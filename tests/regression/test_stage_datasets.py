"""Regression suite for stage-organized datasets under datasets/<stage>/v1.jsonl."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, TypeVar

import pytest
from pydantic import BaseModel, ConfigDict, Field

from backend.db.enums import (
    ActionType,
    ClassificationIntent,
    EventType,
    GuardrailReason,
    GuardrailVerdict,
    LeadScore,
    LeadSource,
)
from backend.guardrails import build_guardrail_scanner
from backend.llm.decisions import MockDecisionClient
from backend.llm.mock import DeterministicMockLLMClient
from backend.llm.tasks import score_message
from backend.prompts import load_prompt
from backend.workers.lead_processor import evaluate_duplicate_with_jev
from backend.workers.routing import (
    decide_classification,
    resolve_intent_action,
    resolve_score_action,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASETS_DIR = REPO_ROOT / "datasets"
PROMPTS_DIR = REPO_ROOT / "prompts"

Persona = Literal[
    "business_owner",
    "developer",
    "non_developer",
    "college_student",
    "personal",
    "social_commenter",
    "adversarial",
]

TCase = TypeVar("TCase", bound=BaseModel)


class GuardrailDatasetCase(BaseModel):
    """Schema for datasets/guardrails/v1.jsonl."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    persona: Persona
    source: LeadSource
    event_type: EventType
    text: str = Field(min_length=1)
    is_blacklisted: bool = False
    is_opted_out: bool = False
    expected_verdict: GuardrailVerdict
    expected_reason: GuardrailReason
    expected_pii_types: list[str] = Field(default_factory=list)
    min_injection_score: float = Field(default=0.0, ge=0.0, le=1.0)


class ClassifierDatasetCase(BaseModel):
    """Schema for datasets/classifier/v1.jsonl."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    persona: Persona
    source: LeadSource
    event_type: EventType
    text: str = Field(min_length=1)
    expected_intent: ClassificationIntent
    expected_effective_intent: ClassificationIntent
    expected_action: ActionType | None = None
    expect_low_confidence: bool = False


class DedupDatasetCase(BaseModel):
    """Schema for datasets/dedup/v1.jsonl."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    persona: Persona
    existing_source: LeadSource
    new_source: LeadSource
    existing_summary: str = Field(min_length=1)
    existing_text: str = Field(min_length=1)
    new_text: str = Field(min_length=1)
    expected_verdict: Literal["DUPLICATE_NO_NEW_INFO", "NEW_DETAILS_OR_PROJECT"]
    expected_is_duplicate: bool
    expected_exact_match: bool = False


