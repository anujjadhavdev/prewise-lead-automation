"""Read models and demo helpers backing the dashboard API."""

from __future__ import annotations

import json
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import cast

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dashboard_schemas import (
    ActionOut,
    ClassificationOut,
    ContactOut,
    EmployeeInboxOut,
    EmployeeOut,
    EvalBenchmarkOut,
    EventOut,
    GuardrailOut,
    InboxItemOut,
    LeadOut,
    MonitoringOut,
    OutboundOut,
    OverviewOut,
    RecentEventMetricOut,
    StageUsageOut,
    UserInboxOut,
    UserOut,
    WorkerHealthOut,
)
from backend.db.enums import (
    ActionType,
    ContactType,
    EventStatus,
    LeadScore,
    LeadStatus,
    OutboundStatus,
)
from backend.db.models import (
    Employee,
    Event,
    EventAction,
    EventClassification,
    EventGuardrail,
    Lead,
    LLMUsageLog,
    OutboundMessage,
    User,
    UserContact,
)
from backend.email_delivery import subject_for_template
from backend.guardrails import extract_raw_text


class DashboardNotFoundError(LookupError):
    """Raised when a requested dashboard entity does not exist."""


async def list_users(session: AsyncSession) -> list[UserOut]:
    """List users with contacts and activity counts."""
    users = (await session.execute(select(User).order_by(User.created_at.asc()))).scalars().all()
    user_ids = [user.id for user in users]
    contacts = (
        (await session.execute(select(UserContact).where(UserContact.user_id.in_(user_ids))))
        .scalars()
        .all()
        if user_ids
        else []
    )
    contact_map: dict[uuid.UUID, list[ContactOut]] = defaultdict(list)
    for contact in contacts:
        contact_map[contact.user_id].append(
            ContactOut(contact_type=contact.contact_type, value=contact.value)
        )

    event_counts: dict[uuid.UUID, int] = {}
    last_activity: dict[uuid.UUID, datetime | None] = {}
    lead_counts: dict[uuid.UUID, int] = {}
    if user_ids:
        event_stats = (
            await session.execute(
                select(
                    Event.user_id,
                    func.count(Event.id),
                    func.max(Event.created_at),
                )
                .where(Event.user_id.in_(user_ids))
                .group_by(Event.user_id)
            )
        ).all()
        for user_id, count, latest in event_stats:
            if user_id is not None:
                event_counts[user_id] = int(count)
                last_activity[user_id] = latest

        lead_stats = (
            await session.execute(
                select(Lead.user_id, func.count(Lead.id))
                .where(Lead.user_id.in_(user_ids))
                .group_by(Lead.user_id)
            )
        ).all()
        for user_id, count in lead_stats:
            if user_id is not None:
                lead_counts[user_id] = int(count)

    return [
        UserOut(
            id=user.id,
            full_name=user.full_name,
            is_opted_out=user.is_opted_out,
            is_blacklisted=user.is_blacklisted,
            contacts=contact_map.get(user.id, []),
            event_count=event_counts.get(user.id, 0),
            lead_count=lead_counts.get(user.id, 0),
            last_activity_at=last_activity.get(user.id),
        )
        for user in users
    ]


async def list_employees(session: AsyncSession) -> list[EmployeeOut]:
    """List employees with active assigned-lead counts."""
    employees = (
        (await session.execute(select(Employee).order_by(Employee.created_at.asc())))
        .scalars()
        .all()
    )
    employee_ids = [employee.id for employee in employees]
    counts: dict[uuid.UUID, int] = {}
    if employee_ids:
        rows = await session.execute(
            select(Lead.assigned_employee_id, func.count(Lead.id))
            .where(Lead.assigned_employee_id.in_(employee_ids))
            .group_by(Lead.assigned_employee_id)
        )
        counts = {emp_id: int(count) for emp_id, count in rows if emp_id is not None}
    return [
        EmployeeOut(
            id=employee.id,
            full_name=employee.full_name,
            email=employee.email,
            is_active=employee.is_active,
            assigned_lead_count=counts.get(employee.id, 0),
        )
        for employee in employees
    ]


