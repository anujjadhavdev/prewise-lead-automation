"""One-way outbound email delivery via EmailJS REST API (native async httpx)."""

from __future__ import annotations

import httpx

from backend.config import Settings
from backend.db.enums import OutboundChannel
from backend.logging_config import get_logger, mask_contact

logger = get_logger(__name__)

EMAILJS_SEND_URL = "https://api.emailjs.com/api/v1.0/email/send"

_SUBJECTS: dict[str, str] = {
    "hot_meeting_link_v1": "Your Prewise consultation",
    "warm_follow_up_v1": "Following up on your Prewise inquiry",
    "greeting_v1": "Thanks for reaching out to Prewise",
}


def subject_for_template(template_id: str | None) -> str:
    """Resolve an approved subject line without model generation."""
    if template_id is not None and template_id in _SUBJECTS:
        return _SUBJECTS[template_id]
    return "Message from Prewise"


class OutboundSender:
    """Send outbound emails via EmailJS REST API; log non-email channels without PII."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)

    async def aclose(self) -> None:
        """Close the underlying async HTTP client when owned by this sender."""
        if self._owns_client:
            await self._client.aclose()

    async def send(
        self,
        *,
        channel: OutboundChannel,
        recipient: str,
        cc_email: str | None,
        template_id: str | None,
        body: str,
        event_id: str,
    ) -> None:
        """Deliver one outbound message via EmailJS (EMAIL) or record simulated non-email."""
        masked_recipient = mask_contact(recipient)
        if channel is not OutboundChannel.EMAIL:
            logger.info(
                "outbound_non_email_simulated",
                channel=channel.value,
                recipient=masked_recipient,
                template_id=template_id,
                event_id=event_id,
            )
            return

        await self._send_emailjs(
            recipient=recipient,
            cc_email=cc_email,
            subject=subject_for_template(template_id),
            body=body,
        )
        logger.info(
            "emailjs_sent",
            recipient=masked_recipient,
            template_id=template_id,
            event_id=event_id,
        )

    async def _send_emailjs(
        self,
        *,
        recipient: str,
        cc_email: str | None,
        subject: str,
        body: str,
    ) -> None:
        settings = self._settings
        missing = [
            name
            for name, val in (
                ("EMAILJS_SERVICE_ID", settings.emailjs_service_id),
                ("EMAILJS_TEMPLATE_ID", settings.emailjs_template_id),
                ("EMAILJS_PUBLIC_KEY", settings.emailjs_public_key),
                ("EMAILJS_PRIVATE_KEY", settings.emailjs_private_key),
            )
            if val is None
        ]
        if missing:
            raise RuntimeError(
                f"Cannot send real email via EmailJS; missing env vars: {', '.join(missing)}"
            )
        assert settings.emailjs_private_key is not None
        response = await self._client.post(
            EMAILJS_SEND_URL,
            json={
                "service_id": settings.emailjs_service_id,
                "template_id": settings.emailjs_template_id,
                "user_id": settings.emailjs_public_key,
                "accessToken": settings.emailjs_private_key.get_secret_value(),
                "template_params": {
                    "to_email": recipient,
                    "cc_email": cc_email or "",
                    "subject": subject,
                    "message": body,
                },
            },
        )
        response.raise_for_status()
