import json
from pathlib import Path

from app.evaluation_lab import dataset_fingerprint


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evaluation" / "cases_v1.json"
SCHEMA = ROOT / "evaluation" / "siel_adjudication.schema.json"
REGISTER = ROOT / "evaluation" / "siel_adjudication_register_v1.json"


def test_adjudication_schema_is_valid_json_and_declares_human_review_fields():
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["properties"]["reviewers"]["minItems"] == 3
    reviewer = schema["properties"]["reviewers"]["items"]
    assert {"ratings", "clarity", "answerability", "comments"} <= set(reviewer["required"])
    assert set(reviewer["properties"]["ratings"]["required"]) == {"domain_fit", "construct_coverage", "anchor_adequacy"}
    required = set(schema["required"])
    assert {
        "reviewers", "reference_answers", "sources", "critical_failures",
        "rubric_anchors", "decision",
    } <= required


def test_register_covers_exact_dataset_cases_without_fabricated_adjudication():
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    register = json.loads(REGISTER.read_text(encoding="utf-8"))
    expected = {case["case_id"] for case in cases["cases"]}
    records = register["records"]

    assert register["dataset_id"] == cases["dataset_id"]
    assert register["dataset_version"] == cases["version"]
    assert register["dataset_fingerprint_sha256"] == dataset_fingerprint(cases["cases"])
    assert {record["case_id"] for record in records} == expected
    assert len(records) == len(expected)

    for record in records:
        assert record["review_status"] == "not_started"
        assert record["reviewers"] == []
        assert record["reference_answers"] == []
        assert record["sources"] == []
        assert record["critical_failures"] == []
        assert record["decision"]["outcome"] == "defer"
        assert record["decision"]["disposition"] == "defer"
        assert record["case_analysis"]["difficulty_rationale"] == ""
        assert record["decision"]["decided_by"] == ""
