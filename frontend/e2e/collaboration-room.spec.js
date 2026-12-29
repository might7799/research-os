import { test, expect } from '@playwright/test';

test('researcher can create a room, persist a message, and safely retry a handoff after reload', async ({ page }) => {
  const state = {
    tasks: [],
    feed: [],
    handoffBodies: [],
    handoffAttempts: 0,
    currentDecision: null,
    delayNextChildRoom: false,
    delayedChildRoomStarted: false,
    releaseDelayedChildRoom: null,
    handoffChild: null,
    externalResponses: [],
  };

  const makeRoom = (task) => ({
    task,
    feed: [...state.feed],
    participants: [
      { id: 'researcher', label: 'الباحث' },
      { id: 'research_orchestrator', label: 'السراج · المنسق' },
      { id: 'methodological_reviewer', label: 'سند · المراجع المنهجي' },
      { id: 'adversarial_reviewer', label: 'المراجع النقدي' },
      { id: 'system', label: 'النظام' },
      ...state.externalResponses.map((response, index) => ({
        id: `external-${index}`,
        label: `${response.provider} · ${response.agent_name}`,
        kind: 'external_agent',
      })),
    ],
    review_runs: task.id === 'task-root' ? [{
      id: 'review-1',
      attempt_number: 1,
      status: 'completed',
      workflow_version: 'e2e-v1',
      arbitration: { status: 'ready_for_human_review', model_relationship: 'same_provider_model' },
      current_decision: state.currentDecision,
      checkpoints: [],
    }] : [],
    collaboration_limits: {
      workflow: 'sequential_role_review',
      independent_model_corroboration: false,
      semantic_agreement: 'not_assessed',
      scientific_truth_assessment: 'not_performed',
    },
  });

  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    const path = url.pathname;
    const json = (body, status = 200) => route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });

    if (path.endsWith('/search-history')) return json([]);
    if (path.endsWith('/ai/sessions') && method === 'GET') return json([]);
    if (path.endsWith('/ai/sessions') && method === 'POST') {
      return json({ id: 'session-e2e', title: 'محادثة اختبار', archived: false }, 201);
    }
    if (path.endsWith('/attachments') || path.includes('/attachments?')) return json([]);

    if (path.endsWith('/agent-tasks') && method === 'GET') return json(state.tasks);
    if (path.endsWith('/agent-tasks') && method === 'POST') {
      const payload = request.postDataJSON();
      const task = {
        id: 'task-root',
        objective: payload.objective,
        task_type: payload.task_type,
        status: 'queued',
        created_at: '2026-12-29T03:00:00Z',
      };
      state.tasks = [task];
      state.feed = [];
      return json(task, 201);
    }

    const roomMatch = path.match(/\/agent-tasks\/([^/]+)\/collaboration$/);
    if (roomMatch && method === 'GET') {
      const task = state.tasks.find((item) => item.id === decodeURIComponent(roomMatch[1]));
      if (!task) return json({ detail: 'Task not found' }, 404);
      if (task.id === 'task-child' && state.delayNextChildRoom && !state.delayedChildRoomStarted) {
        state.delayedChildRoomStarted = true;
        await new Promise((resolve) => { state.releaseDelayedChildRoom = resolve; });
      }
      return json(makeRoom(task));
    }

    const messageMatch = path.match(/\/agent-tasks\/([^/]+)\/messages$/);
    if (messageMatch && method === 'POST') {
      const payload = request.postDataJSON();
      state.feed.push({
        kind: 'message',
        actor: 'researcher',
        actor_label: 'الباحث',
        content: payload.content,
        created_at: '2026-12-29T03:01:00Z',
      });
      return json({ saved: true }, 201);
    }

    const decisionMatch = path.match(/\/agent-tasks\/([^/]+)\/reviews\/([^/]+)\/decision$/);
    if (decisionMatch && method === 'POST') {
      const payload = request.postDataJSON();
      state.currentDecision = {
        decision: payload.decision,
        rationale: payload.rationale,
        created_at: '2026-12-29T03:01:30Z',
      };
      return json(state.currentDecision, 201);
    }

    const externalMatch = path.match(/\/agent-tasks\/([^/]+)\/external-responses$/);
    if (externalMatch && method === 'POST') {
      const payload = request.postDataJSON();
      state.externalResponses.push(payload);
      state.feed.push({
        kind: 'external_agent_response',
        actor: 'external_agent',
        actor_label: `${payload.provider} · ${payload.agent_name}`,
        content: payload.content,
        created_at: '2026-12-29T03:01:15Z',
        metadata: {
          provider: payload.provider,
          agent_name: payload.agent_name,
          model: payload.model,
          role: payload.role,
          sources: payload.sources,
          identity_status: 'user_declared_unverified',
          content_trust: 'untrusted_external_input',
          provider_api_called: false,
        },
      });
      return json({ status: 'saved', provider_api_called: false }, 201);
    }

    const handoffMatch = path.match(/\/agent-tasks\/([^/]+)\/handoff$/);
    if (handoffMatch && method === 'POST') {
      const payload = request.postDataJSON();
      state.handoffBodies.push(payload);
      state.handoffAttempts += 1;
      if (!state.handoffChild) {
        state.handoffChild = {
          id: 'task-child',
          objective: payload.objective,
          task_type: 'general_research',
          status: 'queued',
          created_at: '2026-12-29T03:02:00Z',
        };
        // Model the ambiguous outcome: the server commits the child task and
        // audit event, but the first response is lost before the client receives it.
        state.tasks = [state.handoffChild, ...state.tasks];
        state.feed.push({
          kind: 'handoff',
          actor: 'researcher',
          actor_label: 'الباحث',
          content: payload.objective,
          created_at: '2026-12-29T03:02:00Z',
          metadata: { child_task_id: state.handoffChild.id, handoff_status: 'queued_not_executed' },
        });
      }
      if (state.handoffAttempts === 1) {
        return route.abort('failed');
      }
      const child = state.handoffChild;
      return json({
        parent_task_id: decodeURIComponent(handoffMatch[1]),
        task: child,
        handoff_status: 'queued_not_executed',
        worker_execution: 'not_confirmed',
      }, 202);
    }

    if (path.includes('/agent-tasks/')) return json({ detail: 'Unexpected endpoint in browser test' }, 404);
    return json([]);
  });

  await page.addInitScript(() => {
    localStorage.setItem('research-os-session', JSON.stringify({
      token: 'browser-test-token',
      user: { id: 9001, username: 'browser-test', email: 'browser-test@example.invalid' },
    }));
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'غرفة التعاون' }).click();
  await expect(page.getByRole('heading', { name: 'غرفة التعاون البحثي' }).first()).toBeVisible();

  await page.getByPlaceholder('اكتب سؤال البحث أو المهمة الأولى...').fill('اختبار سير غرفة التعاون');
  await page.getByRole('button', { name: 'بدء جلسة بحث' }).click();
  await expect(page.getByText('اختبار سير غرفة التعاون').first()).toBeVisible();

  await page.locator('#collab-message').fill('هذه رسالة اختبار واجهة محفوظة في سجل المهمة.');
  await page.getByRole('button', { name: 'حفظ الرسالة' }).click();
  await expect(page.getByText('هذه رسالة اختبار واجهة محفوظة في سجل المهمة.')).toBeVisible();

  await page.getByRole('button', { name: 'تجهيز ونسخ تكليف الوكيل الخارجي' }).click();
  await expect(page.locator('.collab-external-import textarea[readonly]')).toBeVisible();
  await page.getByLabel('المنصة').selectOption('Claude');
  await page.getByLabel('اسم الوكيل').fill('Claude reviewer');
  await page.getByLabel('النموذج (اختياري)').fill('Claude test model');
  await page.getByLabel('دور الوكيل').selectOption('adversarial_review');
  const importedText = '<script>window.__externalInjected = true</script>النتيجة لا تبرر التعميم خارج مجتمع الدراسة.';
  await page.getByPlaceholder('الصق التقرير كاملاً هنا...').fill(importedText);
  await page.getByPlaceholder('DOI أو رابط أو وصف مرجعي؛ لن يجري النظام جلبها أو التحقق منها تلقائياً.')
    .fill('10.1234/example.2026\nhttps://example.org/study');
  await page.getByRole('button', { name: 'استيراد الرد إلى غرفة التعاون' }).click();
  await expect(page.getByText(importedText)).toBeVisible();
  expect(await page.evaluate(() => window.__externalInjected)).toBeUndefined();
  await expect(page.getByText('10.1234/example.2026')).toBeVisible();
  await expect(page.getByText('Claude · Claude reviewer · غير متحقق')).toBeVisible();
  expect(state.externalResponses[0].provider).toBe('Claude');
  expect(state.externalResponses[0].role).toBe('adversarial_review');
  expect(state.externalResponses[0].sources).toHaveLength(2);

  await page.getByPlaceholder('اكتب مبررات القرار (20 حرفاً على الأقل)...')
    .fill('أوافق إجرائياً بعد التحقق من حدود المراجعة.');
  await page.getByRole('button', { name: 'حفظ قرار الباحث' }).click();
  await expect(page.getByText('آخر قرار للباحث: طلب مراجعة جديدة')).toBeVisible();

  const objective = 'تحقق من استقرار تسليم المهمة بعد إعادة تحميل الصفحة';
  await page.getByPlaceholder('حدد ما ينبغي على المنسق/المراجع فحصه في الجولة التالية...').fill(objective);
  await page.getByRole('button', { name: 'إنشاء مهمة متابعة' }).click();
  await expect.poll(() => state.handoffAttempts).toBe(1);
  expect(state.handoffBodies[0].idempotency_key).toBeTruthy();
  await expect(page.getByRole('alert')).toBeVisible();

  // On reload, the newest child is initially selected. Hold its response,
  // select the parent, then release the stale response and ensure it is ignored.
  state.delayNextChildRoom = true;
  await page.reload();
  await page.getByRole('button', { name: 'غرفة التعاون' }).click();
  await expect.poll(() => state.delayedChildRoomStarted).toBe(true);
  await page.locator('.collab-task').filter({ hasText: 'اختبار سير غرفة التعاون' }).click();
  await expect(page.locator('.collab-session-head h3')).toHaveText('اختبار سير غرفة التعاون');
  state.releaseDelayedChildRoom?.();
  await page.waitForTimeout(150);
  await expect(page.locator('.collab-session-head h3')).toHaveText('اختبار سير غرفة التعاون');

  await page.getByPlaceholder('حدد ما ينبغي على المنسق/المراجع فحصه في الجولة التالية...').fill(objective);
  await page.getByRole('button', { name: 'إنشاء مهمة متابعة' }).click();
  await expect.poll(() => state.handoffAttempts).toBe(2);
  expect(state.handoffBodies[1].idempotency_key).toBe(state.handoffBodies[0].idempotency_key);
  await expect(page.getByText('تم إنشاء مهمة متابعة في قائمة الانتظار. لم يُثبت تنفيذ العامل لها بعد.')).toBeVisible();
  await expect(page.getByText('task-child').first()).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  const dimensions = await page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    content: document.documentElement.scrollWidth,
  }));
  expect(dimensions.content).toBeLessThanOrEqual(dimensions.viewport);
});
