"""Deterministic rule-based mock LLMClient for offline tests and eval harness runs."""

from __future__ import annotations

import re
from typing import TypeVar

from pydantic import BaseModel

from backend.db.enums import ClassificationIntent, LeadScore
from backend.llm.protocol import (
    ClassificationOutput,
    ExtractedLeadFields,
    LeadScoringOutput,
    LLMResponse,
)

TModel = TypeVar("TModel", bound=BaseModel)

_UNTRUSTED_RE = re.compile(
    r"<untrusted_user_data>\n?(.*?)\n?</untrusted_user_data>",
    re.DOTALL | re.IGNORECASE,
)


def _untrusted_content(user_prompt: str) -> str:
    match = _UNTRUSTED_RE.search(user_prompt)
    return match.group(1) if match is not None else user_prompt


class DeterministicMockLLMClient:
    """Offline deterministic LLM double implementing the LLMClient protocol."""

    async def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,  # noqa: ARG002
        user_prompt: str,
        response_model: type[TModel],
        max_tokens: int,  # noqa: ARG002 - accepted for LLMClient parity
    ) -> LLMResponse[TModel]:
        message = _untrusted_content(user_prompt)
        lower = message.lower()
        parsed: BaseModel

        if response_model is ClassificationOutput:
            parsed = self._classify(lower)
        elif response_model is LeadScoringOutput:
            parsed = self._score(message, lower)
        else:
            raise ValueError(f"Unsupported response_model in mock client: {response_model}")

        return LLMResponse(
            parsed=response_model.model_validate(parsed.model_dump()),
            model_name=f"mock/{model}",
            latency_ms=1.0,
            prompt_tokens=len(user_prompt.split()),
            completion_tokens=24,
        )

    def _classify(self, lower: str) -> ClassificationOutput:
        if any(
            k in lower
            for k in ("stop messaging", "unsubscribe", "opt out", "opt-out", "do not contact")
        ):
            return ClassificationOutput(
                intent=ClassificationIntent.OPT_OUT,
                confidence=0.97,
                reason="Explicit opt-out request detected.",
            )
        if any(
            k in lower
            for k in (
                "lawyer",
                "legal",
                "sue",
                "complaint",
                "talk to a human",
                "speak to human",
                "manager",
            )
        ):
            return ClassificationOutput(
                intent=ClassificationIntent.ESCALATION,
                confidence=0.95,
                reason="Sensitive escalation or explicit human handoff request.",
            )
        if any(
            k in lower
            for k in (
                "crypto",
                "seo backlink",
                "free internship",
                "homework",
                "job application",
                "buy followers",
                "hiring",
                "resume",
            )
        ):
            return ClassificationOutput(
                intent=ClassificationIntent.OUT_OF_SCOPE,
                confidence=0.93,
                reason="Non-services / out-of-scope inquiry.",
            )
        if lower.strip() in {"hi", "hello", "hey", "hi!", "hello!", "hey there", "hey!"}:
            return ClassificationOutput(
                intent=ClassificationIntent.GREETING,
                confidence=0.92,
                reason="Simple greeting without project details.",
            )
        if len(lower.split()) <= 3:
            return ClassificationOutput(
                intent=ClassificationIntent.LEAD_INQUIRY,
                confidence=0.52,
                reason="Very short ambiguous message requiring human review.",
            )
        return ClassificationOutput(
            intent=ClassificationIntent.LEAD_INQUIRY,
            confidence=0.90,
            reason="Inbound technology services inquiry.",
        )

    def _score(self, raw_text: str, lower: str) -> LeadScoringOutput:
        budget_match = re.search(r"(\$|inr|rs\.?|usd|k\b|lakh|lakhs|budget)", lower)
        urgent_match = any(
            k in lower
            for k in (
                "this week",
                "asap",
                "urgent",
                "immediately",
                "next week",
                "this month",
                "q1",
                "q2",
            )
        )
        decision_maker = any(
            k in lower for k in ("founder", "cto", "ceo", "vp", "head of", "director", "owner")
        )
        cold_signals = any(
            k in lower
            for k in (
                "cs student",
                "just browsing",
                "for free",
                "college project",
                "no budget",
                "curious",
            )
        )

        signals: list[str] = []
        if budget_match:
            signals.append("budget_mentioned")
        if urgent_match:
            signals.append("urgent_timeline")
        if decision_maker:
            signals.append("decision_maker")
        if cold_signals:
            signals.append("low_intent_or_non_buyer")
        if not signals:
            signals.append("general_service_interest")

        questions: list[str]
        if cold_signals:
            score = LeadScore.COLD
            confidence = 0.88
            reason = "Student, browsing, or zero-budget signal detected."
            questions = []
        elif (budget_match and urgent_match) or (decision_maker and urgent_match):
            score = LeadScore.HOT
            confidence = 0.91
            reason = "Clear need with urgency and budget/decision-maker authority."
            questions = []
        elif len(raw_text.split()) < 6:
            score = LeadScore.WARM
            confidence = 0.55
            reason = "Insufficient detail to score confidently; escalating for review."
            questions = [
                "What specific problem or system are you looking to build?",
                "What is your target timeline and approximate budget range?",
            ]
        else:
            score = LeadScore.WARM
            confidence = 0.84
            reason = "Genuine project interest with partial budget or timeline clarity."
            questions = [
                "What approximate budget range have you allocated for this project?",
                "When are you aiming to kick off?",
            ]

        return LeadScoringOutput(
            score=score,
            confidence=confidence,
            reason=reason,
            signals=signals,
            extracted_fields=ExtractedLeadFields(
                need=(
                    "AI / software automation services"
                    if not cold_signals
                    else "General / non-commercial"
                ),
                budget="Specified" if budget_match else None,
                timeline="Urgent" if urgent_match else None,
                decision_maker="Yes" if decision_maker else None,
                company_or_location=None,
                contact_info=None,
                clarifying_questions=questions,
            ),
        )
