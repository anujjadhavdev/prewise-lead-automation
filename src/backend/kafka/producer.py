"""Kafka producer protocol and aiokafka implementation."""

from __future__ import annotations

from typing import Protocol

from aiokafka import AIOKafkaProducer


class EventProducer(Protocol):
    """Dependency-inverted producer interface for publishing pipeline events."""

    async def publish(self, topic: str, key: str, value: bytes) -> None:
        """Publish a message to the given topic."""
        ...


class AIOKafkaEventProducer:
    """Thin async wrapper around AIOKafkaProducer."""

    def __init__(self, bootstrap_servers: str) -> None:
        self._bootstrap_servers = bootstrap_servers
        self._producer: AIOKafkaProducer | None = None

    async def start(self) -> None:
        self._producer = AIOKafkaProducer(bootstrap_servers=self._bootstrap_servers)
        await self._producer.start()

    async def stop(self) -> None:
        if self._producer is not None:
            await self._producer.stop()

    async def publish(self, topic: str, key: str, value: bytes) -> None:
        if self._producer is None:
            raise RuntimeError("AIOKafkaEventProducer has not been started")
        await self._producer.send_and_wait(topic, value=value, key=key.encode("utf-8"))
