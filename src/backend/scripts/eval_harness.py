"""Offline/live evaluation harness: accuracy, per-class metrics, routing, cost, and reports."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from backend.db.enums import (
    ActionType,
    ClassificationIntent,
    EventType,
    GuardrailVerdict,
    LeadScore,
    LeadSource,
)
from backend.guardrails import GuardrailScanner, build_guardrail_scanner
from backend.llm.decisions import (
    DecisionClient,
    DecisionInvocationError,
    MockDecisionClient,
    OpenRouterDecisionClient,
)
from backend.llm.mock import DeterministicMockLLMClient
from backend.llm.openrouter import LLMInvocationError, OpenRouterLLMClient
from backend.llm.protocol import LLMClient, LLMResponse
from backend.llm.tasks import classify_message, score_message
from backend.prompts import PromptSpec, load_prompt
from backend.workers.classifier_worker import (
    DEFAULT_CLASSIFIER_JEV_PROMPT_PATH,
    classify_with_cascade,
)
from backend.workers.lead_processor import evaluate_duplicate_with_jev
from backend.workers.routing import (
    resolve_intent_action,
    resolve_score_action,
)

DEFAULT_GUARDRAILS_PROMPT = Path("prompts/guardrails/fast-v1.json")
DEFAULT_CLASSIFIER_PROMPT = Path("prompts/classifier/intent-cot-v2.json")
DEFAULT_SCORING_PROMPT = Path("prompts/scoring/lead-rubric-cot-v2.json")
DEFAULT_DEDUP_PROMPT = Path("prompts/dedup/active-lead-v1.json")

# Approximate public list prices in USD per 1M tokens (prompt, completion).
# The harness labels cost as an estimate; update this table when provider prices change.
MODEL_PRICING_PER_MILLION: dict[str, tuple[float, float]] = {
    "google/gemini-3.1-flash-lite": (0.10, 0.40),
    "google/gemini-3.8-flash": (0.30, 2.50),
    "google/gemini-2.5-flash": (0.30, 2.50),
}


class EvalLeadCase(BaseModel):
    """Single labeled evaluation case in data/eval_leads_*.jsonl."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    source: LeadSource
    event_type: EventType
    sender_key: str = Field(min_length=1)
    text: str = Field(min_length=1)
    expected_guardrail: GuardrailVerdict
    expected_intent: ClassificationIntent | None = None
    expected_score: LeadScore | None = None
    expected_action: ActionType
    is_duplicate: bool = False
    expected_fields: dict[str, str] = Field(default_factory=dict)


class ClassMetrics(BaseModel):
    """Precision/recall/F1 for one score class."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    support: int
    precision: float
    recall: float
    f1: float


class EvalFailure(BaseModel):
    """Single case that missed its expected action or score."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str
    category: str
    expected_action: ActionType
    predicted_action: ActionType
    expected_score: LeadScore | None
    predicted_score: LeadScore | None
    expected_intent: ClassificationIntent | None
    predicted_intent: ClassificationIntent | None
    text: str


class ConfidenceStabilityCase(BaseModel):
    """Result of repeating the exact same input N times to measure confidence variance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str
    stage: str
    labels: list[str]
    confidences: list[float]
    spread: float
    label_consistent: bool
    within_tolerance: bool


class EvalCaseTrace(BaseModel):
    """Per-case trace showing sanitized input, model decisions, extracted fields, and latency."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str
    category: str
    source: str
    sanitised_input: str
    guardrail_verdict: str
    predicted_intent: str | None
    predicted_score: str | None
    confidence: float | None
    extracted_fields: dict[str, str]
    expected_action: str
    predicted_action: str
    passed: bool
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float


