"""LLM and Jev decision client factories with async lifecycle helpers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from backend.config import LLMProvider, Settings
from backend.llm.decisions import (
    DecisionClient,
    MockDecisionClient,
    OpenRouterDecisionClient,
)
from backend.llm.mock import DeterministicMockLLMClient
from backend.llm.openrouter import OpenRouterLLMClient
from backend.llm.protocol import LLMClient

LLMClose = Callable[[], Awaitable[None]]


async def _noop_close() -> None:
    return None


def build_llm_client(settings: Settings) -> tuple[LLMClient, LLMClose]:
    """Build the configured structured-LLM client and its async close callback."""
    if settings.llm_provider is LLMProvider.MOCK:
        return DeterministicMockLLMClient(), _noop_close

    openrouter = OpenRouterLLMClient(
        api_key=settings.open_router_api_key.get_secret_value(),
        base_url=settings.open_router_base_url,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.max_retries,
    )
    return openrouter, openrouter.aclose


def build_decision_client(settings: Settings) -> tuple[DecisionClient, LLMClose]:
    """Build the configured Jev Decisions client and its async close callback."""
    if settings.llm_provider is LLMProvider.MOCK:
        return MockDecisionClient(), _noop_close

    openrouter = OpenRouterDecisionClient(
        api_key=settings.open_router_api_key.get_secret_value(),
        base_url=settings.open_router_base_url,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.max_retries,
    )
    return openrouter, openrouter.aclose
