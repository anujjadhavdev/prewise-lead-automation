"""File-based prompt specification loader (JSON manifest -> Markdown prompt)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _PromptManifest(BaseModel):
    """On-disk JSON manifest pointing to a Markdown system prompt and docs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    version: str = Field(pattern=r"^v\d+$")
    model_name: str = Field(min_length=1)
    confidence_threshold: float = Field(ge=0.0, le=1.0)
    output_schema: str = Field(min_length=1)
    prompt_file: str = Field(min_length=1)
    docs_ref: str = Field(min_length=1)
    user_template: str | None = Field(default=None, min_length=1)
    question_key: str | None = Field(default=None, min_length=1)
    criteria: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_paradigm_fields(self) -> _PromptManifest:
        if self.output_schema == "JevChoiceDecision":
            if self.question_key is None or not self.criteria:
                raise ValueError(
                    f"Jev manifest {self.name!r} requires non-empty question_key and criteria"
                )
            if self.user_template is not None:
                raise ValueError(f"Jev manifest {self.name!r} must not define unused user_template")
        else:
            if self.user_template is None:
                raise ValueError(f"Chat manifest {self.name!r} requires a non-empty user_template")
            if self.question_key is not None or self.criteria:
                raise ValueError(
                    f"Chat manifest {self.name!r} must not define Jev question_key or criteria"
                )
        return self


class PromptSpec(BaseModel):
    """Hydrated prompt specification ready for worker and eval execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    version: str = Field(pattern=r"^v\d+$")
    model_name: str = Field(min_length=1)
    confidence_threshold: float = Field(ge=0.0, le=1.0)
    output_schema: str = Field(min_length=1)
    prompt_file: str = Field(min_length=1)
    docs_ref: str = Field(min_length=1)
    system_prompt: str = Field(min_length=1)
    user_template: str | None = Field(default=None, min_length=1)
    question_key: str | None = Field(default=None, min_length=1)
    criteria: dict[str, str] = Field(default_factory=dict)

    @property
    def is_jev(self) -> bool:
        """Whether this prompt targets the Jev Decisions API."""
        return self.output_schema == "JevChoiceDecision"

    def render_user_prompt(self, **kwargs: str) -> str:
        """Render the Chat Completions user template, failing fast if absent."""
        if self.user_template is None:
            raise ValueError(f"Prompt {self.name!r} does not define a user_template")
        return self.user_template.format(**kwargs)


def load_prompt(path: Path) -> PromptSpec:
    """Load and validate a prompt manifest JSON and its referenced Markdown prompt."""
    manifest = _PromptManifest.model_validate_json(path.read_text(encoding="utf-8"))
    md_path = (path.parent / manifest.prompt_file).resolve()
    if not md_path.is_file():
        raise FileNotFoundError(f"Prompt markdown file not found: {md_path}")
    system_prompt = md_path.read_text(encoding="utf-8").strip()
    if not system_prompt:
        raise ValueError(f"Prompt markdown file is empty: {md_path}")

    return PromptSpec(
        name=manifest.name,
        stage=manifest.stage,
        version=manifest.version,
        model_name=manifest.model_name,
        confidence_threshold=manifest.confidence_threshold,
        output_schema=manifest.output_schema,
        prompt_file=manifest.prompt_file,
        docs_ref=manifest.docs_ref,
        system_prompt=system_prompt,
        user_template=manifest.user_template,
        question_key=manifest.question_key,
        criteria=manifest.criteria,
    )


def list_prompt_versions(prompts_dir: Path, stage: str) -> list[PromptSpec]:
    """Load all versioned prompt manifests for a stage, sorted by version then name."""
    stage_dir = prompts_dir / stage
    if not stage_dir.is_dir():
        raise FileNotFoundError(f"Prompt stage directory not found: {stage_dir}")

    specs = [load_prompt(p) for p in sorted(stage_dir.glob("*.json"))]
    if not specs:
        raise ValueError(f"No prompt JSON manifests found in: {stage_dir}")
    specs.sort(key=lambda s: (int(s.version.removeprefix("v")), s.name))
    return specs
