"""One-way EmailJS delivery adapter and settings validation tests (no external HTTP calls)."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from pydantic import SecretStr

from backend.config import Settings
from backend.db.enums import OutboundChannel
from backend.email_delivery import EMAILJS_SEND_URL, OutboundSender


def _emailjs_settings() -> Settings:
    return Settings(
        DATABASE_URL="postgresql+asyncpg://user:pass@localhost/db",
        KAFKA_BOOTSTRAP_SERVERS="localhost:9092",
        OPEN_ROUTER_API_KEY=SecretStr("test-key"),
        LLM_REASONING_MODEL="test/reasoning",
        VERIFY_WEBHOOK_SIGNATURES=False,
        MAX_RETRIES=3,
        RATE_LIMIT_MAX_MESSAGES_PER_DAY=3,
        DEDUP_WINDOW_DAYS=90,
        EMAILJS_SERVICE_ID="service_test",
        EMAILJS_TEMPLATE_ID="template_test",
        EMAILJS_PUBLIC_KEY="public_test",
        EMAILJS_PRIVATE_KEY=SecretStr("private_test"),
    )


@pytest.mark.asyncio
async def test_emailjs_send_fails_loudly_when_credentials_missing() -> None:
    settings = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+asyncpg://user:pass@localhost/db",
        KAFKA_BOOTSTRAP_SERVERS="localhost:9092",
        OPEN_ROUTER_API_KEY=SecretStr("test-key"),
        LLM_REASONING_MODEL="test/reasoning",
        VERIFY_WEBHOOK_SIGNATURES=False,
        MAX_RETRIES=3,
        RATE_LIMIT_MAX_MESSAGES_PER_DAY=3,
        DEDUP_WINDOW_DAYS=90,
    )
    sender = OutboundSender(settings, client=AsyncMock(spec=httpx.AsyncClient))
    with pytest.raises(RuntimeError, match="missing env vars"):
        await sender.send(
            channel=OutboundChannel.EMAIL,
            recipient="lead@example.net",
            cc_email=None,
            template_id="greeting_v1",
            body="Hello",
            event_id="evt-missing-keys",
        )


@pytest.mark.asyncio
async def test_emailjs_delivery_uses_async_rest_api_with_access_token() -> None:
    response = Mock(spec=httpx.Response)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = response
    sender = OutboundSender(_emailjs_settings(), client=client)

    await sender.send(
        channel=OutboundChannel.EMAIL,
        recipient="lead@example.net",
        cc_email="employee@example.com",
        template_id="greeting_v1",
        body="Thanks for reaching out.",
        event_id="event-test",
    )

    client.post.assert_awaited_once_with(
        EMAILJS_SEND_URL,
        json={
            "service_id": "service_test",
            "template_id": "template_test",
            "user_id": "public_test",
            "accessToken": "private_test",
            "template_params": {
                "to_email": "lead@example.net",
                "cc_email": "employee@example.com",
                "subject": "Thanks for reaching out to Prewise",
                "message": "Thanks for reaching out.",
            },
        },
    )
    response.raise_for_status.assert_called_once_with()
