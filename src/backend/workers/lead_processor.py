"""Lead Processor Worker: dedup, qualification/scoring, deterministic routing."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import Settings
from backend.db.enums import (
    ActionType,
    EventStatus,
    LeadOwnerType,
    LeadStatus,
    OutboundStatus,
    assert_valid_lead_transition,
)
from backend.db.models import (
    Event,
    EventAction,
    EventGuardrail,
    Lead,
    LLMUsageLog,
    OutboundMessage,
)
from backend.db.queries import load_event_with_guardrail, pick_active_employee
from backend.kafka.producer import EventProducer
from backend.kafka.topics import LEAD_INQUIRIES_TOPIC, OUTBOUND_MESSAGES_TOPIC
from backend.llm.decisions import DecisionClient
from backend.llm.factory import build_decision_client, build_llm_client
from backend.llm.protocol import LeadScoringOutput, LLMClient
from backend.llm.tasks import score_message
from backend.prompts import PromptSpec, load_prompt
from backend.tracing import NOOP_TRACER, LLMTracer, build_llm_tracer
from backend.workers.outbound import build_scoring_body, resolve_outbound_target
from backend.workers.routing import resolve_score_action
from backend.workers.runner import HandlerResult, WorkerRuntime, run_worker_lifecycle

DEFAULT_SCORING_PROMPT_PATH = Path("prompts/scoring/lead-rubric-cot-v2.json")
DEFAULT_DEDUP_PROMPT_PATH = Path("prompts/dedup/active-lead-v1.json")
DEDUP_HIGH_CONFIDENCE_THRESHOLD = 0.80


@dataclass(frozen=True)
class DedupEvaluation:
    """Result and telemetry for 90-day active-lead deduplication."""

    is_duplicate: bool
    confidence: float
    reason: str
    model_name: str
    latency_ms: float
    cost_usd: float = 0.0
    retry_count: int = 0


def _normalize_for_exact_dedup(text: str) -> str:
    return " ".join(text.lower().split())


async def evaluate_duplicate_with_jev(
    *,
    decision_client: DecisionClient,
    decision_model: str,
    existing_texts: list[str],
    sanitised_text: str,
    question_key: str = "dedup_verdict",
    instructions: str | None = None,
    criteria: dict[str, str] | None = None,
    confidence_threshold: float = DEDUP_HIGH_CONFIDENCE_THRESHOLD,
) -> DedupEvaluation:
    """2-layer 90-day dedup: exact match (0 calls) -> Jev semantic check (high confidence only)."""
    norm_new = _normalize_for_exact_dedup(sanitised_text)
    for prev_text in existing_texts:
        if _normalize_for_exact_dedup(prev_text) == norm_new:
            return DedupEvaluation(
                is_duplicate=True,
                confidence=1.0,
                reason="Exact match with an existing active lead within 90 days (no new information).",
                model_name="deterministic/exact-match",
                latency_ms=0.0,
            )

    resolved_criteria = criteria or {
        "DUPLICATE_NO_NEW_INFO": "Repeats the same active inquiry with no new qualification details.",
        "NEW_DETAILS_OR_PROJECT": "Adds new budget/timeline/scope or asks about a distinct project.",
    }
    decision = await decision_client.decide_choice(
        model=decision_model,
        state={
            "existing_active_leads": existing_texts,
            "new_message": sanitised_text,
        },
        question_key=question_key,
        instructions=instructions
        or (
            "Compare `new_message` against `existing_active_leads` from the last 90 days to "
            "determine whether it is a redundant duplicate or adds new information."
        ),
        criteria=resolved_criteria,
    )
    is_dup = (
        decision.choice == "DUPLICATE_NO_NEW_INFO" and decision.confidence >= confidence_threshold
    )
    reason = (
        f"Jev dedup: {decision.choice} (p={decision.confidence:.2f}, "
        f"threshold={confidence_threshold:.2f})"
    )
    return DedupEvaluation(
        is_duplicate=is_dup,
        confidence=decision.confidence,
        reason=reason,
        model_name=decision.model_name,
        latency_ms=decision.latency_ms,
        cost_usd=decision.cost_usd,
        retry_count=decision.retry_count,
    )


async def _has_pending_outbound(session: AsyncSession, event_id: uuid.UUID) -> bool:
    pending = (
        await session.execute(
            select(OutboundMessage.id)
            .where(
                OutboundMessage.event_id == event_id,
                OutboundMessage.status == OutboundStatus.PENDING,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return pending is not None


async def _check_active_duplicate(
    session: AsyncSession,
    *,
    event: Event,
    sanitised_text: str,
    decision_client: DecisionClient,
    decision_model: str,
    dedup_prompt: PromptSpec,
    dedup_window_days: int,
    tracer: LLMTracer,
) -> bool:
    if event.user_id is None:
        raise ValueError(f"Missing user_id for lead inquiry event={event.id}")
    cutoff = datetime.now(UTC) - timedelta(days=dedup_window_days)
    active_leads = (
        (
            await session.execute(
                select(Lead)
                .where(
                    Lead.user_id == event.user_id,
                    Lead.status != LeadStatus.CLOSED,
                    Lead.created_at >= cutoff,
                )
                .order_by(Lead.created_at.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )

    if not active_leads:
        return False

    active_event_ids = [lead.event_id for lead in active_leads]
    guardrail_rows = (
        (
            await session.execute(
                select(EventGuardrail).where(EventGuardrail.event_id.in_(active_event_ids))
            )
        )
        .scalars()
        .all()
    )
    text_by_event = {row.event_id: row.sanitised_text for row in guardrail_rows}
    existing_texts = [
        text_by_event[lead.event_id] for lead in active_leads if lead.event_id in text_by_event
    ]

    dedup = await evaluate_duplicate_with_jev(
        decision_client=decision_client,
        decision_model=decision_model,
        existing_texts=existing_texts,
        sanitised_text=sanitised_text,
        question_key=dedup_prompt.question_key or "dedup_verdict",
        instructions=dedup_prompt.system_prompt,
        criteria=dedup_prompt.criteria,
        confidence_threshold=dedup_prompt.confidence_threshold,
    )
    session.add(
        LLMUsageLog(
            event_id=event.id,
            stage="duplicate_comparison",
            model_name=dedup.model_name,
            prompt_version=dedup_prompt.version,
            latency_ms=dedup.latency_ms,
            prompt_tokens=0,
            completion_tokens=0,
            cached_tokens=0,
            cost_usd=dedup.cost_usd,
            retry_count=dedup.retry_count,
            success=True,
        )
    )
    await tracer.record_llm_call(
        stage="duplicate_comparison",
        event_id=str(event.id),
        model_name=dedup.model_name,
        prompt_version=dedup_prompt.version,
        sanitised_input=sanitised_text,
        structured_output={
            "is_same_inquiry": dedup.is_duplicate,
            "confidence": dedup.confidence,
        },
        latency_ms=dedup.latency_ms,
        prompt_tokens=0,
        completion_tokens=0,
        retry_count=dedup.retry_count,
    )
    if not dedup.is_duplicate:
        return False

    event.status = EventStatus.PROCESSED
    session.add(
        EventAction(
            event_id=event.id,
            lead_id=active_leads[0].id,
            action_type=ActionType.SKIP_DUPLICATE,
            reason=dedup.reason,
        )
    )
    return True


async def _create_and_score_lead(
    session: AsyncSession,
    *,
    event: Event,
    sanitised_text: str,
    llm: LLMClient,
    reasoning_model: str,
    scoring_prompt: PromptSpec,
    tracer: LLMTracer,
) -> tuple[Lead, LeadScoringOutput]:
    if event.user_id is None:
        raise ValueError(f"Missing user_id for lead inquiry event={event.id}")
    lead = Lead(
        event_id=event.id,
        user_id=event.user_id,
        source=event.source,
        status=LeadStatus.NEW,
        owner_type=LeadOwnerType.AI_AGENT,
    )
    session.add(lead)
    await session.flush()

    response = await score_message(
        llm,
        model=reasoning_model,
        prompt=scoring_prompt,
        source=event.source.value,
        sanitised_text=sanitised_text,
    )
    scored = response.parsed
    lead.score = scored.score
    lead.score_reason = scored.reason
    lead.score_confidence = scored.confidence
    lead.score_signals = scored.signals
    lead.scoring_model_name = response.model_name
    lead.scoring_prompt_version = scoring_prompt.version
    lead.extracted_fields = scored.extracted_fields.model_dump()
    assert_valid_lead_transition(lead.status, LeadStatus.SCORED)
    lead.status = LeadStatus.SCORED
    session.add(
        LLMUsageLog(
            event_id=event.id,
            stage="lead_scoring",
            model_name=response.model_name,
            prompt_version=scoring_prompt.version,
            latency_ms=response.latency_ms,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            cached_tokens=response.cached_tokens,
            cost_usd=response.cost_usd,
            retry_count=response.retry_count,
            success=True,
        )
    )
    await session.flush()
    await tracer.record_llm_call(
        stage="lead_scoring",
        event_id=str(event.id),
        model_name=response.model_name,
        prompt_version=scoring_prompt.version,
        sanitised_input=sanitised_text,
        structured_output={
            "score": scored.score.value,
            "confidence": scored.confidence,
            "signals": scored.signals,
        },
        latency_ms=response.latency_ms,
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
        retry_count=response.retry_count,
    )
    return lead, scored


async def _route_scored_lead(
    session: AsyncSession,
    *,
    event: Event,
    lead: Lead,
    scored: LeadScoringOutput,
    confidence_threshold: float,
) -> HandlerResult:
    if event.user_id is None:
        raise ValueError(f"Missing user_id for lead inquiry event={event.id}")
    action = resolve_score_action(
        score=scored.score,
        confidence=scored.confidence,
        threshold=confidence_threshold,
    )

    if action is ActionType.ESCALATE_HUMAN:
        employee = await pick_active_employee(session)
        assert_valid_lead_transition(lead.status, LeadStatus.HANDED_OVER)
        lead.status = LeadStatus.HANDED_OVER
        lead.owner_type = LeadOwnerType.HUMAN
        lead.assigned_employee_id = employee.id
        event.status = EventStatus.PROCESSED
        session.add(
            EventAction(
                event_id=event.id,
                lead_id=lead.id,
                action_type=ActionType.ESCALATE_HUMAN,
                assigned_employee_id=employee.id,
                reason=f"Low scoring confidence ({scored.confidence:.2f}): {scored.reason}",
            )
        )
        await session.flush()
        return HandlerResult()

    if action is ActionType.PARK_LEAD:
        assert_valid_lead_transition(lead.status, LeadStatus.CLOSED)
        lead.status = LeadStatus.CLOSED
        event.status = EventStatus.PROCESSED
        session.add(
            EventAction(
                event_id=event.id,
                lead_id=lead.id,
                action_type=ActionType.PARK_LEAD,
                reason=scored.reason,
            )
        )
        await session.flush()
        return HandlerResult()

    channel, recipient = await resolve_outbound_target(
        session,
        user_id=event.user_id,
        source=event.source,
    )
    template_id, body = build_scoring_body(scored)

    cc_employee_id: uuid.UUID | None = None
    if action is ActionType.SEND_MEETING_LINK:
        employee = await pick_active_employee(session)
        assert_valid_lead_transition(lead.status, LeadStatus.HANDED_OVER)
        lead.status = LeadStatus.HANDED_OVER
        lead.owner_type = LeadOwnerType.HUMAN
        lead.assigned_employee_id = employee.id
        cc_employee_id = employee.id
    else:
        assert_valid_lead_transition(lead.status, LeadStatus.FOLLOW_UP_SENT)
        lead.status = LeadStatus.FOLLOW_UP_SENT

    session.add(
        EventAction(
            event_id=event.id,
            lead_id=lead.id,
            action_type=action,
            assigned_employee_id=cc_employee_id,
            reason=scored.reason,
        )
    )
    session.add(
        OutboundMessage(
            event_id=event.id,
            lead_id=lead.id,
            channel=channel,
            recipient=recipient,
            cc_employee_id=cc_employee_id,
            template_id=template_id,
            body=body,
            status=OutboundStatus.PENDING,
        )
    )
    await session.flush()
    return HandlerResult(publish_topic=OUTBOUND_MESSAGES_TOPIC)


async def handle_lead_inquiry_event(
    session: AsyncSession,
    event_id_str: str,
    *,
    decision_client: DecisionClient,
    decision_model: str,
    llm: LLMClient,
    reasoning_model: str,
    scoring_prompt: PromptSpec,
    dedup_prompt: PromptSpec,
    dedup_window_days: int,
    tracer: LLMTracer = NOOP_TRACER,
) -> HandlerResult:
    """Deduplicate, score, and deterministically route one lead inquiry."""
    event_uuid = uuid.UUID(event_id_str)
    existing_lead = (
        await session.execute(select(Lead).where(Lead.event_id == event_uuid))
    ).scalar_one_or_none()
    if existing_lead is not None:
        topic = (
            OUTBOUND_MESSAGES_TOPIC if await _has_pending_outbound(session, event_uuid) else None
        )
        return HandlerResult(publish_topic=topic)

    existing_skip = (
        await session.execute(
            select(EventAction.id)
            .where(
                EventAction.event_id == event_uuid,
                EventAction.action_type == ActionType.SKIP_DUPLICATE,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing_skip is not None:
        return HandlerResult()

    event, guardrail = await load_event_with_guardrail(session, event_uuid)
    if event.user_id is None:
        raise ValueError(f"Missing user_id for lead_inquiry event={event_id_str}")

    if await _check_active_duplicate(
        session,
        event=event,
        sanitised_text=guardrail.sanitised_text,
        decision_client=decision_client,
        decision_model=decision_model,
        dedup_prompt=dedup_prompt,
        dedup_window_days=dedup_window_days,
        tracer=tracer,
    ):
        await session.flush()
        return HandlerResult()

    lead, scored = await _create_and_score_lead(
        session,
        event=event,
        sanitised_text=guardrail.sanitised_text,
        llm=llm,
        reasoning_model=reasoning_model,
        scoring_prompt=scoring_prompt,
        tracer=tracer,
    )
    return await _route_scored_lead(
        session,
        event=event,
        lead=lead,
        scored=scored,
        confidence_threshold=scoring_prompt.confidence_threshold,
    )


async def main() -> None:
    scoring_prompt = load_prompt(DEFAULT_SCORING_PROMPT_PATH)
    dedup_prompt = load_prompt(DEFAULT_DEDUP_PROMPT_PATH)

    def _build(settings: Settings, _producer: EventProducer) -> WorkerRuntime:
        decision_client, close_decision = build_decision_client(settings)
        llm, close_llm = build_llm_client(settings)
        tracer = build_llm_tracer(settings)

        async def _close_all() -> None:
            await close_decision()
            await close_llm()

        async def _handler(session: AsyncSession, eid: str) -> HandlerResult:
            return await handle_lead_inquiry_event(
                session,
                eid,
                decision_client=decision_client,
                decision_model=settings.llm_decision_model,
                llm=llm,
                reasoning_model=settings.llm_reasoning_model,
                scoring_prompt=scoring_prompt,
                dedup_prompt=dedup_prompt,
                dedup_window_days=settings.dedup_window_days,
                tracer=tracer,
            )

        return WorkerRuntime(handler=_handler, close=_close_all)

    await run_worker_lifecycle(
        topic=LEAD_INQUIRIES_TOPIC,
        group_id="lead-processor",
        build_handler=_build,
    )


if __name__ == "__main__":
    asyncio.run(main())
