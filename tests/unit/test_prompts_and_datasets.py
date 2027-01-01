"""Unit tests for file-based prompts, datasets, and deterministic routing."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.db.enums import ActionType, ClassificationIntent
from backend.prompts import list_prompt_versions, load_prompt
from backend.scripts.eval_harness import load_eval_cases
from backend.workers.routing import apply_confidence_gate, resolve_intent_action

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_load_classifier_v1_prompt() -> None:
    prompt = load_prompt(REPO_ROOT / "prompts" / "classifier" / "intent-compact-v1.json")
    assert prompt.stage == "classifier"
    assert prompt.version == "v1"
    assert prompt.confidence_threshold == 0.6
    assert (REPO_ROOT / prompt.docs_ref).is_file()


def test_list_prompt_versions() -> None:
    specs = list_prompt_versions(REPO_ROOT / "prompts", "classifier")
    assert [spec.name for spec in specs] == [
        "classifier-intent-compact-v1",
        "classifier-jev-gate-v1",
        "classifier-intent-cot-v2",
    ]


def test_all_prompt_stages_validate_and_have_templates() -> None:
    for stage in ("classifier", "scoring", "guardrails", "dedup"):
        specs = list_prompt_versions(REPO_ROOT / "prompts", stage)
        assert specs
        for spec in specs:
            assert spec.stage == stage
            assert spec.model_name
            assert spec.system_prompt
            if spec.is_jev:
                assert spec.question_key
                assert spec.criteria
                assert spec.user_template is None
            else:
                assert spec.user_template
                assert spec.question_key is None
                assert not spec.criteria
            assert (REPO_ROOT / spec.docs_ref).is_file()


def test_prompt_templates_include_required_placeholders() -> None:
    classifier = load_prompt(REPO_ROOT / "prompts" / "classifier" / "intent-cot-v2.json")
    assert classifier.user_template is not None
    assert "{source}" in classifier.user_template
    assert "{text}" in classifier.user_template
    scoring = load_prompt(REPO_ROOT / "prompts" / "scoring" / "lead-rubric-cot-v2.json")
    assert scoring.user_template is not None
    assert "{source}" in scoring.user_template
    assert "{text}" in scoring.user_template
    dedup = load_prompt(REPO_ROOT / "prompts" / "dedup" / "active-lead-v1.json")
    assert dedup.is_jev
    assert dedup.user_template is None
    assert dedup.question_key == "dedup_verdict"
    assert "DUPLICATE_NO_NEW_INFO" in dedup.criteria
    assert "NEW_DETAILS_OR_PROJECT" in dedup.criteria


def test_low_confidence_escalates_to_human() -> None:
    assert (
        apply_confidence_gate(
            intent=ClassificationIntent.LEAD_INQUIRY,
            confidence=0.59,
            threshold=0.6,
        )
        == ClassificationIntent.ESCALATION
    )
    assert resolve_intent_action(ClassificationIntent.ESCALATION) == ActionType.ESCALATE_HUMAN


def test_invalid_intents_are_dropped_or_routed_deterministically() -> None:
    assert (
        resolve_intent_action(ClassificationIntent.OUT_OF_SCOPE) == ActionType.DISCARD_OUT_OF_SCOPE
    )
    assert resolve_intent_action(ClassificationIntent.OPT_OUT) == ActionType.OPT_OUT_USER
    assert resolve_intent_action(ClassificationIntent.LEAD_INQUIRY) is None


def test_load_regression_dataset() -> None:
    cases = load_eval_cases(REPO_ROOT / "datasets" / "e2e" / "lead_regression_v1.jsonl")
    assert len(cases) == 10
    assert cases[0].case_id == "reg-001"
    assert any(case.expected_fields for case in cases)


def test_load_eval_cases_rejects_empty(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Empty eval dataset"):
        load_eval_cases(empty)
