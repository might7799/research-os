"""Deterministic SIEL content-gap audit.

This module reports observable dataset coverage gaps. It does not judge scientific
correctness, infer validity, or generate answer keys.
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_CASES = Path(__file__).resolve().parents[1] / "evaluation" / "cases_v1.json"


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    value = re.sub(r"\s+", " ", value).strip()
    return value


def audit_dataset(path: str | Path = DEFAULT_CASES) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases or any(not isinstance(c, dict) for c in cases):
        raise ValueError("SIEL cases must be a non-empty list of objects")

    prompts = [normalize_text(str(c.get("prompt", ""))) for c in cases]
    prompt_counts = Counter(prompts)
    duplicate_prompts = sorted(
        [{"prompt": prompt, "count": count} for prompt, count in prompt_counts.items() if prompt and count > 1],
        key=lambda item: (-item["count"], item["prompt"]),
    )

    category_counts = Counter(str(c.get("category", "missing")) for c in cases)
    declared = {
        str(item.get("id")): item.get("count")
        for item in payload.get("categories", [])
        if isinstance(item, dict)
    }
    category_mismatches = {
        category: {"declared": declared.get(category), "actual": category_counts.get(category, 0)}
        for category in sorted(set(declared) | set(category_counts))
        if declared.get(category) != category_counts.get(category, 0)
    }

    critical_case_coverage: dict[str, set[str]] = {}
    for case in cases:
        case_id = str(case.get("case_id", ""))
        case_failures = {
            normalize_text(str(item))
            for item in case.get("critical_failures", [])
            if isinstance(item, str) and item.strip()
        }
        for failure in case_failures:
            critical_case_coverage.setdefault(failure, set()).add(case_id)
    generic_failures = [
        {"text": text, "case_coverage": count, "total_cases": len(cases)}
        for text, case_ids in sorted(critical_case_coverage.items(), key=lambda item: (-len(item[1]), item[0]))
        for count in [len(case_ids)]
        if count / len(cases) >= 0.8
    ]

    anchor_counts = [len(case.get("scoring_anchors", [])) if isinstance(case.get("scoring_anchors"), list) else 0 for case in cases]
    cases_with_one_anchor = sum(count == 1 for count in anchor_counts)
    cases_without_anchors = sum(count == 0 for count in anchor_counts)

    fields = set().union(*(set(case.keys()) for case in cases))
    answer_key_fields = {"answer_key", "reference_answer", "accepted_answer", "gold_answer"}
    source_fields = {"references", "sources", "source_urls", "doi", "evidence_sources"}
    cases_with_answer_key = sum(any(case.get(field) for field in answer_key_fields) for case in cases)
    cases_with_sources = sum(any(case.get(field) for field in source_fields) for case in cases)

    provenance_values = Counter(
        normalize_text(str(case.get("provenance", ""))) for case in cases
    )
    synthetic_cases = sum(
        1 for case in cases
        if any(term in normalize_text(str(case.get("provenance", ""))).lower()
               for term in ("اصطناعية", "synthetic"))
    )

    levels = Counter(str(case.get("level", "غير محدد")) for case in cases)
    findings: list[dict[str, str]] = []

    if cases_with_answer_key == 0:
        findings.append({
            "severity": "high",
            "code": "NO_REFERENCE_ANSWER_KEYS",
            "finding": "لا توجد مفاتيح إجابة مرجعية مسجلة لأي حالة.",
            "recommendation": "أنشئ إجابات مرجعية متعددة المسارات لكل حالة بعد مراجعة خبراء مستقلين، مع فصل العناصر الضرورية عن البدائل المقبولة.",
        })
    if cases_with_sources == 0:
        findings.append({
            "severity": "high",
            "code": "NO_CASE_LEVEL_SOURCES",
            "finding": "لا توجد مصادر أو مراجع قابلة للتحقق مرتبطة بالحالات.",
            "recommendation": "أضف مصادر أولية أو منهجية موثوقة لكل ادعاء مرجعي، مع عنوان وتاريخ ومعرّف أو رابط ثابت وبيان ما يدعمه المصدر.",
        })
    if generic_failures:
        findings.append({
            "severity": "high",
            "code": "GENERIC_CRITICAL_FAILURES",
            "finding": f"{len(generic_failures)} إخفاقات حرجة عامة تتكرر في 80% على الأقل من الحالات؛ تغطيتها الحالية لا تثبت ملاءمتها لكل حالة.",
            "recommendation": "راجع صلة كل إخفاق حرج بكل حالة على حدة، واحذف ما لا ينطبق أو أضف إخفاقات خاصة بالمهمة.",
        })
    if cases_with_one_anchor:
        findings.append({
            "severity": "medium",
            "code": "THIN_CASE_ANCHORS",
            "finding": f"{cases_with_one_anchor} من {len(cases)} حالة لديها مرساة تقييم واحدة فقط؛ لا توجد تغطية ظاهرة لمستويات الأداء أو الأبعاد الخمسة لكل حالة.",
            "recommendation": "طوّر معايير حالة-بـ-حالة توضح عناصر الإجابة الأساسية والبدائل المقبولة والأخطاء غير الحرجة والأخطاء الجوهرية.",
        })
    if synthetic_cases == len(cases):
        findings.append({
            "severity": "medium",
            "code": "SYNTHETIC_ONLY_DATASET",
            "finding": "جميع الحالات موصوفة بأنها اصطناعية، ولا يظهر أنها خضعت لتحكيم أو اختبار تجريبي موثق.",
            "recommendation": "نفّذ التحكيم المستقل والاختبار التجريبي وفق بروتوكول SIEL قبل استخدامها كمعيار مرجعي أو تعميم نتائج مقارنة النماذج.",
        })
    if duplicate_prompts:
        findings.append({
            "severity": "medium",
            "code": "DUPLICATE_PROMPTS",
            "finding": f"اكتُشفت {len(duplicate_prompts)} صيغ أسئلة مكررة بعد التطبيع النصي.",
            "recommendation": "راجع التكرارات لتحديد ما إذا كانت تكراراً غير مقصود أو حالات متقاربة تقلل تنوع الاختبار.",
        })
    if category_mismatches:
        findings.append({
            "severity": "high",
            "code": "CATEGORY_DISTRIBUTION_MISMATCH",
            "finding": "الأعداد المعلنة للمجالات لا تطابق التوزيع الفعلي.",
            "recommendation": "صحح بيانات المجالات أو الحالات قبل اعتماد أي تحليل حسب المجال.",
        })

    findings.sort(key=lambda item: ({"high": 0, "medium": 1, "low": 2}[item["severity"]], item["code"]))
    return {
        "audit_id": "siel-deterministic-content-gap-audit-v1",
        "dataset_id": payload.get("dataset_id"),
        "dataset_version": payload.get("version"),
        "total_cases": len(cases),
        "declared_case_count": payload.get("case_count"),
        "category_counts": dict(sorted(category_counts.items())),
        "category_mismatches": category_mismatches,
        "level_counts": dict(sorted(levels.items())),
        "duplicate_prompt_count": len(duplicate_prompts),
        "duplicate_prompts": duplicate_prompts,
        "cases_with_one_anchor": cases_with_one_anchor,
        "cases_without_anchors": cases_without_anchors,
        "cases_with_answer_key": cases_with_answer_key,
        "cases_with_case_level_sources": cases_with_sources,
        "synthetic_cases": synthetic_cases,
        "generic_critical_failures": generic_failures,
        "top_level_case_fields": sorted(fields),
        "provenance_patterns": dict(provenance_values),
        "findings": findings,
        "interpretation_limit": (
            "هذه مراجعة حتمية لتغطية الحقول والأنماط الظاهرة فقط. لا تتحقق من صحة المحتوى العلمي، "
            "ولا تثبت الصدق أو الثبات أو صلاحية البناء، ولا تستبدل التحكيم البشري."
        ),
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# تقرير فجوات الجودة في SIEL",
        "",
        f"- المجموعة: `{report['dataset_id']}`",
        f"- الإصدار: `{report['dataset_version']}`",
        f"- عدد الحالات: **{report['total_cases']}**",
        "",
        "## التغطية",
        "",
        "| المجال | عدد الحالات |",
        "|---|---:|",
    ]
    lines.extend(f"| {name} | {count} |" for name, count in report["category_counts"].items())
    lines.extend([
        "",
        "## مؤشرات بنيوية",
        "",
        f"- مستويات الصعوبة: {json.dumps(report['level_counts'], ensure_ascii=False)}",
        f"- الأسئلة المكررة بعد التطبيع: {report['duplicate_prompt_count']}",
        f"- حالات بمرساة تقييم واحدة: {report['cases_with_one_anchor']}",
        f"- حالات بلا مراسي: {report['cases_without_anchors']}",
        f"- حالات ذات مفتاح إجابة: {report['cases_with_answer_key']}",
        f"- حالات ذات مصادر مرتبطة: {report['cases_with_case_level_sources']}",
        f"- حالات موصوفة بأنها اصطناعية: {report['synthetic_cases']}",
        "",
        "## الثغرات المكتشفة",
        "",
    ])
    if report["findings"]:
        for item in report["findings"]:
            lines.extend([
                f"### [{item['severity'].upper()}] {item['code']}",
                "",
                item["finding"],
                "",
                f"**الإجراء المقترح:** {item['recommendation']}",
                "",
            ])
    else:
        lines.append("لم تُكتشف فجوات ضمن الفحوص الحتمية المحددة.")
    lines.extend([
        "## حدود التقرير",
        "",
        report["interpretation_limit"],
        "",
        "لا تُستخدم هذه النتائج لإعلان صلاحية بنك الحالات أو تفوق نموذج على آخر.",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Deterministic SIEL content-gap audit")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    args = parser.parse_args()
    report = audit_dataset(args.cases)
    rendered_json = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    rendered_md = render_markdown(report)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(rendered_json, encoding="utf-8")
    if args.markdown_output:
        args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_output.write_text(rendered_md, encoding="utf-8")
    if not args.json_output and not args.markdown_output:
        print(rendered_md)


if __name__ == "__main__":
    main()
