"""SQLAlchemy 2.0 async ORM models matching the 10-table Supabase PostgreSQL schema."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    desc,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.db.enums import (
    ActionType,
    ClassificationIntent,
    ContactType,
    EventStatus,
    EventType,
    GuardrailReason,
    GuardrailVerdict,
    LeadOwnerType,
    LeadScore,
    LeadSource,
    LeadStatus,
    OutboundChannel,
    OutboundStatus,
)


def _pg_enum(enum_cls: type[StrEnum], name: str) -> SAEnum:
    return SAEnum(
        enum_cls,
        name=name,
        values_callable=lambda obj: [e.value for e in obj],
        create_type=False,
    )


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_opted_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_blacklisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class UserContact(Base):
    __tablename__ = "user_contacts"
    __table_args__ = (
        CheckConstraint(
            "contact_type <> 'instagram_id' OR source_account_id IS NOT NULL",
            name="chk_user_contacts_ig_account_id",
        ),
        Index(
            "uq_user_contacts_identity",
            "contact_type",
            func.coalesce(text("source_account_id"), ""),
            "value",
            unique=True,
        ),
        Index("idx_user_contacts_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    contact_type: Mapped[ContactType] = mapped_column(
        _pg_enum(ContactType, "contact_type"), nullable=False
    )
    source_account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("idx_events_user_id", "user_id"),
        Index("idx_events_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    source: Mapped[LeadSource] = mapped_column(_pg_enum(LeadSource, "lead_source"), nullable=False)
    event_type: Mapped[EventType] = mapped_column(_pg_enum(EventType, "event_type"), nullable=False)
    source_account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_event_id: Mapped[str] = mapped_column(Text, nullable=False)
    external_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[EventStatus] = mapped_column(
        _pg_enum(EventStatus, "event_status"), nullable=False, default=EventStatus.RECEIVED
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class EventGuardrail(Base):
    __tablename__ = "event_guardrails"
    __table_args__ = (
        CheckConstraint(
            "injection_score >= 0.0 AND injection_score <= 1.0",
            name="chk_event_guardrails_injection_score",
        ),
        CheckConstraint(
            "(verdict = 'PASS' AND verdict_reason = 'NONE') "
            "OR (verdict = 'FAIL' AND verdict_reason <> 'NONE')",
            name="chk_event_guardrails_verdict_reason",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    sanitised_text: Mapped[str] = mapped_column(Text, nullable=False)
    pii_entities: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    injection_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    verdict: Mapped[GuardrailVerdict] = mapped_column(
        _pg_enum(GuardrailVerdict, "guardrail_verdict"), nullable=False
    )
    verdict_reason: Mapped[GuardrailReason] = mapped_column(
        _pg_enum(GuardrailReason, "guardrail_reason"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EventClassification(Base):
    __tablename__ = "event_classifications"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    intent: Mapped[ClassificationIntent] = mapped_column(
        _pg_enum(ClassificationIntent, "classification_intent"), nullable=False
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint(
            "(owner_type = 'AI_AGENT' AND assigned_employee_id IS NULL) "
            "OR (owner_type = 'HUMAN' AND assigned_employee_id IS NOT NULL)",
            name="chk_leads_owner_employee",
        ),
        Index("idx_leads_user_id_created_at", "user_id", desc("created_at")),
        Index("idx_leads_assigned_employee_id", "assigned_employee_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[LeadSource] = mapped_column(_pg_enum(LeadSource, "lead_source"), nullable=False)
    status: Mapped[LeadStatus] = mapped_column(
        _pg_enum(LeadStatus, "lead_status"), nullable=False, default=LeadStatus.NEW
    )
    score: Mapped[LeadScore | None] = mapped_column(
        _pg_enum(LeadScore, "lead_score"), nullable=True
    )
    score_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    score_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_signals: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    scoring_model_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    scoring_prompt_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    owner_type: Mapped[LeadOwnerType] = mapped_column(
        _pg_enum(LeadOwnerType, "lead_owner_type"), nullable=False, default=LeadOwnerType.AI_AGENT
    )
    assigned_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class EventAction(Base):
    __tablename__ = "event_actions"
    __table_args__ = (
        Index("idx_event_actions_classification_id", "classification_id"),
        Index("idx_event_actions_lead_id", "lead_id"),
        Index("idx_event_actions_assigned_employee_id", "assigned_employee_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    classification_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("event_classifications.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    lead_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"), nullable=True
    )
    action_type: Mapped[ActionType] = mapped_column(
        _pg_enum(ActionType, "action_type"), nullable=False
    )
    assigned_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OutboundMessage(Base):
    __tablename__ = "outbound_messages"
    __table_args__ = (
        Index("idx_outbound_messages_event_id", "event_id"),
        Index("idx_outbound_messages_lead_id", "lead_id"),
        Index("idx_outbound_messages_cc_employee_id", "cc_employee_id"),
        Index(
            "idx_outbound_messages_event_sent_at",
            "event_id",
            desc("sent_at"),
            postgresql_where=text("status = 'SENT'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    lead_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"), nullable=True
    )
    channel: Mapped[OutboundChannel] = mapped_column(
        _pg_enum(OutboundChannel, "outbound_channel"), nullable=False
    )
    recipient: Mapped[str] = mapped_column(Text, nullable=False)
    cc_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    template_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[OutboundStatus] = mapped_column(
        _pg_enum(OutboundStatus, "outbound_status"), nullable=False, default=OutboundStatus.PENDING
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LLMUsageLog(Base):
    """Non-PII telemetry for model spend, latency, tokens, and retries (no raw prompts)."""

    __tablename__ = "llm_usage_logs"
    __table_args__ = (Index("idx_llm_usage_logs_stage_created_at", "stage", desc("created_at")),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="SET NULL"), nullable=True
    )
    stage: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
