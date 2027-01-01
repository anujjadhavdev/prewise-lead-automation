"""Tests for strict normalized webhook inputs and simulated Instagram profile resolution."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.api.schemas import InstagramWebhookPayload, WebsiteWebhookPayload
from backend.db.enums import ContactType, EventType
from backend.profile_resolver import (
    SimulatedInstagramProfileResolver,
    synthesize_instagram_profile,
)


def test_instagram_event_type_must_be_explicit() -> None:
    with pytest.raises(ValidationError):
        InstagramWebhookPayload.model_validate(
            {
                "event_id": "comment-1",
                "account_id": "account-1",
                "sender_id": "sender-1",
                "text": "Need help with our workflow.",
            }
        )


def test_instagram_normalized_contact_is_account_scoped() -> None:
    payload = InstagramWebhookPayload(
        event_id="comment-42",
        event_type=EventType.COMMENT,
        account_id="ig_acct_123",
        sender_id="sender_999",
        text="How much does this cost?",
    )
    normalized = payload.to_normalized()
    assert len(normalized.contacts) == 1
    ig_contact = normalized.contacts[0]
    assert ig_contact.contact_type is ContactType.INSTAGRAM_ID
    assert ig_contact.source_account_id == "ig_acct_123"
    assert ig_contact.value == "sender_999"


async def test_simulated_instagram_profile_api_returns_username_and_email() -> None:
    resolver = SimulatedInstagramProfileResolver()
    known = await resolver.resolve_profile(
        account_id="prewise_demo",
        sender_id="maya.kapoor.demo",
    )
    assert known.username == "Maya Kapoor"
    assert str(known.email) == "maya.kapoor@demo.prewise.example.com"

    unknown_a = synthesize_instagram_profile("ig_acct_123", "sender_999")
    unknown_b = synthesize_instagram_profile("ig_acct_123", "sender_999")
    other_acct = synthesize_instagram_profile("ig_acct_456", "sender_999")
    assert unknown_a == unknown_b
    assert unknown_a.email != other_acct.email
    assert unknown_a.username.startswith("ig_sender_999_")


def test_website_webhook_requires_company_role_and_requirement() -> None:
    with pytest.raises(ValidationError):
        WebsiteWebhookPayload.model_validate(
            {
                "submission_id": "web-1",
                "full_name": "Alex Demo",
                "email": "alex.demo@example.com",
                "requirement": "Need an AI support workflow.",
            }
        )

    valid = WebsiteWebhookPayload.model_validate(
        {
            "submission_id": "web-2",
            "full_name": "Alex Demo",
            "email": "ALEX.DEMO@example.com",
            "company": "Acme Ops",
            "role": "VP Operations",
            "requirement": "Need an AI support workflow next month.",
        }
    )
    normalized = valid.to_normalized()
    assert normalized.idempotency_key == "web:form:web-2"
    assert normalized.contacts[0].value == "alex.demo@example.com"
    assert normalized.contacts[0].source_account_id is None
