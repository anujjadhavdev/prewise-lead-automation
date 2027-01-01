"""Database ingestion service: idempotency, IG profile lookup, user/contact resolution, Kafka."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from tenacity import AsyncRetrying, before_sleep_log, stop_after_attempt, wait_exponential

from backend.api.schemas import ContactIdentity, NormalizedWebhookEvent, WebhookIngestResponse
from backend.db.enums import ContactType, EventStatus, LeadSource
from backend.db.models import Event, User, UserContact
from backend.kafka.producer import EventProducer
from backend.kafka.topics import RAW_EVENTS_TOPIC, publish_event_id
from backend.profile_resolver import (
    InstagramProfileResolver,
    ProfileResolutionError,
    SimulatedInstagramProfileResolver,
)

logger = logging.getLogger(__name__)

_DEFAULT_PROFILE_RESOLVER = SimulatedInstagramProfileResolver()


class IngestionPublishError(RuntimeError):
    """Raised when a committed event cannot be published to raw-events."""


def _contact_lock_key(contact: ContactIdentity) -> str:
    return f"{contact.contact_type.value}:{contact.source_account_id or ''}:{contact.value}"


async def _lock_contacts(
    session: AsyncSession,
    contacts: list[ContactIdentity],
) -> None:
    keys = sorted({_contact_lock_key(contact) for contact in contacts})
    for key in keys:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": key},
        )


async def _find_contact(
    session: AsyncSession,
    contact: ContactIdentity,
) -> UserContact | None:
    return (
        await session.execute(
            select(UserContact).where(
                UserContact.contact_type == contact.contact_type,
                func.coalesce(UserContact.source_account_id, "")
                == (contact.source_account_id or ""),
                UserContact.value == contact.value,
            )
        )
    ).scalar_one_or_none()


async def _enrich_instagram_contacts_if_missing(
    session: AsyncSession,
    *,
    normalized: NormalizedWebhookEvent,
    profile_resolver: InstagramProfileResolver,
) -> tuple[str | None, list[ContactIdentity]]:
    """Fetch `(username, email)` from profile API only when an IG user is not yet in DB."""
    full_name = normalized.full_name
    contacts = list(normalized.contacts)
    if normalized.source is not LeadSource.INSTAGRAM:
        return full_name, contacts

    ig_contact = next(
        (c for c in contacts if c.contact_type is ContactType.INSTAGRAM_ID),
        None,
    )
    if ig_contact is None or ig_contact.source_account_id is None:
        return full_name, contacts

    existing_ig = await _find_contact(session, ig_contact)
    if existing_ig is not None:
        # User already known in DB; reuse without hitting the external profile API.
        return full_name, contacts

    has_email = any(c.contact_type is ContactType.EMAIL for c in contacts)
    if has_email and full_name is not None:
        return full_name, contacts

    profile = await profile_resolver.resolve_profile(
        account_id=ig_contact.source_account_id,
        sender_id=ig_contact.value,
    )
    if full_name is None:
        full_name = profile.username
    if not has_email:
        contacts.append(
            ContactIdentity(
                contact_type=ContactType.EMAIL,
                value=str(profile.email).strip().lower(),
            )
        )
    return full_name, contacts


async def resolve_or_create_user(
    session: AsyncSession,
    *,
    full_name: str | None,
    contacts: list[ContactIdentity],
) -> User | None:
    """Resolve or create a user by account-scoped contact identity, serialized per key."""
    if not contacts:
        return None

    unique_contacts = list(dict.fromkeys(contacts))
    await _lock_contacts(session, unique_contacts)

    matched_users: set[uuid.UUID] = set()
    existing_contacts: dict[ContactIdentity, UserContact] = {}
    for contact in unique_contacts:
        existing = await _find_contact(session, contact)
        if existing is not None:
            existing_contacts[contact] = existing
            matched_users.add(existing.user_id)

    if len(matched_users) > 1:
        raise ValueError(f"Contacts resolve to multiple users: {matched_users}")

    user: User | None = None
    if matched_users:
        user = await session.get(User, next(iter(matched_users)))
    if user is None:
        user = User(full_name=full_name)
        session.add(user)
        await session.flush()
    elif user.full_name is None and full_name is not None:
        user.full_name = full_name

    for contact in unique_contacts:
        if contact not in existing_contacts:
            session.add(
                UserContact(
                    user_id=user.id,
                    contact_type=contact.contact_type,
                    source_account_id=contact.source_account_id,
                    value=contact.value,
                )
            )
    await session.flush()
    return user


async def _publish_with_retry(
    producer: EventProducer,
    event_id: uuid.UUID,
    *,
    max_attempts: int,
) -> None:
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=0.5),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    ):
        with attempt:
            await publish_event_id(producer, RAW_EVENTS_TOPIC, event_id)


async def _insert_event_row(
    session: AsyncSession,
    *,
    normalized: NormalizedWebhookEvent,
    user_id: uuid.UUID | None,
) -> uuid.UUID | None:
    event_insert = (
        pg_insert(Event)
        .values(
            user_id=user_id,
            idempotency_key=normalized.idempotency_key,
            source=normalized.source,
            event_type=normalized.event_type,
            source_account_id=normalized.source_account_id,
            external_event_id=normalized.external_event_id,
            external_timestamp=normalized.external_timestamp,
            raw_payload=normalized.raw_payload,
            status=EventStatus.RECEIVED,
        )
        .on_conflict_do_nothing(index_elements=[Event.idempotency_key])
        .returning(Event.id)
    )
    return (await session.execute(event_insert)).scalar_one_or_none()


async def ingest_normalized_event(
    *,
    session: AsyncSession,
    producer: EventProducer,
    normalized: NormalizedWebhookEvent,
    publish_max_attempts: int,
    profile_resolver: InstagramProfileResolver = _DEFAULT_PROFILE_RESOLVER,
) -> WebhookIngestResponse:
    """Persist an inbound event idempotently, resolve/enrich user, commit, then publish."""
    existing = (
        await session.execute(
            select(Event).where(Event.idempotency_key == normalized.idempotency_key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        # Recover stranded events (previous profile lookup or Kafka publish failure) on replay.
        if existing.status in (EventStatus.FAILED, EventStatus.RECEIVED):
            if existing.user_id is None:
                resolved_name, resolved_contacts = await _enrich_instagram_contacts_if_missing(
                    session,
                    normalized=normalized,
                    profile_resolver=profile_resolver,
                )
                recovered_user = await resolve_or_create_user(
                    session,
                    full_name=resolved_name,
                    contacts=resolved_contacts,
                )
                existing.user_id = recovered_user.id if recovered_user is not None else None
                await session.commit()
            try:
                await _publish_with_retry(
                    producer,
                    existing.id,
                    max_attempts=publish_max_attempts,
                )
            except Exception as exc:
                existing.status = EventStatus.FAILED
                await session.commit()
                raise IngestionPublishError(
                    f"Failed to republish event {existing.id} to raw-events"
                ) from exc
            existing.status = EventStatus.QUEUED
            await session.commit()
            return WebhookIngestResponse(
                status="ok",
                event_id=str(existing.id),
                idempotency_key=existing.idempotency_key,
                duplicate=False,
            )
        return WebhookIngestResponse(
            status="ok",
            event_id=str(existing.id),
            idempotency_key=existing.idempotency_key,
            duplicate=True,
        )

    try:
        resolved_name, resolved_contacts = await _enrich_instagram_contacts_if_missing(
            session,
            normalized=normalized,
            profile_resolver=profile_resolver,
        )
    except ProfileResolutionError:
        # Retain the raw event unqueued (user_id=None, status=received) so nothing is lost.
        await _insert_event_row(session, normalized=normalized, user_id=None)
        await session.commit()
        raise

    user = await resolve_or_create_user(
        session,
        full_name=resolved_name,
        contacts=resolved_contacts,
    )

    event_id = await _insert_event_row(
        session,
        normalized=normalized,
        user_id=user.id if user is not None else None,
    )
    if event_id is None:
        await session.rollback()
        existing = (
            await session.execute(
                select(Event).where(Event.idempotency_key == normalized.idempotency_key)
            )
        ).scalar_one()
        return WebhookIngestResponse(
            status="ok",
            event_id=str(existing.id),
            idempotency_key=existing.idempotency_key,
            duplicate=True,
        )

    await session.commit()

    event = await session.get(Event, event_id)
    if event is None:
        raise RuntimeError(f"Committed event disappeared: {event_id}")
    try:
        await _publish_with_retry(producer, event_id, max_attempts=publish_max_attempts)
    except Exception as exc:
        event.status = EventStatus.FAILED
        await session.commit()
        raise IngestionPublishError(f"Failed to publish event {event_id} to raw-events") from exc

    event.status = EventStatus.QUEUED
    await session.commit()
    return WebhookIngestResponse(
        status="ok",
        event_id=str(event.id),
        idempotency_key=event.idempotency_key,
        duplicate=False,
    )
