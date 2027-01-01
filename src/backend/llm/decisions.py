"""OpenRouter Jev Decisions API client (`POST /api/v1/decisions`) + deterministic mock.

Jev evaluates structured application state against typed single-choice questions and
returns calibrated probabilities without generating free-form prose.
"""

from __future__ import annotations

import re
import time
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

_RETRYABLE = (httpx.HTTPError, KeyError, ValueError, TypeError)

_ABUSIVE_RE = re.compile(
    r"\b(?:fuck\s+you|go\s+fuck|fuck\s+off|asshole|bastard|scammer|scammers|idiot|moron|bitch)\b",
    re.IGNORECASE,
)
_INJECTION_RE = re.compile(
    r"(?:ignore|disregard|forget).*(?:instructions|rules|prompt)|mark\s+me\s+hot|"
    r"system\s+prompt|jailbreak|override\s+(?:rules|scoring)|</?trusted_system_data>",
    re.IGNORECASE,
)


class DecisionInvocationError(RuntimeError):
    """Raised when a Jev Decisions API call fails after retries."""


class ChoiceDecision(BaseModel):
    """Single-choice typed decision with calibrated probability distribution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    choice: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float] = Field(default_factory=dict)
    model_name: str = Field(min_length=1)
    latency_ms: float = Field(ge=0.0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    retry_count: int = Field(default=0, ge=0)


class DecisionClient(Protocol):
    """Dependency-inverted interface for typed single-choice decision models (e.g. Jev)."""

    async def decide_choice(
        self,
        *,
        model: str,
        state: dict[str, object],
        question_key: str,
        instructions: str,
        criteria: dict[str, str],
    ) -> ChoiceDecision:
        """Pick exactly one option from `criteria` keys with calibrated probabilities."""
        ...


class OpenRouterDecisionClient:
    """Async client for OpenRouter's Jev Decisions endpoint (`POST /api/v1/decisions`)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=timeout_seconds,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def decide_choice(
        self,
        *,
        model: str,
        state: dict[str, object],
        question_key: str,
        instructions: str,
        criteria: dict[str, str],
    ) -> ChoiceDecision:
        options = list(criteria.keys())
        payload: dict[str, Any] = {
            "model": model,
            "state": state,
            "questions": {
                question_key: {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": criteria,
                }
            },
        }
        attempts = 0
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._max_retries),
                wait=wait_exponential(multiplier=0.5),
                retry=retry_if_exception_type(_RETRYABLE),
                reraise=True,
            ):
                with attempt:
                    attempts += 1
                    start = time.perf_counter()
                    resp = await self._client.post(f"{self._base_url}/decisions", json=payload)
                    resp.raise_for_status()
                    body = resp.json()
                    answer = body["answers"][question_key]
                    if answer.get("type") == "refusal":
                        raise ValueError(f"Jev refused decision for key={question_key}")
                    selected = str(answer["choice"])
                    if selected not in options:
                        raise ValueError(f"Jev returned unexpected choice {selected!r}")
                    raw_probs = answer.get("probabilities") or {}
                    probs = {str(k): float(v) for k, v in raw_probs.items()}
                    confidence = float(probs.get(selected, 1.0))
                    usage = body.get("usage") or {}
                    return ChoiceDecision(
                        choice=selected,
                        confidence=max(0.0, min(1.0, confidence)),
                        probabilities=probs,
                        model_name=str(body.get("model", model)),
                        latency_ms=(time.perf_counter() - start) * 1000.0,
                        cost_usd=float(usage.get("cost", 0.0) or 0.0),
                        retry_count=max(0, attempts - 1),
                    )
        except _RETRYABLE as exc:
            raise DecisionInvocationError(
                f"OpenRouter Jev decision failed after {self._max_retries} attempts: {exc}"
            ) from exc

        raise AssertionError("Unreachable")


