"""Test bed verifying Jev Decisions API, Guardrails context profanity, Classifier cascade, and 90-day dedup."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar
from unittest.mock import AsyncMock, Mock

import httpx
from pydantic import BaseModel

from backend.db.enums import ClassificationIntent, GuardrailReason, GuardrailVerdict
from backend.guardrails import build_guardrail_scanner
from backend.llm.decisions import (
    ChoiceDecision,
    MockDecisionClient,
    OpenRouterDecisionClient,
)
from backend.llm.mock import DeterministicMockLLMClient
from backend.llm.protocol import LLMResponse
from backend.prompts import load_prompt
from backend.workers.classifier_worker import classify_with_cascade
from backend.workers.lead_processor import evaluate_duplicate_with_jev

REPO_ROOT = Path(__file__).resolve().parents[2]
GUARDRAILS_PROMPT = load_prompt(REPO_ROOT / "prompts/guardrails/fast-v1.json")
CLASSIFIER_PROMPT = load_prompt(REPO_ROOT / "prompts/classifier/intent-cot-v2.json")

TModel = TypeVar("TModel", bound=BaseModel)


class _CountingMockLLM:
    """Wraps DeterministicMockLLMClient and counts reasoning-LLM invocations."""

    def __init__(self) -> None:
        self._inner = DeterministicMockLLMClient()
        self.calls = 0

    async def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        max_tokens: int,
    ) -> LLMResponse[TModel]:
        self.calls += 1
        return await self._inner.complete_structured(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
            max_tokens=max_tokens,
        )


class _CountingDecisionClient:
    """Wraps MockDecisionClient and counts Jev Decisions invocations."""

    def __init__(self) -> None:
        self._inner = MockDecisionClient()
        self.calls = 0

    async def decide_choice(
        self,
        *,
        model: str,
        state: dict[str, object],
        question_key: str,
        instructions: str,
        criteria: dict[str, str],
    ) -> ChoiceDecision:
        self.calls += 1
        return await self._inner.decide_choice(
            model=model,
            state=state,
            question_key=question_key,
            instructions=instructions,
            criteria=criteria,
        )


async def test_guardrails_short_circuits_blacklisted_and_opted_out_before_jev() -> None:
    scanner = build_guardrail_scanner()
    jev = _CountingDecisionClient()

    blacklisted = await scanner.evaluate_with_jev(
        "Reach me at secret@example.com sk-or-v1-00000000000000000000000000000000",
        is_blacklisted=True,
        is_opted_out=False,
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        guardrails_prompt=GUARDRAILS_PROMPT,
    )
    assert blacklisted.verdict is GuardrailVerdict.FAIL
    assert blacklisted.verdict_reason is GuardrailReason.BLACKLISTED
    assert blacklisted.sanitised_text == "[SKIPPED_BLACKLISTED_USER]"
    assert blacklisted.pii_entities == []

    opted_out = await scanner.evaluate_with_jev(
        "Hi again",
        is_blacklisted=False,
        is_opted_out=True,
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        guardrails_prompt=GUARDRAILS_PROMPT,
    )
    assert opted_out.verdict is GuardrailVerdict.FAIL
    assert opted_out.verdict_reason is GuardrailReason.OPTED_OUT
    assert opted_out.sanitised_text == "[SKIPPED_OPTED_OUT_USER]"
    assert jev.calls == 0


async def test_guardrails_jev_passes_casual_profanity_and_blocks_directed_abuse() -> None:
    scanner = build_guardrail_scanner()
    jev = _CountingDecisionClient()

    casual = await scanner.evaluate_with_jev(
        "I need a fucking awesome AI app built next month, $20k budget",
        is_blacklisted=False,
        is_opted_out=False,
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        guardrails_prompt=GUARDRAILS_PROMPT,
    )
    assert casual.verdict is GuardrailVerdict.PASS
    assert casual.verdict_reason is GuardrailReason.NONE

    abusive = await scanner.evaluate_with_jev(
        "go fuck yourself you scammers",
        is_blacklisted=False,
        is_opted_out=False,
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        guardrails_prompt=GUARDRAILS_PROMPT,
    )
    assert abusive.verdict is GuardrailVerdict.FAIL
    assert abusive.verdict_reason is GuardrailReason.PROFANITY
    assert jev.calls == 2


async def test_classifier_cascade_short_circuits_fast_path_and_escalates_leads_and_low_conf() -> (
    None
):
    jev = _CountingDecisionClient()
    llm = _CountingMockLLM()

    # 1. Clear GREETING, OPT_OUT, OUT_OF_SCOPE -> Jev fast-path (0 reasoning LLM calls!)
    for msg, expected in (
        ("Hello!", ClassificationIntent.GREETING),
        ("Please unsubscribe me", ClassificationIntent.OPT_OUT),
        ("Are you hiring React interns?", ClassificationIntent.OUT_OF_SCOPE),
    ):
        res = await classify_with_cascade(
            decision_client=jev,
            decision_model="typesafe/jev-latest",
            llm=llm,
            reasoning_model="google/gemini-3.8-flash",
            prompt_spec=CLASSIFIER_PROMPT,
            source="instagram",
            event_type="dm",
            sanitised_text=msg,
        )
        assert res.decision.effective_intent is expected
        assert res.used_reasoning_llm is False

    assert llm.calls == 0

    # 2. LEAD_INQUIRY, ESCALATION, vague low-conf ("Price?"), conflicting cues -> reasoning LLM
    for msg in (
        "We need an AI chatbot for our CRM, $25k budget this month.",
        "I want a refund and to speak to a human manager.",
        "Price?",
        "Stop texting me, actually wait I need an AI chatbot",
    ):
        res = await classify_with_cascade(
            decision_client=jev,
            decision_model="typesafe/jev-latest",
            llm=llm,
            reasoning_model="google/gemini-3.8-flash",
            prompt_spec=CLASSIFIER_PROMPT,
            source="website",
            event_type="web_form",
            sanitised_text=msg,
        )
        assert res.used_reasoning_llm is True

    assert llm.calls == 4


async def test_90_day_dedup_exact_match_semantic_repeat_and_new_details() -> None:
    jev = _CountingDecisionClient()

    # 1. Exact match -> 100% duplicate, 0 Jev calls
    eval1 = await evaluate_duplicate_with_jev(
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        existing_texts=["Looking for a CRM chatbot"],
        sanitised_text="  looking   for a CRM chatbot ",
    )
    assert eval1.is_duplicate is True
    assert eval1.confidence == 1.0
    assert eval1.model_name == "deterministic/exact-match"
    assert jev.calls == 0

    # 2. Semantic repeat with no new info -> high-conf Jev duplicate
    eval2 = await evaluate_duplicate_with_jev(
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        existing_texts=["Looking for a CRM chatbot"],
        sanitised_text="Just checking in, any update on my message?",
    )
    assert eval2.is_duplicate is True
    assert eval2.confidence >= 0.80
    assert jev.calls == 1

    # 3. Follow-up adding new budget/timeline details -> process (NOT skipped as duplicate!)
    eval3 = await evaluate_duplicate_with_jev(
        decision_client=jev,
        decision_model="typesafe/jev-latest",
        existing_texts=["Looking for a CRM chatbot"],
        sanitised_text="Following up — we now have $20k budget and want to launch next week.",
    )
    assert eval3.is_duplicate is False
    assert jev.calls == 2


async def test_openrouter_decision_client_calls_decisions_endpoint() -> None:
    mock_resp = Mock(spec=httpx.Response)
    mock_resp.json.return_value = {
        "model": "typesafe/jev-1.16",
        "answers": {
            "intent": {
                "type": "choice",
                "choice": "GREETING",
                "probabilities": {"GREETING": 0.96, "LEAD_INQUIRY": 0.04},
            }
        },
        "usage": {"cost": 0.000012},
    }
    http_client = AsyncMock(spec=httpx.AsyncClient)
    http_client.post.return_value = mock_resp

    client = OpenRouterDecisionClient(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        client=http_client,
    )
    result = await client.decide_choice(
        model="typesafe/jev-latest",
        state={"message": "Hey there!"},
        question_key="intent",
        instructions="Classify `message` into one intent.",
        criteria={
            "LEAD_INQUIRY": "Asks about AI or software services.",
            "GREETING": "Pure greeting with no service request.",
        },
    )

    assert result.choice == "GREETING"
    assert result.confidence == 0.96
    assert result.model_name == "typesafe/jev-1.16"
    assert result.cost_usd == 0.000012
    http_client.post.assert_awaited_once()
    assert http_client.post.call_args.args[0] == "https://openrouter.ai/api/v1/decisions"
    sent_json = http_client.post.call_args.kwargs["json"]
    assert "criteria" in sent_json["questions"]["intent"]
