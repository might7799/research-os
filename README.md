# Research OS v1.4.0

نظام ويب عربي للبحث الأكاديمي يجمع نتائج البحث من OpenAlex وSemantic Scholar وCrossref، ثم يزيل التكرار ويعرض النتائج في واجهة بسيطة ومباشرة.

## المميزات
- FastAPI كخادم API
- بحث متوازٍ عبر عدة مصادر أكاديمية
- إزالة التكرار تلقائيًا
- واجهة عربية مبسطة
- جاهز لـ Docker و Render

## التشغيل محلي
```bash
cp .env.example .env
python3 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
export APP_ENV=development
export DATABASE_URL="sqlite:///$PWD/backend/data/research_os.db"
export JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export PYTHONPATH="$PWD/backend"
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
افتح المتصفح على:
`http://127.0.0.1:8000`

## تشغيل الواجهة الأمامية
```bash
cd frontend
npm install
npm run dev -- --host 0.0.0.0 --port 5173
```
افتح:
`http://localhost:5173`

## إعدادات البيئة
```env
APP_ENV=development
DATABASE_URL=sqlite:////workspaces/research-os/backend/data/research_os.db
JWT_SECRET=<generate-a-random-key-of-at-least-32-bytes>
JWT_ALGORITHM=HS256
```
يُستخدم SQLite للتطوير والاختبارات المعزولة فقط. في الإنتاج، اضبط `APP_ENV=production` ووفّر `DATABASE_URL` لـ PostgreSQL و`JWT_SECRET` قويًا من متغيرات بيئة المنصة. يتوقف التطبيق عند غياب الإعدادات أو فشل الاتصال. ينفّذ التطبيق افتراضياً عند بدء التشغيل تهيئة PostgreSQL غير هدّامة (`RESEARCH_OS_AUTO_MIGRATE_POSTGRES=1` أو عدم ضبط المتغير): ينشئ الجداول والفهارس الناقصة، ويضيف فقط أعمدة محددة صراحةً ذات قيم افتراضية آمنة إلى بعض الجداول القديمة. لا يحذف الجداول أو يفرغها أو يعيد تسميتها. يتحقق من الأعمدة المطلوبة غير الإضافية قبل تنفيذ تغييرات المخطط، ويتوقف عند اكتشاف جدول قائم غير مكتمل أو جداول Research OS في مخطط آخر. بعد التهيئة، يتحقق من الاتصال وينفّذ استعلامات المخطط التي يحتاجها بدء التطبيق؛ وهذا ليس تدقيقاً شاملاً لسلامة المخطط. لتعطيل التهيئة اضبط `RESEARCH_OS_AUTO_MIGRATE_POSTGRES=0` فقط بعد التحقق المستقل من اكتمال المخطط.

لـ PostgreSQL استخدم قيمة مثل:
```env
DATABASE_URL=postgresql://user:password@host:5432/dbname
```
لا تطبّق ملفات `backend/migrations/` يدوياً على قاعدة الإنتاج كخطوة تشغيل اعتيادية؛ فتهيئة المخطط الإنتاجي تتم عند بدء API وفق الضوابط الموضحة أدناه. استخدم ملفات الترحيل فقط عند تنفيذ تغيير مخطط موثق ومراجع، وفي بيئة مناسبة. لا تستخدم بيانات اتصال الإنتاج في الاختبارات.

## التحقق السريع
```bash
pytest backend/tests -q
```
تُشغّل الاختبارات على قاعدة SQLite مؤقتة منفصلة، ولا تستخدم قاعدة التطبيق المحلية أو الإنتاجية.

## تشغيل Docker
```bash
docker build -t research-os .
docker run -p 8000:3000 research-os
```

## النشر على Render
- ارفع المشروع إلى GitHub
- أنشئ Web Service جديد
- استخدم Dockerfile الموجود
- ثم قم بربطه بالنشر التلقائي أو التشغيل اليدوي

## نقاط النهاية
- `GET /` — الصفحة الرئيسية
- `GET /api/health` — فحص الخدمة
- `GET /api/search?q=AI` — البحث الأكاديمي

## PostgreSQL production schema bootstrap

The production API runs a non-destructive PostgreSQL bootstrap on startup.
It can be disabled by setting `RESEARCH_OS_AUTO_MIGRATE_POSTGRES=0` on the
API service.

The bootstrap creates missing Research OS tables and indexes in the active
PostgreSQL schema. It also applies a small, explicitly allowlisted set of
additive columns with safe defaults (currently evidence source-locator fields,
the agent-task budget counter, and the legacy chat-session archive flag). It
never drops, truncates, or renames tables. It validates all non-additive required
columns before issuing DDL and stops if an existing table is incomplete or if
Research OS tables are found in another user schema. After bootstrap it verifies
database connectivity and executes the schema queries required by application
startup; this is not a comprehensive schema-integrity audit.

The bootstrap runs by default when the production API starts. Set
`RESEARCH_OS_AUTO_MIGRATE_POSTGRES=0` only after independently verifying that
the production schema is already complete. Do not run schema changes manually
against production or recreate its database/volume to recover from an error.

Never recreate the PostgreSQL service or its persistent volume to resolve a
missing-table error.
