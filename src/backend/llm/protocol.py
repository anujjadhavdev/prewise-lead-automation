"""LLM client protocol and CoT-ordered strict structured-output contracts.

Field ordering is intentional: in autoregressive JSON Schema generation (`strict: true`),
reasoning, extracted facts, and signals are generated BEFORE confidence and the final
categorical decision (intent / score / verdict).
"""

from __future__ import annotations

from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from backend.db.enums import ClassificationIntent, LeadScore

TModel = TypeVar("TModel", bound=BaseModel)


class LLMResponse(BaseModel, Generic[TModel]):
    """Validated structured response returned by any LLM provider."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    parsed: TModel
    model_name: str = Field(min_length=1)
    latency_ms: float = Field(ge=0.0)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    retry_count: int = Field(default=0, ge=0)


class LLMClient(Protocol):
    """Dependency-inverted interface for structured LLM completions."""

    async def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        max_tokens: int,
    ) -> LLMResponse[TModel]:
        """Execute a structured completion (capped at max_tokens) and validate output."""
        ...


class ClassificationOutput(BaseModel):
    """Inbound message intent classification result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    intent: ClassificationIntent


class ExtractedLeadFields(BaseModel):
    """Structured qualification fields extracted from a lead inquiry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    need: str | None
    budget: str | None
    timeline: str | None
    decision_maker: str | None
    company_or_location: str | None
    contact_info: str | None
    clarifying_questions: list[str] = Field(max_length=2)


class LeadScoringOutput(BaseModel):
    """Lead qualification, field extraction, and scoring result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    extracted_fields: ExtractedLeadFields
    signals: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    score: LeadScore
