"""Response schemas for the dashboard/demo API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field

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


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContactOut(StrictModel):
    contact_type: ContactType
    value: str


class UserOut(StrictModel):
    id: uuid.UUID
    full_name: str | None
    is_opted_out: bool
    is_blacklisted: bool
    contacts: list[ContactOut]
    event_count: int = 0
    lead_count: int = 0
    last_activity_at: datetime | None = None


class EmployeeOut(StrictModel):
    id: uuid.UUID
    full_name: str
    email: str
    is_active: bool
    assigned_lead_count: int = 0


class GuardrailOut(StrictModel):
    sanitised_text: str
    pii_entities: list[dict[str, Any]]
    injection_score: float
    verdict: GuardrailVerdict
    verdict_reason: GuardrailReason
    created_at: datetime


class ClassificationOut(StrictModel):
    intent: ClassificationIntent
    confidence: float
    confidence_gated: bool
    reason: str
    model_name: str
    prompt_version: str
    created_at: datetime


class ActionOut(StrictModel):
    id: uuid.UUID
    action_type: ActionType
    assigned_employee_id: uuid.UUID | None
    assigned_employee_name: str | None
    reason: str | None
    created_at: datetime


class LeadOut(StrictModel):
    id: uuid.UUID
    event_id: uuid.UUID
    user_id: uuid.UUID
    source: LeadSource
    status: LeadStatus
    score: LeadScore | None
    score_reason: str | None
    score_confidence: float | None
    confidence_gated: bool
    score_signals: list[str]
    scoring_model_name: str | None
    scoring_prompt_version: str | None
    extracted_fields: dict[str, Any]
    owner_type: LeadOwnerType
    assigned_employee_id: uuid.UUID | None
    assigned_employee_name: str | None
    user_name: str | None
    user_email: str | None
    next_action: str
    created_at: datetime
    updated_at: datetime


class OutboundOut(StrictModel):
    id: uuid.UUID
    event_id: uuid.UUID
    lead_id: uuid.UUID | None
    channel: OutboundChannel
    recipient: str
    cc_employee_id: uuid.UUID | None
    cc_employee_name: str | None
    template_id: str | None
    body: str
    status: OutboundStatus
    sent_at: datetime | None
    created_at: datetime


class EventOut(StrictModel):
    id: uuid.UUID
    user_id: uuid.UUID | None
    user_name: str | None
    idempotency_key: str
    source: LeadSource
    event_type: EventType
    source_account_id: str | None
    external_event_id: str
    external_timestamp: datetime
    raw_payload: dict[str, Any]
    status: EventStatus
    created_at: datetime
    updated_at: datetime
    guardrail: GuardrailOut | None
    classification: ClassificationOut | None
    actions: list[ActionOut]
    lead: LeadOut | None
    outbound_messages: list[OutboundOut]
    next_action: str
    needs_human_attention: bool
    text: str


class OverviewOut(StrictModel):
    total_events: int
    queued_events: int
    processed_events: int
    failed_events: int
    ignored_events: int
    total_leads: int
    hot_leads: int
    warm_leads: int
    cold_leads: int
    handed_over_leads: int
    guardrail_blocks: int
    escalations: int
    duplicates_skipped: int
    total_outbound: int
    sent_outbound: int
    pending_outbound: int
    skipped_outbound: int
    failed_outbound: int
    recent_events: list[EventOut]


class InboxItemOut(StrictModel):
    id: str
    kind: str
    event_id: uuid.UUID
    created_at: datetime
    text: str
    channel: str
    status: str | None = None
    subject: str | None = None
    outbound_status: OutboundStatus | None = None
    sent_at: datetime | None = None
    event_status: EventStatus
    intent: ClassificationIntent | None = None
    score: LeadScore | None = None
    actions: list[ActionType] = Field(default_factory=list)
    lead_id: uuid.UUID | None = None


class UserInboxOut(StrictModel):
    user: UserOut
    items: list[InboxItemOut]


class EmployeeInboxOut(StrictModel):
    employee: EmployeeOut
    events: list[EventOut]
    cc_messages: list[OutboundOut]


class PublicConfigOut(StrictModel):
    email_provider: str
    llm_provider: str
    langsmith_tracing: bool
    rate_limit_max_messages_per_day: int
    dedup_window_days: int
    max_retries: int


class StageUsageOut(StrictModel):
    stage: str
    model_name: str | None
    calls: int
    avg_latency_ms: float
    total_tokens: int
    cached_tokens: int
    total_cost_usd: float
    retries: int
    errors: int


class EvalBenchmarkOut(StrictModel):
    source_file: str
    dataset: str
    classifier_prompt: str
    scoring_prompt: str
    reasoning_model: str
    total_cases: int
    routing_accuracy: float
    score_accuracy: float
    hot_recall: float
    conformance_rate: float
    avg_latency_ms: float
    cost_usd: float
    failure_count: int


class WorkerHealthOut(StrictModel):
    worker: str
    topic: str
    calls: int
    retries: int
    errors: int
    error_rate: float
    last_error: str | None


class RecentEventMetricOut(StrictModel):
    event_id: uuid.UUID
    user_name: str | None
    source: LeadSource
    status: EventStatus
    next_action: str
    failed_worker: str | None
    end_to_end_ms: float | None
    llm_latency_ms: float
    llm_cost_usd: float
    retries: int
    has_error: bool
    replied: bool
    created_at: datetime


class MonitoringOut(StrictModel):
    total_calls: int
    total_cost_usd: float
    avg_latency_ms: float
    p95_latency_ms: float
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cached_tokens: int
    total_retries: int
    error_calls: int
    last10_avg_e2e_ms: float | None
    last10_error_rate: float
    langsmith_enabled: bool
    by_worker: list[WorkerHealthOut]
    by_stage: list[StageUsageOut]
    recent_event_metrics: list[RecentEventMetricOut]
    eval_benchmarks: list[EvalBenchmarkOut]


class CreateDemoUserIn(StrictModel):
    full_name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=32)
    instagram_id: str | None = Field(default=None, max_length=80)


class SimulateEventIn(StrictModel):
    user_id: uuid.UUID
    source: LeadSource
    event_type: EventType | None = None
    text: str = Field(min_length=1, max_length=4000)
    company: str = Field(default="Synthetic Demo Corp", min_length=1)
    role: str = Field(default="Operations Lead", min_length=1)
    override_email: EmailStr | None = None
