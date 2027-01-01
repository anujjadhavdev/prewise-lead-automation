"""Separate regression test suite for file-stored prompts and datasets."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.llm.mock import DeterministicMockLLMClient
from backend.prompts import list_prompt_versions
from backend.scripts.eval_harness import load_eval_cases, run_eval

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"
DATASETS_DIR = REPO_ROOT / "datasets"


@pytest.mark.regression
def test_all_prompt_versions_validate_against_schema() -> None:
    specs = list_prompt_versions(PROMPTS_DIR, "classifier")
    assert len(specs) >= 1
    for spec in specs:
        if spec.is_jev:
            assert spec.question_key == "intent"
            assert spec.criteria
            assert spec.user_template is None
        else:
            assert spec.user_template is not None
            assert "{source}" in spec.user_template
            assert "{text}" in spec.user_template


@pytest.mark.regression
def test_all_regression_datasets_run_cleanly() -> None:
    dataset_files = sorted((DATASETS_DIR / "e2e").glob("*.jsonl"))
    assert dataset_files, "Expected at least one .jsonl dataset in datasets/e2e/"

    for dataset_path in dataset_files:
        cases = load_eval_cases(dataset_path)
        assert cases
        assert all(case.case_id for case in cases)


@pytest.mark.regression
async def test_regression_dataset_routes_perfectly_with_mock() -> None:
    report = await run_eval(
        DATASETS_DIR / "e2e" / "lead_regression_v1.jsonl",
        llm=DeterministicMockLLMClient(),
        classifier_prompt_path=PROMPTS_DIR / "classifier" / "intent-cot-v2.json",
        scoring_prompt_path=PROMPTS_DIR / "scoring" / "lead-rubric-cot-v2.json",
    )
    assert report.total_cases == 10
    assert report.routing_accuracy == 1.0
    assert not report.failure_cases


@pytest.mark.regression
async def test_eval_harness_52_leads_prompt_variants_offline() -> None:
    for cls_file, score_file in (
        ("intent-compact-v1", "lead-rubric-v1"),
        ("intent-cot-v2", "lead-rubric-cot-v2"),
    ):
        report = await run_eval(
            REPO_ROOT / "datasets" / "e2e" / "eval_leads_50.jsonl",
            llm=DeterministicMockLLMClient(),
            classifier_prompt_path=PROMPTS_DIR / "classifier" / f"{cls_file}.json",
            scoring_prompt_path=PROMPTS_DIR / "scoring" / f"{score_file}.json",
        )
        assert report.total_cases == 52
        assert report.hot_recall == 1.0
        assert report.guardrail_blocks == 5
        assert report.duplicates_skipped == 5
        assert report.conformance_rate == 1.0
        assert report.confidence_stability_runs == 3
        assert report.confidence_stability_checked == 5
        assert report.confidence_stability_rate == 1.0
        assert report.classifier_prompt == f"classifier-{cls_file}"
        assert report.scoring_prompt == f"scoring-{score_file}"
        assert report.routing_accuracy == 1.0
        assert report.estimated_cost_usd == 0.0


@pytest.mark.regression
def test_prompt_threshold_never_silently_drops_low_confidence() -> None:
    from backend.db.enums import ClassificationIntent
    from backend.workers.routing import apply_confidence_gate

    specs = list_prompt_versions(PROMPTS_DIR, "classifier")
    for spec in specs:
        assert (
            apply_confidence_gate(
                intent=ClassificationIntent.LEAD_INQUIRY,
                confidence=max(0.0, spec.confidence_threshold - 0.05),
                threshold=spec.confidence_threshold,
            )
            == ClassificationIntent.ESCALATION
        )
