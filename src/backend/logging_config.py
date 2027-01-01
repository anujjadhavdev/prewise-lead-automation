"""Structured logging setup using structlog with deterministic PII contact masking."""

from __future__ import annotations

import logging
import sys

import structlog

_CONFIGURED = False


def mask_contact(value: str) -> str:
    """Mask an email address, phone number, or handle before writing to logs."""
    cleaned = value.strip()
    if not cleaned:
        return "[empty]"
    if "@" in cleaned and not cleaned.startswith("@"):
        local, domain = cleaned.split("@", 1)
        prefix = local[:1] if local else ""
        return f"{prefix}***@{domain}"
    if cleaned.startswith("@"):
        return f"@{cleaned[1:2]}***" if len(cleaned) > 1 else "@***"
    if len(cleaned) <= 4:
        return "***"
    return f"{cleaned[:2]}***{cleaned[-2:]}"


def configure_logging(level: int = logging.INFO) -> None:
    """Configure structlog once for API and worker processes."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.KeyValueRenderer(key_order=["timestamp", "level", "event"]),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _CONFIGURED = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger."""
    configure_logging()
    return structlog.get_logger(name)  # type: ignore[no-any-return]
