import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseURL = process.env.RESEARCH_OS_E2E_URL || 'http://127.0.0.1:5173';
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 1365, height: 900 } });
const page = await context.newPage();
const tasks = new Map();
const events = new Map();
const handoffs = new Map();
const handoffKeys = [];
let handoffAttempts = 0;
let childSequence = 0;
let currentDecision = null;
let delayNextChildRoom = false;
let releaseDelayedChildRoom;
const delayedChildRoom = new Promise((resolve) => { releaseDelayedChildRoom = resolve; });
const parentObjective = 'اختبار غرفة التعاون البحثي';
const messageText = 'ملاحظة الباحث: افحص حدود الاستنتاج.';
const handoffObjective = 'تحقق من عدم تكرار التسليم بعد إعادة تحميل الصفحة.';

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

await page.route('**/api/**', async (route) => {
  const request = route.request();
  const url = new URL(request.url());
  const path = url.pathname;
  const method = request.method();

  if (method === 'GET' && path === '/api/agent-tasks') {
    return json(route, 200, [...tasks.values()].sort((a, b) => b.created_at.localeCompare(a.created_at)));
  }

  if (method === 'POST' && path === '/api/agent-tasks') {
    const body = request.postDataJSON();
    const task = {
      id: 'parent-task',
      objective: body.objective,
      agent_id: 'research_orchestrator',
      task_type: body.task_type,
      status: 'queued',
      created_at: '2026-12-29T03:00:00Z',
    };
    tasks.set(task.id, task);
    events.set(task.id, []);
    return json(route, 202, task);
  }

  const collaborationMatch = path.match(/^\/api\/agent-tasks\/([^/]+)\/collaboration$/);
  if (method === 'GET' && collaborationMatch) {
    const taskId = decodeURIComponent(collaborationMatch[1]);
    if (taskId === 'child-task-1' && delayNextChildRoom) {
      delayNextChildRoom = false;
      await delayedChildRoom;
    }
    const task = tasks.get(taskId);
    if (!task) return json(route, 404, { detail: 'Task not found' });
    const feed = [
      {
        kind: 'task', actor: 'user', actor_label: 'الباحث',
        content: task.objective, created_at: task.created_at, sequence: 0, metadata: {},
      },
      ...(events.get(taskId) || []),
    ];
    return json(route, 200, {
      task,
      participants: [
        { id: 'user', label: 'الباحث', kind: 'human' },
        { id: 'research_orchestrator', label: 'السراج · منسق البحث', kind: 'agent' },
        { id: 'methodological_reviewer', label: 'سند · المراجع المنهجي', kind: 'agent' },
        { id: 'adversarial_reviewer', label: 'سند · المراجع النقدي', kind: 'agent' },
        { id: 'system', label: 'سجل النظام', kind: 'system' },
      ],
      feed,
      review_runs: taskId === 'parent-task' ? [{
        id: 'review-1',
        attempt_number: 1,
        status: 'completed',
        workflow_version: 'test-v1',
        arbitration: { status: 'ready_for_human_review', model_relationship: 'same_provider_model' },
        current_decision: currentDecision,
        checkpoints: [{
          role: 'methodological_reviewer', output_text: 'مراجعة منهجية تجريبية.',
          created_at: '2026-12-29T03:01:00Z', sequence: 1,
          provider: 'fake', model: 'fake-model', status: 'completed',
        }],
      }] : [],
      collaboration_limits: {
        workflow: 'sequential_role_review',
        independent_model_corroboration: false,
        semantic_agreement: 'not_assessed',
        scientific_truth_assessment: 'not_performed',
      },
    });
  }

  const messageMatch = path.match(/^\/api\/agent-tasks\/([^/]+)\/messages$/);
  if (method === 'POST' && messageMatch) {
    const taskId = decodeURIComponent(messageMatch[1]);
    const body = request.postDataJSON();
    const event = {
      kind: 'message', actor: 'user', actor_label: 'الباحث', content: body.content,
      created_at: '2026-12-29T03:02:00Z', sequence: 0, metadata: {},
    };
    events.get(taskId).push(event);
    return json(route, 201, { event_type: 'collaboration_message', metadata: { content: body.content } });
  }

  const decisionMatch = path.match(/^\/api\/agent-tasks\/([^/]+)\/reviews\/([^/]+)\/decision$/);
  if (method === 'POST' && decisionMatch) {
    const body = request.postDataJSON();
    currentDecision = {
      decision: body.decision,
      rationale: body.rationale,
      created_at: '2026-12-29T03:03:00Z',
    };
    return json(route, 201, currentDecision);
  }

  const handoffMatch = path.match(/^\/api\/agent-tasks\/([^/]+)\/handoff$/);
  if (method === 'POST' && handoffMatch) {
    const parentId = decodeURIComponent(handoffMatch[1]);
    const body = request.postDataJSON();
    handoffAttempts += 1;
    handoffKeys.push(body.idempotency_key);
    let child = handoffs.get(body.idempotency_key);
    if (!child) {
      childSequence += 1;
      child = {
        id: `child-task-${childSequence}`,
        objective: body.objective,
        agent_id: 'research_orchestrator',
        task_type: 'general_research',
        status: 'queued',
        created_at: `2026-12-29T03:0${4 + childSequence}:00Z`,
      };
      handoffs.set(body.idempotency_key, child);
      tasks.set(child.id, child);
      events.set(child.id, []);
      events.get(parentId).push({
        kind: 'handoff', actor: 'user', actor_label: 'الباحث',
        content: 'collaboration_handoff', created_at: '2026-12-29T03:04:00Z',
        sequence: 0, metadata: { child_task_id: child.id, handoff_status: 'queued_not_executed' },
      });
    }
    if (handoffAttempts === 1) {
      // Simulate the server committing the handoff but the response timing out.
      return json(route, 504, { detail: 'انتهت مهلة الاتصال بعد قبول التسليم' });
    }
    return json(route, 202, {
      parent_task_id: parentId,
      task: child,
      handoff_status: 'queued_not_executed',
      worker_execution: 'not_confirmed',
    });
  }

  return json(route, 404, { detail: `Unhandled test API route: ${method} ${path}` });
});

