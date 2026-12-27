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


def test_quadratic_weighted_kappa_is_one_for_identical_ordinal_ratings():
    from app.evaluation_lab import quadratic_weighted_cohen_kappa

    result = quadratic_weighted_cohen_kappa([0, 1, 2, 3, 4], [0, 1, 2, 3, 4])
    assert result["n"] == 5
    assert result["exact_agreement"] == 1
    assert result["quadratic_weighted_cohen_kappa"] == 1
    assert result["status"] == "estimated"


def test_quadratic_weighted_kappa_marks_zero_expected_disagreement_undefined():
    from app.evaluation_lab import quadratic_weighted_cohen_kappa

    result = quadratic_weighted_cohen_kappa([3, 3, 3], [3, 3, 3])
    assert result["exact_agreement"] == 1
    assert result["quadratic_weighted_cohen_kappa"] is None
    assert result["status"] == "undefined_zero_expected_disagreement"


def test_inter_rater_agreement_matches_exact_same_outputs_and_reports_each_dimension():
    from app.evaluation_lab import inter_rater_agreement

    cases = load_cases()
    first = row(cases[0]["case_id"], score=3)
    second = dict(first)
    first["rater_id"] = "reviewer-A"
    second["rater_id"] = "reviewer-B"
    report = inter_rater_agreement([first, second], "reviewer-A", "reviewer-B", cases)
    assert report["matched_outputs"] == 1
    assert report["unmatched_rater_a"] == 0
    assert report["unmatched_rater_b"] == 0
    assert set(report["dimensions"]) == {
        "scientific_accuracy", "reasoning", "methodological_rigor", "uncertainty", "integrity",
    }
    assert all(item["exact_agreement"] == 1 for item in report["dimensions"].values())
    assert "No confidence intervals" in report["interpretation_warning"]


def test_inter_rater_agreement_rejects_different_responses_for_same_run():
    from app.evaluation_lab import inter_rater_agreement

    cases = load_cases()
    first = row(cases[0]["case_id"])
    second = dict(first, response="إجابة مختلفة")
    first["rater_id"] = "reviewer-A"
    second["rater_id"] = "reviewer-B"
    with pytest.raises(EvaluationDataError, match="exact same response"):
        inter_rater_agreement([first, second], "reviewer-A", "reviewer-B", cases)


def test_inter_rater_agreement_rejects_duplicate_rating_by_same_rater():
    from app.evaluation_lab import inter_rater_agreement

    cases = load_cases()
    first = row(cases[0]["case_id"])
    second = dict(first)
    first["rater_id"] = "reviewer-A"
    second["rater_id"] = "reviewer-A"
    third = dict(first, rater_id="reviewer-B")
    with pytest.raises(EvaluationDataError, match="Duplicate rating"):
        inter_rater_agreement([first, second, third], "reviewer-A", "reviewer-B", cases)


def test_inter_rater_agreement_requires_distinct_raters_and_matched_outputs():
    from app.evaluation_lab import inter_rater_agreement

    cases = load_cases()
    with pytest.raises(EvaluationDataError, match="distinct"):
        inter_rater_agreement([], "same", "same", cases)
    first = row(cases[0]["case_id"])
    first["rater_id"] = "reviewer-A"
    with pytest.raises(EvaluationDataError, match="No identical model outputs"):
        inter_rater_agreement([first], "reviewer-A", "reviewer-B", cases)



def test_scoring_rubric_has_five_distinct_dimensions_and_five_ordinal_anchors_each():
    from app.evaluation_lab import SCORING_RUBRIC, SCORE_FIELDS

    dimensions = SCORING_RUBRIC["dimensions"]
    assert {item["field"] for item in dimensions} == set(SCORE_FIELDS)
    assert len(dimensions) == 5
    for dimension in dimensions:
        assert dimension["focus_ar"]
        assert [level["score"] for level in dimension["levels"]] == [0, 1, 2, 3, 4]
        assert all(level["label_ar"] and level["anchor_ar"] for level in dimension["levels"])
    assert "ليست معياراً ذهبياً" in SCORING_RUBRIC["interpretation_note_ar"]



def test_dataset_loader_rejects_inconsistent_category_counts(tmp_path):
    import json

    payload = {
        "case_count": 1,
        "categories": [{"id": "domain-a", "count": 2}],
        "cases": [{
            "case_id": "A-01", "category": "domain-a", "category_ar": "مجال",
            "level": "متقدم", "prompt": "سؤال", "provenance": "حالة اصطناعية",
            "scoring_anchors": ["عنصر متوقع"], "critical_failures": [],
        }],
    }
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(EvaluationDataError, match="category counts"):
        load_cases(path)


def test_dataset_loader_rejects_missing_case_specific_anchor(tmp_path):
    import json

    payload = {
        "case_count": 1,
        "categories": [{"id": "domain-a", "count": 1}],
        "cases": [{
            "case_id": "A-01", "category": "domain-a", "category_ar": "مجال",
            "level": "متقدم", "prompt": "سؤال", "provenance": "حالة اصطناعية",
            "scoring_anchors": [], "critical_failures": [],
        }],
    }
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(EvaluationDataError, match="scoring anchors"):
        load_cases(path)


def test_dataset_loader_rejects_non_object_case(tmp_path):
    import json

    payload = {"case_count": 1, "categories": [], "cases": [None]}
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(EvaluationDataError, match="must be an object"):
        load_cases(path)