class EvalReport(BaseModel):
    """Structured evaluation summary with routing, scoring, field, stability, and cost metrics."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset: str
    generated_at: datetime
    classifier_prompt: str
    scoring_prompt: str
    guardrails_prompt: str
    reasoning_model: str
    fast_model: str
    total_cases: int
    routing_correct: int
    routing_accuracy: float
    guardrail_blocks: int
    guardrail_expected_blocks: int
    guardrail_correct: int
    guardrail_accuracy: float
    escalations: int
    duplicates_skipped: int
    duplicates_expected: int
    score_total: int
    score_correct: int
    score_accuracy: float
    hot_recall: float
    confusion_matrix: dict[str, dict[str, int]]
    per_class_metrics: dict[str, ClassMetrics]
    field_accuracy: dict[str, float]
    routing_counts: dict[str, int]
    failure_cases: list[EvalFailure]
    avg_prompt_tokens: float
    avg_completion_tokens: float
    cached_tokens: int
    avg_latency_ms: float
    schema_failures: int
    conformance_rate: float
    reported_cost_usd: float
    estimated_cost_usd: float
    confidence_stability_runs: int = 3
    confidence_stability_tolerance: float = 0.10
    confidence_stability_checked: int = 0
    confidence_stability_passed: int = 0
    confidence_stability_rate: float = 1.0
    confidence_stability_details: list[ConfidenceStabilityCase] = Field(default_factory=list)
    case_traces: list[EvalCaseTrace] = Field(default_factory=list)


@dataclass(frozen=True)
class _CaseOutcome:
    action: ActionType | None
    guardrail_verdict: GuardrailVerdict | None
    sanitised_input: str
    original_intent: ClassificationIntent | None
    effective_intent: ClassificationIntent | None
    score: LeadScore | None
    confidence: float | None
    extracted_fields: dict[str, str]
    tokens: tuple[tuple[str, int, int], ...]
    cached_tokens: int
    cost_usd: float
    schema_failed: bool
    latency_ms: float


def load_eval_cases(path: Path) -> list[EvalLeadCase]:
    """Load and validate an evaluation JSONL dataset."""
    cases = [
        EvalLeadCase.model_validate_json(line.strip())
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not cases:
        raise ValueError(f"Empty eval dataset: {path}")
    return cases


TResponse = TypeVar("TResponse", bound=BaseModel)


def _usage(
    response: LLMResponse[TResponse],
) -> tuple[str, int, int]:
    return (response.model_name, response.prompt_tokens, response.completion_tokens)


async def _evaluate_case(
    case: EvalLeadCase,
    *,
    llm: LLMClient,
    decision_client: DecisionClient,
    scanner: GuardrailScanner,
    guardrails_prompt: PromptSpec,
    cls_jev_prompt: PromptSpec,
    cls_prompt: PromptSpec,
    score_prompt: PromptSpec,
    dedup_prompt: PromptSpec,
    reasoning_model: str,
    decision_model: str,
    seen_senders: dict[str, list[str]],
) -> _CaseOutcome:
    t0 = time.perf_counter()
    tokens: list[tuple[str, int, int]] = []
    cached = 0
    cost = 0.0

    try:
        gr = await scanner.evaluate_with_jev(
            case.text,
            is_blacklisted=False,
            is_opted_out=False,
            decision_client=decision_client,
            decision_model=decision_model,
            guardrails_prompt=guardrails_prompt,
        )
        cost += gr.cost_usd
        if gr.verdict is GuardrailVerdict.FAIL:
            return _CaseOutcome(
                action=ActionType.BLOCKED_BY_GUARDRAIL,
                guardrail_verdict=gr.verdict,
                sanitised_input=gr.sanitised_text,
                original_intent=None,
                effective_intent=None,
                score=None,
                confidence=None,
                extracted_fields={},
                tokens=tuple(tokens),
                cached_tokens=cached,
                cost_usd=cost,
                schema_failed=False,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        cascade = await classify_with_cascade(
            decision_client=decision_client,
            decision_model=decision_model,
            llm=llm,
            reasoning_model=reasoning_model,
            prompt_spec=cls_prompt,
            jev_prompt_spec=cls_jev_prompt,
            source=case.source.value,
            event_type=case.event_type.value,
            sanitised_text=gr.sanitised_text,
        )
        if cascade.prompt_tokens > 0 or cascade.completion_tokens > 0:
            tokens.append((cascade.model_name, cascade.prompt_tokens, cascade.completion_tokens))
        cached += cascade.cached_tokens
        cost += cascade.cost_usd
        decision = cascade.decision
        terminal_action = resolve_intent_action(decision.effective_intent)
        if terminal_action is not None:
            return _CaseOutcome(
                action=terminal_action,
                guardrail_verdict=gr.verdict,
                sanitised_input=gr.sanitised_text,
                original_intent=decision.original_intent,
                effective_intent=decision.effective_intent,
                score=None,
                confidence=decision.confidence,
                extracted_fields={},
                tokens=tuple(tokens),
                cached_tokens=cached,
                cost_usd=cost,
                schema_failed=False,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if case.sender_key in seen_senders:
            dedup_eval = await evaluate_duplicate_with_jev(
                decision_client=decision_client,
                decision_model=decision_model,
                existing_texts=seen_senders[case.sender_key],
                sanitised_text=gr.sanitised_text,
                question_key=dedup_prompt.question_key or "dedup_verdict",
                instructions=dedup_prompt.system_prompt,
                criteria=dedup_prompt.criteria,
                confidence_threshold=dedup_prompt.confidence_threshold,
            )
            cost += dedup_eval.cost_usd
            if dedup_eval.is_duplicate:
                return _CaseOutcome(
                    action=ActionType.SKIP_DUPLICATE,
                    guardrail_verdict=gr.verdict,
                    sanitised_input=gr.sanitised_text,
                    original_intent=decision.original_intent,
                    effective_intent=decision.effective_intent,
                    score=None,
                    confidence=dedup_eval.confidence,
                    extracted_fields={},
                    tokens=tuple(tokens),
                    cached_tokens=cached,
                    cost_usd=cost,
                    schema_failed=False,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                )

        seen_senders.setdefault(case.sender_key, []).append(gr.sanitised_text)
        score_resp = await score_message(
            llm,
            model=reasoning_model,
            prompt=score_prompt,
            source=case.source.value,
            sanitised_text=gr.sanitised_text,
        )
        tokens.append(_usage(score_resp))
        cached += score_resp.cached_tokens
        cost += score_resp.cost_usd
        action = resolve_score_action(
            score=score_resp.parsed.score,
            confidence=score_resp.parsed.confidence,
            threshold=score_prompt.confidence_threshold,
        )
        extracted = {
            key: value
            for key, value in score_resp.parsed.extracted_fields.model_dump().items()
            if isinstance(value, str) and value
        }
        return _CaseOutcome(
            action=action,
            guardrail_verdict=gr.verdict,
            sanitised_input=gr.sanitised_text,
            original_intent=decision.original_intent,
            effective_intent=decision.effective_intent,
            score=score_resp.parsed.score,
            confidence=score_resp.parsed.confidence,
            extracted_fields=extracted,
            tokens=tuple(tokens),
            cached_tokens=cached,
            cost_usd=cost,
            schema_failed=False,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
    except (LLMInvocationError, DecisionInvocationError):
        return _CaseOutcome(
            action=None,
            guardrail_verdict=None,
            sanitised_input=case.text,
            original_intent=None,
            effective_intent=None,
            score=None,
            confidence=None,
            extracted_fields={},
            tokens=tuple(tokens),
            cached_tokens=cached,
            cost_usd=cost,
            schema_failed=True,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )


def _normalise_text(value: str) -> list[str]:
    return "".join(ch.lower() if ch.isalnum() else " " for ch in value).split()


def _field_matches(actual: str, expected: str) -> bool:
    actual_tokens = set(_normalise_text(actual))
    expected_tokens = set(_normalise_text(expected))
    if not actual_tokens or not expected_tokens:
        return False
    if expected.lower() in actual.lower() or actual.lower() in expected.lower():
        return True
    overlap = len(actual_tokens & expected_tokens) / len(expected_tokens)
    return overlap >= 0.5


def _estimate_cost(tokens: list[tuple[str, int, int]]) -> float:
    total = 0.0
    for model_name, prompt_tokens, completion_tokens in tokens:
        if model_name.startswith("mock/"):
            continue
        pricing = MODEL_PRICING_PER_MILLION.get(model_name)
        if pricing is None:
            continue
        prompt_price, completion_price = pricing
        total += (prompt_tokens * prompt_price + completion_tokens * completion_price) / 1_000_000
    return round(total, 6)


def _class_metrics(confusion: dict[str, dict[str, int]]) -> dict[str, ClassMetrics]:
    labels = [score.value for score in LeadScore]
    metrics: dict[str, ClassMetrics] = {}
    for label in labels:
        true_positive = confusion[label][label]
        false_positive = sum(confusion[other][label] for other in labels if other != label)
        false_negative = sum(confusion[label][other] for other in labels if other != label)
        support = sum(confusion[label].values())
        precision = (
            true_positive / (true_positive + false_positive)
            if (true_positive + false_positive)
            else 0.0
        )
        recall = (
            true_positive / (true_positive + false_negative)
            if (true_positive + false_negative)
            else 0.0
        )
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        metrics[label] = ClassMetrics(
            support=support,
            precision=round(precision, 4),
            recall=round(recall, 4),
            f1=round(f1, 4),
        )
    return metrics


async def run_confidence_stability_check(
    cases: list[EvalLeadCase],
    *,
    llm: LLMClient,
    scanner: GuardrailScanner,
    cls_prompt: PromptSpec,
    score_prompt: PromptSpec,
    reasoning_model: str,
    runs: int = 3,
    max_cases: int = 5,
    tolerance: float = 0.10,
) -> list[ConfidenceStabilityCase]:
    """Repeat the same input N times and verify label consistency and confidence within +/-tolerance."""
    if runs < 2 or max_cases <= 0:
        return []

    selected: list[EvalLeadCase] = []
    seen_categories: set[str] = set()
    for case in cases:
        if case.expected_guardrail is GuardrailVerdict.FAIL or case.is_duplicate:
            continue
        if case.category not in seen_categories:
            selected.append(case)
            seen_categories.add(case.category)
        if len(selected) >= max_cases:
            break

    results: list[ConfidenceStabilityCase] = []
    for case in selected:
        det = scanner.evaluate_deterministic(case.text, is_blacklisted=False, is_opted_out=False)
        sanitised = det.sanitised_text
        labels: list[str] = []
        confidences: list[float] = []
        stage = "scoring" if case.expected_score is not None else "classifier"

        for _ in range(runs):
            try:
                if stage == "scoring":
                    resp = await score_message(
                        llm,
                        model=reasoning_model,
                        prompt=score_prompt,
                        source=case.source.value,
                        sanitised_text=sanitised,
                    )
                    labels.append(resp.parsed.score.value)
                    confidences.append(round(resp.parsed.confidence, 4))
                else:
                    cls_resp = await classify_message(
                        llm,
                        model=reasoning_model,
                        prompt=cls_prompt,
                        source=case.source.value,
                        event_type=case.event_type.value,
                        sanitised_text=sanitised,
                    )
                    labels.append(cls_resp.parsed.intent.value)
                    confidences.append(round(cls_resp.parsed.confidence, 4))
            except LLMInvocationError:
                labels.append("ERROR")
                confidences.append(0.0)

        spread = round(max(confidences) - min(confidences), 4) if confidences else 0.0
        label_consistent = len(set(labels)) == 1 and labels[0] != "ERROR"
        within_tolerance = label_consistent and spread <= tolerance
        results.append(
            ConfidenceStabilityCase(
                case_id=case.case_id,
                stage=stage,
                labels=labels,
                confidences=confidences,
                spread=spread,
                label_consistent=label_consistent,
                within_tolerance=within_tolerance,
            )
        )
    return results


async def run_eval(
    dataset_path: Path,
    *,
    llm: LLMClient,
    decision_client: DecisionClient | None = None,
    guardrails_prompt_path: Path = DEFAULT_GUARDRAILS_PROMPT,
    classifier_jev_prompt_path: Path = DEFAULT_CLASSIFIER_JEV_PROMPT_PATH,
    classifier_prompt_path: Path = DEFAULT_CLASSIFIER_PROMPT,
    scoring_prompt_path: Path = DEFAULT_SCORING_PROMPT,
    dedup_prompt_path: Path = DEFAULT_DEDUP_PROMPT,
    reasoning_model: str | None = None,
    fast_model: str | None = None,
    scanner: GuardrailScanner | None = None,
    stability_runs: int = 3,
    stability_cases: int = 5,
    stability_tolerance: float = 0.10,
) -> EvalReport:
    """Execute the production Jev-cascade pipeline over a labeled dataset."""
    cases = load_eval_cases(dataset_path)
    guardrails_prompt = load_prompt(guardrails_prompt_path)
    cls_jev_prompt = load_prompt(classifier_jev_prompt_path)
    cls_prompt = load_prompt(classifier_prompt_path)
    score_prompt = load_prompt(scoring_prompt_path)
    dedup_prompt = load_prompt(dedup_prompt_path)
    guardrail_scanner = scanner or build_guardrail_scanner()
    resolved_decision_client: DecisionClient = decision_client or MockDecisionClient()
    resolved_reasoning_model = reasoning_model or score_prompt.model_name
    resolved_decision_model = fast_model or guardrails_prompt.model_name

    seen_senders: dict[str, list[str]] = {}
    routing_correct = 0
    guardrail_blocks = 0
    guardrail_expected_blocks = 0
    guardrail_correct = 0
    escalations = 0
    duplicates_skipped = 0
    duplicates_expected = 0
    score_total = 0
    score_correct = 0
    hot_tp = 0
    hot_fn = 0
    latencies: list[float] = []
    prompt_tokens_list: list[int] = []
    completion_tokens_list: list[int] = []
    all_tokens: list[tuple[str, int, int]] = []
    total_cached_tokens = 0
    total_reported_cost = 0.0
    schema_failures = 0
    routing_counts: dict[str, int] = defaultdict(int)
    failures: list[EvalFailure] = []
    case_traces: list[EvalCaseTrace] = []
    field_hits: dict[str, int] = defaultdict(int)
    field_totals: dict[str, int] = defaultdict(int)

    labels = [s.value for s in LeadScore]
    cm: dict[str, dict[str, int]] = {exp: dict.fromkeys(labels, 0) for exp in labels}

    for case in cases:
        outcome = await _evaluate_case(
            case,
            llm=llm,
            decision_client=resolved_decision_client,
            scanner=guardrail_scanner,
            guardrails_prompt=guardrails_prompt,
            cls_jev_prompt=cls_jev_prompt,
            cls_prompt=cls_prompt,
            score_prompt=score_prompt,
            dedup_prompt=dedup_prompt,
            reasoning_model=resolved_reasoning_model,
            decision_model=resolved_decision_model,
            seen_senders=seen_senders,
        )
        latencies.append(outcome.latency_ms)
        case_prompt_tokens = sum(t[1] for t in outcome.tokens)
        case_completion_tokens = sum(t[2] for t in outcome.tokens)
        if case_prompt_tokens > 0:
            prompt_tokens_list.append(case_prompt_tokens)
            completion_tokens_list.append(case_completion_tokens)
        all_tokens.extend(outcome.tokens)
        total_cached_tokens += outcome.cached_tokens
        total_reported_cost += outcome.cost_usd
        if outcome.schema_failed:
            schema_failures += 1
        routing_counts[
            outcome.action.value if outcome.action is not None else "SCHEMA_FAILURE"
        ] += 1

        if case.expected_guardrail is GuardrailVerdict.FAIL:
            guardrail_expected_blocks += 1
        if outcome.guardrail_verdict is case.expected_guardrail:
            guardrail_correct += 1
        if outcome.action is ActionType.BLOCKED_BY_GUARDRAIL:
            guardrail_blocks += 1
        if outcome.action is ActionType.ESCALATE_HUMAN:
            escalations += 1
        if outcome.action is ActionType.SKIP_DUPLICATE:
            duplicates_skipped += 1
        if case.is_duplicate:
            duplicates_expected += 1
        if outcome.action is case.expected_action:
            routing_correct += 1

        if case.expected_score is not None:
            score_total += 1
            if outcome.score is not None:
                cm[case.expected_score.value][outcome.score.value] += 1
                if outcome.score is case.expected_score:
                    score_correct += 1
            if case.expected_score is LeadScore.HOT:
                if outcome.score is LeadScore.HOT:
                    hot_tp += 1
                else:
                    hot_fn += 1

        for field_name, expected_value in case.expected_fields.items():
            field_totals[field_name] += 1
            actual_value = outcome.extracted_fields.get(field_name, "")
            if actual_value and _field_matches(actual_value, expected_value):
                field_hits[field_name] += 1

        action_mismatch = outcome.action is not case.expected_action
        score_mismatch = (
            case.expected_score is not None and outcome.score is not case.expected_score
        )
        intent_mismatch = (
            case.expected_intent is not None
            and outcome.effective_intent is not case.expected_intent
        )
        if action_mismatch or score_mismatch or intent_mismatch:
            failures.append(
                EvalFailure(
                    case_id=case.case_id,
                    category=case.category,
                    expected_action=case.expected_action,
                    predicted_action=outcome.action or ActionType.ESCALATE_HUMAN,
                    expected_score=case.expected_score,
                    predicted_score=outcome.score,
                    expected_intent=case.expected_intent,
                    predicted_intent=outcome.effective_intent,
                    text=case.text,
                )
            )
        case_traces.append(
            EvalCaseTrace(
                case_id=case.case_id,
                category=case.category,
                source=case.source.value,
                sanitised_input=outcome.sanitised_input,
                guardrail_verdict=(
                    outcome.guardrail_verdict.value if outcome.guardrail_verdict else "ERROR"
                ),
                predicted_intent=(
                    outcome.effective_intent.value if outcome.effective_intent else None
                ),
                predicted_score=outcome.score.value if outcome.score else None,
                confidence=outcome.confidence,
                extracted_fields=outcome.extracted_fields,
                expected_action=case.expected_action.value,
                predicted_action=(
                    outcome.action.value if outcome.action is not None else "SCHEMA_FAILURE"
                ),
                passed=not (action_mismatch or score_mismatch or intent_mismatch),
                prompt_tokens=case_prompt_tokens,
                completion_tokens=case_completion_tokens,
                latency_ms=round(outcome.latency_ms, 1),
            )
        )

    stability_details = await run_confidence_stability_check(
        cases,
        llm=llm,
        scanner=guardrail_scanner,
        cls_prompt=cls_prompt,
        score_prompt=score_prompt,
        reasoning_model=resolved_reasoning_model,
        runs=stability_runs,
        max_cases=stability_cases,
        tolerance=stability_tolerance,
    )
    stability_passed = sum(1 for item in stability_details if item.within_tolerance)
    stability_rate = stability_passed / len(stability_details) if stability_details else 1.0

    hot_recall = hot_tp / (hot_tp + hot_fn) if (hot_tp + hot_fn) > 0 else 1.0
    return EvalReport(
        dataset=str(dataset_path),
        generated_at=datetime.now(UTC),
        classifier_prompt=cls_prompt.name,
        scoring_prompt=score_prompt.name,
        guardrails_prompt=guardrails_prompt.name,
        reasoning_model=resolved_reasoning_model,
        fast_model=resolved_decision_model,
        total_cases=len(cases),
        routing_correct=routing_correct,
        routing_accuracy=routing_correct / len(cases),
        guardrail_blocks=guardrail_blocks,
        guardrail_expected_blocks=guardrail_expected_blocks,
        guardrail_correct=guardrail_correct,
        guardrail_accuracy=guardrail_correct / len(cases),
        escalations=escalations,
        duplicates_skipped=duplicates_skipped,
        duplicates_expected=duplicates_expected,
        score_total=score_total,
        score_correct=score_correct,
        score_accuracy=score_correct / score_total if score_total else 1.0,
        hot_recall=hot_recall,
        confusion_matrix=cm,
        per_class_metrics=_class_metrics(cm),
        field_accuracy={
            field_name: round(field_hits[field_name] / total, 4)
            for field_name, total in sorted(field_totals.items())
            if total
        },
        routing_counts=dict(sorted(routing_counts.items())),
        failure_cases=failures,
        avg_prompt_tokens=(
            sum(prompt_tokens_list) / len(prompt_tokens_list) if prompt_tokens_list else 0.0
        ),
        avg_completion_tokens=(
            sum(completion_tokens_list) / len(completion_tokens_list)
            if completion_tokens_list
            else 0.0
        ),
        cached_tokens=total_cached_tokens,
        avg_latency_ms=sum(latencies) / len(latencies),
        schema_failures=schema_failures,
        conformance_rate=(len(cases) - schema_failures) / len(cases),
        reported_cost_usd=round(total_reported_cost, 6),
        estimated_cost_usd=_estimate_cost(all_tokens),
        confidence_stability_runs=stability_runs,
        confidence_stability_tolerance=stability_tolerance,
        confidence_stability_checked=len(stability_details),
        confidence_stability_passed=stability_passed,
        confidence_stability_rate=round(stability_rate, 4),
        confidence_stability_details=stability_details,
        case_traces=case_traces,
    )


def render_traces_markdown(report: EvalReport) -> str:
    """Render per-case input/output traces for full audit inspection."""
    lines = [
        f"# Evaluation Run Traces — {report.dataset}",
        "",
        f"- Generated: {report.generated_at.isoformat()}",
        f"- Prompts: `{report.guardrails_prompt}`, `{report.classifier_prompt}`, `{report.scoring_prompt}`",
        f"- Models: reasoning `{report.reasoning_model}`, fast `{report.fast_model}`",
        "",
        "| Case | Category | Sanitised Input | Guardrail | Intent / Score (Conf) | Expected -> Predicted | Tokens (In/Out) | Latency | Pass |",
        "| --- | --- | --- | --- | --- | --- | ---: | ---: | :---: |",
    ]
    for t in report.case_traces:
        snippet = t.sanitised_input.replace("|", "\\|").replace("\n", " ")
        if len(snippet) > 72:
            snippet = snippet[:71] + "…"
        decision = t.predicted_score or t.predicted_intent or "—"
        if t.confidence is not None:
            decision = f"{decision} ({t.confidence:.2f})"
        mark = "PASS" if t.passed else "FAIL"
        lines.append(
            f"| `{t.case_id}` | {t.category} | {snippet} | {t.guardrail_verdict} | "
            f"{decision} | `{t.expected_action}` -> `{t.predicted_action}` | "
            f"{t.prompt_tokens}/{t.completion_tokens} | {t.latency_ms:.1f} ms | {mark} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_markdown(report: EvalReport) -> str:
    """Render one EvalReport as a concise Markdown report."""
    lines = [
        f"# Evaluation Report — {report.dataset}",
        "",
        f"- Generated: {report.generated_at.isoformat()}",
        f"- Prompts: guardrails `{report.guardrails_prompt}`, classifier `{report.classifier_prompt}`, scoring `{report.scoring_prompt}`",
        f"- Models: reasoning `{report.reasoning_model}`, fast `{report.fast_model}`",
        "",
        "## Headline",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Total cases | {report.total_cases} |",
        f"| Routing accuracy | {report.routing_accuracy:.1%} ({report.routing_correct}/{report.total_cases}) |",
        f"| Guardrail accuracy | {report.guardrail_accuracy:.1%} ({report.guardrail_correct}/{report.total_cases}) |",
        f"| Guardrail blocks | {report.guardrail_blocks} (expected {report.guardrail_expected_blocks}) |",
        f"| Score accuracy | {report.score_accuracy:.1%} ({report.score_correct}/{report.score_total}) |",
        f"| HOT recall | {report.hot_recall:.1%} |",
        f"| Duplicates skipped | {report.duplicates_skipped}/{report.duplicates_expected} expected |",
        f"| Escalations | {report.escalations} |",
        f"| Avg prompt tokens / case | {report.avg_prompt_tokens:.1f} |",
        f"| Avg completion tokens / case | {report.avg_completion_tokens:.1f} |",
        f"| Avg latency | {report.avg_latency_ms:.1f} ms |",
        f"| Output conformance | {report.conformance_rate:.1%} ({report.schema_failures} schema failures) |",
        f"| Confidence stability ({report.confidence_stability_runs}x, ±{report.confidence_stability_tolerance:.0%}) | {report.confidence_stability_rate:.1%} ({report.confidence_stability_passed}/{report.confidence_stability_checked}) |",
        f"| Estimated cost | ${report.estimated_cost_usd:.6f} |",
        "",
        "## Per-class score metrics",
        "",
        "| Class | Support | Precision | Recall | F1 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for label, metrics in report.per_class_metrics.items():
        lines.append(
            f"| {label} | {metrics.support} | {metrics.precision:.3f} | "
            f"{metrics.recall:.3f} | {metrics.f1:.3f} |"
        )

    labels = list(report.per_class_metrics)
    lines += [
        "",
        "## Confusion matrix",
        "",
        "| Expected \\ Predicted | " + " | ".join(labels) + " |",
    ]
    lines.append("| --- | " + " | ".join("---:" for _ in labels) + " |")
    for expected in labels:
        row = report.confusion_matrix[expected]
        lines.append(f"| {expected} | " + " | ".join(str(row[p]) for p in labels) + " |")

    lines += ["", "## Routing counts", ""]
    for action, count in report.routing_counts.items():
        lines.append(f"- `{action}`: {count}")

    if report.field_accuracy:
        lines += ["", "## Extracted-field accuracy", ""]
        for field_name, score in report.field_accuracy.items():
            lines.append(f"- `{field_name}`: {score:.1%}")

    lines += ["", "## Failure analysis", ""]
    if not report.failure_cases:
        lines.append("No mismatches.")
    else:
        for failure in report.failure_cases:
            lines.append(
                f"- **{failure.case_id}** ({failure.category}): expected "
                f"`{failure.expected_action}` / `{failure.expected_score}` / "
                f"`{failure.expected_intent}`, got `{failure.predicted_action}` / "
                f"`{failure.predicted_score}` / `{failure.predicted_intent}` — "
                f"{failure.text[:140]}"
            )
    lines.append("")
    return "\n".join(lines)


def _build_live_client() -> OpenRouterLLMClient:
    load_dotenv()
    api_key = os.environ.get("OPEN_ROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPEN_ROUTER_API_KEY must be set for --provider openrouter")
    base_url = os.environ.get("OPEN_ROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "30"))
    return OpenRouterLLMClient(
        api_key=api_key,
        base_url=base_url,
        timeout_seconds=timeout,
        max_retries=3,
    )


async def _run_cli(args: argparse.Namespace) -> None:
    live_client: OpenRouterLLMClient | None = None
    live_decision_client: OpenRouterDecisionClient | None = None
    if args.provider == "openrouter":
        live_client = _build_live_client()
        llm: LLMClient = live_client
        live_decision_client = OpenRouterDecisionClient(
            api_key=os.environ["OPEN_ROUTER_API_KEY"],
            base_url=os.environ.get("OPEN_ROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            timeout_seconds=float(os.environ.get("LLM_TIMEOUT_SECONDS", "30")),
            max_retries=3,
        )
        decision_client: DecisionClient = live_decision_client
    else:
        llm = DeterministicMockLLMClient()
        decision_client = MockDecisionClient()

    reasoning_model = args.reasoning_model or os.environ.get("LLM_REASONING_MODEL")
    fast_model = args.fast_model or os.environ.get("LLM_DECISION_MODEL")
    try:
        classifier_paths: list[Path]
        if args.compare_classifiers:
            classifier_paths = [
                Path("prompts/classifier") / f"{version.strip()}.json"
                for version in args.compare_classifiers.split(",")
                if version.strip()
            ]
        else:
            classifier_paths = [args.classifier_prompt]

        reports: list[EvalReport] = []
        scanner = build_guardrail_scanner()
        for classifier_path in classifier_paths:
            report = await run_eval(
                args.dataset,
                llm=llm,
                decision_client=decision_client,
                guardrails_prompt_path=args.guardrails_prompt,
                classifier_prompt_path=classifier_path,
                scoring_prompt_path=args.scoring_prompt,
                dedup_prompt_path=args.dedup_prompt,
                reasoning_model=reasoning_model,
                fast_model=fast_model,
                scanner=scanner,
                stability_runs=args.stability_runs,
                stability_cases=args.stability_cases,
                stability_tolerance=args.stability_tolerance,
            )
            reports.append(report)
    finally:
        if live_client is not None:
            await live_client.aclose()
        if live_decision_client is not None:
            await live_decision_client.aclose()

    payload: object = (
        reports[0].model_dump(mode="json")
        if len(reports) == 1
        else {"reports": [report.model_dump(mode="json") for report in reports]}
    )
    print(json.dumps(payload, indent=2))

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        markdown_path = args.output.with_suffix(".md")
        markdown = "\n\n---\n\n".join(render_markdown(report) for report in reports)
        markdown_path.write_text(markdown, encoding="utf-8")
        traces_path = args.output.with_name(f"{args.output.stem}-traces.md")
        traces_md = "\n\n---\n\n".join(render_traces_markdown(report) for report in reports)
        traces_path.write_text(traces_md, encoding="utf-8")
        print(f"Wrote {args.output}, {markdown_path}, and {traces_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the evaluation harness.")
    parser.add_argument("--dataset", type=Path, default=Path("datasets/e2e/eval_leads_30.jsonl"))
    parser.add_argument("--provider", choices=("mock", "openrouter"), default="mock")
    parser.add_argument("--guardrails-prompt", type=Path, default=DEFAULT_GUARDRAILS_PROMPT)
    parser.add_argument("--classifier-prompt", type=Path, default=DEFAULT_CLASSIFIER_PROMPT)
    parser.add_argument("--scoring-prompt", type=Path, default=DEFAULT_SCORING_PROMPT)
    parser.add_argument("--dedup-prompt", type=Path, default=DEFAULT_DEDUP_PROMPT)
    parser.add_argument("--compare-classifiers", default=None)
    parser.add_argument("--reasoning-model", default=None)
    parser.add_argument("--fast-model", default=None)
    parser.add_argument("--stability-runs", type=int, default=3)
    parser.add_argument("--stability-cases", type=int, default=5)
    parser.add_argument("--stability-tolerance", type=float, default=0.10)
    parser.add_argument("--output", type=Path, default=None)
    asyncio.run(_run_cli(parser.parse_args()))


if __name__ == "__main__":
    main()
