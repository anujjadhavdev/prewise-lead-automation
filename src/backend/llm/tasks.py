"""Shared structured-LLM tasks used by workers and the evaluation harness."""

from __future__ import annotations

from backend.llm.protocol import (
    ClassificationOutput,
    LeadScoringOutput,
    LLMClient,
    LLMResponse,
)
from backend.llm.sanitization import wrap_untrusted_data
from backend.prompts import PromptSpec

REASONING_TASK_MAX_TOKENS = 2000


async def classify_message(
    llm: LLMClient,
    *,
    model: str,
    prompt: PromptSpec,
    source: str,
    event_type: str,
    sanitised_text: str,
) -> LLMResponse[ClassificationOutput]:
    """Classify sanitized inbound text with the reasoning model."""
    return await llm.complete_structured(
        model=model,
        system_prompt=prompt.system_prompt,
        user_prompt=prompt.render_user_prompt(
            source=source,
            event_type=event_type,
            text=wrap_untrusted_data(sanitised_text),
        ),
        response_model=ClassificationOutput,
        max_tokens=REASONING_TASK_MAX_TOKENS,
    )


async def score_message(
    llm: LLMClient,
    *,
    model: str,
    prompt: PromptSpec,
    source: str,
    sanitised_text: str,
) -> LLMResponse[LeadScoringOutput]:
    """Qualify and score a lead inquiry with the reasoning model."""
    return await llm.complete_structured(
        model=model,
        system_prompt=prompt.system_prompt,
        user_prompt=prompt.render_user_prompt(
            source=source,
            text=wrap_untrusted_data(sanitised_text),
        ),
        response_model=LeadScoringOutput,
        max_tokens=REASONING_TASK_MAX_TOKENS,
    )
