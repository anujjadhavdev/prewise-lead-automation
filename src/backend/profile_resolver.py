"""Simulated upstream Instagram profile service + swappable HTTP resolver protocol.

Given an account-scoped Instagram identity `(account_id, sender_id)`, returns the
user's `username` and `email` so ingestion can link cross-channel leads and deliver
outbound email via EmailJS.
"""

from __future__ import annotations

import hashlib
import re
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, EmailStr, Field

_SLUG_RE = re.compile(r"[^a-z0-9]+")


class ProfileResolutionError(RuntimeError):
    """Raised when the upstream Instagram profile lookup fails."""


class InstagramProfile(BaseModel):
    """Minimal profile returned by the simulated/upstream Instagram profile API."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str = Field(min_length=1)
    email: EmailStr


class InstagramProfileResolver(Protocol):
    """Dependency-inverted interface for resolving `(account_id, sender_id)` profiles."""

    async def resolve_profile(self, *, account_id: str, sender_id: str) -> InstagramProfile:
        """Fetch username and email for an Instagram sender scoped to an account."""
        ...


# Known synthetic directory entries aligned with demo/eval users.
_KNOWN_PROFILES: dict[tuple[str, str], InstagramProfile] = {
    ("prewise_demo", "maya.kapoor.demo"): InstagramProfile(
        username="Maya Kapoor",
        email="maya.kapoor@demo.prewise.example.com",
    ),
    ("prewise_demo", "daniel.brooks.demo"): InstagramProfile(
        username="Daniel Brooks",
        email="daniel.brooks@demo.prewise.example.com",
    ),
    ("prewise_demo", "sana.qureshi.demo"): InstagramProfile(
        username="Sana Qureshi",
        email="sana.qureshi@demo.prewise.example.com",
    ),
    ("prewise_demo", "liam.chen.demo"): InstagramProfile(
        username="Liam Chen",
        email="liam.chen@demo.prewise.example.com",
    ),
    ("prewise_demo", "priyanka.nair.demo"): InstagramProfile(
        username="Priyanka Nair",
        email="priyanka.nair@demo.prewise.example.com",
    ),
}


def synthesize_instagram_profile(account_id: str, sender_id: str) -> InstagramProfile:
    """Return a deterministic synthetic `(username, email)` for any `(account_id, sender_id)`."""
    clean_account = account_id.strip()
    clean_sender = sender_id.strip()
    if not clean_account or not clean_sender:
        raise ProfileResolutionError("account_id and sender_id must be non-empty")

    known = _KNOWN_PROFILES.get((clean_account, clean_sender))
    if known is not None:
        return known

    slug = _SLUG_RE.sub("_", clean_sender.lower()).strip("_") or "user"
    digest = hashlib.sha256(f"{clean_account}:{clean_sender}".encode()).hexdigest()[:6]
    username = f"ig_{slug}_{digest}"
    email = f"{username}@ig-profile.example.com"
    return InstagramProfile(username=username, email=email)


class SimulatedInstagramProfileResolver:
    """In-process simulated Instagram profile API (returns deterministic username + email)."""

    async def resolve_profile(self, *, account_id: str, sender_id: str) -> InstagramProfile:
        return synthesize_instagram_profile(account_id, sender_id)


class HttpInstagramProfileResolver:
    """HTTP client adapter for calling an external profile API endpoint."""

    def __init__(self, *, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=10.0)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def resolve_profile(self, *, account_id: str, sender_id: str) -> InstagramProfile:
        try:
            response = await self._client.get(
                f"{self._base_url}/mock/instagram/profiles/{account_id}/{sender_id}"
            )
            response.raise_for_status()
            return InstagramProfile.model_validate(response.json())
        except Exception as exc:
            raise ProfileResolutionError(
                f"Failed to resolve Instagram profile for account={account_id} sender={sender_id}"
            ) from exc
