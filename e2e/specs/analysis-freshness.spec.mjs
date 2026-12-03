/** One explicitly unconsented write in a separate disposable campaign only. */
import { test, expect } from '@playwright/test';
import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';

const isolated = process.env.ITEAM_E2E_ISOLATED === '1';
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const sha256 = value => createHash('sha256').update(value, 'utf8').digest('hex');

test('isolated freshness: stale source -> separate blocked interpretation without paid consent', async ({ browser }) => {
  test.skip(!isolated, 'Mutation regression is forbidden in production-readonly acceptance.');
  const campaignId = process.env.ITEAM_E2E_FRESHNESS_CAMPAIGN_ID;
  const sourceId = process.env.ITEAM_E2E_FRESHNESS_ANALYSIS_ID;
  if (!uuid.test(campaignId || '') || !uuid.test(sourceId || '')) throw new Error('ISOLATED_FRESHNESS_FIXTURE_IDS_REQUIRED');
  const front = new URL(process.env.ITEAM_E2E_FRONTEND_URL || '');
  const api = new URL(process.env.ITEAM_E2E_API_URL || '');
  for (const url of [front, api]) {
    if (url.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(url.hostname)
      || !url.port || ['3000', '8000', '80', '443'].includes(url.port)
      || Number(url.port) < 1024 || url.username || url.password || url.search || url.hash) {
      throw new Error('ISOLATED_NONPRODUCTION_LOOPBACK_ORIGINS_REQUIRED');
    }
  }
  if (front.origin === api.origin || front.pathname !== '/' || api.pathname.replace(/\/$/, '') !== '/api/v1') throw new Error('ISOLATED_FRESHNESS_DISTINCT_FRONTEND_AND_API_REQUIRED');
  if (!process.env.ITEAM_E2E_STORAGE_STATE || process.env.ITEAM_E2E_EMAIL || process.env.ITEAM_E2E_PASSWORD) throw new Error('NORMAL_AUTH_STATE_WITHOUT_CREDENTIALS_REQUIRED');

  const output = process.env.ITEAM_E2E_OUTPUT || path.resolve('test-results');
  const prefix = '/api/v1';
  const campaignPath = `${prefix}/campaigns/${campaignId}`;
  const reanalysisPath = `${prefix}/feedback-analysis/${sourceId}/reanalyze`;
  const allowedReads = new Set([
    `${prefix}/auth/me`, `${prefix}/auth/capabilities`, `${prefix}/agents`, `${prefix}/campaigns`,
    `${prefix}/publications/delivery-status`, `${prefix}/system/status`, `${prefix}/system/runtime`,
    campaignPath,
    ...['workspace', 'feedback', 'feedback-analysis', 'performance-analysis', 'publication-plans', 'performance', 'performance/wordpress', 'kpis', 'experiments', 'optimization-proposals'].map(part => `${campaignPath}/${part}`),
    `${prefix}/publications/campaign/${campaignId}`, `${prefix}/publications/campaign/${campaignId}/calendar`,
    `${prefix}/feedback-analysis/${sourceId}`,
  ]);
  const scopedLists = new Set(['tasks', 'content', 'activities', 'agent-runs'].map(part => `${prefix}/${part}`));
  let expectedPayload;
  let preparationArmed = false;
  let preparationCount = 0;
  let allowedMutationCount = 0;
  const blocked = [];
  const pageErrors = [];
  const report = {
    status: 'FAIL', target: 'isolated-candidate-only', campaign_id: campaignId, source_analysis_id: sourceId,
    candidate_sha: process.env.ITEAM_E2E_CANDIDATE_SHA || null,
    normal_authentication: true, model_requests: 0, paid_consent_submitted: false,
    external_publications: 0, api_response_mocks: 0, checks: [], screenshots: [], forbidden_requests: blocked,
    scope: 'Deterministic real API/UI; no workers or scheduler started by CI wrapper.',
  };
  const context = await browser.newContext({
    storageState: process.env.ITEAM_E2E_STORAGE_STATE,
    viewport: { width: 1440, height: 1000 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block',
  });
  context.setDefaultTimeout(20000);
  context.setDefaultNavigationTimeout(45000);

  const readAllowed = url => allowedReads.has(url.pathname)
    || (scopedLists.has(url.pathname) && url.searchParams.get('campaign_id') === campaignId)
    || (url.pathname === `${prefix}/approvals` && url.searchParams.get('object_id') === campaignId && url.searchParams.get('object_type') === 'CAMPAIGN_STRATEGY');
  const safeURL = raw => {
    try {
      const url = new URL(raw);
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || /[%\\]/u.test(url.pathname)) return null;
      return url;
    } catch { return null; }
  };
  await context.route('**/*', async route => {
    const request = route.request();
    const url = safeURL(request.url());
    const method = request.method();
    let allowed = false;
    if (url?.origin === api.origin && url.pathname.startsWith(`${prefix}/`)) {
      if (['GET', 'HEAD', 'OPTIONS'].includes(method) && readAllowed(url)) allowed = true;
      if (url.pathname === reanalysisPath && !url.search && preparationArmed) {
        if (method === 'OPTIONS') allowed = true;
        else if (method === 'POST' && preparationCount === 0) {
          let payload;
          try { payload = request.postDataJSON(); } catch { /* Deny invalid JSON. */ }
          // Exact comparison forbids a paid flag, a hidden budget, or extra fields.
          if (payload && JSON.stringify(Object.keys(payload).sort()) === JSON.stringify(Object.keys(expectedPayload).sort())
            && Object.entries(expectedPayload).every(([key, value]) => payload[key] === value)) {
            allowed = true;
            preparationCount += 1;
            allowedMutationCount += 1;
          }
        }
      }
    } else if (url?.origin === front.origin && ['GET', 'HEAD'].includes(method)
      && !url.pathname.startsWith('/api/')) {
      // Static assets and page prefetches are reads on this disposable frontend.
      allowed = true;
    }
    if (!allowed) {
      if (blocked.length < 50) blocked.push({ method: ['GET', 'HEAD', 'OPTIONS', 'POST', 'PATCH', 'PUT', 'DELETE'].includes(method) ? method : 'OTHER', path: url && [front.origin, api.origin].includes(url.origin) && /^[a-zA-Z0-9/_-]{1,240}$/.test(url.pathname) ? url.pathname : '[redacted]', reason: url && [front.origin, api.origin].includes(url.origin) ? 'OUTSIDE_EXACT_ALLOWLIST' : 'EXTERNAL_OR_INVALID_ORIGIN' });
      await route.abort('blockedbyclient');
      return;
    }
    await route.continue();
  });
  if (typeof context.routeWebSocket === 'function') {
    await context.routeWebSocket('**/*', async socket => {
      blocked.push({ method: 'WEBSOCKET', reason: 'WEBSOCKET_FORBIDDEN' });
      await socket.close({ code: 1008, reason: 'Isolated freshness fence' });
    });
  }
  const page = await context.newPage();
  page.on('pageerror', () => pageErrors.push('UNHANDLED_PAGE_ERROR'));
  const check = (name, details = {}) => report.checks.push({ name, status: 'PASS', ...details });
  const get = async relative => {
    const url = new URL(`${prefix}${relative}`, api.origin);
    if (!readAllowed(url)) throw new Error('FRESHNESS_API_READ_OUTSIDE_ALLOWLIST');
    // Browser fetch uses the normal login cookie and the same routing fence;
    // No separate HTTP client can bypass the mutation/origin restrictions.
    const response = await page.evaluate(async url => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 20000);
      try {
        const answer = await fetch(url, { method: 'GET', credentials: 'include', mode: 'cors', cache: 'no-store', redirect: 'error', signal: controller.signal });
        return { status: answer.status, data: answer.status === 200 ? await answer.json() : null };
      } catch { return { status: 0, data: null }; }
      finally { clearTimeout(timer); }
    }, url.href);
    if (response.status !== 200) throw new Error('FRESHNESS_API_READ_FAILED');
    return response.data;
  };

  await fs.mkdir(output, { recursive: true });
  try {
    await page.goto(`${front.origin}/campaigns/${campaignId}/performance`, { waitUntil: 'domcontentloaded' });
    const sourceCard = page.locator(`#analysis-${sourceId}`);
    await expect(sourceCard).toBeVisible();
    await expect(sourceCard.getByRole('status', { name: 'Актуальность отчёта' })).toContainText('Контекст изменился');
    await expect(sourceCard).toContainText('Изменилась маркетинговая цель.');
    const before = await get(`/feedback-analysis/${sourceId}`);
    expect(before.status).toBe('DRAFT');
    expect(before.generated_at).toBeTruthy();
    expect(before.freshness.status).toBe('CONTEXT_CHANGED');
    expect(before.freshness.reanalysis_allowed).toBe(true);
    expect(before.freshness.reasons.map(row => row.code)).toContain('GOAL_CHANGED');
    const oldSnapshotBytes = JSON.stringify(before.input_snapshot);
    const oldSnapshotHash = sha256(oldSnapshotBytes);
    const oldIdentity = { status: before.status, reviewed_at: before.reviewed_at, reviewed_by_user_id: before.reviewed_by_user_id, evidence_fingerprint: before.evidence_fingerprint, analysis_context_digest: before.analysis_context_digest, input_snapshot_digest: before.input_snapshot_digest, task_id: before.task_id, agent_run_id: before.agent_run_id };
    const runsBefore = await get(`/agent-runs?campaign_id=${campaignId}`);
    expect(runsBefore).toEqual([]);
    check('stale_goal_explanation_on_real_frozen_source');

    await sourceCard.getByRole('button', { name: 'Подготовить повторный анализ', exact: true }).click();
    const consent = sourceCard.getByRole('checkbox', { name: /Разрешаю до 2 платных запросов/ });
    await expect(consent).not.toBeChecked();
    expect(preparationCount).toBe(0);
    expectedPayload = {
      confirm_reanalysis: true,
      expected_context_digest: before.freshness.current_context_digest,
      expected_evidence_fingerprint: before.freshness.current_evidence_fingerprint,
      authorize_model_requests: false,
    };
    preparationArmed = true;
    const preparedResponse = page.waitForResponse(response => {
      const url = safeURL(response.url());
      return url?.origin === api.origin && url.pathname === reanalysisPath && response.request().method() === 'POST';
    });
    await sourceCard.getByRole('button', { name: 'Подтвердить подготовку', exact: true }).click();
    const preparedHTTP = await preparedResponse;
    preparationArmed = false;
    expect(preparedHTTP.status()).toBe(202);
    const prepared = await preparedHTTP.json();
    expect(preparationCount).toBe(1);
    expect(prepared.id).not.toBe(sourceId);
    expect(prepared.campaign_id).toBe(campaignId);
    expect(prepared.parent_analysis_id).toBe(sourceId);
    expect(prepared.status).toBe('DRAFT');
    expect(prepared.generated_at).toBeNull();
    expect(prepared.freshness.status).toBe('CURRENT');
    expect(prepared.model_request_limit).toBeNull();
    expect(prepared.model_requests_used).toBe(0);
    expect(prepared.model_requests_authorized_at).toBeNull();
    expect(prepared.model_requests_authorized_by_user_id).toBeNull();
    expect(prepared.agent_run_id).toBeNull();
    expect(uuid.test(prepared.task_id)).toBe(true);
    allowedReads.add(`${prefix}/tasks/${prepared.task_id}`);
    allowedReads.add(`${prefix}/feedback-analysis/${prepared.id}`);
    const childCard = page.locator(`#analysis-${prepared.id}`);
    await expect(childCard).toBeVisible();
    await expect(childCard.getByRole('status', { name: 'Актуальность отчёта' }).getByText('Актуален', { exact: true })).toBeVisible();
    await expect(childCard.getByRole('button', { name: 'Рассмотреть запуск модели', exact: true })).toBeVisible();
    await expect(childCard).toContainText('Выполнение заблокировано до согласия инициатора на расходы.');
    const childTask = await get(`/tasks/${prepared.task_id}`);
    expect(childTask.status).toBe('BLOCKED');
    expect(childTask.started_at).toBeNull();
    expect(childTask.input_data.analysis_id).toBe(prepared.id);
    const runsAfter = await get(`/agent-runs?campaign_id=${campaignId}`);
    expect(runsAfter).toEqual([]);
    check('unchecked_default_creates_current_child_with_blocked_task_and_zero_runs', { new_analysis_id: prepared.id, new_task_id: prepared.task_id });

    // Open the cost dialog to prove the NULL-budget child is recoverable in UI,
    // but never check its paid control or submit any second mutation.
    await childCard.getByRole('button', { name: 'Рассмотреть запуск модели', exact: true }).click();
    await expect(childCard.getByRole('checkbox', { name: /Разрешаю до 2 платных запросов/ })).not.toBeChecked();
    await expect(childCard.getByRole('button', { name: 'Подтвердить подготовку', exact: true })).toBeDisabled();
    await childCard.getByRole('button', { name: 'Отмена', exact: true }).click();
    expect(allowedMutationCount).toBe(1);
    check('paid_consent_visible_but_never_checked_or_submitted');

    const after = await get(`/feedback-analysis/${sourceId}`);
    expect(JSON.stringify(after.input_snapshot)).toBe(oldSnapshotBytes);
    expect(sha256(JSON.stringify(after.input_snapshot))).toBe(oldSnapshotHash);
    expect({ status: after.status, reviewed_at: after.reviewed_at, reviewed_by_user_id: after.reviewed_by_user_id, evidence_fingerprint: after.evidence_fingerprint, analysis_context_digest: after.analysis_context_digest, input_snapshot_digest: after.input_snapshot_digest, task_id: after.task_id, agent_run_id: after.agent_run_id }).toEqual(oldIdentity);
    const allAnalyses = await get(`/campaigns/${campaignId}/feedback-analysis`);
    expect(allAnalyses.map(row => row.id).sort()).toEqual([sourceId, prepared.id].sort());
    expect(blocked).toEqual([]);
    expect(pageErrors).toEqual([]);
    const screenshot = 'analysis-freshness-no-paid-consent.png';
    // Capture only synthetic report cards; the authenticated shell/user is absent.
    await page.locator('#analyses').screenshot({ path: path.join(output, screenshot) });
    report.screenshots.push(screenshot);
    report.new_task_status = childTask.status;
    report.new_analysis_id = prepared.id;
    report.old_snapshot_unchanged = true;
    report.old_snapshot_sha256_before = oldSnapshotHash;
    report.old_snapshot_sha256_after = sha256(JSON.stringify(after.input_snapshot));
    report.old_status_before = before.status;
    report.old_status_after = after.status;
    report.new_model_request_limit = prepared.model_request_limit;
    report.new_model_requests_used = prepared.model_requests_used;
    report.agent_runs_before = runsBefore.length;
    report.agent_runs_after = runsAfter.length;
    report.allowed_mutations = allowedMutationCount;
    report.status = 'PASS';
    check('original_snapshot_bytes_digests_status_and_provenance_unchanged');
  } catch {
    // Do not emit SDK call logs, storage state, cookies or whole API responses.
    report.error = 'ISOLATED_ANALYSIS_FRESHNESS_ACCEPTANCE_FAILED';
    throw new Error(report.error);
  } finally {
    report.forbidden_requests = blocked;
    report.page_errors = pageErrors;
    await fs.writeFile(path.join(output, 'analysis-freshness.json'), JSON.stringify(report, null, 2));
    await context.close();
  }
});
