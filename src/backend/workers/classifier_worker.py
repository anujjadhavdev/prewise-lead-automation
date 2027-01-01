"""Classifier Worker: Jev single-choice fast gate -> reasoning-LLM cascade + deterministic routing."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import Settings
from backend.db.enums import ActionType, ClassificationIntent, EventStatus, OutboundStatus
from backend.db.models import (
    Event,
    EventAction,
    EventClassification,
    LLMUsageLog,
    OutboundMessage,
    User,
)
from backend.db.queries import load_event_with_guardrail, pick_active_employee
from backend.kafka.producer import EventProducer
from backend.kafka.topics import (
    LEAD_INQUIRIES_TOPIC,
    OUTBOUND_MESSAGES_TOPIC,
    SANITIZED_EVENTS_TOPIC,
)
from backend.llm.decisions import DecisionClient
from backend.llm.factory import build_decision_client, build_llm_client
from backend.llm.protocol import LLMClient
from backend.llm.tasks import classify_message
from backend.prompts import PromptSpec, load_prompt
from backend.tracing import NOOP_TRACER, LLMTracer, build_llm_tracer
from backend.workers.outbound import build_greeting_body, resolve_outbound_target
from backend.workers.routing import (
    ClassificationDecision,
    decide_classification,
    resolve_intent_action,
)
from backend.workers.runner import HandlerResult, WorkerRuntime, run_worker_lifecycle

DEFAULT_CLASSIFIER_PROMPT_PATH = Path("prompts/classifier/intent-cot-v2.json")
DEFAULT_CLASSIFIER_JEV_PROMPT_PATH = Path("prompts/classifier/jev-gate-v1.json")

# Intents that Jev can short-circuit without calling the reasoning model when confidence >= threshold.
_JEV_FAST_PATH_INTENTS = frozenset(
    {
        ClassificationIntent.OUT_OF_SCOPE,
        ClassificationIntent.OPT_OUT,
        ClassificationIntent.GREETING,
    }
)


@dataclass(frozen=True)
class CascadeClassificationResult:
    """Result of the Jev -> Reasoning LLM classification cascade with per-call telemetry."""

    decision: ClassificationDecision
    model_name: str
    prompt_version: str
    used_reasoning_llm: bool
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0
    cost_usd: float = 0.0
    retry_count: int = 0
    jev_model_name: str = ""
    jev_prompt_version: str = ""
    jev_latency_ms: float = 0.0
    jev_cost_usd: float = 0.0
    jev_retry_count: int = 0


async def classify_with_cascade(
    *,
    decision_client: DecisionClient,
    decision_model: str,
    llm: LLMClient,
    reasoning_model: str,
    prompt_spec: PromptSpec,
    source: str,
    event_type: str,
    sanitised_text: str,
    jev_prompt_spec: PromptSpec | None = None,
) -> CascadeClassificationResult:
    """Run Jev single-choice first; escalate to reasoning LLM for leads, escalations, or low confidence."""
    jev_prompt = jev_prompt_spec or load_prompt(DEFAULT_CLASSIFIER_JEV_PROMPT_PATH)
    criteria = jev_prompt.criteria or {
        intent.value: intent.value for intent in ClassificationIntent
    }
    jev = await decision_client.decide_choice(
        model=decision_model,
        state={
            "source": source,
            "event_type": event_type,
            "message": sanitised_text,
        },
        question_key=jev_prompt.question_key or "intent",
        instructions=jev_prompt.system_prompt,
        criteria=criteria,
    )
    jev_intent = ClassificationIntent(jev.choice)
    if jev_intent in _JEV_FAST_PATH_INTENTS and jev.confidence >= jev_prompt.confidence_threshold:
        decision = decide_classification(
            original_intent=jev_intent,
            confidence=jev.confidence,
            reason=f"Jev fast-path: {jev_intent.value} (p={jev.confidence:.2f})",
            threshold=jev_prompt.confidence_threshold,
        )
        return CascadeClassificationResult(
            decision=decision,
            model_name=jev.model_name,
            prompt_version=jev_prompt.version,
            used_reasoning_llm=False,
            latency_ms=jev.latency_ms,
            prompt_tokens=0,
            completion_tokens=0,
            cached_tokens=0,
            cost_usd=jev.cost_usd,
            retry_count=jev.retry_count,
            jev_model_name=jev.model_name,
            jev_prompt_version=jev_prompt.version,
            jev_latency_ms=jev.latency_ms,
            jev_cost_usd=jev.cost_usd,
            jev_retry_count=jev.retry_count,
        )

    response = await classify_message(
        llm,
        model=reasoning_model,
        prompt=prompt_spec,
        source=source,
        event_type=event_type,
        sanitised_text=sanitised_text,
    )
    decision = decide_classification(
        original_intent=response.parsed.intent,
        confidence=response.parsed.confidence,
        reason=response.parsed.reason,
        threshold=prompt_spec.confidence_threshold,
    )
    return CascadeClassificationResult(
        decision=decision,
        model_name=response.model_name,
        prompt_version=prompt_spec.version,
        used_reasoning_llm=True,
        latency_ms=response.latency_ms,
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
        cached_tokens=response.cached_tokens,
        cost_usd=response.cost_usd,
        retry_count=response.retry_count,
        jev_model_name=jev.model_name,
        jev_prompt_version=jev_prompt.version,
        jev_latency_ms=jev.latency_ms,
        jev_cost_usd=jev.cost_usd,
        jev_retry_count=jev.retry_count,
    )


async def _pending_outbound_exists(session: AsyncSession, event_id: uuid.UUID) -> bool:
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


def _publish_target_for_existing(
    existing: EventClassification,
    threshold: float,
    has_pending_outbound: bool,
) -> str | None:
    decision = decide_classification(
        original_intent=existing.intent,
        confidence=existing.confidence,
        reason=existing.reason,
        threshold=threshold,
    )
    action = resolve_intent_action(decision.effective_intent)
    if action is None:
        return LEAD_INQUIRIES_TOPIC
    if action is ActionType.SEND_GREETING and has_pending_outbound:
        return OUTBOUND_MESSAGES_TOPIC
    return None


async def _route_classification_intent(
    session: AsyncSession,
    *,
    event: Event,
    classification: EventClassification,
    decision: ClassificationDecision,
) -> HandlerResult:
    intent = decision.effective_intent
    terminal_action = resolve_intent_action(intent)
    if terminal_action is None:
        return HandlerResult(publish_topic=LEAD_INQUIRIES_TOPIC)

    if intent is ClassificationIntent.OPT_OUT and event.user_id is not None:
        user = await session.get(User, event.user_id)
        if user is not None:
            user.is_opted_out = True

    assigned_employee_id: uuid.UUID | None = None
    if terminal_action is ActionType.ESCALATE_HUMAN:
        employee = await pick_active_employee(session)
        assigned_employee_id = employee.id

    session.add(
        EventAction(
            event_id=event.id,
            classification_id=classification.id,
            action_type=terminal_action,
            assigned_employee_id=assigned_employee_id,
            reason=decision.reason,
        )
    )

    if terminal_action is ActionType.SEND_GREETING and event.user_id is not None:
        channel, recipient = await resolve_outbound_target(
            session,
            user_id=event.user_id,
            source=event.source,
        )
        template_id, body = build_greeting_body()
        session.add(
            OutboundMessage(
                event_id=event.id,
                channel=channel,
                recipient=recipient,
                template_id=template_id,
                body=body,
                status=OutboundStatus.PENDING,
            )
        )
        await session.flush()
        return HandlerResult(publish_topic=OUTBOUND_MESSAGES_TOPIC)

    event.status = EventStatus.PROCESSED
    await session.flush()
    return HandlerResult()


async def handle_classifier_event(
    session: AsyncSession,
    event_id_str: str,
    *,
    decision_client: DecisionClient,
    decision_model: str,
    llm: LLMClient,
    reasoning_model: str,
    prompt_spec: PromptSpec,
    tracer: LLMTracer = NOOP_TRACER,
) -> HandlerResult:
    """Classify one sanitized-events message using the Jev -> Reasoning LLM cascade."""
    event_uuid = uuid.UUID(event_id_str)

    existing = (
        await session.execute(
            select(EventClassification).where(EventClassification.event_id == event_uuid)
        )
    ).scalar_one_or_none()
    if existing is not None:
        has_pending = await _pending_outbound_exists(session, event_uuid)
        topic = _publish_target_for_existing(
            existing,
            prompt_spec.confidence_threshold,
            has_pending,
        )
        return HandlerResult(publish_topic=topic)

    event, guardrail = await load_event_with_guardrail(session, event_uuid)
    cascade = await classify_with_cascade(
        decision_client=decision_client,
        decision_model=decision_model,
        llm=llm,
        reasoning_model=reasoning_model,
        prompt_spec=prompt_spec,
        source=event.source.value,
        event_type=event.event_type.value,
        sanitised_text=guardrail.sanitised_text,
    )
    decision = cascade.decision
    await tracer.record_llm_call(
        stage="intent_classification",
        event_id=event_id_str,
        model_name=cascade.jev_model_name or cascade.model_name,
        prompt_version=cascade.jev_prompt_version or cascade.prompt_version,
        sanitised_input=guardrail.sanitised_text,
        structured_output={
            "stage_step": "jev_gate",
            "escalated_to_reasoning_llm": cascade.used_reasoning_llm,
            "effective_intent": decision.effective_intent.value,
            "confidence": decision.confidence,
        },
        latency_ms=cascade.jev_latency_ms,
        prompt_tokens=0,
        completion_tokens=0,
        retry_count=cascade.jev_retry_count,
    )
    if cascade.used_reasoning_llm:
        await tracer.record_llm_call(
            stage="intent_classification",
            event_id=event_id_str,
            model_name=cascade.model_name,
            prompt_version=cascade.prompt_version,
            sanitised_input=guardrail.sanitised_text,
            structured_output={
                "stage_step": "reasoning_llm",
                "intent": decision.original_intent.value,
                "effective_intent": decision.effective_intent.value,
                "confidence": decision.confidence,
                "gated": decision.gated,
            },
            latency_ms=cascade.latency_ms,
            prompt_tokens=cascade.prompt_tokens,
            completion_tokens=cascade.completion_tokens,
            retry_count=cascade.retry_count,
        )
    classification = EventClassification(
        event_id=event.id,
        intent=decision.original_intent,
        confidence=decision.confidence,
        reason=decision.reason,
        model_name=cascade.model_name,
        prompt_version=cascade.prompt_version,
    )
    session.add(classification)
    session.add(
        LLMUsageLog(
            event_id=event.id,
            stage="intent_classification_jev",
            model_name=cascade.jev_model_name or cascade.model_name,
            prompt_version=cascade.jev_prompt_version or cascade.prompt_version,
            latency_ms=cascade.jev_latency_ms,
            prompt_tokens=0,
            completion_tokens=0,
            cached_tokens=0,
            cost_usd=cascade.jev_cost_usd,
            retry_count=cascade.jev_retry_count,
            success=True,
        )
    )
    if cascade.used_reasoning_llm:
        session.add(
            LLMUsageLog(
                event_id=event.id,
                stage="intent_classification_llm",
                model_name=cascade.model_name,
                prompt_version=cascade.prompt_version,
                latency_ms=cascade.latency_ms,
                prompt_tokens=cascade.prompt_tokens,
                completion_tokens=cascade.completion_tokens,
                cached_tokens=cascade.cached_tokens,
                cost_usd=cascade.cost_usd,
                retry_count=cascade.retry_count,
                success=True,
            )
        )
    await session.flush()

    return await _route_classification_intent(
        session,
        event=event,
        classification=classification,
        decision=decision,
    )


async def main() -> None:
    prompt_spec = load_prompt(DEFAULT_CLASSIFIER_PROMPT_PATH)

    def _build(settings: Settings, _producer: EventProducer) -> WorkerRuntime:
        decision_client, close_decision = build_decision_client(settings)
        llm, close_llm = build_llm_client(settings)
        tracer = build_llm_tracer(settings)

        async def _close_all() -> None:
            await close_decision()
            await close_llm()

        async def _handler(session: AsyncSession, eid: str) -> HandlerResult:
            return await handle_classifier_event(
                session,
                eid,
                decision_client=decision_client,
                decision_model=settings.llm_decision_model,
                llm=llm,
                reasoning_model=settings.llm_reasoning_model,
                prompt_spec=prompt_spec,
                tracer=tracer,
            )

        return WorkerRuntime(handler=_handler, close=_close_all)

    await run_worker_lifecycle(
        topic=SANITIZED_EVENTS_TOPIC,
        group_id="classifier-worker",
        build_handler=_build,
    )


if __name__ == "__main__":
    asyncio.run(main())
