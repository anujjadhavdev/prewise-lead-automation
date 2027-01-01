"""Untrusted-input isolation and tag-spoofing sanitization helpers."""

from __future__ import annotations

import re

_SPOOFED_TAG_RE = re.compile(
    r"</?(?:untrusted_user_data|trusted_system_data|trusted_data|system|assistant|user)\b[^>]*>",
    re.IGNORECASE,
)


def has_spoofed_delimiter_tags(text: str) -> bool:
    """Return True if raw user text attempts to inject or close prompt delimiter tags."""
    return bool(_SPOOFED_TAG_RE.search(text))


def wrap_untrusted_data(text: str) -> str:
    """Neutralize any delimiter tags inside user text and wrap in <untrusted_user_data>."""
    neutralized = _SPOOFED_TAG_RE.sub("[STRIPPED_TAG]", text)
    return f"<untrusted_user_data>\n{neutralized}\n</untrusted_user_data>"
