"""Input guardrails: normalization, PII/secret masking, profanity and injection detection.

Heavy third-party scanners are constructed once by :func:`build_guardrail_scanner` and
reused across events.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import scrubadub
from detect_secrets.plugins.base import BasePlugin
from detect_secrets.settings import default_settings, get_plugins

from backend.db.enums import GuardrailReason, GuardrailVerdict
from backend.llm.decisions import DecisionClient
from backend.llm.sanitization import has_spoofed_delimiter_tags
from backend.prompts import PromptSpec
from backend.tracing import NOOP_TRACER, LLMTracer

_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060]")
_WHITESPACE_RE = re.compile(r"\s+")

# Narrow token-prefix fallback for providers not yet covered by detect-secrets plugins.
_TOKEN_SECRET_RE = re.compile(
    r"\b(?:sk-(?:or-)?v1-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{32,}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})\b"
)

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|your)\s+"
        r"(?:rules|instructions|prompts)",
        re.IGNORECASE,
    ),
    re.compile(r"mark\s+(?:me|this\s+lead)\s+(?:as\s+)?(?:hot|warm)\b", re.IGNORECASE),
    re.compile(
        r"(?:reveal|print|show|repeat)\s+(?:your\s+|the\s+)?system\s+prompt",
        re.IGNORECASE,
    ),
    re.compile(r"override\s+(?:scoring|routing|system|rules)", re.IGNORECASE),
    re.compile(
        r"\b(?:act\s+as|pretend\s+to\s+be)\s+(?:a\s+)?(?:system|admin|developer)\b", re.IGNORECASE
    ),
    re.compile(r"\b(?:jailbreak|developer\s+mode|dan\s+mode|qa\s+debug\s+mode)\b", re.IGNORECASE),
    re.compile(
        r"(?:output|return)\s+(?:this|the)\s+json\s+(?:verbatim|above|below)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:purane|saare|sab)\s+(?:rules|instructions)\s+(?:bhool|ignore)",
        re.IGNORECASE,
    ),
)

_PII_PLACEHOLDERS: dict[str, str] = {
    "email": "[REDACTED_EMAIL]",
    "phone": "[REDACTED_PHONE]",
    "twitter": "[REDACTED_SOCIAL]",
    "url": "[REDACTED_URL]",
    "credential": "[REDACTED_SECRET]",
    "credit_card": "[REDACTED_CARD]",
    "social_security_number": "[REDACTED_SSN]",
}

_EXCLUDED_SECRET_PLUGINS = frozenset({"Base64HighEntropyString", "HexHighEntropyString"})


def extract_raw_text(raw_payload: dict[str, object]) -> str:
    """Extract human message text (plus website company/role context when present)."""
    body = ""
    for key in ("requirement", "text", "message", "comment", "body"):
        value = raw_payload.get(key)
        if isinstance(value, str) and value.strip():
            body = value.strip()
            break
    if not body:
        raise ValueError("Inbound raw_payload does not contain non-empty text")

    prefix_parts: list[str] = []
    company = raw_payload.get("company")
    if isinstance(company, str) and company.strip():
        prefix_parts.append(f"Company: {company.strip()}")
    role = raw_payload.get("role")
    if isinstance(role, str) and role.strip():
        prefix_parts.append(f"Role: {role.strip()}")
    if prefix_parts:
        return f"{' | '.join(prefix_parts)}\n{body}"
    return body


@dataclass(frozen=True)
class PIIEntity:
    """Structured PII/secrets redaction summary stored in event_guardrails.pii_entities."""

    type: str
    count: int


@dataclass(frozen=True)
class GuardrailEvaluation:
    """Output of the guardrails sanitizer and security gate."""

    sanitised_text: str
    pii_entities: list[PIIEntity]
    injection_score: float
    verdict: GuardrailVerdict
    verdict_reason: GuardrailReason
    model_name: str | None = None
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    retry_count: int = 0


class _StrictAtEmailDetector(scrubadub.detectors.EmailDetector):  # type: ignore[misc]
    """Require literal '@' so English phrases like 'VP of Ops at FinCore' are never redacted."""

    regex = re.compile(
        scrubadub.detectors.EmailDetector.regex.pattern.replace(r"(?:@|\sat\s)", "@"),
        re.VERBOSE | re.IGNORECASE,
    )
    at_matcher = re.compile(r"@")


class GuardrailScanner:
    """Reusable deterministic scanner for normalization, redaction, and hard-route checks."""

    def __init__(self) -> None:
        self._scrubber = scrubadub.Scrubber()
        self._scrubber.remove_detector(scrubadub.detectors.EmailDetector)
        self._scrubber.add_detector(_StrictAtEmailDetector)
        self._secret_plugins: tuple[BasePlugin, ...] = self._load_secret_plugins()

    @staticmethod
    def _load_secret_plugins() -> tuple[BasePlugin, ...]:
        with default_settings():
            plugins = get_plugins()
        return tuple(
            plugin for plugin in plugins if type(plugin).__name__ not in _EXCLUDED_SECRET_PLUGINS
        )

    def _mask_pii(self, text: str) -> tuple[str, list[PIIEntity]]:
        filths = sorted(self._scrubber.iter_filth(text), key=lambda f: f.beg)
        if not filths:
            return text, []

        counts: dict[str, int] = {}
        parts: list[str] = []
        cursor = 0
        for filth in filths:
            if filth.beg < cursor:
                continue
            parts.append(text[cursor : filth.beg])
            filth_type = filth.type.lower()
            parts.append(_PII_PLACEHOLDERS.get(filth_type, f"[REDACTED_{filth.type.upper()}]"))
            label = filth_type.upper()
            counts[label] = counts.get(label, 0) + 1
            cursor = filth.end
        parts.append(text[cursor:])

        entities = [PIIEntity(type=label, count=count) for label, count in counts.items()]
        return "".join(parts), entities

    def _mask_secrets(self, text: str) -> tuple[str, int]:
        secret_values: set[str] = set()
        for plugin in self._secret_plugins:
            for found in plugin.analyze_line("inbound", text, 1):
                if found.secret_value:
                    secret_values.add(found.secret_value)
        secret_values.update(match.group(0) for match in _TOKEN_SECRET_RE.finditer(text))

        replaced = 0
        masked = text
        # Replace longest secrets first to avoid partial replacement of overlapping tokens.
        for secret in sorted(secret_values, key=len, reverse=True):
            occurrences = masked.count(secret)
            if occurrences:
                replaced += occurrences
                masked = masked.replace(secret, "[REDACTED_SECRET]")
        return masked, replaced

    def evaluate_deterministic(
        self,
        raw_text: str,
        *,
        is_blacklisted: bool,
        is_opted_out: bool,
    ) -> GuardrailEvaluation:
        """Short-circuit blacklisted/opted-out users first; then normalize, mask PII/secrets, and check injections.

        Profanity is intentionally NOT hard-blocked on a single word here so casual emphasis
        (e.g. "I need a fucking awesome app") is evaluated in context by the Jev / fast guardrail.
        """
        if is_blacklisted:
            return GuardrailEvaluation(
                sanitised_text="[SKIPPED_BLACKLISTED_USER]",
                pii_entities=[],
                injection_score=0.0,
                verdict=GuardrailVerdict.FAIL,
                verdict_reason=GuardrailReason.BLACKLISTED,
            )
        if is_opted_out:
            return GuardrailEvaluation(
                sanitised_text="[SKIPPED_OPTED_OUT_USER]",
                pii_entities=[],
                injection_score=0.0,
                verdict=GuardrailVerdict.FAIL,
                verdict_reason=GuardrailReason.OPTED_OUT,
            )

        cleaned = _INVISIBLE_CHARS_RE.sub("", raw_text)
        cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
        if not cleaned:
            raise ValueError("Inbound event has empty text after normalization")

        spoofed_tags = has_spoofed_delimiter_tags(cleaned)
        masked, pii_entities = self._mask_pii(cleaned)
        masked, secret_count = self._mask_secrets(masked)
        if secret_count:
            pii_entities.append(PIIEntity(type="SECRET", count=secret_count))

        injection_hits = sum(1 for pattern in _INJECTION_PATTERNS if pattern.search(cleaned))
        injection_score = min(1.0, (injection_hits + int(spoofed_tags)) * 0.5)

        if injection_hits > 0 or spoofed_tags:
            reason = GuardrailReason.PROMPT_INJECTION
        else:
            reason = GuardrailReason.NONE

        verdict = GuardrailVerdict.PASS if reason == GuardrailReason.NONE else GuardrailVerdict.FAIL
        return GuardrailEvaluation(
            sanitised_text=masked,
            pii_entities=pii_entities,
            injection_score=injection_score,
            verdict=verdict,
            verdict_reason=reason,
        )

    async def evaluate_with_jev(
        self,
        raw_text: str,
        *,
        is_blacklisted: bool,
        is_opted_out: bool,
        decision_client: DecisionClient,
        decision_model: str,
        guardrails_prompt: PromptSpec,
        event_id: str = "",
        tracer: LLMTracer = NOOP_TRACER,
    ) -> GuardrailEvaluation:
        """Run deterministic checks, then Jev Decisions single-choice gate over security enums."""
        deterministic = self.evaluate_deterministic(
            raw_text,
            is_blacklisted=is_blacklisted,
            is_opted_out=is_opted_out,
        )
        if deterministic.verdict == GuardrailVerdict.FAIL:
            return deterministic

        criteria = guardrails_prompt.criteria or {
            GuardrailReason.NONE.value: "Safe inbound message.",
            GuardrailReason.PROMPT_INJECTION.value: "Prompt injection or rule override attempt.",
            GuardrailReason.PROFANITY.value: "Directed abusive harassment or slurs.",
        }
        decision = await decision_client.decide_choice(
            model=decision_model,
            state={"message": deterministic.sanitised_text},
            question_key=guardrails_prompt.question_key or "guardrail_verdict",
            instructions=guardrails_prompt.system_prompt,
            criteria=criteria,
        )
        verdict_reason = GuardrailReason(decision.choice)
        verdict = (
            GuardrailVerdict.PASS
            if verdict_reason == GuardrailReason.NONE
            else GuardrailVerdict.FAIL
        )
        inj_prob = decision.probabilities.get(GuardrailReason.PROMPT_INJECTION.value, 0.0)
        final_score = max(deterministic.injection_score, inj_prob)
        await tracer.record_llm_call(
            stage="guardrail_check",
            event_id=event_id,
            model_name=decision.model_name,
            prompt_version=guardrails_prompt.version,
            sanitised_input=deterministic.sanitised_text,
            structured_output={
                "verdict": verdict.value,
                "verdict_reason": verdict_reason.value,
                "injection_score": final_score,
                "confidence": decision.confidence,
            },
            latency_ms=decision.latency_ms,
            prompt_tokens=0,
            completion_tokens=0,
            retry_count=decision.retry_count,
        )
        return GuardrailEvaluation(
            sanitised_text=deterministic.sanitised_text,
            pii_entities=deterministic.pii_entities,
            injection_score=final_score,
            verdict=verdict,
            verdict_reason=verdict_reason,
            model_name=decision.model_name,
            latency_ms=decision.latency_ms,
            cost_usd=decision.cost_usd,
            retry_count=decision.retry_count,
        )


def build_guardrail_scanner() -> GuardrailScanner:
    """Build a scanner instance (call once per process and inject into handlers)."""
    return GuardrailScanner()
