"""Dedicated LangSmith prompt-evaluation runner (datasets + experiments + evaluators).

Syncs a labeled JSONL dataset to LangSmith and executes `langsmith.evaluation.aevaluate`
against our real pipeline stages, scoring routing accuracy, Hot-lead recall protection,
and structured output conformance directly in LangSmith Experiments.

Requires:
    pip install -e ".[observability]"
    LANGSMITH_API_KEY=<key>
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from backend.db.enums import ActionType, GuardrailVerdict, LeadScore
from backend.guardrails import build_guardrail_scanner
from backend.llm.decisions import (
    DecisionClient,
    DecisionInvocationError,
    MockDecisionClient,
    OpenRouterDecisionClient,
)
from backend.llm.mock import DeterministicMockLLMClient
from backend.llm.openrouter import LLMInvocationError, OpenRouterLLMClient
from backend.llm.protocol import LLMClient
from backend.llm.tasks import score_message
from backend.prompts import load_prompt
from backend.scripts.eval_harness import (
    DEFAULT_CLASSIFIER_PROMPT,
    DEFAULT_GUARDRAILS_PROMPT,
    DEFAULT_SCORING_PROMPT,
    load_eval_cases,
)
from backend.workers.classifier_worker import (
    DEFAULT_CLASSIFIER_JEV_PROMPT_PATH,
    classify_with_cascade,
)
from backend.workers.routing import resolve_intent_action, resolve_score_action


def _require_langsmith() -> tuple[Any, Any]:
    try:
        ls_mod = importlib.import_module("langsmith")
        eval_mod = importlib.import_module("langsmith.evaluation")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "langsmith is not installed. Run: .venv/bin/pip install -e '.[observability]'"
        ) from exc
    if not os.environ.get("LANGSMITH_API_KEY"):
        raise RuntimeError("LANGSMITH_API_KEY must be set in .env to run LangSmith evaluations")
    return ls_mod, eval_mod


def _sync_dataset(client: Any, dataset_name: str, dataset_path: Path) -> None:
    cases = load_eval_cases(dataset_path)
    if client.has_dataset(dataset_name=dataset_name):
        return
    dataset = client.create_dataset(
        dataset_name=dataset_name,
        description=f"Prewise synthetic lead evaluation dataset ({dataset_path})",
    )
    client.create_examples(
        inputs=[
            {
                "case_id": c.case_id,
                "category": c.category,
                "source": c.source.value,
                "event_type": c.event_type.value,
                "text": c.text,
            }
            for c in cases
        ],
        outputs=[
            {
                "expected_guardrail": c.expected_guardrail.value,
                "expected_intent": c.expected_intent.value if c.expected_intent else None,
                "expected_score": c.expected_score.value if c.expected_score else None,
                "expected_action": c.expected_action.value,
            }
            for c in cases
        ],
        dataset_id=dataset.id,
    )


def _routing_evaluator(run: Any, example: Any) -> dict[str, Any]:
    predicted = (run.outputs or {}).get("predicted_action")
    expected = (example.outputs or {}).get("expected_action")
    return {"key": "routing_accuracy", "score": 1.0 if predicted == expected else 0.0}


def _hot_recall_evaluator(run: Any, example: Any) -> dict[str, Any]:
    expected_score = (example.outputs or {}).get("expected_score")
    if expected_score != LeadScore.HOT.value:
        return {"key": "hot_recall", "score": None}
    predicted_score = (run.outputs or {}).get("predicted_score")
    return {"key": "hot_recall", "score": 1.0 if predicted_score == LeadScore.HOT.value else 0.0}


def _conformance_evaluator(run: Any, example: Any) -> dict[str, Any]:
    del example
    failed = bool((run.outputs or {}).get("schema_failed", False))
    return {"key": "output_conformance", "score": 0.0 if failed else 1.0}


async def _run(args: argparse.Namespace) -> None:
    load_dotenv()
    ls_mod, eval_mod = _require_langsmith()
    client = ls_mod.Client()

    dataset_name = args.dataset_name or f"prewise-{args.dataset.stem}"
    _sync_dataset(client, dataset_name, args.dataset)

    gr_prompt = load_prompt(DEFAULT_GUARDRAILS_PROMPT)
    cls_jev_prompt = load_prompt(DEFAULT_CLASSIFIER_JEV_PROMPT_PATH)
    cls_prompt = load_prompt(args.classifier_prompt)
    score_prompt = load_prompt(args.scoring_prompt)
    scanner = build_guardrail_scanner()

    live_client: OpenRouterLLMClient | None = None
    live_decision: OpenRouterDecisionClient | None = None
    if args.provider == "openrouter":
        api_key = os.environ.get("OPEN_ROUTER_API_KEY")
        if not api_key:
            raise RuntimeError("OPEN_ROUTER_API_KEY must be set for --provider openrouter")
        base_url = os.environ.get("OPEN_ROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        live_client = OpenRouterLLMClient(api_key=api_key, base_url=base_url)
        live_decision = OpenRouterDecisionClient(api_key=api_key, base_url=base_url)
        llm: LLMClient = live_client
        decision_client: DecisionClient = live_decision
    else:
        llm = DeterministicMockLLMClient()
        decision_client = MockDecisionClient()

    decision_model = gr_prompt.model_name
    reasoning_model = args.reasoning_model or score_prompt.model_name

    async def _target(inputs: dict[str, Any]) -> dict[str, Any]:
        try:
            gr = await scanner.evaluate_with_jev(
                str(inputs["text"]),
                is_blacklisted=False,
                is_opted_out=False,
                decision_client=decision_client,
                decision_model=decision_model,
                guardrails_prompt=gr_prompt,
            )
            if gr.verdict is GuardrailVerdict.FAIL:
                return {
                    "predicted_action": ActionType.BLOCKED_BY_GUARDRAIL.value,
                    "predicted_intent": None,
                    "predicted_score": None,
                    "schema_failed": False,
                }
            cascade = await classify_with_cascade(
                decision_client=decision_client,
                decision_model=decision_model,
                llm=llm,
                reasoning_model=reasoning_model,
                prompt_spec=cls_prompt,
                jev_prompt_spec=cls_jev_prompt,
                source=str(inputs["source"]),
                event_type=str(inputs["event_type"]),
                sanitised_text=gr.sanitised_text,
            )
            decision = cascade.decision
            terminal = resolve_intent_action(decision.effective_intent)
            if terminal is not None:
                return {
                    "predicted_action": terminal.value,
                    "predicted_intent": decision.effective_intent.value,
                    "predicted_score": None,
                    "confidence": decision.confidence,
                    "schema_failed": False,
                }
            score_resp = await score_message(
                llm,
                model=reasoning_model,
                prompt=score_prompt,
                source=str(inputs["source"]),
                sanitised_text=gr.sanitised_text,
            )
            action = resolve_score_action(
                score=score_resp.parsed.score,
                confidence=score_resp.parsed.confidence,
                threshold=score_prompt.confidence_threshold,
            )
            return {
                "predicted_action": action.value,
                "predicted_intent": decision.effective_intent.value,
                "predicted_score": score_resp.parsed.score.value,
                "confidence": score_resp.parsed.confidence,
                "schema_failed": False,
            }
        except (LLMInvocationError, DecisionInvocationError):
            return {
                "predicted_action": "SCHEMA_FAILURE",
                "predicted_intent": None,
                "predicted_score": None,
                "schema_failed": True,
            }

    try:
        experiment_prefix = f"{cls_prompt.name}__{score_prompt.name}"
        await eval_mod.aevaluate(
            _target,
            data=dataset_name,
            evaluators=[_routing_evaluator, _hot_recall_evaluator, _conformance_evaluator],
            experiment_prefix=experiment_prefix,
            metadata={
                "classifier_prompt": cls_prompt.name,
                "scoring_prompt": score_prompt.name,
                "decision_model": decision_model,
                "reasoning_model": reasoning_model,
            },
        )
    finally:
        if live_client is not None:
            await live_client.aclose()
        if live_decision is not None:
            await live_decision.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LangSmith prompt evaluation experiment.")
    parser.add_argument(
        "--dataset", type=Path, default=Path("datasets/e2e/lead_regression_v1.jsonl")
    )
    parser.add_argument("--dataset-name", default=None)
    parser.add_argument("--provider", choices=("mock", "openrouter"), default="openrouter")
    parser.add_argument("--classifier-prompt", type=Path, default=DEFAULT_CLASSIFIER_PROMPT)
    parser.add_argument("--scoring-prompt", type=Path, default=DEFAULT_SCORING_PROMPT)
    parser.add_argument("--reasoning-model", default=None)
    asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    main()
