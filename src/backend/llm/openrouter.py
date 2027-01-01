"""OpenRouter HTTP client implementing the LLMClient protocol with tenacity retries."""

from __future__ import annotations

import json
import logging
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    before_sleep_log,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from backend.llm.protocol import LLMResponse

logger = logging.getLogger(__name__)
TModel = TypeVar("TModel", bound=BaseModel)

_RETRYABLE_ERRORS = (
    httpx.HTTPError,
    KeyError,
    IndexError,
    json.JSONDecodeError,
    ValidationError,
)


class LLMInvocationError(RuntimeError):
    """Raised when an LLM call fails or returns invalid structured output after retries."""


class OpenRouterLLMClient:
    """Async OpenRouter client with connection reuse, tenacity backoff, and Pydantic validation."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    async def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        max_tokens: int,
    ) -> LLMResponse[TModel]:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.0,
            "max_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__,
                    "strict": True,
                    "schema": response_model.model_json_schema(),
                },
            },
        }

        attempts = 0
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._max_retries),
                wait=wait_exponential(multiplier=0.5),
                retry=retry_if_exception_type(_RETRYABLE_ERRORS),
                before_sleep=before_sleep_log(logger, logging.WARNING),
                reraise=True,
            ):
                with attempt:
                    attempts += 1
                    start = time.perf_counter()
                    resp = await self._client.post(
                        f"{self._base_url}/chat/completions", json=payload
                    )
                    resp.raise_for_status()
                    body = resp.json()
                    parsed = response_model.model_validate_json(
                        body["choices"][0]["message"]["content"]
                    )
                    usage = body.get("usage") or {}
                    prompt_details = usage.get("prompt_tokens_details") or {}
                    return LLMResponse(
                        parsed=parsed,
                        model_name=str(body.get("model", model)),
                        latency_ms=(time.perf_counter() - start) * 1000.0,
                        prompt_tokens=int(usage.get("prompt_tokens", 0)),
                        completion_tokens=int(usage.get("completion_tokens", 0)),
                        cached_tokens=int(prompt_details.get("cached_tokens", 0)),
                        cost_usd=float(usage.get("cost", 0.0) or 0.0),
                        retry_count=max(0, attempts - 1),
                    )
        except _RETRYABLE_ERRORS as exc:
            raise LLMInvocationError(
                f"OpenRouter structured completion failed after {self._max_retries} attempts: {exc}"
            ) from exc

        raise AssertionError("Unreachable")
