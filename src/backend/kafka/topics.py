"""Kafka topic names, DLQ contracts, and idempotent topic provisioning."""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime

from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError
from pydantic import BaseModel, ConfigDict, Field

from backend.kafka.producer import EventProducer

RAW_EVENTS_TOPIC = "raw-events"
SANITIZED_EVENTS_TOPIC = "sanitized-events"
LEAD_INQUIRIES_TOPIC = "lead-inquiries"
OUTBOUND_MESSAGES_TOPIC = "outbound-messages"

STAGE_TOPICS: tuple[str, ...] = (
    RAW_EVENTS_TOPIC,
    SANITIZED_EVENTS_TOPIC,
    LEAD_INQUIRIES_TOPIC,
    OUTBOUND_MESSAGES_TOPIC,
)


def dlq_topic_for(source_topic: str) -> str:
    """Return the stage-specific DLQ topic name."""
    return f"{source_topic}-dlq"


ALL_TOPICS: tuple[str, ...] = STAGE_TOPICS + tuple(dlq_topic_for(t) for t in STAGE_TOPICS)


class EventBusMessage(BaseModel):
    """Canonical message envelope passed between pipeline stages."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(min_length=1)


class DLQMessage(BaseModel):
    """Dead-letter queue payload emitted after retry exhaustion."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(min_length=1)
    source_topic: str = Field(min_length=1)
    error: str = Field(min_length=1)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


async def publish_event_id(
    producer: EventProducer,
    topic: str,
    event_id: uuid.UUID | str,
) -> None:
    """Serialize and publish a canonical EventBusMessage for the given event_id."""
    eid = str(event_id)
    payload = EventBusMessage(event_id=eid).model_dump_json().encode("utf-8")
    await producer.publish(topic, key=eid, value=payload)


async def ensure_topics(bootstrap_servers: str) -> None:
    """Create all stage and DLQ topics if missing."""
    admin = AIOKafkaAdminClient(bootstrap_servers=bootstrap_servers)
    await admin.start()
    try:
        existing = set(await admin.list_topics())
        new_topics = [
            NewTopic(name=topic, num_partitions=1, replication_factor=1)
            for topic in ALL_TOPICS
            if topic not in existing
        ]
        if new_topics:
            with contextlib.suppress(TopicAlreadyExistsError):
                await admin.create_topics(new_topics)
    finally:
        await admin.close()