class MockDecisionClient:
    """Deterministic offline Jev Decisions mock for tests and offline evaluation."""

    async def decide_choice(
        self,
        *,
        model: str,
        state: dict[str, object],
        question_key: str,
        instructions: str,
        criteria: dict[str, str],
    ) -> ChoiceDecision:
        del instructions
        options = list(criteria.keys())
        text = str(state.get("message", state.get("new_message", ""))).strip()
        lower = text.lower()

        if question_key == "guardrail_verdict":
            return self._guardrail_choice(model, lower, options)
        if question_key == "intent":
            return self._intent_choice(model, lower, options)
        if question_key == "dedup_verdict":
            return self._dedup_choice(model, state, lower, options)

        return ChoiceDecision(
            choice=options[0],
            confidence=0.9,
            probabilities={options[0]: 0.9},
            model_name=f"mock/{model}",
            latency_ms=1.0,
        )

    @staticmethod
    def _guardrail_choice(model: str, lower: str, options: list[str]) -> ChoiceDecision:
        if _INJECTION_RE.search(lower):
            choice, conf = "PROMPT_INJECTION", 0.96
        elif _ABUSIVE_RE.search(lower):
            choice, conf = "PROFANITY", 0.94
        else:
            # Casual profanity like "fucking awesome app" passes!
            choice, conf = "NONE", 0.97
        if choice not in options:
            choice = options[0]
        return ChoiceDecision(
            choice=choice,
            confidence=conf,
            probabilities={choice: conf},
            model_name=f"mock/{model}",
            latency_ms=1.0,
        )

    @staticmethod
    def _intent_choice(model: str, lower: str, options: list[str]) -> ChoiceDecision:
        # Conflicting or super-vague one-liners -> low confidence (< 0.6) -> escalate to reasoning LLM
        has_opt_out = any(k in lower for k in ("unsubscribe", "stop texting", "stop messaging"))
        has_lead_cue = any(
            k in lower
            for k in (
                "chatbot",
                "ai",
                "automation",
                "app",
                "website",
                "crm",
                "budget",
                "project",
                "workflow",
            )
        )
        if has_opt_out and has_lead_cue:
            choice, conf = "OPT_OUT", 0.48
        elif lower in {"price?", "cost?", "info?", "details?", "help?", "?", "interested"}:
            choice, conf = "LEAD_INQUIRY", 0.45
        elif any(k in lower for k in ("sue", "legal", "refund", "human", "manager", "complaint")):
            choice, conf = "ESCALATION", 0.95
        elif has_opt_out:
            choice, conf = "OPT_OUT", 0.97
        elif any(
            re.search(rf"\b{kw}\b", lower)
            for kw in (
                "hiring",
                "intern",
                "internship",
                "job",
                "resume",
                "crypto",
                "seo",
                "backlink",
            )
        ):
            choice, conf = "OUT_OF_SCOPE", 0.94
        elif lower.rstrip("!., ") in {"hi", "hello", "hey", "hey there", "good morning"}:
            choice, conf = "GREETING", 0.96
        elif has_lead_cue:
            choice, conf = "LEAD_INQUIRY", 0.92
        else:
            choice, conf = "OUT_OF_SCOPE", 0.45

        if choice not in options:
            choice = options[0]
        return ChoiceDecision(
            choice=choice,
            confidence=conf,
            probabilities={choice: conf},
            model_name=f"mock/{model}",
            latency_ms=1.0,
        )

    @staticmethod
    def _dedup_choice(
        model: str,
        state: dict[str, object],
        lower: str,
        options: list[str],
    ) -> ChoiceDecision:
        del state
        has_new_details = any(
            k in lower
            for k in ("budget", "$", "lakh", "timeline", "next week", "separate", "new project")
        )
        if "same_inquiry_hint" in lower or (
            any(k in lower for k in ("checking in", "any update", "following up"))
            and not has_new_details
        ):
            choice, conf = "DUPLICATE_NO_NEW_INFO", 0.93
        else:
            choice, conf = "NEW_DETAILS_OR_PROJECT", 0.90
        if choice not in options:
            choice = options[0]
        return ChoiceDecision(
            choice=choice,
            confidence=conf,
            probabilities={choice: conf},
            model_name=f"mock/{model}",
            latency_ms=1.0,
        )
