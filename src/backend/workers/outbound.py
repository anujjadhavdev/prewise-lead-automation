"""Shared outbound target resolution and approved template bodies."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.enums import ContactType, LeadScore, LeadSource, OutboundChannel
from backend.db.models import UserContact
from backend.llm.protocol import LeadScoringOutput


async def resolve_outbound_target(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    source: LeadSource,
) -> tuple[OutboundChannel, str]:
    """Pick the best reachable channel/recipient for a user."""
    contacts = (
        (await session.execute(select(UserContact).where(UserContact.user_id == user_id)))
        .scalars()
        .all()
    )
    by_type: dict[ContactType, str] = {}
    for contact in contacts:
        by_type.setdefault(contact.contact_type, contact.value)

    if source is LeadSource.INSTAGRAM and ContactType.INSTAGRAM_ID in by_type:
        return OutboundChannel.INSTAGRAM_DM, by_type[ContactType.INSTAGRAM_ID]
    if ContactType.EMAIL in by_type:
        return OutboundChannel.EMAIL, by_type[ContactType.EMAIL]
    if ContactType.PHONE in by_type:
        return OutboundChannel.WHATSAPP, by_type[ContactType.PHONE]
    if ContactType.INSTAGRAM_ID in by_type:
        return OutboundChannel.INSTAGRAM_DM, by_type[ContactType.INSTAGRAM_ID]
    raise ValueError(f"No reachable contact found for user_id={user_id}")


def build_greeting_body() -> tuple[str, str]:
    """Approved template for a greeting without project details."""
    return (
        "greeting_v1",
        "Hi there,\n\n"
        "Thanks for reaching out to Prewise Digital!\n\n"
        "How can we help you today? Reply with a quick note about your project, goals, "
        "or timeline and our team will get right back to you.\n\n"
        "Best regards,\n"
        "Prewise Digital Team",
    )


def build_scoring_body(scoring: LeadScoringOutput) -> tuple[str, str]:
    """Build template-constrained outbound body without inventing facts or pricing."""
    if scoring.score is LeadScore.HOT:
        need = scoring.extracted_fields.need
        need_line = f" about {need}" if need else ""
        return (
            "hot_meeting_link_v1",
            "Hi there,\n\n"
            f"Thanks for reaching out to Prewise Digital{need_line}! Your project sounds like "
            "a strong fit for our engineering team.\n\n"
            "We have looped in our solutions specialist on this thread to fast-track your "
            "discovery call. They will reply shortly with available slots on Google Meet or "
            "Microsoft Teams.\n\n"
            "Best regards,\n"
            "Prewise Digital Team",
        )
    questions = scoring.extracted_fields.clarifying_questions
    question_block = ""
    if questions:
        formatted = "\n".join(f"{idx}. {question}" for idx, question in enumerate(questions[:2], 1))
        question_block = (
            f"\n\nTo help us tailor the right approach for you, could you quickly share:\n"
            f"{formatted}"
        )
    return (
        "warm_follow_up_v1",
        "Hi there,\n\n"
        "Thanks for contacting Prewise Digital! We would love to learn more about what "
        "you are looking to build."
        f"{question_block}\n\n"
        "Reply whenever convenient and our team will follow up with concrete next steps.\n\n"
        "Best regards,\n"
        "Prewise Digital Team",
    )