def _lead_next_action(lead: Lead) -> str:
    """Derive a plain-language next action from lead status and score."""
    if lead.status is LeadStatus.HANDED_OVER:
        if lead.score is LeadScore.HOT:
            return "Confirm consultation slot"
        return "Human review required"
    if lead.status is LeadStatus.FOLLOW_UP_SENT:
        return "Await reply to follow-up"
    if lead.status is LeadStatus.CLOSED:
        return "Parked / closed"
    if lead.status is LeadStatus.SCORED:
        return "Pending routing"
    return "Awaiting qualification"


def _event_next_action(
    event: Event,
    *,
    lead: Lead | None,
    actions: Sequence[EventAction],
) -> tuple[str, bool]:
    """Derive (next_action, needs_human_attention) for an event."""
    action_types = {action.action_type for action in actions}
    if event.status in (EventStatus.RECEIVED, EventStatus.QUEUED):
        return "Processing in pipeline", False
    if event.status is EventStatus.FAILED:
        return "Inspect DLQ failure", True
    if ActionType.BLOCKED_BY_GUARDRAIL in action_types:
        return "Blocked by guardrail", False
    if ActionType.OPT_OUT_USER in action_types:
        return "Respect opt-out", False
    if ActionType.SKIP_DUPLICATE in action_types:
        return "Merged into active lead", False
    if ActionType.DISCARD_OUT_OF_SCOPE in action_types:
        return "No action (out of scope)", False
    if ActionType.ESCALATE_HUMAN in action_types:
        return "Human review required", True
    if lead is not None:
        needs_human = lead.status is LeadStatus.HANDED_OVER
        return _lead_next_action(lead), needs_human
    if ActionType.SEND_GREETING in action_types:
        return "Greeting sent; await details", False
    return "Completed", False


def _is_confidence_gated(
    *,
    confidence: float | None,
    actions: Sequence[EventAction],
    threshold: float = 0.6,
) -> bool:
    if confidence is None:
        return False
    return confidence < threshold and any(
        action.action_type is ActionType.ESCALATE_HUMAN for action in actions
    )


def _event_query() -> Select[Event]:
    return select(Event).order_by(Event.created_at.desc())


