# عقد API لشبكة الوكلاء — الإصدار 1

**الحالة:** مسودة تصميم؛ المسارات أدناه غير منفذة.  
**النقل:** HTTPS JSON فقط.  
**نمط الاتصال:** Pull؛ العميل الخارجي يبدأ الاتصال.  
**الإصدار:** `/api/agent-network/v1`.

## 1. مبادئ البروتوكول

1. لا يثق الخادم بأي `agent_id` أو صلاحية يرسلها العميل داخل body.
2. هوية الوكيل تُستخرج من رمز المصادقة بعد التحقق منه.
3. كل endpoint يطبق authorization على المورد المطلوب، لا المصادقة وحدها.
4. كل payload محدود الحجم، ويخضع للتحقق الصارم من schema.
5. لا URLs أو callbacks أو webhooks يحددها الوكيل في الإصدار الأول.
6. لا تقبل النتيجة حقولاً مثل `approved`, `merged`, `deployed` بوصفها أوامر أو حالات موثوقة.
7. جميع العمليات الحساسة قابلة للتدقيق، والتسليم idempotent.
8. لا بيانات أسرار أو مفاتيح مزود أو قاعدة بيانات في task payload.

## 2. التسجيل والمصادقة

### 2.1 إنشاء الهوية (مالك المشروع فقط)

`POST /api/agent-network/v1/agents`

هذا المسار إداري ويتطلب جلسة مستخدم Research OS، مع تحقق خادمي من أن المستخدم هو المالك المحدد في إعداد موثوق. لا يوجد endpoint تسجيل عام في الإصدار الأول. ينشئ الخادم UUID وحالة `active` بعد تحقق الصلاحية؛ ولا يختار العميل owner ID أو scopes.

مثال طلب:

```json
{
  "display_name": "External Research Reviewer",
  "provider_kind": "local_open_source",
  "provider_name": "local-runtime",
  "model_name": "model-identifier",
  "agent_version": "0.1.0",
  "capabilities": ["research.literature_review", "research.methodology_review"]
}
```

يُرفض أي capability غير موجودة في allowlist. scopes ليست مدخلاً للعميل؛ يمنح الخادم في B نطاق `identity:read` فقط. الخدمات المستضافة تظل معطلة ما لم يسمح بها إعداد مستقل بعد موافقة المالك.

### 2.2 إصدار الرمز

ينشئ الخادم credential عشوائياً عالي الإنتروبيا ويعرضه مرة واحدة في استجابة الإنشاء أو التدوير. يخزن الخادم SHA-256 digest فقط، لا القيمة الصريحة. لا يعاد الرمز في list أو identity أو audit endpoints.

المواصفات المطلوبة:

- رمز عشوائي لا يقل عن 256 bit من CSPRNG.
- ربط الرمز بمعرف وكيل واحد.
- scopes محددة ومحدودة.
- تاريخ انتهاء ودعم الإبطال والتدوير.
- لا تضمين الرمز في logs أو task events أو URLs.
- مقارنة آمنة للبصمات، مع rate limiting.
- TLS إلزامي.
- رمز مستقل لكل وكيل/بيئة، لا مشاركة الرموز.
- لا استخدام JWT طويل العمر كبديل عن الإبطال الفوري؛ يمكن استخدام opaque bearer token مع lookup إلى digest.

### 2.3 قراءة الهوية

`GET /api/agent-network/v1/agents/me`

يعيد: معرف الوكيل، حالته، capabilities المصرح بها، scopes، حدود المعدل، إصدار البروتوكول، وتواريخ الرمز. لا يعيد credential أو hash أو بيانات داخلية حساسة.

## 3. سحب المهام

### 3.1 طلب مهمة

`POST /api/agent-network/v1/tasks/claim`

مثال:

```json
{
  "protocol_version": "1",
  "supported_task_types": ["research.literature_review"],
  "wait_seconds": 0
}
```

الاستجابة عند وجود مهمة:

