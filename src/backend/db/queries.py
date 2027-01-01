"""Shared database query helpers used across pipeline workers."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Employee, Event, EventGuardrail


async def pick_active_employee(session: AsyncSession) -> Employee:
    """Return an active employee for handover/escalation, failing loudly if pool is empty."""
    stmt = select(Employee).where(Employee.is_active.is_(True)).order_by(Employee.created_at.asc())
    employee = (await session.execute(stmt)).scalars().first()
    if employee is None:
        raise RuntimeError("No active employees available for human handover/escalation")
    return employee


async def load_event_with_guardrail(
    session: AsyncSession,
    event_uuid: uuid.UUID,
) -> tuple[Event, EventGuardrail]:
    """Load an Event and its EventGuardrail record, failing loudly if either is missing."""
    event = await session.get(Event, event_uuid)
    guardrail = (
        await session.execute(select(EventGuardrail).where(EventGuardrail.event_id == event_uuid))
    ).scalar_one_or_none()
    if event is None or guardrail is None:
        raise ValueError(f"Event or EventGuardrail missing for event_id={event_uuid}")
    return event, guardrail
