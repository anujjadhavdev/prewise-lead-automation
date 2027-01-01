"""Shared Kafka consumer loop, tenacity retry/DLQ routing, and worker lifecycle helper."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from aiokafka import AIOKafkaConsumer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import AsyncRetrying, before_sleep_log, stop_after_attempt, wait_exponential

from backend.config import Settings, load_settings
from backend.db.enums import EventStatus
from backend.db.models import Event, LLMUsageLog
from backend.db.session import create_db_engine, create_session_factory
from backend.kafka.producer import AIOKafkaEventProducer, EventProducer
from backend.kafka.topics import DLQMessage, EventBusMessage, dlq_topic_for, ensure_topics

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HandlerResult:
    """Side effects to execute after the handler's DB transaction commits."""

    publish_topic: str | None = None


FailureHook = Callable[[AsyncSession, uuid.UUID], Awaitable[None]]
MessageHandler = Callable[[AsyncSession, str], Awaitable[HandlerResult]]


@dataclass(frozen=True)
class WorkerRuntime:
    """Worker handler plus lifecycle hooks built from validated settings."""

    handler: MessageHandler
    close: Callable[[], Awaitable[None]] | None = None
    on_dlq: FailureHook | None = None


WorkerFactory = Callable[[Settings, EventProducer], WorkerRuntime]


async def _mark_failed_and_publish_dlq(
    *,
    event_id_str: str,
    event_uuid: uuid.UUID | None,
    source_topic: str,
    error_message: str,
    error_summary: str,
    retry_count: int,
    session_factory: async_sessionmaker[AsyncSession],
    producer: EventProducer,
    on_dlq: FailureHook | None,
) -> None:
    if event_uuid is not None:
        async with session_factory() as session:
            try:
                if on_dlq is not None:
                    await on_dlq(session, event_uuid)
                event = await session.get(Event, event_uuid)
                if event is not None:
                    event.status = EventStatus.FAILED
                session.add(
                    LLMUsageLog(
                        event_id=event_uuid,
                        stage=f"dlq:{source_topic}",
                        model_name=error_summary[:120] or "pipeline_error",
                        prompt_version="dlq",
                        latency_ms=0.0,
                        prompt_tokens=0,
                        completion_tokens=0,
                        cached_tokens=0,
                        cost_usd=0.0,
                        retry_count=retry_count,
                        success=False,
                    )
                )
                await session.commit()
            except Exception:
                await session.rollback()
                logger.exception("Failed to record DLQ outcome for event_id=%s", event_id_str)

    dlq_payload = DLQMessage(
        event_id=event_id_str,
        source_topic=source_topic,
        error=error_message,
    )
    await producer.publish(
        dlq_topic_for(source_topic),
        key=event_id_str,
        value=dlq_payload.model_dump_json().encode("utf-8"),
    )


async def process_with_retry_and_dlq(
    *,
    raw_value: bytes,
    source_topic: str,
    session_factory: async_sessionmaker[AsyncSession],
    producer: EventProducer,
    handler: MessageHandler,
    max_retries: int,
    on_dlq: FailureHook | None = None,
) -> None:
    """Process one message with retries; commit DB before publish; DLQ on exhaustion."""
    event_id_str = "malformed"
    last_error: Exception | None = None

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(max_retries),
            wait=wait_exponential(multiplier=0.5),
            before_sleep=before_sleep_log(logger, logging.WARNING),
            reraise=True,
        ):
            with attempt:
                bus_msg = EventBusMessage.model_validate_json(raw_value.decode("utf-8"))
                event_id_str = bus_msg.event_id
                async with session_factory() as session:
                    result = await handler(session, event_id_str)
                    await session.commit()
                if result.publish_topic is not None:
                    from backend.kafka.topics import publish_event_id

                    await publish_event_id(producer, result.publish_topic, event_id_str)
        return
    except Exception as exc:
        last_error = exc

    assert last_error is not None
    try:
        event_uuid: uuid.UUID | None = uuid.UUID(event_id_str)
    except ValueError:
        event_uuid = None

    error_summary = f"{type(last_error).__name__}: {last_error}".splitlines()[0]
    await _mark_failed_and_publish_dlq(
        event_id_str=event_id_str,
        event_uuid=event_uuid,
        source_topic=source_topic,
        error_message=str(last_error),
        error_summary=error_summary,
        retry_count=max_retries,
        session_factory=session_factory,
        producer=producer,
        on_dlq=on_dlq,
    )


async def run_kafka_worker(
    *,
    topic: str,
    group_id: str,
    bootstrap_servers: str,
    session_factory: async_sessionmaker[AsyncSession],
    producer: EventProducer,
    handler: MessageHandler,
    max_retries: int,
    on_dlq: FailureHook | None = None,
) -> None:
    """Consume messages, committing offsets only after DB + publish/DLQ completion."""
    await ensure_topics(bootstrap_servers)
    consumer = AIOKafkaConsumer(
        topic,
        bootstrap_servers=bootstrap_servers,
        group_id=group_id,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    await consumer.start()
    try:
        async for msg in consumer:
            if msg.value is None:
                await consumer.commit()
                continue
            await process_with_retry_and_dlq(
                raw_value=msg.value,
                source_topic=topic,
                session_factory=session_factory,
                producer=producer,
                handler=handler,
                max_retries=max_retries,
                on_dlq=on_dlq,
            )
            await consumer.commit()
    finally:
        await consumer.stop()


async def run_worker_lifecycle(
    *,
    topic: str,
    group_id: str,
    build_handler: WorkerFactory,
) -> None:
    """Shared worker entrypoint managing settings, DB engine, Kafka, and cleanup."""
    settings = load_settings()
    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    producer = AIOKafkaEventProducer(settings.kafka_bootstrap_servers)
    runtime = build_handler(settings, producer)

    await producer.start()
    try:
        await run_kafka_worker(
            topic=topic,
            group_id=group_id,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            session_factory=session_factory,
            producer=producer,
            handler=runtime.handler,
            max_retries=settings.max_retries,
            on_dlq=runtime.on_dlq,
        )
    finally:
        if runtime.close is not None:
            await runtime.close()
        await producer.stop()
        await engine.dispose()