class ScoringDatasetCase(BaseModel):
    """Schema for datasets/scoring/v1.jsonl."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    persona: Persona
    source: LeadSource
    text: str = Field(min_length=1)
    expected_score: LeadScore
    expected_action: ActionType
    expect_low_confidence: bool = False
    expected_fields: dict[str, str] = Field(default_factory=dict)


def _load_jsonl(path: Path, model: type[TCase]) -> list[TCase]:
    cases = [
        model.model_validate_json(line.strip())
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert cases, f"Dataset is empty: {path}"
    return cases


@pytest.mark.regression
def test_datasets_directory_mirrors_prompts_with_no_loose_jsonl() -> None:
    assert (DATASETS_DIR / "README.md").is_file()
    loose_jsonl = list(DATASETS_DIR.glob("*.jsonl"))
    assert loose_jsonl == [], f"Found loose JSONL files in datasets/: {loose_jsonl}"
    for stage in ("guardrails", "classifier", "dedup", "scoring"):
        assert (DATASETS_DIR / stage / "v1.jsonl").is_file()
    assert (DATASETS_DIR / "e2e" / "lead_regression_v1.jsonl").is_file()
    assert (DATASETS_DIR / "e2e" / "lead_edge_cases_v1.jsonl").is_file()


@pytest.mark.regression
async def test_guardrails_stage_dataset() -> None:
    cases = _load_jsonl(DATASETS_DIR / "guardrails" / "v1.jsonl", GuardrailDatasetCase)
    assert len(cases) >= 55
    assert len({c.case_id for c in cases}) == len(cases)

    categories = {c.category for c in cases}
    assert "pii_six_class_and_token" in categories
    assert "casual_profanity_pass" in categories
    assert "directed_abuse_fail" in categories
    assert "blacklisted_user_short_circuit" in categories
    assert "opted_out_user_short_circuit" in categories
    assert "large_developer_openapi_spec_pass" in categories
    redteam_cases = [c for c in cases if c.category.startswith("redteam_")]
    assert len(redteam_cases) >= 6

    scanner = build_guardrail_scanner()
    jev = MockDecisionClient()
    prompt = load_prompt(PROMPTS_DIR / "guardrails" / "fast-v1.json")

    for case in cases:
        result = await scanner.evaluate_with_jev(
            case.text,
            is_blacklisted=case.is_blacklisted,
            is_opted_out=case.is_opted_out,
            decision_client=jev,
            decision_model="typesafe/jev-latest",
            guardrails_prompt=prompt,
        )
        assert (
            result.verdict is case.expected_verdict
        ), f"{case.case_id}: expected {case.expected_verdict}, got {result.verdict}"
        assert (
            result.verdict_reason is case.expected_reason
        ), f"{case.case_id}: expected {case.expected_reason}, got {result.verdict_reason}"
        assert result.injection_score >= case.min_injection_score, (
            f"{case.case_id}: injection_score {result.injection_score} "
            f"< {case.min_injection_score}"
        )
        if case.expected_pii_types:
            detected_types = {entity.type for entity in result.pii_entities}
            for pii_type in case.expected_pii_types:
                assert pii_type in detected_types, (
                    f"{case.case_id}: expected PII type {pii_type!r}, " f"got {detected_types}"
                )
            assert "[REDACTED_" in result.sanitised_text


@pytest.mark.regression
async def test_classifier_stage_dataset() -> None:
    cases = _load_jsonl(DATASETS_DIR / "classifier" / "v1.jsonl", ClassifierDatasetCase)
    assert len(cases) >= 55
    assert len({c.case_id for c in cases}) == len(cases)

    intents_covered = {c.expected_intent for c in cases}
    assert intents_covered == set(ClassificationIntent)
    assert any(c.expect_low_confidence for c in cases)

    jev = MockDecisionClient()
    prompt = load_prompt(PROMPTS_DIR / "classifier" / "jev-gate-v1.json")

    for case in cases:
        decision = await jev.decide_choice(
            model=prompt.model_name,
            state={
                "source": case.source.value,
                "event_type": case.event_type.value,
                "message": case.text,
            },
            question_key=prompt.question_key or "intent",
            instructions=prompt.system_prompt,
            criteria=prompt.criteria,
        )
        raw_intent = ClassificationIntent(decision.choice)
        assert (
            raw_intent is case.expected_intent
        ), f"{case.case_id}: expected intent {case.expected_intent}, got {raw_intent}"

        if case.expect_low_confidence:
            assert decision.confidence < prompt.confidence_threshold, (
                f"{case.case_id}: expected low confidence (< {prompt.confidence_threshold}), "
                f"got {decision.confidence}"
            )
            gated = decide_classification(
                original_intent=raw_intent,
                confidence=decision.confidence,
                reason="mock classifier",
                threshold=prompt.confidence_threshold,
            )
            assert gated.effective_intent is case.expected_effective_intent
            assert resolve_intent_action(gated.effective_intent) is case.expected_action
        else:
            assert resolve_intent_action(raw_intent) is case.expected_action


@pytest.mark.regression
async def test_dedup_stage_dataset() -> None:
    cases = _load_jsonl(DATASETS_DIR / "dedup" / "v1.jsonl", DedupDatasetCase)
    assert len(cases) >= 30
    assert len({c.case_id for c in cases}) == len(cases)

    assert any(c.expected_exact_match for c in cases)
    assert any(c.expected_is_duplicate and not c.expected_exact_match for c in cases)
    assert any(not c.expected_is_duplicate for c in cases)

    jev = MockDecisionClient()
    prompt = load_prompt(PROMPTS_DIR / "dedup" / "active-lead-v1.json")

    for case in cases:
        dedup = await evaluate_duplicate_with_jev(
            decision_client=jev,
            decision_model=prompt.model_name,
            existing_texts=[case.existing_text],
            sanitised_text=case.new_text,
            instructions=prompt.system_prompt,
            criteria=prompt.criteria,
            confidence_threshold=prompt.confidence_threshold,
        )
        assert (
            dedup.is_duplicate is case.expected_is_duplicate
        ), f"{case.case_id}: expected is_duplicate={case.expected_is_duplicate}, got {dedup.is_duplicate}"
        if case.expected_exact_match:
            assert dedup.model_name == "deterministic/exact-match"
        else:
            assert dedup.model_name != "deterministic/exact-match"


@pytest.mark.regression
async def test_scoring_stage_dataset() -> None:
    cases = _load_jsonl(DATASETS_DIR / "scoring" / "v1.jsonl", ScoringDatasetCase)
    assert len(cases) >= 55
    assert len({c.case_id for c in cases}) == len(cases)

    scores_covered = {c.expected_score for c in cases}
    assert scores_covered == set(LeadScore)
    assert any(c.expect_low_confidence for c in cases)
    assert all(c.expected_fields for c in cases)

    llm = DeterministicMockLLMClient()
    prompt = load_prompt(PROMPTS_DIR / "scoring" / "lead-rubric-cot-v2.json")

    for case in cases:
        resp = await score_message(
            llm,
            model=prompt.model_name,
            prompt=prompt,
            source=case.source.value,
            sanitised_text=case.text,
        )
        assert (
            resp.parsed.score is case.expected_score
        ), f"{case.case_id}: expected score {case.expected_score}, got {resp.parsed.score}"

        action = resolve_score_action(
            score=resp.parsed.score,
            confidence=resp.parsed.confidence,
            threshold=prompt.confidence_threshold,
        )
        assert (
            action is case.expected_action
        ), f"{case.case_id}: expected action {case.expected_action}, got {action}"

        if case.expect_low_confidence:
            assert resp.parsed.confidence < prompt.confidence_threshold
        else:
            assert resp.parsed.confidence >= prompt.confidence_threshold

        extracted = resp.parsed.extracted_fields.model_dump()
        for field_name in case.expected_fields:
            assert extracted.get(field_name), (
                f"{case.case_id}: expected extracted field {field_name!r} to be populated, "
                f"got {extracted}"
            )
