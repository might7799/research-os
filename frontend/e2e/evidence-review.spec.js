import { expect, test } from '@playwright/test';

test('researcher can verify a unique source quote and record an authenticated relevance review', async ({ page }) => {
  const state = { attachments: [], review: null, reviewRequest: null };
  const source = {
    source_id: 'test-source-1',
    title: 'Delayed retention intervention study',
    authors: ['A. Researcher'],
    year: 2026,
    doi: '10.1234/delayed-retention',
    url: 'https://example.org/delayed-retention',
    source: 'Test fixture',
    abstract: 'The intervention improved delayed retention scores.',
  };
  const claim = { id: 11, claim_text: 'The intervention improves delayed retention.', status: 'draft', evidence: [] };
  const evidence = {
    id: 22,
    source_title: source.title,
    year: source.year,
    evidence_type: 'full_text',
    relation: 'supporting',
    excerpt: 'The intervention improved delayed retention scores.',
    confidence: null,
  };

  await page.addInitScript(() => {
    localStorage.setItem('research-os-session', JSON.stringify({
      token: 'browser-test-token',
      user: { username: 'browser-reviewer', email: 'reviewer@example.org' },
    }));
  });

  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

    if (path === '/api/search-history' && method === 'GET') return json([]);
    if (path === '/api/ai/sessions' && method === 'GET') return json([{ id: 5, title: 'Test session' }]);
    if (path === '/api/ai/sessions/5' && method === 'GET') return json({ session: { id: 5 }, messages: [] });
    if (path === '/api/search' && method === 'GET') return json({ results: [source] });
    if (path === '/api/claims' && method === 'POST') return json(claim, 201);
    if (path === '/api/evidence' && method === 'POST') return json(evidence, 201);
    if (path === '/api/claims/11/evidence' && method === 'POST') {
      return json({ ...claim, evidence: [evidence] }, 200);
    }
    if (path === '/api/attachments' && method === 'GET') {
      return json(url.searchParams.get('scope_type') === 'evidence' ? state.attachments : []);
    }
    if (path === '/api/attachments' && method === 'POST') {
      const attachment = {
        id: 33, scope_type: 'evidence', scope_id: 22, filename: 'source.txt',
        mime_type: 'text/plain', size_bytes: 68, sha256: 'attachment-sha256-fixture',
      };
      state.attachments = [attachment];
      return json(attachment, 201);
    }
    if (path === '/api/attachments/33/verify-excerpt' && method === 'POST') {
      return json({
        verification_id: 44,
        verified_at: '2026-12-29T18:00:00Z',
        source_text_truncated: false,
        page: null,
        verification: {
          status: 'exact_match',
          method: 'literal_substring',
          occurrence_count: 1,
          exact_offsets: [12],
          source_sha256: 'extracted-text-sha256-fixture',
          excerpt_sha256: 'excerpt-sha256-fixture',
        },
      });
    }
    if (path === '/api/claims/11/evidence/22/relevance-reviews' && method === 'POST') {
      state.reviewRequest = request.postDataJSON();
      state.review = {
        id: 55, reviewer_user_id: 7, reviewer_identity: 'authenticated_user_request',
        relation: state.reviewRequest.relation, rationale: state.reviewRequest.rationale,
        created_at: '2026-12-29T18:01:00Z', exact_offsets: [12],
        source_authenticated: false, scientific_validity: 'not_determined',
        claim_truth: 'not_determined', automatic_relation_inference: false,
      };
      return json(state.review, 201);
    }
    if (path === '/api/claims/11/evidence/22/relevance-reviews' && method === 'GET') {
      return json(state.review ? [state.review] : []);
    }
    return json({ detail: `Unhandled test API route: ${method} ${path}` }, 404);
  });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await page.getByPlaceholder('ابحث عن موضوع علمي أو عنوان دراسة...').fill('delayed retention');
  await page.locator('.search-panel button').click();
  await page.getByRole('button', { name: 'إنشاء ادعاء' }).first().click();
  await page.getByPlaceholder('اكتب الادعاء البحثي...').fill('The intervention improves delayed retention.');
  await page.locator('.evidence-form button.primary').click();

  await page.getByPlaceholder('أدخل المقتطف الذي يستند إليه هذا الدليل...').fill(evidence.excerpt);
  await page.getByLabel('نوع الدليل').selectOption('full_text');
  await page.getByLabel('علاقة الدليل بالادعاء').selectOption('supporting');
  await page.locator('.evidence-form button.primary').click();

  const sourceInput = page.locator('.evidence-item input[type="file"]');
  await sourceInput.setInputFiles({ name: 'source.txt', mimeType: 'text/plain', buffer: Buffer.from(evidence.excerpt) });
  await expect(page.getByText('source.txt')).toBeVisible();
  await page.getByRole('button', { name: 'التحقق من الاقتباس' }).click();
  await expect(page.getByText('نتيجة فحص الاقتباس: مطابقة حرفية واحدة')).toBeVisible();

  await page.getByLabel('العلاقة التي يراها الباحث').selectOption('contradicts');
  await page.getByPlaceholder('اشرح لماذا يرتبط هذا المقتطف بالادعاء بهذه العلاقة...')
    .fill('The quoted outcome conflicts with the broad wording of the claim and limits its generalization.');
  await page.getByRole('button', { name: 'تسجيل المراجعة البشرية' }).click();
  await expect(page.locator('.attachment-review-history').getByText('يناقض الادعاء')).toBeVisible();
  await expect(page.locator('.attachment-review-history').getByText('مراجع موثق بحساب المستخدم #7')).toBeVisible();
  await expect(page.locator('.evidence-meta').getByText('يدعم الادعاء')).toBeVisible();
  expect(state.reviewRequest.relation).toBe('contradicts');
  expect(state.reviewRequest.attachment_id).toBe(33);

  await page.getByRole('button', { name: 'عرض سجل المراجعات البشرية' }).click();
  await expect(page.locator('.attachment-review-history').getByText('يناقض الادعاء')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});