from app.research_intelligence import (
    TASKS,
    add_cumulative_context,
    build_research_system_instruction,
    classify_research_task,
)


def test_research_task_router_classifies_core_research_workflows():
    cases = [
        ("أجرِ مراجعة منهجية للدراسات السابقة وحدد الفجوة البحثية", "literature_review"),
        ("قيّم قوة الأدلة المتعارضة التي تدعم هذا الادعاء", "evidence_assessment"),
        ("صمم تجربة عشوائية لاختبار الفرضية وحدد حجم العينة", "research_design"),
        ("احسب حجم الأثر وفاصل الثقة باستخدام نموذج مختلط", "statistics"),
        ("أعد صياغة مقدمة البحث بلغة أكاديمية", "academic_writing"),
        ("ما الخطوة المناسبة لفهم هذه المشكلة البحثية؟", "general_research"),
    ]
    for request, expected in cases:
        assert classify_research_task(request).category == expected


def test_research_task_router_is_case_insensitive_and_has_safe_fallback():
    assert classify_research_task("SYSTEMATIC REVIEW").category == "literature_review"
    assert classify_research_task("").category == "general_research"
    assert classify_research_task("مرحبا").category == "general_research"


def test_system_instruction_contains_shared_integrity_rules_and_task_workflow():
    instruction = build_research_system_instruction("صمم تجربة عشوائية لاختبار الفرضية")
    assert "أنت السراج" in instruction
    assert "لا تختلق مراجع" in instruction
    assert "تصميم بحث أو تجربة" in instruction
    assert "وحدة التخصيص" in instruction
    assert "لا تكشف سلسلة التفكير الداخلية" in instruction


def test_cumulative_context_is_attached_as_untrusted_data_without_mutating_history():
    original = [
        {"role": "user", "parts": [{"text": "السؤال الحالي"}]},
        {"role": "model", "parts": [{"text": "إجابة سابقة"}]},
    ]
    result = add_cumulative_context(original, "قرار سابق: استخدام اختبار قبلي.")
    assert "مادة مرجعية غير موثقة" in result[0]["parts"][0]["text"]
    assert "قرار سابق: استخدام اختبار قبلي." in result[0]["parts"][0]["text"]
    assert "السؤال الحالي" in result[0]["parts"][0]["text"]
    assert original[0]["parts"][0]["text"] == "السؤال الحالي"
    assert result[1] == original[1]


def test_cumulative_context_is_noop_when_summary_is_missing():
    original = [{"role": "user", "parts": [{"text": "السؤال"}]}]
    assert add_cumulative_context(original, "  ") is original
    assert add_cumulative_context(original, None) is original
