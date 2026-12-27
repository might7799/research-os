import pytest
from app.evaluation_lab import EvaluationDataError, dataset_fingerprint, load_cases, paired_comparison, record_score, summarize_scores, validate_records


def row(case_id, model="model-a", score=3):
    return {
        "case_id": case_id, "provider": "manual", "model": model,
        "model_version": "v1", "prompt_version": "p1", "run_id": "run-1",
        "response": "إجابة اختبار",
        "token_usage": {"input_tokens": 10, "output_tokens": 20},
        "scores": {
            "scientific_accuracy": score, "reasoning": score,
            "methodological_rigor": score, "uncertainty": score, "integrity": score,
        },
    }


def test_dataset_has_60_unique_arabic_cases_in_six_domains():
    cases = load_cases()
    assert len(cases) == 60
    assert len({case["case_id"] for case in cases}) == 60
    assert len({case["category"] for case in cases}) == 6
    assert all(case["prompt"] and case["scoring_anchors"] for case in cases)
    assert dataset_fingerprint(cases) == dataset_fingerprint(cases)


def test_validation_rejects_unknown_case_and_invalid_score():
    cases = load_cases()
    assert len(validate_records([row(cases[0]["case_id"])], cases, True)) == 1
    with pytest.raises(EvaluationDataError, match="Unknown case_id"):
        validate_records([row("NOT-A-CASE")], cases, True)
    with pytest.raises(EvaluationDataError, match="between 0 and 4"):
        validate_records([row(cases[0]["case_id"], score=5)], cases, True)


def test_summary_reports_coverage_and_descriptive_warning():
    cases = load_cases()
    report = summarize_scores([
        row(cases[0]["case_id"], score=4), row(cases[1]["case_id"], score=2)
    ], cases)
    item = report["summaries"][0]
    assert item["cases_scored"] == 2
    assert item["case_coverage"] == pytest.approx(0.0333)
    assert item["mean_score_0_100"] == 75
    assert "No superiority claim" in report["interpretation_warning"]


def test_paired_comparison_uses_matched_cases_only():
    cases = load_cases()
    a = [row(cases[0]["case_id"], "A", 4), row(cases[1]["case_id"], "A", 2)]
    b = [row(cases[0]["case_id"], "B", 2), row(cases[2]["case_id"], "B", 1)]
    result = paired_comparison(a, b, cases)
    assert result["matched_cases"] == 1
    assert result["mean_difference_a_minus_b_0_4"] == 2


def test_summary_rejects_duplicate_model_case_records():
    cases = load_cases()
    item = row(cases[0]["case_id"])
    with pytest.raises(EvaluationDataError, match="Duplicate"):
        summarize_scores([item, dict(item)], cases)


def test_summary_keeps_independent_raters_separate():
    cases = load_cases()
    first = row(cases[0]["case_id"], score=4)
    second = row(cases[0]["case_id"], score=2)
    first["rater_id"] = "rater-1"
    second["rater_id"] = "rater-2"
    report = summarize_scores([first, second], cases)
    assert len(report["summaries"]) == 2
    assert {item["rater_id"] for item in report["summaries"]} == {"rater-1", "rater-2"}
