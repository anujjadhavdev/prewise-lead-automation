"""Seed deterministic demo users/contacts and the employee pool (idempotent)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import load_settings
from backend.db.enums import ContactType
from backend.db.models import Employee, User, UserContact
from backend.db.session import create_db_engine, create_session_factory

DEMO_UUID_NAMESPACE = uuid.UUID("6f5f6f2a-7e1f-4c1f-9a59-1b3a1d6c4e10")


@dataclass(frozen=True)
class DemoUserSpec:
    full_name: str
    email: str
    instagram_id: str
    phone: str


DEMO_USERS: tuple[DemoUserSpec, ...] = (
    DemoUserSpec(
        full_name="Maya Kapoor",
        email="maya.kapoor@demo.prewise.example.com",
        instagram_id="maya.kapoor.demo",
        phone="+919876543210",
    ),
    DemoUserSpec(
        full_name="Daniel Brooks",
        email="daniel.brooks@demo.prewise.example.com",
        instagram_id="daniel.brooks.demo",
        phone="+14155550123",
    ),
    DemoUserSpec(
        full_name="Sana Qureshi",
        email="sana.qureshi@demo.prewise.example.com",
        instagram_id="sana.qureshi.demo",
        phone="+919812345678",
    ),
    DemoUserSpec(
        full_name="Liam Chen",
        email="liam.chen@demo.prewise.example.com",
        instagram_id="liam.chen.demo",
        phone="+14155550124",
    ),
    DemoUserSpec(
        full_name="Priyanka Nair",
        email="priyanka.nair@demo.prewise.example.com",
        instagram_id="priyanka.nair.demo",
        phone="+919898765432",
    ),
)

DEMO_EMPLOYEES: tuple[tuple[str, str], ...] = (
    ("Aarav Mehta", "aarav@prewise.example.com"),
    ("Priya Nair", "priya@prewise.example.com"),
    ("Rohan Kapoor", "rohan@prewise.example.com"),
)


def demo_uuid(kind: str, key: str) -> uuid.UUID:
    """Return a stable UUID for seeded demo rows."""
    return uuid.uuid5(DEMO_UUID_NAMESPACE, f"{kind}:{key}")


async def seed_demo_data(session: AsyncSession) -> None:
    """Insert demo employees, users, and contacts without duplicating existing rows."""
    for full_name, email in DEMO_EMPLOYEES:
        existing = (
            await session.execute(select(Employee).where(Employee.email == email))
        ).scalar_one_or_none()
        if existing is None:
            session.add(Employee(full_name=full_name, email=email, is_active=True))

    for spec in DEMO_USERS:
        contacts: tuple[tuple[ContactType, str | None, str], ...] = (
            (ContactType.EMAIL, None, spec.email),
            (ContactType.INSTAGRAM_ID, "prewise_demo", spec.instagram_id),
            (ContactType.PHONE, None, spec.phone),
        )
        existing_contacts = (
            (
                await session.execute(
                    select(UserContact).where(
                        UserContact.contact_type.in_([c[0] for c in contacts]),
                        UserContact.value.in_([c[2] for c in contacts]),
                    )
                )
            )
            .scalars()
            .all()
        )
        found_user_ids = {contact.user_id for contact in existing_contacts}
        if len(found_user_ids) > 1:
            raise RuntimeError(f"Demo contacts resolve to multiple users: {found_user_ids}")
        if found_user_ids:
            user = await session.get(User, next(iter(found_user_ids)))
            if user is None:
                raise RuntimeError("Existing contact points to a missing user")
            if user.full_name != spec.full_name:
                user.full_name = spec.full_name
        else:
            user = User(
                id=demo_uuid("user", spec.email),
                full_name=spec.full_name,
            )
            session.add(user)
            await session.flush()

        existing_keys = {
            (contact.contact_type, contact.source_account_id, contact.value)
            for contact in existing_contacts
        }
        for contact_type, source_account_id, value in contacts:
            if (contact_type, source_account_id, value) in existing_keys:
                continue
            session.add(
                UserContact(
                    id=demo_uuid(
                        "contact",
                        f"{contact_type.value}:{source_account_id or ''}:{value}",
                    ),
                    user_id=user.id,
                    contact_type=contact_type,
                    source_account_id=source_account_id,
                    value=value,
                )
            )

    await session.commit()


async def main() -> None:
    settings = load_settings()
    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            await seed_demo_data(session)
        print(f"Seeded {len(DEMO_USERS)} demo users and {len(DEMO_EMPLOYEES)} employees.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
