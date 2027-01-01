"""Database enums and deterministic state-transition rules."""

from __future__ import annotations

from enum import StrEnum


class LeadSource(StrEnum):
    INSTAGRAM = "instagram"
    WEBSITE = "website"
    X = "x"


class EventType(StrEnum):
    DM = "dm"
    COMMENT = "comment"
    WEB_FORM = "web_form"


class EventStatus(StrEnum):
    RECEIVED = "received"
    QUEUED = "queued"
    PROCESSED = "processed"
    FAILED = "failed"
    IGNORED = "ignored"


class GuardrailVerdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"


class GuardrailReason(StrEnum):
    NONE = "NONE"
    PROMPT_INJECTION = "PROMPT_INJECTION"
    PROFANITY = "PROFANITY"
    BLACKLISTED = "BLACKLISTED"
    OPTED_OUT = "OPTED_OUT"


class ContactType(StrEnum):
    EMAIL = "email"
    PHONE = "phone"
    INSTAGRAM_ID = "instagram_id"
    X_ID = "x_id"


class ClassificationIntent(StrEnum):
    LEAD_INQUIRY = "LEAD_INQUIRY"
    GREETING = "GREETING"
    ESCALATION = "ESCALATION"
    OPT_OUT = "OPT_OUT"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


class LeadStatus(StrEnum):
    NEW = "NEW"
    SCORED = "SCORED"
    FOLLOW_UP_SENT = "FOLLOW_UP_SENT"
    HANDED_OVER = "HANDED_OVER"
    CLOSED = "CLOSED"


class LeadScore(StrEnum):
    HOT = "HOT"
    WARM = "WARM"
    COLD = "COLD"


class LeadOwnerType(StrEnum):
    AI_AGENT = "AI_AGENT"
    HUMAN = "HUMAN"


class ActionType(StrEnum):
    SKIP_DUPLICATE = "SKIP_DUPLICATE"
    SEND_MEETING_LINK = "SEND_MEETING_LINK"
    SEND_FOLLOW_UP = "SEND_FOLLOW_UP"
    SEND_NURTURE = "SEND_NURTURE"
    PARK_LEAD = "PARK_LEAD"
    SEND_GREETING = "SEND_GREETING"
    ESCALATE_HUMAN = "ESCALATE_HUMAN"
    OPT_OUT_USER = "OPT_OUT_USER"
    BLOCKED_BY_GUARDRAIL = "BLOCKED_BY_GUARDRAIL"
    DISCARD_OUT_OF_SCOPE = "DISCARD_OUT_OF_SCOPE"


class OutboundChannel(StrEnum):
    INSTAGRAM_DM = "INSTAGRAM_DM"
    EMAIL = "EMAIL"
    WHATSAPP = "WHATSAPP"


class OutboundStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


VALID_LEAD_TRANSITIONS: dict[LeadStatus, frozenset[LeadStatus]] = {
    LeadStatus.NEW: frozenset({LeadStatus.SCORED, LeadStatus.HANDED_OVER, LeadStatus.CLOSED}),
    LeadStatus.SCORED: frozenset(
        {LeadStatus.FOLLOW_UP_SENT, LeadStatus.HANDED_OVER, LeadStatus.CLOSED}
    ),
    LeadStatus.FOLLOW_UP_SENT: frozenset({LeadStatus.HANDED_OVER, LeadStatus.CLOSED}),
    LeadStatus.HANDED_OVER: frozenset({LeadStatus.CLOSED}),
    LeadStatus.CLOSED: frozenset(),
}


def assert_valid_lead_transition(current: LeadStatus, target: LeadStatus) -> None:
    """Enforce deterministic lead status transitions in code."""
    allowed = VALID_LEAD_TRANSITIONS[current]
    if target not in allowed:
        raise ValueError(f"Invalid lead status transition: {current} -> {target}")