const pageErrors = [];
page.on('pageerror', (error) => pageErrors.push(error.message));

try {
  await page.goto(`${baseURL}/e2e/collaboration-room.html`);
  await page.getByRole('heading', { name: 'غرفة التعاون البحثي' }).waitFor();

  await page.getByPlaceholder('اكتب سؤال البحث أو المهمة الأولى...').fill(parentObjective);
  await page.getByRole('button', { name: 'بدء جلسة بحث' }).click();
  await page.getByText(parentObjective, { exact: true }).first().waitFor();

  await page.getByLabel('رسالة الباحث').fill(messageText);
  await page.getByRole('button', { name: 'حفظ الرسالة' }).click();
  await page.getByText(messageText, { exact: true }).waitFor();

  await page.getByPlaceholder('اكتب مبررات القرار (20 حرفاً على الأقل)...')
    .fill('أوافق إجرائياً بعد التحقق من حدود المراجعة.');
  await page.getByRole('button', { name: 'حفظ قرار الباحث' }).click();
  await page.getByText('آخر قرار للباحث: طلب مراجعة جديدة').waitFor();

  await page.getByPlaceholder('حدد ما ينبغي على المنسق/المراجع فحصه في الجولة التالية...')
    .fill(handoffObjective);
  await page.getByRole('button', { name: 'إنشاء مهمة متابعة' }).click();
  await page.getByText('انتهت مهلة الاتصال بعد قبول التسليم').waitFor();

  // Hold the initial (newest child task) room response so it arrives only
  // after the researcher selects the original parent task.
  delayNextChildRoom = true;
  await page.reload();
  await page.getByRole('heading', { name: 'غرفة التعاون البحثي' }).waitFor();
  await page.locator('.collab-task').filter({ hasText: parentObjective }).click();
  await page.locator('.collab-session-head h3').getByText(parentObjective, { exact: true }).waitFor();
  releaseDelayedChildRoom();
  await page.waitForTimeout(100);
  assert.equal(
    await page.locator('.collab-session-head h3').innerText(),
    parentObjective,
    'A delayed response for the previously selected child task must not replace the parent room.',
  );
  await page.getByPlaceholder('حدد ما ينبغي على المنسق/المراجع فحصه في الجولة التالية...')
    .fill(handoffObjective);
  await page.getByRole('button', { name: 'إنشاء مهمة متابعة' }).click();
  try {
    await page.getByText('تم إنشاء مهمة متابعة في قائمة الانتظار').waitFor({ timeout: 5000 });
  } catch (error) {
    const visibleText = await page.locator('body').innerText();
    throw new Error(`Retry did not complete. Visible page text:\\n${visibleText}\\nOriginal error: ${error.message}`);
  }

  assert.equal(handoffAttempts, 2, 'The retry should be attempted exactly once after the simulated timeout.');
  assert.equal(new Set(handoffKeys).size, 1, 'The idempotency key must survive a page reload.');
  assert.equal([...tasks.keys()].filter((id) => id.startsWith('child-task-')).length, 1,
    'A retry after reload must not create a duplicate child task.');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(150);
  const layout = await page.evaluate(() => ({
    viewportWidth: window.innerWidth,
    documentWidth: document.documentElement.scrollWidth,
  }));
  assert.ok(layout.documentWidth <= layout.viewportWidth,
    `Mobile layout overflows horizontally: ${JSON.stringify(layout)}`);
  assert.deepEqual(pageErrors, [], `Browser runtime errors: ${pageErrors.join('; ')}`);

  process.stdout.write('PASS: browser collaboration flow, message persistence UI, human decision, reload-safe handoff idempotency, and mobile overflow check.\n');
} finally {
  await context.close();
  await browser.close();
}