async def build_event_outs(
    session: AsyncSession,
    events: Sequence[Event],
) -> list[EventOut]:
    """Hydrate events with guardrails, classifications, actions, leads, and outbound."""
    if not events:
        return []

    event_ids = [event.id for event in events]
    user_ids = {event.user_id for event in events if event.user_id is not None}

    users = (
        {
            user.id: user
            for user in (await session.execute(select(User).where(User.id.in_(user_ids))))
            .scalars()
            .all()
        }
        if user_ids
        else {}
    )
    guardrails = {
        row.event_id: row
        for row in (
            await session.execute(
                select(EventGuardrail).where(EventGuardrail.event_id.in_(event_ids))
            )
        )
        .scalars()
        .all()
    }
    classifications = {
        row.event_id: row
        for row in (
            await session.execute(
                select(EventClassification).where(EventClassification.event_id.in_(event_ids))
            )
        )
        .scalars()
        .all()
    }
    actions = (
        (
            await session.execute(
                select(EventAction)
                .where(EventAction.event_id.in_(event_ids))
                .order_by(EventAction.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    actions_map: dict[uuid.UUID, list[EventAction]] = defaultdict(list)
    for action in actions:
        actions_map[action.event_id].append(action)

    leads = {
        row.event_id: row
        for row in (await session.execute(select(Lead).where(Lead.event_id.in_(event_ids))))
        .scalars()
        .all()
    }
    outbound_rows = (
        (
            await session.execute(
                select(OutboundMessage)
                .where(OutboundMessage.event_id.in_(event_ids))
                .order_by(OutboundMessage.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    outbound_map: dict[uuid.UUID, list[OutboundMessage]] = defaultdict(list)
    for outbound in outbound_rows:
        outbound_map[outbound.event_id].append(outbound)

    employee_ids = {a.assigned_employee_id for a in actions if a.assigned_employee_id is not None}
    employee_ids.update(
        lead.assigned_employee_id
        for lead in leads.values()
        if lead.assigned_employee_id is not None
    )
    employee_ids.update(
        message.cc_employee_id
        for messages in outbound_map.values()
        for message in messages
        if message.cc_employee_id is not None
    )
    employees = (
        {
            employee.id: employee
            for employee in (
                await session.execute(select(Employee).where(Employee.id.in_(employee_ids)))
            )
            .scalars()
            .all()
        }
        if employee_ids
        else {}
    )

    email_by_user: dict[uuid.UUID, str] = {}
    if user_ids:
        email_contacts = (
            (
                await session.execute(
                    select(UserContact).where(
                        UserContact.user_id.in_(user_ids),
                        UserContact.contact_type == ContactType.EMAIL,
                    )
                )
            )
            .scalars()
            .all()
        )
        for contact in email_contacts:
            email_by_user.setdefault(contact.user_id, contact.value)

    lead_outs: dict[uuid.UUID, LeadOut] = {}
    for event_id, lead in leads.items():
        employee = (
            employees.get(lead.assigned_employee_id)
            if lead.assigned_employee_id is not None
            else None
        )
        user = users.get(lead.user_id)
        event_actions = actions_map.get(event_id, [])
        lead_outs[event_id] = LeadOut(
            id=lead.id,
            event_id=lead.event_id,
            user_id=lead.user_id,
            source=lead.source,
            status=lead.status,
            score=lead.score,
            score_reason=lead.score_reason,
            score_confidence=lead.score_confidence,
            confidence_gated=_is_confidence_gated(
                confidence=lead.score_confidence,
                actions=event_actions,
            ),
            score_signals=lead.score_signals,
            scoring_model_name=lead.scoring_model_name,
            scoring_prompt_version=lead.scoring_prompt_version,
            extracted_fields=lead.extracted_fields,
            owner_type=lead.owner_type,
            assigned_employee_id=lead.assigned_employee_id,
            assigned_employee_name=employee.full_name if employee is not None else None,
            user_name=user.full_name if user is not None else None,
            user_email=email_by_user.get(lead.user_id),
            next_action=_lead_next_action(lead),
            created_at=lead.created_at,
            updated_at=lead.updated_at,
        )

    results: list[EventOut] = []
    for event in events:
        user = users.get(event.user_id) if event.user_id is not None else None
        guardrail = guardrails.get(event.id)
        classification = classifications.get(event.id)
        outbound_outs = [
            OutboundOut(
                id=message.id,
                event_id=message.event_id,
                lead_id=message.lead_id,
                channel=message.channel,
                recipient=message.recipient,
                cc_employee_id=message.cc_employee_id,
                cc_employee_name=(
                    employees[message.cc_employee_id].full_name
                    if message.cc_employee_id is not None and message.cc_employee_id in employees
                    else None
                ),
                template_id=message.template_id,
                body=message.body,
                status=message.status,
                sent_at=message.sent_at,
                created_at=message.created_at,
            )
            for message in outbound_map.get(event.id, [])
        ]
        event_actions = actions_map.get(event.id, [])
        event_lead = leads.get(event.id)
        next_action, needs_human_attention = _event_next_action(
            event,
            lead=event_lead,
            actions=event_actions,
        )
        results.append(
            EventOut(
                id=event.id,
                user_id=event.user_id,
                user_name=user.full_name if user is not None else None,
                idempotency_key=event.idempotency_key,
                source=event.source,
                event_type=event.event_type,
                source_account_id=event.source_account_id,
                external_event_id=event.external_event_id,
                external_timestamp=event.external_timestamp,
                raw_payload=event.raw_payload,
                status=event.status,
                created_at=event.created_at,
                updated_at=event.updated_at,
                guardrail=(
                    GuardrailOut(
                        sanitised_text=guardrail.sanitised_text,
                        pii_entities=guardrail.pii_entities,
                        injection_score=guardrail.injection_score,
                        verdict=guardrail.verdict,
                        verdict_reason=guardrail.verdict_reason,
                        created_at=guardrail.created_at,
                    )
                    if guardrail is not None
                    else None
                ),
                classification=(
                    ClassificationOut(
                        intent=classification.intent,
                        confidence=classification.confidence,
                        confidence_gated=_is_confidence_gated(
                            confidence=classification.confidence,
                            actions=event_actions,
                        ),
                        reason=classification.reason,
                        model_name=classification.model_name,
                        prompt_version=classification.prompt_version,
                        created_at=classification.created_at,
                    )
                    if classification is not None
                    else None
                ),
                actions=[
                    ActionOut(
                        id=action.id,
                        action_type=action.action_type,
                        assigned_employee_id=action.assigned_employee_id,
                        assigned_employee_name=(
                            employees[action.assigned_employee_id].full_name
                            if action.assigned_employee_id is not None
                            and action.assigned_employee_id in employees
                            else None
                        ),
                        reason=action.reason,
                        created_at=action.created_at,
                    )
                    for action in event_actions
                ],
                lead=lead_outs.get(event.id),
                outbound_messages=outbound_outs,
                next_action=next_action,
                needs_human_attention=needs_human_attention,
                text=extract_raw_text(event.raw_payload),
            )
        )
    return results


async def list_events(session: AsyncSession, *, limit: int = 200) -> list[EventOut]:
    """Return newest events with hydrated lifecycle detail."""
    events = cast(list[Event], (await session.execute(_event_query().limit(limit))).scalars().all())
    return await build_event_outs(session, events)


async def get_event(session: AsyncSession, event_id: uuid.UUID) -> EventOut:
    """Return one hydrated event or raise LookupError."""
    event = await session.get(Event, event_id)
    if event is None:
        raise DashboardNotFoundError(f"Event not found: {event_id}")
    return (await build_event_outs(session, [event]))[0]


async def list_leads(session: AsyncSession) -> list[LeadOut]:
    """Return leads ordered newest first."""
    leads = (await session.execute(select(Lead).order_by(Lead.created_at.desc()))).scalars().all()
    if not leads:
        return []
    lead_event_ids = [lead.event_id for lead in leads]
    events = cast(
        list[Event],
        (await session.execute(select(Event).where(Event.id.in_(lead_event_ids)))).scalars().all(),
    )
    hydrated = await build_event_outs(session, events)
    lead_by_id = {item.lead.id: item.lead for item in hydrated if item.lead is not None}
    return [lead_by_id[lead.id] for lead in leads if lead.id in lead_by_id]


async def list_handovers(session: AsyncSession, *, limit: int = 100) -> list[EventOut]:
    """Return events needing human attention (escalations, handed-over leads, failures)."""
    escalated_ids = select(EventAction.event_id).where(
        EventAction.action_type == ActionType.ESCALATE_HUMAN
    )
    handed_over_ids = select(Lead.event_id).where(Lead.status == LeadStatus.HANDED_OVER)
    failed_ids = select(Event.id).where(Event.status == EventStatus.FAILED)
    events = cast(
        list[Event],
        (
            await session.execute(
                _event_query()
                .where(
                    Event.id.in_(escalated_ids.union(handed_over_ids, failed_ids)),
                )
                .limit(limit)
            )
        )
        .scalars()
        .all(),
    )
    return await build_event_outs(session, events)


async def build_overview(session: AsyncSession) -> OverviewOut:
    """Aggregate dashboard headline metrics and recent events."""
    event_counts = dict(
        (
            await session.execute(select(Event.status, func.count(Event.id)).group_by(Event.status))
        ).all()
    )
    lead_counts = dict(
        (
            await session.execute(select(Lead.status, func.count(Lead.id)).group_by(Lead.status))
        ).all()
    )
    score_counts = dict(
        (
            await session.execute(
                select(Lead.score, func.count(Lead.id))
                .where(Lead.score.is_not(None))
                .group_by(Lead.score)
            )
        ).all()
    )
    outbound_counts = dict(
        (
            await session.execute(
                select(OutboundMessage.status, func.count(OutboundMessage.id)).group_by(
                    OutboundMessage.status
                )
            )
        ).all()
    )
    guardrail_blocks = int(
        (
            await session.execute(
                select(func.count(EventAction.id)).where(
                    EventAction.action_type == ActionType.BLOCKED_BY_GUARDRAIL
                )
            )
        ).scalar_one()
    )
    escalations = int(
        (
            await session.execute(
                select(func.count(EventAction.id)).where(
                    EventAction.action_type == ActionType.ESCALATE_HUMAN
                )
            )
        ).scalar_one()
    )
    duplicates = int(
        (
            await session.execute(
                select(func.count(EventAction.id)).where(
                    EventAction.action_type == ActionType.SKIP_DUPLICATE
                )
            )
        ).scalar_one()
    )
    total_leads = sum(int(count) for count in lead_counts.values())
    total_outbound = sum(int(count) for count in outbound_counts.values())
    recent_events = cast(
        list[Event], (await session.execute(_event_query().limit(8))).scalars().all()
    )

    return OverviewOut(
        total_events=sum(int(count) for count in event_counts.values()),
        queued_events=int(event_counts.get(EventStatus.QUEUED, 0)),
        processed_events=int(event_counts.get(EventStatus.PROCESSED, 0)),
        failed_events=int(event_counts.get(EventStatus.FAILED, 0)),
        ignored_events=int(event_counts.get(EventStatus.IGNORED, 0)),
        total_leads=total_leads,
        hot_leads=int(score_counts.get(LeadScore.HOT, 0)),
        warm_leads=int(score_counts.get(LeadScore.WARM, 0)),
        cold_leads=int(score_counts.get(LeadScore.COLD, 0)),
        handed_over_leads=int(lead_counts.get(LeadStatus.HANDED_OVER, 0)),
        guardrail_blocks=guardrail_blocks,
        escalations=escalations,
        duplicates_skipped=duplicates,
        total_outbound=total_outbound,
        sent_outbound=int(outbound_counts.get(OutboundStatus.SENT, 0)),
        pending_outbound=int(outbound_counts.get(OutboundStatus.PENDING, 0)),
        skipped_outbound=int(outbound_counts.get(OutboundStatus.SKIPPED, 0)),
        failed_outbound=int(outbound_counts.get(OutboundStatus.FAILED, 0)),
        recent_events=await build_event_outs(session, recent_events),
    )


async def build_user_inbox(session: AsyncSession, user_id: uuid.UUID) -> UserInboxOut:
    """Return the simulated inbox/thread view for one user."""
    users = await list_users(session)
    user_out = next((user for user in users if user.id == user_id), None)
    if user_out is None:
        raise DashboardNotFoundError(f"User not found: {user_id}")

    events = cast(
        list[Event],
        (await session.execute(_event_query().where(Event.user_id == user_id).limit(200)))
        .scalars()
        .all(),
    )
    hydrated = await build_event_outs(session, events)
    items: list[InboxItemOut] = []
    for event in hydrated:
        actions = [action.action_type for action in event.actions]
        inbound = InboxItemOut(
            id=f"in-{event.id}",
            kind="inbound",
            event_id=event.id,
            created_at=event.created_at,
            text=event.text,
            channel=event.source.value,
            event_status=event.status,
            intent=event.classification.intent if event.classification else None,
            score=event.lead.score if event.lead else None,
            actions=actions,
            lead_id=event.lead.id if event.lead else None,
        )
        items.append(inbound)
        for outbound in event.outbound_messages:
            items.append(
                InboxItemOut(
                    id=f"out-{outbound.id}",
                    kind="outbound",
                    event_id=event.id,
                    created_at=outbound.sent_at or outbound.created_at,
                    text=outbound.body,
                    channel=outbound.channel.value,
                    status=outbound.status.value,
                    subject=subject_for_template(outbound.template_id),
                    outbound_status=outbound.status,
                    sent_at=outbound.sent_at,
                    event_status=event.status,
                    intent=event.classification.intent if event.classification else None,
                    score=event.lead.score if event.lead else None,
                    actions=actions,
                    lead_id=event.lead.id if event.lead else None,
                )
            )
    items.sort(key=lambda item: item.created_at, reverse=True)
    return UserInboxOut(user=user_out, items=items)


async def build_employee_inbox(session: AsyncSession, employee_id: uuid.UUID) -> EmployeeInboxOut:
    """Return assigned events and CC'd outbound messages for one employee."""
    employees = await list_employees(session)
    employee_out = next((emp for emp in employees if emp.id == employee_id), None)
    if employee_out is None:
        raise DashboardNotFoundError(f"Employee not found: {employee_id}")

    assigned_action_events = select(EventAction.event_id).where(
        EventAction.assigned_employee_id == employee_id
    )
    assigned_lead_events = select(Lead.event_id).where(Lead.assigned_employee_id == employee_id)
    events = cast(
        list[Event],
        (
            await session.execute(
                _event_query().where(
                    Event.id.in_(assigned_action_events.union(assigned_lead_events))
                )
            )
        )
        .scalars()
        .all(),
    )
    hydrated = await build_event_outs(session, events)
    cc_messages = [
        outbound
        for event in hydrated
        for outbound in event.outbound_messages
        if outbound.cc_employee_id == employee_id
    ]
    return EmployeeInboxOut(
        employee=employee_out,
        events=hydrated,
        cc_messages=cc_messages,
    )


async def reset_user_flags(session: AsyncSession, user_id: uuid.UUID) -> UserOut:
    """Clear demo-relevant opted-out/blacklisted flags for a user."""
    user = await session.get(User, user_id)
    if user is None:
        raise DashboardNotFoundError(f"User not found: {user_id}")
    user.is_opted_out = False
    user.is_blacklisted = False
    await session.commit()
    users = await list_users(session)
    return next(user_out for user_out in users if user_out.id == user_id)


def _load_saved_eval_benchmarks(docs_dir: Path) -> list[EvalBenchmarkOut]:
    """Read saved JSON eval reports (preferring live OpenRouter runs) for the Monitoring UI."""
    if not docs_dir.is_dir():
        return []
    files = sorted(docs_dir.glob("eval-live-*.json")) or sorted(
        docs_dir.glob("eval-results-*.json")
    )
    benchmarks: list[EvalBenchmarkOut] = []
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        entries = raw.get("reports", [raw]) if isinstance(raw, dict) else []
        for item in entries:
            if not isinstance(item, dict) or "routing_accuracy" not in item:
                continue
            reported = float(item.get("reported_cost_usd", 0.0) or 0.0)
            estimated = float(item.get("estimated_cost_usd", 0.0) or 0.0)
            benchmarks.append(
                EvalBenchmarkOut(
                    source_file=path.name,
                    dataset=str(item.get("dataset", "")),
                    classifier_prompt=str(item.get("classifier_prompt", "")),
                    scoring_prompt=str(item.get("scoring_prompt", "")),
                    reasoning_model=str(item.get("reasoning_model", "")),
                    total_cases=int(item.get("total_cases", 0)),
                    routing_accuracy=float(item.get("routing_accuracy", 0.0)),
                    score_accuracy=float(item.get("score_accuracy", 0.0)),
                    hot_recall=float(item.get("hot_recall", 0.0)),
                    conformance_rate=float(item.get("conformance_rate", 1.0)),
                    avg_latency_ms=float(item.get("avg_latency_ms", 0.0)),
                    cost_usd=reported if reported > 0.0 else estimated,
                    failure_count=len(item.get("failure_cases", [])),
                )
            )
    return benchmarks


async def build_monitoring(
    session: AsyncSession,
    *,
    langsmith_enabled: bool,
    docs_dir: Path | None = None,
) -> MonitoringOut:
    """Aggregate non-PII spend, latency percentiles, tokens, retries, and eval benchmarks."""
    rows = (
        (await session.execute(select(LLMUsageLog).order_by(LLMUsageLog.created_at.desc())))
        .scalars()
        .all()
    )
    model_rows = [r for r in rows if not r.stage.startswith("dlq:")]
    latencies = sorted(r.latency_ms for r in model_rows)
    total_calls = len(model_rows)
    avg_latency = sum(latencies) / total_calls if total_calls else 0.0
    p95_idx = min(total_calls - 1, int(total_calls * 0.95)) if total_calls else 0
    p95_latency = latencies[p95_idx] if total_calls else 0.0

    stage_defs: tuple[tuple[str, str], ...] = (
        ("guardrail_check", "Guardrail Check"),
        ("intent_classification_jev", "Intent Fast Gate"),
        ("intent_classification_llm", "Intent Reasoning"),
        ("duplicate_comparison", "Duplicate Check"),
        ("lead_scoring", "Lead Scoring"),
    )
    stage_buckets: dict[str, list[LLMUsageLog]] = defaultdict(list)
    for r in model_rows:
        stage_buckets[r.stage].append(r)

    by_stage: list[StageUsageOut] = []
    for raw_stage, display_label in stage_defs:
        items = stage_buckets.get(raw_stage, [])
        by_stage.append(
            StageUsageOut(
                stage=display_label,
                model_name=items[0].model_name if items else None,
                calls=len(items),
                avg_latency_ms=(
                    round(sum(i.latency_ms for i in items) / len(items), 2) if items else 0.0
                ),
                total_tokens=sum(i.prompt_tokens + i.completion_tokens for i in items),
                cached_tokens=sum(i.cached_tokens for i in items),
                total_cost_usd=round(sum(i.cost_usd for i in items), 6),
                retries=sum(i.retry_count for i in items),
                errors=sum(1 for i in items if not i.success),
            )
        )

    # Per-worker health and error attribution across all 4 pipeline workers.
    worker_defs: tuple[tuple[str, str, set[str]], ...] = (
        ("guardrails_worker", "raw-events", {"guardrail_check", "dlq:raw-events"}),
        (
            "classifier_worker",
            "sanitized-events",
            {"intent_classification_jev", "intent_classification_llm", "dlq:sanitized-events"},
        ),
        (
            "lead_processor",
            "lead-inquiries",
            {"duplicate_comparison", "lead_scoring", "dlq:lead-inquiries"},
        ),
        ("message_sender", "outbound-messages", {"dlq:outbound-messages"}),
    )
    outbound_counts_rows = (await session.execute(select(OutboundMessage.status))).scalars().all()
    sent_or_skipped_outbound = sum(
        1 for st in outbound_counts_rows if st in (OutboundStatus.SENT, OutboundStatus.SKIPPED)
    )
    failed_outbound_rows = sum(1 for st in outbound_counts_rows if st is OutboundStatus.FAILED)

    by_worker: list[WorkerHealthOut] = []
    for worker_name, topic_name, stages in worker_defs:
        w_logs = [r for r in rows if r.stage in stages]
        w_errors = sum(1 for r in w_logs if not r.success)
        w_retries = sum(r.retry_count for r in w_logs)
        w_calls = len(w_logs)
        if worker_name == "message_sender":
            w_calls = max(w_calls, sent_or_skipped_outbound + failed_outbound_rows)
            w_errors = max(w_errors, failed_outbound_rows)
        last_err_log = next((r for r in w_logs if not r.success), None)
        last_err = (
            last_err_log.model_name
            if last_err_log is not None and last_err_log.model_name != "pipeline_error"
            else ("DLQ failure (check worker log)" if w_errors > 0 else None)
        )
        err_rate = round(w_errors / w_calls, 4) if w_calls > 0 else 0.0
        by_worker.append(
            WorkerHealthOut(
                worker=worker_name,
                topic=topic_name,
                calls=w_calls,
                retries=w_retries,
                errors=w_errors,
                error_rate=err_rate,
                last_error=last_err,
            )
        )

    stage_to_worker = {
        "dlq:raw-events": "guardrails_worker",
        "dlq:sanitized-events": "classifier_worker",
        "dlq:lead-inquiries": "lead_processor",
        "dlq:outbound-messages": "message_sender",
    }

    # Compute last-10-events speed-to-lead, LLM latency, and error rate.
    recent_events_raw = cast(
        list[Event],
        (await session.execute(_event_query().limit(10))).scalars().all(),
    )
    recent_hydrated = await build_event_outs(session, recent_events_raw)
    usage_by_event: dict[uuid.UUID, list[LLMUsageLog]] = defaultdict(list)
    for r in rows:
        if r.event_id is not None:
            usage_by_event[r.event_id].append(r)

    recent_metrics: list[RecentEventMetricOut] = []
    e2e_samples: list[float] = []
    recent_errors = 0
    for ev in recent_hydrated:
        ev_logs = usage_by_event.get(ev.id, [])
        sent_times = [m.sent_at for m in ev.outbound_messages if m.sent_at is not None]
        replied = bool(sent_times)
        end_ts: datetime | None = None
        if sent_times:
            end_ts = min(sent_times)
        elif ev.status in (EventStatus.PROCESSED, EventStatus.IGNORED, EventStatus.FAILED):
            end_ts = ev.updated_at
        e2e_ms: float | None = None
        if end_ts is not None:
            e2e_ms = max(0.0, (end_ts - ev.created_at).total_seconds() * 1000.0)
            e2e_samples.append(e2e_ms)
        has_error = ev.status is EventStatus.FAILED or any(not log.success for log in ev_logs)
        failed_worker: str | None = None
        if has_error:
            recent_errors += 1
            dlq_log = next((log for log in ev_logs if log.stage in stage_to_worker), None)
            if dlq_log is not None:
                failed_worker = stage_to_worker[dlq_log.stage]
            elif any(m.status is OutboundStatus.FAILED for m in ev.outbound_messages):
                failed_worker = "message_sender"
            elif ev.guardrail is None:
                failed_worker = "guardrails_worker"
            elif ev.classification is None:
                failed_worker = "classifier_worker"
            else:
                failed_worker = "lead_processor"
        recent_metrics.append(
            RecentEventMetricOut(
                event_id=ev.id,
                user_name=ev.user_name,
                source=ev.source,
                status=ev.status,
                next_action=ev.next_action,
                failed_worker=failed_worker,
                end_to_end_ms=round(e2e_ms, 1) if e2e_ms is not None else None,
                llm_latency_ms=round(sum(log.latency_ms for log in ev_logs), 1),
                llm_cost_usd=round(sum(log.cost_usd for log in ev_logs), 6),
                retries=sum(log.retry_count for log in ev_logs),
                has_error=has_error,
                replied=replied,
                created_at=ev.created_at,
            )
        )

    last10_avg_e2e = round(sum(e2e_samples) / len(e2e_samples), 1) if e2e_samples else None
    last10_err_rate = round(recent_errors / len(recent_metrics), 4) if recent_metrics else 0.0

    resolved_docs = docs_dir or (Path(__file__).resolve().parents[3] / "docs")
    return MonitoringOut(
        total_calls=total_calls,
        total_cost_usd=round(sum(r.cost_usd for r in rows), 6),
        avg_latency_ms=round(avg_latency, 2),
        p95_latency_ms=round(p95_latency, 2),
        total_prompt_tokens=sum(r.prompt_tokens for r in rows),
        total_completion_tokens=sum(r.completion_tokens for r in rows),
        total_cached_tokens=sum(r.cached_tokens for r in rows),
        total_retries=sum(r.retry_count for r in rows),
        error_calls=sum(1 for r in rows if not r.success),
        last10_avg_e2e_ms=last10_avg_e2e,
        last10_error_rate=last10_err_rate,
        langsmith_enabled=langsmith_enabled,
        by_worker=by_worker,
        by_stage=by_stage,
        recent_event_metrics=recent_metrics,
        eval_benchmarks=_load_saved_eval_benchmarks(resolved_docs),
    )
