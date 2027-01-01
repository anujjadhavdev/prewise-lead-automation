"""Pydantic webhook payload schemas and normalized ingestion models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import phonenumbers
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from backend.db.enums import ContactType, EventType, LeadSource


def normalize_phone(value: str) -> str:
    """Validate and normalize a phone number to E.164."""
    candidate = value.strip()
    try:
        parsed = phonenumbers.parse(candidate, None)
    except phonenumbers.NumberParseException as exc:
        raise ValueError("phone must be a valid E.164 number (e.g. +919876543210)") from exc
    if not phonenumbers.is_valid_number(parsed):
        raise ValueError("phone must be a valid E.164 number (e.g. +919876543210)")
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


class ContactIdentity(BaseModel):
    """Normalized contact key, account-scoped for Instagram IDs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contact_type: ContactType
    value: str = Field(min_length=1)
    source_account_id: str | None = None


class InstagramWebhookPayload(BaseModel):
    """Normalized Instagram DM / comment / lead-form webhook payload."""

    model_config = ConfigDict(extra="allow")

    event_id: str = Field(min_length=1)
    event_type: EventType
    account_id: str = Field(min_length=1)
    sender_id: str = Field(min_length=1)
    sender_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    text: str = Field(min_length=1, max_length=4000)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("email")
    @classmethod
    def _lower_email(cls, value: EmailStr | None) -> str | None:
        return str(value).strip().lower() if value is not None else None

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_phone(value)

    def to_normalized(self) -> NormalizedWebhookEvent:
        """Convert an Instagram payload into the unified NormalizedWebhookEvent."""
        contacts: list[ContactIdentity] = [
            ContactIdentity(
                contact_type=ContactType.INSTAGRAM_ID,
                value=self.sender_id.strip(),
                source_account_id=self.account_id.strip(),
            ),
        ]
        if self.email is not None:
            contacts.append(ContactIdentity(contact_type=ContactType.EMAIL, value=self.email))
        if self.phone is not None:
            contacts.append(ContactIdentity(contact_type=ContactType.PHONE, value=self.phone))

        return NormalizedWebhookEvent(
            idempotency_key=f"ig:{self.event_type.value}:{self.event_id}",
            source=LeadSource.INSTAGRAM,
            event_type=self.event_type,
            source_account_id=self.account_id.strip(),
            external_event_id=self.event_id,
            external_timestamp=self.timestamp,
            full_name=self.sender_name,
            contacts=contacts,
            raw_payload=self.model_dump(mode="json"),
        )


class WebsiteWebhookPayload(BaseModel):
    """Website contact / lead form webhook payload (minimal required B2B fields)."""

    model_config = ConfigDict(extra="allow")

    submission_id: str = Field(min_length=1)
    full_name: str = Field(min_length=1)
    email: EmailStr
    company: str = Field(min_length=1)
    role: str = Field(min_length=1)
    requirement: str = Field(min_length=1, max_length=4000)
    phone: str | None = None
    submitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("email")
    @classmethod
    def _lower_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_phone(value)

    def to_normalized(self) -> NormalizedWebhookEvent:
        """Convert a Website form payload into the unified NormalizedWebhookEvent."""
        contacts: list[ContactIdentity] = [
            ContactIdentity(contact_type=ContactType.EMAIL, value=str(self.email)),
        ]
        if self.phone is not None:
            contacts.append(ContactIdentity(contact_type=ContactType.PHONE, value=self.phone))

        return NormalizedWebhookEvent(
            idempotency_key=f"web:form:{self.submission_id}",
            source=LeadSource.WEBSITE,
            event_type=EventType.WEB_FORM,
            source_account_id=None,
            external_event_id=self.submission_id,
            external_timestamp=self.submitted_at,
            full_name=self.full_name,
            contacts=contacts,
            raw_payload=self.model_dump(mode="json"),
        )


class NormalizedWebhookEvent(BaseModel):
    """Unified internal representation produced by webhook endpoints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    idempotency_key: str = Field(min_length=1)
    source: LeadSource
    event_type: EventType
    source_account_id: str | None = None
    external_event_id: str = Field(min_length=1)
    external_timestamp: datetime
    full_name: str | None = None
    contacts: list[ContactIdentity]
    raw_payload: dict[str, Any]


class WebhookIngestResponse(BaseModel):
    """HTTP response returned by webhook ingestion endpoints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str
    event_id: str
    idempotency_key: str
    duplicate: bool
