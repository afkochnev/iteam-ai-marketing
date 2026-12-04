/** Explicit UI decisions in a new nonce-owned real WordPress lab. No response mocks. */
import { test, expect, chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { createMaintenanceLabPolicy } from '../lib/maintenance-lab-policy.mjs';
import { assertExpectedLoginBootstrap } from '../lib/login-bootstrap-evidence.mjs';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu;
const hash = value => createHash('sha256').update(value).digest('hex');

test('exact observation, diff, fresh approval, Worker update and historical restore', async () => {
  test.skip(process.env.ITEAM_E2E_WCM_MAINTENANCE !== '1', 'Dedicated disposable B2 real WordPress lab only.');
  test.setTimeout(360000);
  const campaign = process.env.MAINTENANCE_LAB_CAMPAIGN_ID || '';
  const placement = process.env.MAINTENANCE_LAB_PLACEMENT_ID || '';
  const originalPreparation = process.env.MAINTENANCE_LAB_ORIGINAL_PREPARATION_ID || '';
  const candidatePreparation = process.env.MAINTENANCE_LAB_CANDIDATE_PREPARATION_ID || '';
  const nonce = process.env.ITEAM_WCM_B2_DISPOSABLE || '';
  const digest = process.env.MAINTENANCE_LAB_SOURCE_DIGEST || '';
  const source = process.env.MAINTENANCE_LAB_SOURCE_SHA || '';
  if (process.env.ITEAM_E2E_ISOLATED !== '1' || process.env.ITEAM_E2E_STORAGE_STATE
    || ![campaign, placement, originalPreparation, candidatePreparation].every(value => UUID.test(value))
    || !/^[0-9a-f]{32}$/u.test(nonce) || !/^[0-9a-f]{64}$/u.test(digest) || !/^[0-9a-f]{40}$/u.test(source)) throw Error('EXACT_DISPOSABLE_MAINTENANCE_SCOPE_REQUIRED');
  let front, api;
  try { front = new URL(process.env.ITEAM_E2E_FRONTEND_URL || ''); api = new URL(process.env.ITEAM_E2E_API_URL || ''); }
  catch { throw Error('EXACT_LOOPBACK_URLS_REQUIRED'); }
  for (const url of [front, api]) {
    if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost'].includes(url.hostname) || !url.port
      || Number(url.port) < 1024 || ['3000', '8000'].includes(url.port) || url.username || url.password || url.search || url.hash) throw Error('ISOLATED_LOOPBACK_PORT_REQUIRED');
  }
  if (front.origin === api.origin || front.pathname !== '/' || api.pathname.replace(/\/$/u, '') !== '/api/v1') throw Error('EXACT_FRONTEND_API_ROOT_REQUIRED');
  const email = process.env.MAINTENANCE_LAB_EMAIL || '', password = process.env.MAINTENANCE_LAB_PASSWORD || '';
  if (email !== `wcm-b2-${nonce.slice(0, 12)}@example.com` || password.length < 24) throw Error('SYNTHETIC_LAB_LOGIN_REQUIRED');
  const outputRoot = process.env.ITEAM_E2E_OUTPUT;
  if (!outputRoot) throw Error('NEW_EXPLICIT_EVIDENCE_DIRECTORY_REQUIRED');
  // The runner creates its own report/artifact parent before the test starts.
  // Our scenario still requires an unused child and never overwrites receipts.
  await fs.mkdir(outputRoot, { recursive: true });
  const output = path.join(outputRoot, 'maintenance');
  await fs.mkdir(output, { recursive: false });
  const report = { status: 'FAIL', source_sha: source, source_digest: digest, fixture: 'OWNED_REAL_WORDPRESS_SYNTHETIC_SOURCES',
    real_model_calls: 0, working_calls: 0, api_response_mocks: 0, saved_storage_or_cookies_or_har_or_trace: false,
    decisions: [], observations: [], screenshots: [], blocked: [], page_errors: [], responses: [] };
  const browser = await chromium.launch({ headless: true,
    ...(process.env.MAINTENANCE_LAB_CHROMIUM ? { executablePath: process.env.MAINTENANCE_LAB_CHROMIUM } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, locale: 'ru-RU',
    timezoneId: 'Europe/Budapest', serviceWorkers: 'block', acceptDownloads: false });
  const policy = createMaintenanceLabPolicy({ frontendURL: front.href, apiURL: api.href, campaignId: campaign });
  await context.route('**/*', async route => {
    const request = route.request();
    if (!policy.allow(request.url(), request.method(), request.postData())) {
      report.blocked.push({ method: request.method(), path: '[redacted]' });
      await route.abort('blockedbyclient'); return;
    }
    await route.continue();
  });
  await context.routeWebSocket('**/*', async socket => { report.blocked.push({ method: 'WEBSOCKET' }); await socket.close({ code: 1008, reason: 'Isolated lab' }); });
  context.on('response', response => {
    const url = new URL(response.url()), request = response.request();
    if (url.origin === api.origin) report.responses.push({ path: url.pathname, method: request.method(), status: response.status() });
    if (url.origin === api.origin && url.pathname === '/api/v1/auth/login' && request.method() === 'POST' && response.status() === 200) policy.closeLogin();
  });
  const page = await context.newPage();
  page.on('pageerror', () => report.page_errors.push('UNHANDLED_PAGE_ERROR'));
  const get = async suffix => {
    const target = suffix === '/health' ? api.origin + suffix : api.href.replace(/\/$/u, '') + suffix;
    const result = await page.evaluate(async url => { const response = await fetch(url, { credentials: 'include' }); return { http: response.status, value: await response.json() }; }, target);
    expect(result.http).toBe(200); return result.value;
  };
  let panel;
  const ready = async () => expect(panel.getByRole('button', { name: 'Обновить состояние версий', exact: true })).toBeEnabled();
  const refresh = async () => {
    await panel.getByRole('button', { name: 'Обновить состояние версий', exact: true }).click(); await ready();
  };
  const inventory = async () => {
    const value = await get(`/campaigns/${campaign}/website-inventory`);
    const row = value.entries.find(entry => entry.receipt_ref?.placement_id === placement);
    expect(row?.mapping_state).toBe('MANAGED_EXACT_BRIDGE');
    return row;
  };
  const scope = row => ({ placement_id: placement, expected_current_version_id: row.receipt_ref.current_version_id,
    expected_current_revision_id: row.receipt_ref.current_revision_id, expected_current_hash: row.preparation_ref.studio_snapshot_hash });
  async function mutate(kind, expected, button, proposalId) {
    policy.arm(kind, expected, proposalId);
    const responsePromise = page.waitForResponse(response => response.request().method() === 'POST'
      && response.url().startsWith(api.origin + '/api/v1/') && !response.url().endsWith('/auth/login'));
    await button.click();
    const response = await responsePromise;
    expect(response.status()).toBeGreaterThanOrEqual(200); expect(response.status()).toBeLessThan(300);
    const result = await response.json(); policy.assertConsumed(); await ready(); return result;
  }
  async function capture(row) {
    await panel.getByRole('spinbutton').fill('1');
    const observed = await mutate('capture', { ...scope(row), link_limit: 1 }, panel.getByRole('button', { name: 'Прочитать текущую страницу', exact: true }));
    expect(observed.current_version_id).toBe(row.receipt_ref.current_version_id);
    expect(observed.body.hash_scheme).toBe('SHA256_UTF8_RENDERED_HTML');
    expect(hash(Buffer.from(observed.body.html, 'utf8'))).toBe(observed.body.sha256);
    expect(observed.links.filter(link => link.state === 'HTTP_OBSERVED').length).toBeLessThanOrEqual(1);
    for (const link of observed.links.filter(value => value.state === 'HTTP_OBSERVED')) expect(link.source_ref?.site_snapshot_id).toMatch(UUID);
    report.observations.push({ id: observed.id, observation_hash: observed.observation_hash, current_version_id: observed.current_version_id,
      current_revision_id: observed.current_revision_id, current_hash: observed.current_hash, body_sha256: observed.body.sha256,
      observed_at: observed.observed_at, link_states: observed.links.map(link => ({ state: link.state, reason: link.reason, source_ref: link.source_ref })) });
    return observed;
  }
  async function proposal(row, observed, mode, preparationId) {
    await panel.getByRole('combobox', { name: 'Операция', exact: true }).selectOption(mode);
    await panel.getByRole('combobox', { name: mode === 'restore' ? 'Историческая опубликованная версия' : 'Согласованная подготовленная версия', exact: true }).selectOption(preparationId);
    const prepared = await get(`/website-preparations/${preparationId}`);
    const value = await mutate('proposal', { ...scope(row), observation_id: observed.id, mode,
      candidate_preparation_id: preparationId, expected_candidate_preparation_hash: prepared.preparation_hash,
      expected_candidate_studio_hash: prepared.studio_snapshot_hash }, panel.getByRole('button', { name: 'Подготовить предложение с разницей', exact: true }));
    expect(value.status).toBe('PROPOSED'); expect(value.execution_revision_id).toBeNull();
    expect(value.diff.length).toBeGreaterThan(0);
    await expect(panel.getByRole('checkbox', { name: 'Проверил текст, оформление, ссылки и разницу именно этой версии', exact: true })).not.toBeChecked();
    await expect(panel.getByRole('button', { name: 'Согласовать эту версию', exact: true })).toBeDisabled();
    await expect(panel.getByRole('button', { name: mode === 'restore' ? 'Запросить восстановление WordPress' : 'Запросить обновление WordPress', exact: true })).toHaveCount(0);
    const sourceDetails = panel.getByText('Точная версия, согласование и история', { exact: true });
    await sourceDetails.click();
    const provenance = JSON.parse(await sourceDetails.locator('..').locator('pre').textContent());
    expect(provenance.proposal_hash).toBe(value.proposal_hash); expect(provenance.source).toEqual(value.source_ref);
    expect(provenance.candidate_source).toEqual(value.candidate_source_ref);
    await sourceDetails.click();
    return value;
  }
  async function approveAndExecute(value) {
    await panel.getByRole('checkbox', { name: 'Проверил текст, оформление, ссылки и разницу именно этой версии', exact: true }).check();
    if (value.mode === 'restore') {
      await expect(panel.getByRole('button', { name: 'Согласовать эту версию', exact: true })).toBeDisabled();
      await panel.getByRole('checkbox', { name: 'Подтверждаю восстановление этой исторической версии; текущая версия Writer может отличаться', exact: true }).check();
    }
    const approved = await mutate('approve', { expected_proposal_hash: value.proposal_hash, acknowledges_diff: true,
      acknowledges_historical_source: value.mode === 'restore' }, panel.getByRole('button', { name: 'Согласовать эту версию', exact: true }), value.id);
    expect(approved.approved_at).toBeTruthy(); expect(approved.execution_revision_id).toBeNull();
    const queued = await mutate('execute', { expected_proposal_hash: value.proposal_hash, expected_current_version_id: value.expected_current_version_id,
      expected_current_revision_id: value.expected_current_revision_id, expected_current_hash: value.expected_current_hash },
    panel.getByRole('button', { name: value.mode === 'restore' ? 'Запросить восстановление WordPress' : 'Запросить обновление WordPress', exact: true }), value.id);
    expect(queued.execution_revision_id).toMatch(UUID);
    let result;
    await expect.poll(async () => { result = await get(`/website-revision-proposals/${value.id}`); return result.execution_status; }, { timeout: 90000, intervals: [1000, 2000] }).toBe('SUCCEEDED');
    expect(result.execution_evidence.some(event => event.kind === 'PHASE_RESULT' && event.receipt?.id)).toBe(true);
    report.decisions.push({ id: result.id, mode: result.mode, proposal_hash: result.proposal_hash, observation_id: result.observation_id,
      approved_by: result.approved_by, approved_at: result.approved_at, execution_revision_id: result.execution_revision_id,
      execution_status: result.execution_status, source_ref: result.source_ref, candidate_source_ref: result.candidate_source_ref,
      candidate_preparation_id: result.candidate_preparation_id, candidate_studio_hash: result.candidate_studio_hash,
      diff_fields: result.diff.map(row => row.field), execution_evidence: result.execution_evidence });
    await refresh(); return result;
  }
  try {
    await page.goto(front.origin, { waitUntil: 'domcontentloaded' });
    await page.waitForURL(url => url.pathname === '/login');
    await page.getByLabel('Email', { exact: true }).fill(email); await page.getByLabel('Пароль', { exact: true }).fill(password);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await page.getByRole('heading', { name: 'Маркетинг под контролем', exact: true }).waitFor();
    expect((await get('/health')).build_sha).toBe(source);
    const original = await inventory();
    expect(original.preparation_ref.preparation_id).toBe(originalPreparation);
    await page.goto(`${front.origin}/campaigns/${campaign}/studio`, { waitUntil: 'domcontentloaded' });
    panel = page.getByRole('region', { name: 'Обновление и восстановление страниц сайта', exact: true });
    await expect(panel).toBeVisible(); await ready();
    expect(policy.approved).toHaveLength(0);
    const first = await capture(original), fresh = await capture(original);
    expect(fresh.id).not.toBe(first.id); expect(fresh.observation_hash).not.toBe(first.observation_hash);
    const update = await proposal(original, fresh, 'update', candidatePreparation);
    await approveAndExecute(update);
    const updated = await inventory();
    expect(updated.preparation_ref.preparation_id).toBe(candidatePreparation);
    expect(updated.receipt_ref.current_revision_id).not.toBe(original.receipt_ref.current_revision_id);
    const observedUpdated = await capture(updated);
    const restore = await proposal(updated, observedUpdated, 'restore', originalPreparation);
    expect(restore.proposal_hash).not.toBe(update.proposal_hash);
    await approveAndExecute(restore);
    const restored = await inventory();
    expect(restored.preparation_ref).toEqual(original.preparation_ref); expect(restored.source_ref).toEqual(original.source_ref);
    expect(restored.receipt_ref.current_revision_id).not.toBe(updated.receipt_ref.current_revision_id);
    const observedRestored = await capture(restored);
    const cancelled = await proposal(restored, observedRestored, 'update', candidatePreparation);
    const cancelledResult = await mutate('cancel', { expected_proposal_hash: cancelled.proposal_hash }, panel.getByRole('button', { name: 'Отменить предложение и отозвать запись', exact: true }), cancelled.id);
    expect(cancelledResult.cancelled_at).toBeTruthy(); expect(cancelledResult.execution_revision_id).toBeNull();
    for (const [name, viewport] of [['desktop', { width: 1440, height: 1100 }], ['mobile', { width: 390, height: 844 }]]) {
      await page.setViewportSize(viewport);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      const file = `website-maintenance-${name}.png`; await panel.screenshot({ path: path.join(output, file) });
      report.screenshots.push({ file, sha256: hash(await fs.readFile(path.join(output, file))), viewport });
    }
    policy.assertConsumed(); expect(policy.approved.filter(row => row.kind === 'execute')).toHaveLength(2);
    expect(report.blocked).toEqual([]); expect(report.page_errors).toEqual([]);
    report.http_bootstrap = assertExpectedLoginBootstrap(report.responses);
    report.controlled_ui_requests = policy.approved; report.cancelled_proposal = { id: cancelled.id, proposal_hash: cancelled.proposal_hash, cancelled_at: cancelledResult.cancelled_at };
    report.final_receipt = restored.receipt_ref; report.status = 'PASS';
  } catch { report.failure = 'SAFE_MAINTENANCE_BROWSER_EXPECTATION_FAILED'; throw Error(report.failure); }
  finally {
    await context.close(); await browser.close(); report.browser_context_closed = true;
    await fs.writeFile(path.join(output, 'website-maintenance.json'), JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
  }
});
