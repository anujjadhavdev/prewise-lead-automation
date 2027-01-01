"""Message Sender Worker: pre-send opt-out & per-user rate check + EmailJS delivery."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import Settings
from backend.db.enums import EventStatus, OutboundChannel, OutboundStatus
from backend.db.models import Employee, Event, OutboundMessage, User
from backend.email_delivery import OutboundSender
from backend.kafka.producer import EventProducer
from backend.kafka.topics import OUTBOUND_MESSAGES_TOPIC
from backend.logging_config import get_logger, mask_contact
from backend.workers.runner import HandlerResult, WorkerRuntime, run_worker_lifecycle

logger = get_logger(__name__)


async def _pending_outbound(
    session: AsyncSession,
    event_id: uuid.UUID,
) -> OutboundMessage | None:
    return (
        await session.execute(
            select(OutboundMessage)
            .where(
                OutboundMessage.event_id == event_id,
                OutboundMessage.status == OutboundStatus.PENDING,
            )
            .order_by(OutboundMessage.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def handle_outbound_message_event(
    session: AsyncSession,
    event_id_str: str,
    *,
    sender: OutboundSender,
    rate_limit_max_per_day: int,
) -> HandlerResult:
    """Re-verify opt-out & per-user rate limit, then deliver or skip."""
    event_uuid = uuid.UUID(event_id_str)
    event = await session.get(Event, event_uuid)
    if event is None:
        return HandlerResult()

    outbound = await _pending_outbound(session, event_uuid)
    if outbound is None:
        return HandlerResult()

    if event.user_id is None:
        raise ValueError(f"Outbound event missing user_id: {event_id_str}")
    user = await session.get(User, event.user_id)
    if user is not None and user.is_opted_out:
        outbound.status = OutboundStatus.SKIPPED
        event.status = EventStatus.PROCESSED
        logger.info(
            "outbound_skipped_opted_out",
            event_id=event_id_str,
            recipient=mask_contact(outbound.recipient),
        )
        await session.flush()
        return HandlerResult()

    since = datetime.now(UTC) - timedelta(days=1)
    sent_count = (
        await session.execute(
            select(func.count(OutboundMessage.id))
            .join(Event, Event.id == OutboundMessage.event_id)
            .where(
                Event.user_id == event.user_id,
                OutboundMessage.status == OutboundStatus.SENT,
                OutboundMessage.sent_at >= since,
            )
        )
    ).scalar_one()
    if sent_count >= rate_limit_max_per_day:
        outbound.status = OutboundStatus.SKIPPED
        event.status = EventStatus.PROCESSED
        logger.info(
            "outbound_skipped_rate_limit",
            event_id=event_id_str,
            user_id=str(event.user_id),
        )
        await session.flush()
        return HandlerResult()

    override_to = event.raw_payload.get("delivery_override_email")
    has_override_email = isinstance(override_to, str) and "@" in override_to
    if has_override_email:
        outbound.channel = OutboundChannel.EMAIL
        outbound.recipient = str(override_to).strip().lower()
    elif (
        bool(event.raw_payload.get("skip_email_delivery"))
        and outbound.channel is OutboundChannel.EMAIL
    ):
        outbound.status = OutboundStatus.SKIPPED
        event.status = EventStatus.PROCESSED
        logger.info(
            "outbound_skipped_no_real_email_provided",
            event_id=event_id_str,
            recipient=mask_contact(outbound.recipient),
        )
        await session.flush()
        return HandlerResult()

    cc_email: str | None = None
    if outbound.cc_employee_id is not None:
        employee = await session.get(Employee, outbound.cc_employee_id)
        if employee is not None:
            cc_email = employee.email

    await sender.send(
        channel=outbound.channel,
        recipient=outbound.recipient,
        cc_email=cc_email,
        template_id=outbound.template_id,
        body=outbound.body,
        event_id=event_id_str,
    )
    outbound.status = OutboundStatus.SENT
    outbound.sent_at = datetime.now(UTC)
    event.status = EventStatus.PROCESSED
    await session.flush()
    return HandlerResult()


async def mark_outbound_failed_on_dlq(session: AsyncSession, event_id: uuid.UUID) -> None:
    """Mark pending outbound row FAILED when send retries are exhausted."""
    outbound = await _pending_outbound(session, event_id)
    if outbound is not None:
        outbound.status = OutboundStatus.FAILED
        await session.flush()


async def main() -> None:
    def _build(settings: Settings, _producer: EventProducer) -> WorkerRuntime:
        sender = OutboundSender(settings)

        async def _handler(session: AsyncSession, eid: str) -> HandlerResult:
            return await handle_outbound_message_event(
                session,
                eid,
                sender=sender,
                rate_limit_max_per_day=settings.rate_limit_max_messages_per_day,
            )

        return WorkerRuntime(
            handler=_handler,
            close=sender.aclose,
            on_dlq=mark_outbound_failed_on_dlq,
        )

    await run_worker_lifecycle(
        topic=OUTBOUND_MESSAGES_TOPIC,
        group_id="message-sender",
        build_handler=_build,
    )


if __name__ == "__main__":
    asyncio.run(main())
