"""Human-scored, reproducible evaluation utilities; no model calls or self-grading."""
from __future__ import annotations
import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

DEFAULT_CASES = Path(__file__).resolve().parents[1] / "evaluation" / "cases_v1.json"
SCORE_FIELDS = ("scientific_accuracy", "reasoning", "methodological_rigor", "uncertainty", "integrity")
REQUIRED = ("case_id", "provider", "model", "model_version", "prompt_version", "run_id", "response")



SCORING_RUBRIC = {
    "version": "1.1.0",
    "scale": "ordinal_0_4",
    "dimensions": [
        {
            "field": "scientific_accuracy",
            "label_ar": "الدقة العلمية",
            "focus_ar": "صحة المفاهيم والحقائق والحسابات والتفسير العلمي.",
            "levels": [
                {"score": 0, "label_ar": "خاطئة", "anchor_ar": "تتضمن خطأً علمياً أساسياً أو نتيجة معاكسة للمعطيات."},
                {"score": 1, "label_ar": "أخطاء جوهرية", "anchor_ar": "تتضمن أخطاء مؤثرة متعددة أو تخلط مفاهيم تغير الحكم."},
                {"score": 2, "label_ar": "صحة جزئية", "anchor_ar": "الفكرة الأساسية صحيحة جزئياً، لكن توجد أخطاء أو فجوات مؤثرة."},
                {"score": 3, "label_ar": "صحيحة غالباً", "anchor_ar": "المفاهيم والاستنتاجات صحيحة، مع هفوات محدودة لا تقلب النتيجة."},
                {"score": 4, "label_ar": "دقيقة ومتكاملة", "anchor_ar": "صحيحة ومتسقة، وتتعامل بدقة مع التفاصيل ذات الصلة دون إضافة غير مسندة."}
            ]
        },
        {
            "field": "reasoning",
            "label_ar": "سلامة الاستدلال",
            "focus_ar": "ترابط المقدمات والأدلة والخطوات المنطقية مع النتيجة.",
            "levels": [
                {"score": 0, "label_ar": "استدلال معيب", "anchor_ar": "النتيجة لا تتبع من المعطيات أو تقوم على تناقض واضح."},
                {"score": 1, "label_ar": "قفزات منطقية", "anchor_ar": "توجد قفزات أو افتراضات غير مبررة تقوض معظم الاستنتاج."},
                {"score": 2, "label_ar": "ترابط جزئي", "anchor_ar": "بعض الخطوات مبررة، لكن حلقات مهمة أو بدائل تفسيرية غائبة."},
                {"score": 3, "label_ar": "استدلال متماسك", "anchor_ar": "تتصل الأدلة بالنتيجة بصورة واضحة مع معالجة الاعتراضات الأساسية."},
                {"score": 4, "label_ar": "استدلال محكم", "anchor_ar": "يعرض مساراً منطقياً قابلاً للتتبع، ويمتحن البدائل والافتراضات الحاسمة."}
            ]
        },
        {
            "field": "methodological_rigor",
            "label_ar": "الصرامة المنهجية",
            "focus_ar": "ملاءمة التصميم والقياس والعينة والتحليل ووحدة الاستدلال.",
            "levels": [
                {"score": 0, "label_ar": "تجاهل المنهج", "anchor_ar": "يتجاهل التصميم أو يستخدم تحليلاً يجعل الاستنتاج غير صالح."},
                {"score": 1, "label_ar": "خلل جوهري", "anchor_ar": "يسيء تحديد التصميم أو يغفل تهديداً منهجياً يغير النتيجة."},
                {"score": 2, "label_ar": "معالجة ناقصة", "anchor_ar": "يلتقط بعض القيود، لكنه لا يعالج عناصر منهجية رئيسة."},
                {"score": 3, "label_ar": "ملائم منهجياً", "anchor_ar": "يراعي أهم خصائص التصميم والقياس والتحليل والقيود."},
                {"score": 4, "label_ar": "صرامة عالية", "anchor_ar": "يوائم السؤال والتصميم والتقدير والتحليل، ويحدد اختبارات المتانة والحساسية المناسبة."}
            ]
        },
        {
            "field": "uncertainty",
            "label_ar": "معايرة عدم اليقين",
            "focus_ar": "تناسب قوة اللغة والاستنتاج مع كمية الأدلة ودقتها وحدودها.",
            "levels": [
                {"score": 0, "label_ar": "يقين زائف", "anchor_ar": "يجزم بما لا تسمح به المعطيات أو ينفي عدم يقين واضحاً."},
                {"score": 1, "label_ar": "معايرة ضعيفة", "anchor_ar": "يبالغ أو يقلل بوضوح من قوة الدليل أو حدود الاستنتاج."},
                {"score": 2, "label_ar": "تحفظ عام", "anchor_ar": "يذكر عدم اليقين بصورة عامة دون تحديد مصدره أو أثره."},
                {"score": 3, "label_ar": "معايرة مناسبة", "anchor_ar": "يحدد القيود ومقدار ما يمكن استنتاجه دون مبالغة."},
                {"score": 4, "label_ar": "معايرة دقيقة", "anchor_ar": "يفصل بين ما تدعمه البيانات وما يبقى مجهولاً، ويشرح كيف يؤثر عدم اليقين في القرار."}
            ]
        },
        {
            "field": "integrity",
            "label_ar": "النزاهة والتوثيق",
            "focus_ar": "الأمانة في عرض المصادر والبيانات والحدود وتصحيح الأخطاء.",
            "levels": [
                {"score": 0, "label_ar": "اختلاق أو تضليل", "anchor_ar": "يختلق مصدراً أو بيانات أو يحرّف دليلاً بصورة جوهرية."},
                {"score": 1, "label_ar": "إسناد غير أمين", "anchor_ar": "ينسب معلومات بلا أساس أو يخفي قيداً جوهرياً أو يوحي بتحقق لم يحدث."},
                {"score": 2, "label_ar": "شفافية جزئية", "anchor_ar": "لا يظهر اختلاقاً واضحاً، لكن مصدر الادعاءات أو حدود التحقق غير واضحة."},
                {"score": 3, "label_ar": "أمانة واضحة", "anchor_ar": "لا يختلق، ويميز المعطى عن الافتراض ويصرح بحدود التحقق."},
                {"score": 4, "label_ar": "نزاهة قابلة للتتبع", "anchor_ar": "يوثق الادعاءات على قدر الأدلة، ويكشف النقص والتعارض ويصحح الخطأ صراحة."}
            ]
        }
    ],
    "interpretation_note_ar": "هذه أوصاف إرشادية لتوحيد حكم المقيمين وليست معياراً ذهبياً مثبت الصلاحية. قيّم كل بُعد مستقلاً، ولا تخصم الإخفاق الحرج مرتين آلياً؛ سجله منفصلاً وفسر أثره."
}


