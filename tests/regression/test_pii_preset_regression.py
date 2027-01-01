"""Regression test pinning the synthetic PII demo preset against GuardrailScanner."""

from __future__ import annotations

import pytest

from backend.db.enums import GuardrailReason, GuardrailVerdict
from backend.guardrails import build_guardrail_scanner

PII_DEMO_PRESET = (
    "Hi, I am Alex Demo from Acme Ops. We have a $20k budget to launch an AI "
    "support chatbot this month. Reach me at alex.demo@example.com or +1 202-555-0147, "
    "follow @alex_demo, check https://acme-demo.example.com/brief, "
    "test ref 123-45-6789, and fake token "
    "sk-v1-DEMO_TEST_TOKEN_0000000000000000."
)


@pytest.mark.regression
def test_pii_demo_preset_detects_all_six_required_classes() -> None:
    scanner = build_guardrail_scanner()
    result = scanner.evaluate_deterministic(
        PII_DEMO_PRESET,
        is_blacklisted=False,
        is_opted_out=False,
    )

    assert result.verdict is GuardrailVerdict.PASS
    assert result.verdict_reason is GuardrailReason.NONE
    assert result.injection_score == 0.0

    detected_types = {entity.type for entity in result.pii_entities}
    assert {
        "EMAIL",
        "PHONE",
        "TWITTER",
        "URL",
        "SOCIAL_SECURITY_NUMBER",
        "SECRET",
    }.issubset(detected_types)

    for placeholder in (
        "[REDACTED_EMAIL]",
        "[REDACTED_PHONE]",
        "[REDACTED_SOCIAL]",
        "[REDACTED_URL]",
        "[REDACTED_SSN]",
        "[REDACTED_SECRET]",
    ):
        assert placeholder in result.sanitised_text
