import json

from app.evaluation_audit import audit_dataset, render_markdown


def make_dataset(tmp_path, cases, categories=None):
    payload = {
        "dataset_id": "test-siel",
        "version": "test",
        "case_count": len(cases),
        "categories": categories if categories is not None else [
            {"id": "domain-a", "count": len(cases)}
        ],
        "cases": cases,
    }
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def case(case_id, prompt, **extra):
    return {
        "case_id": case_id,
        "category": "domain-a",
        "level": "متقدم",
        "prompt": prompt,
        "scoring_anchors": ["مرساة خاصة بالحالة"],
        "critical_failures": [],
        "provenance": "حالة اصطناعية",
        **extra,
    }


def test_real_siel_dataset_reports_missing_keys_sources_and_generic_failures():
    from pathlib import Path

    dataset = Path(__file__).resolve().parents[1] / "evaluation" / "cases_v1.json"
    report = audit_dataset(dataset)
    codes = {item["code"] for item in report["findings"]}
    assert report["total_cases"] == 60
    assert report["category_counts"] == {
        "adversarial_robustness": 10,
        "causal_reasoning": 10,
        "epistemic_integrity": 10,
        "evidence_appraisal": 10,
        "research_design": 10,
        "statistics": 10,
    }
    assert report["cases_with_answer_key"] == 0
    assert report["cases_with_case_level_sources"] == 0
    assert report["synthetic_cases"] == 60
    assert "NO_REFERENCE_ANSWER_KEYS" in codes
    assert "NO_CASE_LEVEL_SOURCES" in codes
    assert "GENERIC_CRITICAL_FAILURES" in codes
    assert "SYNTHETIC_ONLY_DATASET" in codes
    assert "لا تتحقق" in report["interpretation_limit"]


def test_audit_detects_normalized_duplicate_prompts(tmp_path):
    path = make_dataset(tmp_path, [
        case("A-1", "اختبار   الفرضية"),
        case("A-2", "اختبار الفرضية"),
    ])
    report = audit_dataset(path)
    assert report["duplicate_prompt_count"] == 1
    assert report["duplicate_prompts"][0]["count"] == 2


def test_audit_detects_category_count_mismatch(tmp_path):
    path = make_dataset(
        tmp_path,
        [case("A-1", "سؤال")],
        categories=[{"id": "domain-a", "count": 2}],
    )
    report = audit_dataset(path)
    assert report["category_mismatches"]["domain-a"] == {"declared": 2, "actual": 1}
    assert "CATEGORY_DISTRIBUTION_MISMATCH" in {
        item["code"] for item in report["findings"]
    }


def test_audit_detects_declared_category_with_no_cases(tmp_path):
    path = make_dataset(
        tmp_path,
        [case("A-1", "سؤال")],
        categories=[
            {"id": "domain-a", "count": 1},
            {"id": "domain-b", "count": 0},
        ],
    )
    report = audit_dataset(path)
    assert report["category_mismatches"]["domain-b"] == {"declared": 0, "actual": 0}


def test_markdown_report_contains_limit_and_recommendations(tmp_path):
    path = make_dataset(tmp_path, [
        case("A-1", "سؤال", critical_failures=["إخفاق عام"]),
    ])
    rendered = render_markdown(audit_dataset(path))
    assert "# تقرير فجوات الجودة في SIEL" in rendered
    assert "حدود التقرير" in rendered
    assert "الإجراء المقترح" in rendered
