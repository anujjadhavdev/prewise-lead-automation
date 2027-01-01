"""Guardrails Worker: blacklist/opt-out first + PII/secret masking + Jev Decisions gate."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import Settings
from backend.db.enums import ActionType, EventStatus, GuardrailVerdict
from backend.db.models import Event, EventAction, EventGuardrail, LLMUsageLog, User
from backend.guardrails import (
    GuardrailEvaluation,
    GuardrailScanner,
    build_guardrail_scanner,
    extract_raw_text,
)
from backend.kafka.producer import EventProducer
from backend.kafka.topics import RAW_EVENTS_TOPIC, SANITIZED_EVENTS_TOPIC
from backend.llm.decisions import DecisionClient
from backend.llm.factory import build_decision_client
from backend.prompts import PromptSpec, load_prompt
from backend.tracing import NOOP_TRACER, LLMTracer, build_llm_tracer
from backend.workers.runner import HandlerResult, WorkerRuntime, run_worker_lifecycle

DEFAULT_GUARDRAILS_PROMPT_PATH = Path("prompts/guardrails/fast-v1.json")


async def handle_guardrails_event(
    session: AsyncSession,
    event_id_str: str,
    *,
    scanner: GuardrailScanner,
    decision_client: DecisionClient,
    decision_model: str,
    guardrails_prompt: PromptSpec,
    tracer: LLMTracer = NOOP_TRACER,
) -> HandlerResult:
    """Process one raw-events message through deterministic + Jev Decisions guardrails."""
    event_uuid = uuid.UUID(event_id_str)
    existing = (
        await session.execute(select(EventGuardrail).where(EventGuardrail.event_id == event_uuid))
    ).scalar_one_or_none()
    if existing is not None:
        if existing.verdict is GuardrailVerdict.FAIL:
            return HandlerResult()
        return HandlerResult(publish_topic=SANITIZED_EVENTS_TOPIC)

    event = await session.get(Event, event_uuid)
    if event is None:
        raise ValueError(f"Event not found: {event_id_str}")

    user = await session.get(User, event.user_id) if event.user_id is not None else None
    raw_text = extract_raw_text(event.raw_payload)
    evaluation: GuardrailEvaluation = await scanner.evaluate_with_jev(
        raw_text,
        is_blacklisted=user.is_blacklisted if user is not None else False,
        is_opted_out=user.is_opted_out if user is not None else False,
        decision_client=decision_client,
        decision_model=decision_model,
        guardrails_prompt=guardrails_prompt,
        event_id=event_id_str,
        tracer=tracer,
    )

    session.add(
        EventGuardrail(
            event_id=event.id,
            sanitised_text=evaluation.sanitised_text,
            pii_entities=[
                {"type": entity.type, "count": entity.count} for entity in evaluation.pii_entities
            ],
            injection_score=evaluation.injection_score,
            verdict=evaluation.verdict,
            verdict_reason=evaluation.verdict_reason,
        )
    )
    if evaluation.model_name is not None:
        session.add(
            LLMUsageLog(
                event_id=event.id,
                stage="guardrail_check",
                model_name=evaluation.model_name,
                prompt_version=guardrails_prompt.version,
                latency_ms=evaluation.latency_ms,
                prompt_tokens=0,
                completion_tokens=0,
                cached_tokens=0,
                cost_usd=evaluation.cost_usd,
                retry_count=evaluation.retry_count,
                success=True,
            )
        )

    if evaluation.verdict is GuardrailVerdict.FAIL:
        event.status = EventStatus.IGNORED
        session.add(
            EventAction(
                event_id=event.id,
                action_type=ActionType.BLOCKED_BY_GUARDRAIL,
                reason=f"Guardrail blocked: {evaluation.verdict_reason.value}",
            )
        )
        await session.flush()
        return HandlerResult()

    await session.flush()
    return HandlerResult(publish_topic=SANITIZED_EVENTS_TOPIC)


async def main() -> None:
    prompt_spec = load_prompt(DEFAULT_GUARDRAILS_PROMPT_PATH)

    def _build(settings: Settings, _producer: EventProducer) -> WorkerRuntime:
        decision_client, close_decision = build_decision_client(settings)
        scanner = build_guardrail_scanner()
        tracer = build_llm_tracer(settings)

        async def _handler(session: AsyncSession, eid: str) -> HandlerResult:
            return await handle_guardrails_event(
                session,
                eid,
                scanner=scanner,
                decision_client=decision_client,
                decision_model=settings.llm_decision_model,
                guardrails_prompt=prompt_spec,
                tracer=tracer,
            )

        return WorkerRuntime(handler=_handler, close=close_decision)

    await run_worker_lifecycle(
        topic=RAW_EVENTS_TOPIC,
        group_id="guardrails-worker",
        build_handler=_build,
    )


if __name__ == "__main__":
    asyncio.run(main())
