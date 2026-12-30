# تنفيذ الحزمة B — هوية الوكيل الخارجي

**الحالة:** تنفيذ أولي في PR #91؛ غير مدمج وغير منشور.  
**المرحلة:** B — هوية وتسجيل ومصادقة فقط.

## المسارات المنفذة

| الطريقة | المسار | التفويض |
|---|---|---|
| POST | /api/agent-network/v1/agents | مستخدم Research OS المالك فقط |
| GET | /api/agent-network/v1/agents | المالك فقط |
| GET | /api/agent-network/v1/agents/{id}/events | المالك فقط |
| POST | /api/agent-network/v1/agents/{id}/suspend | المالك فقط |
| POST | /api/agent-network/v1/agents/{id}/activate | المالك فقط |
| POST | /api/agent-network/v1/agents/{id}/revoke | المالك فقط |
| POST | /api/agent-network/v1/agents/{id}/rotate-token | المالك فقط |
| GET | /api/agent-network/v1/agents/me | opaque bearer token صالح |

لا يوجد endpoint تسجيل عام. إنشاء الهوية عملية إدارية، وتفعيلها نتيجة قرار المالك. لا يقبل الخادم owner ID أو scopes من العميل.

## إعدادات التشغيل

كل الإعدادات التالية opt-in، ولا تُضبط تلقائياً:

- AGENT_NETWORK_SCHEMA_ENABLED=1: يسمح بإنشاء مخطط الجداول الإضافية ويفتح وظائف السجل. القيمة الافتراضية 0.
- AGENT_NETWORK_OWNER_USER_ID: رقم حساب المالك الذي وحده يدير الهويات. غيابه يؤدي إلى رفض إدارة السجل.
- AGENT_NETWORK_ALLOW_HOSTED=1: يسمح بإنشاء هويات لمزود مستضاف. القيمة الافتراضية 0. لا ينفذ هذا أي استدعاء مزود.

لا تُضف هذه القيم إلى Railway أو أي بيئة إنتاج ضمن PR. يجب اتخاذ قرار نشر مستقل ومراجعة حدود التكلفة والبيانات أولاً.

## نموذج الاعتماد

- 32 bytes عشوائية من secrets.token_urlsafe (256-bit entropy).
- prefix ثابت للتمييز التشغيلي، والسر الكامل يعرض مرة واحدة عند الإنشاء/التدوير.
- التخزين SHA-256 digest فقط؛ لا يحتفظ الجدول بالقيمة الأصلية.
- عمر افتراضي 30 يوماً؛ يمكن خفضه عبر AGENT_NETWORK_TOKEN_TTL_DAYS، ويُحصر خادمياً بين يوم و30 يوماً.
- التدوير يستبدل digest فوراً ويبطل الرمز السابق بلا نافذة تداخل.
- الإبطال يزيل digest ويثبت الحالة revoked.
- التعليق يوقف المصادقة دون حذف سجل الهوية.
- identity:read هو النطاق الوحيد الممنوح في B؛ صلاحيات المهام مؤجلة إلى C.

## الجداول

المخطط منفصل في backend/app/external_agent_migrations.py:
- external_agents
- external_agent_events

لا تُضاف الجداول إلى bootstrap PostgreSQL الافتراضي. ينفذ الترحيل فقط عند ضبط AGENT_NETWORK_SCHEMA_ENABLED=1. يستخدم قفل PostgreSQL advisory lock، ويفشل إذا كان هناك جدول قديم ناقص الأعمدة المطلوبة. لا توجد عمليات DROP أو ALTER أو إعادة كتابة بيانات.

## ما لم ينفذ بعد

- لا claim أو heartbeat أو result.
- لا rate limiting أو usage ledger أو ميزانية رموز/تكلفة (D).
- لا مزود AI أو عامل مهام أو scheduler.
- لا sandbox أو تنفيذ كود (E).
- لا إنشاء PR أو تعديل GitHub أو دمج أو نشر.
- لا اختبار إنتاجي.

## التحقق

اختبارات الحزمة تغطي إنشاء الرمز وإظهاره مرة واحدة، تخزين digest، إخفاء السر من القوائم وسجل التدقيق، التدوير، انتهاء الصلاحية، التعليق/التفعيل/الإبطال، رفض scopes وcapabilities غير المسموحة، وعزل صلاحية المالك. يجب أن تمر على SQLite وPostgreSQL CI قبل إغلاق B.