```json
{
  "task": {
    "task_id": "opaque-task-id",
    "task_type": "research.literature_review",
    "task_version": "1",
    "objective": "Review the supplied research question and identify methodological limitations.",
    "created_at": "2026-12-30T10:00:00Z",
    "deadline": "2026-12-30T10:05:00Z",
    "lease": {
      "expires_at": "2026-12-30T10:01:30Z",
      "heartbeat_after_seconds": 30
    },
    "scope": {
      "workspace_ref": null,
      "allowed_resource_refs": ["resource-ref-1"],
      "data_classification": "public"
    },
    "input": {
      "question": "Example research question",
      "materials": []
    },
    "output_contract": {
      "schema": "research-review-result-v1",
      "max_bytes": 24000
    },
    "limits": {
      "max_runtime_seconds": 300,
      "max_result_bytes": 24000,
      "max_attempts": 1
    }
  }
}
```

عند عدم وجود مهمة: `204 No Content` أو استجابة موحدة `200 { "task": null }`. يجب اختيار نمط واحد عند التنفيذ وتوثيقه في OpenAPI.

لا يختار العميل المستأجر أو المستخدم أو أولوية المهمة. الخادم يقرر نطاق المهمة.

### 3.2 Heartbeat

`POST /api/agent-network/v1/tasks/{task_id}/heartbeat`

```json
{
  "progress": {
    "stage": "reviewing",
    "percent": 40
  }
}
```

- يجدد الخادم lease فقط إذا كانت المهمة مملوكة للوكيل الحالي ولم تنتهِ ولم تلغَ.
- لا يسمح heartbeat بتمديد غير محدود؛ deadline مطلق للمهمة.
- progress معلومات غير موثوقة ولا تؤثر في الصلاحيات أو الاعتماد.
- lease مفقود أو منتهٍ ينتج `409 lease_lost`.

## 4. تسليم النتائج

`POST /api/agent-network/v1/tasks/{task_id}/results`

Header إلزامي: `Idempotency-Key: <opaque-random-value>`.

مثال نتيجة بحث:

```json
{
  "protocol_version": "1",
  "task_version": "1",
  "status": "completed",
  "result": {
    "summary": "Concise findings.",
    "findings": [
      {
        "finding_id": "f1",
        "statement": "The supplied abstract does not report a sampling strategy.",
        "severity": "moderate",
        "evidence_refs": ["resource-ref-1"],
        "limitations": ["Only the supplied abstract was available."]
      }
    ],
    "uncertainties": ["The full text was not supplied."],
    "recommendations": ["Inspect the full methods section."]
  },
  "execution": {
    "started_at": "2026-12-30T10:00:05Z",
    "finished_at": "2026-12-30T10:01:05Z",
    "provider": "declared-provider",
    "model": "declared-model",
    "input_tokens": null,
    "output_tokens": null,
    "cost_amount": null,
    "cost_currency": null
  }
}
```

الحقول في `execution` تصريحات من العميل وليست قياسات موثوقة إلا إذا دعمتها آلية تحقق مستقلة. لا تستخدم لإثبات أن المهمة مجانية.

استجابة النجاح: `202 Accepted` أو `200 OK` مع `result_id` وحالة `submitted`. يعيد الطلب المتكرر بنفس idempotency key النتيجة المسجلة نفسها، ولا ينشئ نتيجة ثانية. إعادة استخدام المفتاح مع payload مختلف ينتج `409 idempotency_conflict`.

لا يقبل endpoint نتيجة بعد انتهاء lease أو بعد إبطال الوكيل أو إلغاء المهمة.

## 5. مقترحات التغيير

`POST /api/agent-network/v1/tasks/{task_id}/proposals`

هذا endpoint مستقبل مقترح، ولا يتيح تطبيق التغييرات. يدعم نوعين مبدئياً:

- `documentation`: نص مقترح.
- `patch`: unified diff محدود الحجم ومسارات allowlisted.

مثال:

```json
{
  "proposal_type": "patch",
  "title": "Fix bounded input validation",
  "base_revision": "commit-sha",
  "patch_format": "unified_diff",
  "patch": "diff --git ...",
  "changed_paths": ["backend/app/example.py"],
  "rationale": "The current validation permits ...",
  "tests": [
    {
      "command_id": "approved-test-suite",
      "claimed_status": "passed",
      "evidence_ref": "test-log-ref"
    }
  ]
}
```

قيود:

- لا يقبل patch مسارات مطلقة أو `..` أو symlinks أو submodules أو ملفات ثنائية.
- لا يسمح بتعديل workflows أو Dockerfile أو ملفات النشر أو migrations أو إعدادات الأسرار في أول مرحلة.
- لا ينفذ الخادم patch عند الاستلام.
- ادعاء نجاح الاختبار ليس نتيجة اختبار؛ يجب تشغيل الاختبار داخلياً في sandbox موثوق قبل اعتماده.
- الموافقة مرتبطة ببصمة patch وbase revision ونتائج الاختبار.

