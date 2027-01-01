"""Optional, fail-open LangSmith tracing for the four LLM pipeline stages.

Disabled by default (`LANGSMITH_TRACING=false`). Missing credentials, missing SDK,
or LangSmith outages never interrupt lead processing. Only sanitized prompt text
and non-PII structured metadata are recorded.
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from backend.config import Settings
from backend.logging_config import get_logger

logger = get_logger(__name__)

LLMStage = Literal[
    "guardrail_check",
    "intent_classification",
    "duplicate_comparison",
    "lead_scoring",
]


class LLMTracer:
    """Fail-open LangSmith run logger for sanitized LLM calls."""

    def __init__(
        self,
        *,
        enabled: bool,
        project_name: str,
        client: Any | None,
        agent_id: str | None = None,
        agent_environment: str | None = None,
    ) -> None:
        self._enabled = enabled and client is not None
        self._project_name = project_name
        self._client = client
        self._agent_id = agent_id
        self._agent_environment = agent_environment

    @property
    def enabled(self) -> bool:
        """Whether tracing is actively configured."""
        return self._enabled

    async def record_llm_call(
        self,
        *,
        stage: LLMStage,
        event_id: str,
        model_name: str,
        prompt_version: str,
        sanitised_input: str,
        structured_output: dict[str, object],
        latency_ms: float,
        prompt_tokens: int,
        completion_tokens: int,
        retry_count: int = 0,
    ) -> None:
        """Record a completed LLM stage run to LangSmith without blocking or failing."""
        client = self._client
        if not self._enabled or client is None:
            return

        end_time = datetime.now(UTC)
        start_time = end_time - timedelta(milliseconds=max(latency_ms, 0.0))
        metadata: dict[str, object] = {
            "stage": stage,
            "event_id": event_id,
            "model_name": model_name,
            "prompt_version": prompt_version,
            "latency_ms": round(latency_ms, 2),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "retry_count": retry_count,
        }
        tags = [stage, f"prompt:{prompt_version}"]
        if self._agent_id:
            metadata["agent_id"] = self._agent_id
            tags.append(f"agent:{self._agent_id}")
        if self._agent_environment:
            metadata["agent_environment"] = self._agent_environment
            tags.append(f"env:{self._agent_environment}")

        def _post() -> None:
            client.create_run(
                name=f"llm.{stage}",
                run_type="llm",
                project_name=self._project_name,
                inputs={"sanitised_text": sanitised_input},
                outputs=structured_output,
                start_time=start_time,
                end_time=end_time,
                tags=tags,
                extra={"metadata": metadata},
            )

        try:
            await asyncio.to_thread(_post)
        except Exception as exc:
            logger.warning(
                "langsmith_trace_failed",
                stage=stage,
                event_id=event_id,
                error=type(exc).__name__,
            )


def build_llm_tracer(settings: Settings) -> LLMTracer:
    """Construct a fail-open LangSmith tracer from validated settings."""
    if not settings.langsmith_tracing or settings.langsmith_api_key is None:
        return LLMTracer(enabled=False, project_name=settings.langsmith_project, client=None)

    try:
        langsmith_mod = importlib.import_module("langsmith")
        client = langsmith_mod.Client(
            api_url=settings.langsmith_endpoint,
            api_key=settings.langsmith_api_key.get_secret_value(),
        )
    except Exception as exc:
        logger.warning("langsmith_init_skipped", error=type(exc).__name__)
        return LLMTracer(enabled=False, project_name=settings.langsmith_project, client=None)

    return LLMTracer(
        enabled=True,
        project_name=settings.langsmith_project,
        client=client,
        agent_id=settings.langsmith_agent_id,
        agent_environment=settings.langsmith_agent_environment,
    )


NOOP_TRACER = LLMTracer(enabled=False, project_name="disabled", client=None)