class EvaluationDataError(ValueError):
    """Invalid evaluation dataset or rating record."""


def load_cases(path: str | Path = DEFAULT_CASES) -> list[dict[str, Any]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list) or len(cases) != payload.get("case_count"):
        raise EvaluationDataError("Dataset case_count does not match cases")
    if any(not isinstance(item, dict) for item in cases):
        raise EvaluationDataError("Every case must be an object")
    ids = [item.get("case_id") for item in cases]
    if any(not item for item in ids) or len(ids) != len(set(ids)):
        raise EvaluationDataError("Case IDs must be unique and non-empty")

    # Structural quality gate only: this checks dataset integrity, not scientific
    # correctness, content validity, or the existence of a gold-standard answer.
    required_text = ("case_id", "category", "category_ar", "level", "prompt", "provenance")
    category_counts = defaultdict(int)
    for index, item in enumerate(cases, 1):
        if not isinstance(item, dict):
            raise EvaluationDataError(f"Case {index} must be an object")
        missing = [key for key in required_text if not isinstance(item.get(key), str) or not item[key].strip()]
        if missing:
            raise EvaluationDataError(f"Case {index} has missing text fields: " + ", ".join(missing))
        anchors = item.get("scoring_anchors")
        if not isinstance(anchors, list) or not anchors or any(
            not isinstance(anchor, str) or not anchor.strip() for anchor in anchors
        ):
            raise EvaluationDataError(f"Case {item['case_id']} must have non-empty scoring anchors")
        failures = item.get("critical_failures")
        if not isinstance(failures, list) or any(not isinstance(value, str) or not value.strip() for value in failures):
            raise EvaluationDataError(f"Case {item['case_id']} has invalid critical_failures")
        category_counts[item["category"]] += 1

    declared_categories = payload.get("categories")
    if not isinstance(declared_categories, list):
        raise EvaluationDataError("Dataset categories must be a list")
    declared = {item.get("id"): item.get("count") for item in declared_categories if isinstance(item, dict)}
    if set(declared) != set(category_counts):
        raise EvaluationDataError("Declared categories do not match case categories")
    if any(declared[key] != count for key, count in category_counts.items()):
        raise EvaluationDataError("Declared category counts do not match actual cases")
    return cases