## 6. أنواع المهام

يجب استخدام allowlist خادمية. قائمة أولية مستقبلية:

| النوع | المدخلات | المخرجات |
|---|---|---|
| `research.literature_review` | سؤال ومصادر مسموحة | ملخص، فجوات، حدود |
| `research.methodology_review` | تصميم دراسة | نقد منهجي وأدلة |
| `research.evidence_audit` | سجلات أدلة ومقتطفات مصرح بها | ملاحظات تحقق لا حكم بالحقيقة |
| `engineering.code_review` | diff أو ملفات محددة | findings ومخاطر |
| `engineering.test_design` | وصف تغيير | حالات اختبار مقترحة |
| `security.threat_review` | مخطط/تغيير غير سري | تهديدات وضوابط |

هذه ليست الأنواع الحالية في `SUPPORTED_TASK_TYPES`؛ إضافتها تتطلب تنفيذ allowlist واختبارات منفصلة. لا يُسمح للوكيل بإنشاء task_type جديد.

## 7. أخطاء البروتوكول

صيغة موحدة مقترحة:

```json
{
  "error": {
    "code": "lease_lost",
    "message": "The task lease is no longer valid.",
    "request_id": "request-id",
    "retryable": false
  }
}
```

حالات HTTP:

| الحالة | الاستخدام |
|---|---|
| 400 | JSON أو schema غير صالح |
| 401 | رمز مفقود/غير صالح |
| 403 | الوكيل مصادق لكن غير مخول |
| 404 | المورد غير موجود أو غير مرئي لهذا الوكيل |
| 409 | lease أو idempotency أو حالة متعارضة |
| 413 | payload أكبر من الحد |
| 422 | قيمة صحيحة شكلياً لكنها غير مسموحة |
| 429 | تجاوز حد المعدل |
| 503 | خدمة غير متاحة مؤقتاً |

رسائل الخطأ لا تكشف وجود موارد مستأجرين آخرين ولا تفاصيل المصادقة الداخلية.

## 8. الحدود الافتراضية المقترحة للإصدار الأول

هذه قيم تصميم أولية، وتحتاج اختبار حمل قبل اعتمادها:

- 1 مهمة متزامنة لكل وكيل.
- 5 مهام في الساعة لكل وكيل مفعّل.
- 24 KB كحد أولي لنتيجة JSON.
- 300 ثانية كحد أقصى للمهمة غير التنفيذية.
- lease أولي 90 ثانية مع heartbeat، وdeadline مطلق 5 دقائق.
- 3 محاولات كحد أعلى للمهمة فقط إذا كانت العملية idempotent وآمنة.
- لا polling أسرع من مرة كل ثانيتين.
- لا long-poll في الإصدار الأول.

يجب أن تكون الحدود قابلة للتكوين من جهة الخادم، وألا يملك الوكيل رفعها.

## 9. سجل التدقيق

لكل عملية سجل يتضمن على الأقل:

- request_id وagent_id الداخلي.
- task_id وresult_id/proposal_id عند وجودهما.
- نوع الحدث ونتيجة التفويض.
- وقت الخادم UTC.
- hash للـ payload أو مرجع نسخة محفوظة، وفق سياسة الخصوصية.
- حجم الطلب والاستجابة.
- قرار rate limit والحد الذي طُبق.
- تغييرات الحالة والفاعل.
- استخدام المورد الموثوق أو المعلن مع تمييز المصدر.

لا تسجل الرموز أو الأسرار أو محتوى خاص غير لازم. سجل التدقيق append-only على مستوى التطبيق، ولا يدعي مقاومة العبث المطلقة ما لم توجد آلية تخزين مستقلة.

## 10. التوافق والإصدار

- كل endpoint تحت `/v1`.
- كل task وresult يحمل `protocol_version` و`task_version`.
- إضافة حقول اختيارية متوافقة ممكنة؛ تغيير المعنى أو إزالة حقل يتطلب إصداراً جديداً.
- الخادم يرفض إصداراً غير مدعوم برسالة واضحة.
- لا تُمرر حقول JSON غير معروفة إلى منطق الصلاحيات أو التنفيذ.