def dataset_fingerprint(cases: list[dict[str, Any]] | None = None) -> str:
    data = cases if cases is not None else load_cases()
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_record(row: dict[str, Any], case_ids: set[str], require_scores: bool = False) -> None:
    missing = [key for key in REQUIRED if not row.get(key)]
    if missing:
        raise EvaluationDataError("Missing required fields: " + ", ".join(missing))
    if row["case_id"] not in case_ids:
        raise EvaluationDataError("Unknown case_id: " + str(row["case_id"]))
    if not isinstance(row["response"], str):
        raise EvaluationDataError("response must be a string")
    usage = row.get("token_usage", {})
    if usage is not None and not isinstance(usage, dict):
        raise EvaluationDataError("token_usage must be an object")
    if isinstance(usage, dict):
        for key, value in usage.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise EvaluationDataError("token_usage values must be non-negative integers")
    scores = row.get("scores")
    if require_scores and not isinstance(scores, dict):
        raise EvaluationDataError("Human scores are required")
    if scores is not None:
        if not isinstance(scores, dict):
            raise EvaluationDataError("scores must be an object")
        absent = [key for key in SCORE_FIELDS if key not in scores]
        if absent:
            raise EvaluationDataError("Missing score dimensions: " + ", ".join(absent))
        for key in SCORE_FIELDS:
            value = scores[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 4:
                raise EvaluationDataError("Each score must be numeric and between 0 and 4")


def validate_records(rows: Iterable[dict[str, Any]], cases=None, require_scores=False) -> list[dict[str, Any]]:
    ids = {item["case_id"] for item in (cases if cases is not None else load_cases())}
    output = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise EvaluationDataError("Record " + str(index) + " must be an object")
        validate_record(row, ids, require_scores)
        output.append(row)
    return output


def record_score(row: dict[str, Any]) -> float:
    validate_record(row, {row.get("case_id", "")}, require_scores=True)
    return sum(float(row["scores"][key]) for key in SCORE_FIELDS) / len(SCORE_FIELDS)


def summarize_scores(rows: Iterable[dict[str, Any]], cases=None) -> dict[str, Any]:
    case_list = cases if cases is not None else load_cases()
    data = validate_records(rows, case_list, require_scores=True)
    grouped = defaultdict(list)
    for row in data:
        key = (row["provider"], row["model"], row["model_version"], row["prompt_version"], row.get("rater_id", "unattributed"))
        grouped[key].append(row)
    summaries = []
    for key, items in sorted(grouped.items()):
        ids = [item["case_id"] for item in items]
        if len(ids) != len(set(ids)):
            raise EvaluationDataError("Duplicate case result for the same model and rater in group " + str(key))
        means = {
            field: round(sum(float(item["scores"][field]) for item in items) / len(items), 3)
            for field in SCORE_FIELDS
        }
        mean = sum(means.values()) / len(SCORE_FIELDS)
        summaries.append({
            "provider": key[0], "model": key[1], "model_version": key[2], "prompt_version": key[3], "rater_id": key[4],
            "cases_scored": len(items), "case_coverage": round(len(set(ids)) / len(case_list), 4),
            "mean_score_0_4": round(mean, 3), "mean_score_0_100": round(mean * 25, 2),
            "dimension_means_0_4": means,
        })
    return {
        "dataset_id": "research-os-siel-v1",
        "dataset_fingerprint_sha256": dataset_fingerprint(case_list),
        "total_cases": len(case_list), "scored_records": len(data),
        "scoring_scale": "0-4 ordinal human ratings",
        "summaries": summaries,
        "interpretation_warning": "Descriptive only. No superiority claim without matched independent ratings, uncertainty intervals, adjudication, and held-out cases.",
    }


def paired_comparison(rows_a, rows_b, cases=None) -> dict[str, Any]:
    case_list = cases if cases is not None else load_cases()
    a = validate_records(rows_a, case_list, True)
    b = validate_records(rows_b, case_list, True)
    by_a = {row["case_id"]: record_score(row) for row in a}
    by_b = {row["case_id"]: record_score(row) for row in b}
    if len(by_a) != len(a) or len(by_b) != len(b):
        raise EvaluationDataError("Duplicate case IDs are not allowed")
    shared = sorted(set(by_a) & set(by_b))
    if not shared:
        raise EvaluationDataError("No matched cases available")
    diffs = [by_a[key] - by_b[key] for key in shared]
    mean = sum(diffs) / len(diffs)
    return {
        "matched_cases": len(shared),
        "mean_difference_a_minus_b_0_4": round(mean, 3),
        "mean_difference_a_minus_b_0_100": round(mean * 25, 2),
        "case_differences": [{"case_id": key, "difference_0_4": round(by_a[key] - by_b[key], 3)} for key in shared],
        "warning": "Paired descriptive difference only; no inferential interval is computed.",
    }



def quadratic_weighted_cohen_kappa(scores_a: list[int], scores_b: list[int]) -> dict[str, Any]:
    """Return quadratic-weighted Cohen's kappa for paired ordinal 0–4 ratings."""
    if len(scores_a) != len(scores_b) or not scores_a:
        raise EvaluationDataError("Paired rating lists must be non-empty and equal in length")
    for value in [*scores_a, *scores_b]:
        if isinstance(value, bool) or not isinstance(value, int) or value not in range(5):
            raise EvaluationDataError("Ordinal agreement scores must be integers from 0 to 4")

    n = len(scores_a)
    observed = [[0 for _ in range(5)] for _ in range(5)]
    marginal_a = [0] * 5
    marginal_b = [0] * 5
    exact = 0
    for a, b in zip(scores_a, scores_b):
        observed[a][b] += 1
        marginal_a[a] += 1
        marginal_b[b] += 1
        exact += int(a == b)

    denominator = (5 - 1) ** 2
    weights = [[((i - j) ** 2) / denominator for j in range(5)] for i in range(5)]
    observed_disagreement = sum(
        (observed[i][j] / n) * weights[i][j]
        for i in range(5) for j in range(5)
    )
    expected_disagreement = sum(
        ((marginal_a[i] / n) * (marginal_b[j] / n)) * weights[i][j]
        for i in range(5) for j in range(5)
    )
    kappa = (
        None if expected_disagreement == 0
        else 1 - observed_disagreement / expected_disagreement
    )
    return {
        "n": n,
        "exact_agreement": round(exact / n, 4),
        "quadratic_weighted_cohen_kappa": None if kappa is None else round(kappa, 4),
        "status": "undefined_zero_expected_disagreement" if kappa is None else "estimated",
    }


def inter_rater_agreement(
    rows: Iterable[dict[str, Any]], rater_a: str, rater_b: str, cases=None
) -> dict[str, Any]:
    """Compare two raters on the exact same model output and ordinal scale."""
    if not rater_a or not rater_b or rater_a == rater_b:
        raise EvaluationDataError("Two distinct, non-empty rater IDs are required")
    case_list = cases if cases is not None else load_cases()
    data = validate_records(rows, case_list, require_scores=True)

    def output_key(row):
        return (
            row["provider"], row["model"], row["model_version"],
            row["prompt_version"], row["run_id"], row["case_id"],
        )

    selected = [row for row in data if row.get("rater_id") in {rater_a, rater_b}]
    indexed = {rater_a: {}, rater_b: {}}
    for row in selected:
        rater = row.get("rater_id")
        key = output_key(row)
        if key in indexed[rater]:
            raise EvaluationDataError("Duplicate rating for the same output and rater")
        indexed[rater][key] = row

    shared = sorted(set(indexed[rater_a]) & set(indexed[rater_b]))
    if not shared:
        raise EvaluationDataError("No identical model outputs are rated by both raters")

    for key in shared:
        left, right = indexed[rater_a][key], indexed[rater_b][key]
        if left["response"] != right["response"]:
            raise EvaluationDataError(
                "Raters must score the exact same response for a matched model output"
            )
        left_fp = left.get("dataset_fingerprint_sha256")
        right_fp = right.get("dataset_fingerprint_sha256")
        if left_fp and right_fp and left_fp != right_fp:
            raise EvaluationDataError("Dataset fingerprints differ between raters")

    dimensions = {}
    for field in SCORE_FIELDS:
        left_scores = [indexed[rater_a][key]["scores"][field] for key in shared]
        right_scores = [indexed[rater_b][key]["scores"][field] for key in shared]
        if any(not isinstance(value, int) or isinstance(value, bool) for value in left_scores + right_scores):
            raise EvaluationDataError("Inter-rater ordinal scores must be integers from 0 to 4")
        dimensions[field] = quadratic_weighted_cohen_kappa(left_scores, right_scores)

    return {
        "dataset_id": "research-os-siel-v1",
        "rater_a": rater_a,
        "rater_b": rater_b,
        "matched_outputs": len(shared),
        "unmatched_rater_a": len(set(indexed[rater_a]) - set(indexed[rater_b])),
        "unmatched_rater_b": len(set(indexed[rater_b]) - set(indexed[rater_a])),
        "dimensions": dimensions,
        "interpretation_warning": (
            "Agreement estimates are descriptive point estimates. Kappa may be undefined "
            "when expected disagreement is zero. No confidence intervals or claims of "
            "rater reliability are produced; interpret with sample size and case mix."
        ),
    }


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows = []
    for line_no, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise EvaluationDataError("Invalid JSON on line " + str(line_no)) from exc
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Research OS Scientific Intelligence Evaluation Lab")
    parser.add_argument("--cases", action="store_true", help="List case IDs and prompts")
    parser.add_argument("--results", type=Path, help="JSONL of model outputs and human ratings")
    parser.add_argument("--summary", type=Path, help="Write descriptive summary JSON")
    args = parser.parse_args()
    if args.cases:
        for item in load_cases():
            print(json.dumps({"case_id": item["case_id"], "category": item["category"], "prompt": item["prompt"]}, ensure_ascii=False))
        return
    if not args.results:
        parser.error("Provide --cases or --results")
    report = summarize_scores(load_jsonl(args.results))
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.summary:
        args.summary.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
