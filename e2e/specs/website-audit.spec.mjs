/** Root-only real API/retained B2 observations. Read-only browser; no response mocks. */
import { test, expect, chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { createReadOnlyPolicy } from '../lib/read-only.mjs';

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu;
const digest = value => createHash('sha256').update(value).digest('hex');

test('retained audit GET keeps exact observation provenance and explicit partial criteria', async () => {
  test.skip(process.env.ITEAM_E2E_WCM_AUDIT !== '1', 'Dedicated Root-owned B3 read-only lab only.');
  const campaign = process.env.AUDIT_LAB_CAMPAIGN_ID || '';
  const nonce = process.env.ITEAM_WCM_B3_DISPOSABLE || '';
  const fixture = process.env.AUDIT_LAB_FIXTURE_NONCE || '';
  const sourceDigest = process.env.AUDIT_LAB_SOURCE_DIGEST || '', sourceSha = process.env.AUDIT_LAB_SOURCE_SHA || '';
  if (process.env.ITEAM_E2E_ISOLATED !== '1' || process.env.ITEAM_E2E_STORAGE_STATE || !uuid.test(campaign)
    || !/^[0-9a-f]{32}$/u.test(nonce) || !/^[0-9a-f]{32}$/u.test(fixture)
    || !/^[0-9a-f]{64}$/u.test(sourceDigest) || !/^[0-9a-f]{40}$/u.test(sourceSha)) throw Error('EXACT_DISPOSABLE_AUDIT_SCOPE_REQUIRED');
  let front, api;
  try { front = new URL(process.env.ITEAM_E2E_FRONTEND_URL || ''); api = new URL(process.env.ITEAM_E2E_API_URL || ''); }
  catch { throw Error('EXACT_LOOPBACK_URLS_REQUIRED'); }
  for (const url of [front, api]) {
    if (url.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(url.hostname) || !url.port || Number(url.port) < 1024
      || ['3000', '8000'].includes(url.port) || url.username || url.password || url.search || url.hash) throw Error('ISOLATED_LOOPBACK_PORT_REQUIRED');
  }
  if (front.origin === api.origin || front.pathname !== '/' || api.pathname.replace(/\/$/u, '') !== '/api/v1') throw Error('EXACT_FRONTEND_API_ROOT_REQUIRED');
  const email = process.env.AUDIT_LAB_EMAIL || '', password = process.env.AUDIT_LAB_PASSWORD || '';
  if (email !== `wcm-b2-${fixture.slice(0, 12)}@example.com` || password.length < 24) throw Error('EXACT_SYNTHETIC_B2_SOURCE_LOGIN_REQUIRED');
  const sourceEvidence = process.env.AUDIT_LAB_SOURCE_EVIDENCE_SHA256 || '';
  let approvedObservations;
  try { approvedObservations = JSON.parse(process.env.AUDIT_LAB_OBSERVATIONS_JSON || ''); }
  catch { throw Error('EXACT_ACCEPTED_B2_OBSERVATION_REFS_REQUIRED'); }
  if (!/^[0-9a-f]{64}$/u.test(sourceEvidence) || !Array.isArray(approvedObservations) || approvedObservations.length < 1 || approvedObservations.length > 100
    || !approvedObservations.every(row => row && uuid.test(row.id) && /^[0-9a-f]{64}$/u.test(row.observation_hash))
    || new Set(approvedObservations.map(row => row.id)).size !== approvedObservations.length) throw Error('EXACT_ACCEPTED_B2_OBSERVATION_REFS_REQUIRED');
  const approved = new Map(approvedObservations.map(row => [row.id, row.observation_hash]));
  const outputRoot = process.env.ITEAM_E2E_OUTPUT;
  if (!outputRoot) throw Error('NEW_EXPLICIT_EVIDENCE_DIRECTORY_REQUIRED');
  await fs.mkdir(outputRoot, { recursive: true });
  const output = path.join(outputRoot, 'audit'); await fs.mkdir(output, { recursive: false });
  const report = { status: 'FAIL', source_sha: sourceSha, source_digest: sourceDigest, source_evidence_sha256: sourceEvidence,
    scope: 'ROOT_OWNED_RETAINED_B2_OBSERVATIONS_READONLY', source_fixture: 'REAL_B2_OBSERVATIONS_NOT_RESEEDED_BY_AUDIT',
    api_response_mocks: 0, real_model_calls: 0, cms_calls: 0, business_mutations: 0,
    password_or_cookies_or_storage_saved: false, trace_har_created: false, checks: [], screenshots: [], blocked: [], page_errors: [], responses: [] };
  const browser = await chromium.launch({ headless: true,
    ...(process.env.AUDIT_LAB_CHROMIUM ? { executablePath: process.env.AUDIT_LAB_CHROMIUM } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block', acceptDownloads: false });
  const policy = createReadOnlyPolicy({ frontendURL: front.href, apiURL: api.href, allowLogin: true });
  let loginClosed = false;
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    if (loginClosed && url.pathname === '/api/v1/auth/login' || !policy.classify(request.url(), request.method())) {
      report.blocked.push({ method: request.method(), path: '[redacted]' }); await route.abort('blockedbyclient'); return;
    }
    await route.continue();
  });
  await context.routeWebSocket('**/*', async socket => { report.blocked.push({ method: 'WEBSOCKET' }); await socket.close({ code: 1008, reason: 'Read-only lab' }); });
  context.on('response', response => {
    const url = new URL(response.url()), request = response.request();
    if (url.origin === api.origin) report.responses.push({ path: url.pathname, method: request.method(), status: response.status() });
    if (url.origin === api.origin && url.pathname === '/api/v1/auth/login' && request.method() === 'POST' && response.status() === 200) loginClosed = true;
  });
  const page = await context.newPage(); page.on('pageerror', () => report.page_errors.push('UNHANDLED_PAGE_ERROR'));
  const auditPath = `/api/v1/campaigns/${campaign}/website-audit`;
  const get = async suffix => {
    const url = suffix === '/health' ? api.origin + suffix : api.href.replace(/\/$/u, '') + suffix;
    if (!policy.explain(url, 'GET').allowed) throw Error('READ_API_NOT_ALLOWLISTED');
    const result = await page.evaluate(async target => { const response = await fetch(target, { credentials: 'include' }); return { http: response.status, body: await response.json() }; }, url);
    expect(result.http).toBe(200); return result.body;
  };
  try {
    await page.goto(front.origin, { waitUntil: 'domcontentloaded' }); await page.waitForURL(url => url.pathname === '/login');
    await page.getByLabel('Email', { exact: true }).fill(email); await page.getByLabel('Пароль', { exact: true }).fill(password);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await page.getByRole('heading', { name: 'Маркетинг под контролем', exact: true }).waitFor();
    expect((await get('/health')).build_sha).toBe(sourceSha);
    const authenticatedStart = report.responses.length;
    const opening = page.waitForResponse(response => new URL(response.url()).pathname === auditPath && response.request().method() === 'GET');
    await page.goto(`${front.origin}/campaigns/${campaign}/studio`, { waitUntil: 'domcontentloaded' });
    const initialResponse = await opening; expect(initialResponse.status()).toBe(200);
    const initial = await initialResponse.json();
    expect(initial.criteria).toEqual({ topics: [], max_observation_age_seconds: null });
    expect(initial.complete_inventory).toBe(false); expect(initial.scope).toBe('STORED_PARTIAL_AUDIT');
    const panel = page.getByRole('region', { name: 'Аудит сохранённых материалов сайта', exact: true });
    const apply = panel.getByRole('button', { name: 'Применить условия и перечитать', exact: true });
    await expect(apply).toBeEnabled(); await expect(panel.getByRole('article')).toHaveCount(initial.entries.length);
    await expect(panel).toContainText('Выборка всегда частичная.');
    await expect(panel).toContainText('Смысловые повторы, полнота тем и фактическое устаревание не оценены.');
    expect(initial.entries.some(row => row.assessment_state === 'AS_OBSERVED')).toBe(true);
    for (const row of initial.entries.filter(value => value.assessment_state === 'AS_OBSERVED')) expect(approved.get(row.observation_ref?.id)).toBe(row.observation_ref?.observation_hash);
    const count = report.responses.filter(row => row.path === auditPath).length;
    await panel.getByRole('textbox').fill('measured\nb3-unobserved-fixture-phrase');
    await panel.getByRole('spinbutton').fill('3600');
    await expect(panel).toContainText('Условия изменены. Примените их для нового чтения.');
    await get('/health'); // Complete a browser round trip; editing must not dispatch another audit read.
    expect(report.responses.filter(row => row.path === auditPath)).toHaveLength(count);
    const appliedResponsePromise = page.waitForResponse(response => {
      const url = new URL(response.url()); return url.pathname === auditPath && url.searchParams.get('max_observation_age_seconds') === '3600' && response.request().method() === 'GET';
    });
    await apply.click(); const appliedResponse = await appliedResponsePromise; expect(appliedResponse.status()).toBe(200);
    const applied = await appliedResponse.json(); await expect(apply).toBeEnabled();
    expect(applied.criteria).toEqual({ topics: ['measured', 'b3-unobserved-fixture-phrase'], max_observation_age_seconds: 3600 });
    await expect(panel.getByRole('region', { name: 'Применённые условия аудита', exact: true })).toContainText('Порог возраста наблюдения: 3600 с.');
    const bindings = [];
    for (const row of applied.entries) {
      if (row.assessment_state === 'AS_OBSERVED') expect(approved.get(row.observation_ref?.id)).toBe(row.observation_ref?.observation_hash);
      const card = panel.getByRole('article', { name: `Аудит материала: ${row.title ?? 'Без заголовка'}`, exact: true });
      await expect(card).toBeVisible(); await expect(card.getByRole('button')).toHaveCount(0);
      const details = card.getByText('Источники аудита и контрольные суммы', { exact: true }); await details.click();
      const actual = JSON.parse(await details.locator('..').locator('pre').textContent());
      const expected = { source: row.source_ref, preparation: row.preparation_ref, receipt: row.receipt_ref, observation: row.observation_ref, text_sha256: row.text_sha256, links: row.links };
      expect(actual).toEqual(expected); await details.click();
      bindings.push({ entry_key: row.entry_key, ...expected, age_review: row.age_review });
      expect(row.can_update).toBe(false); expect(row.can_restore).toBe(false);
      for (const link of row.links) expect(link.current_reachability).toBe('NOT_OBSERVED');
    }
    for (const finding of applied.topic_coverage.topics) {
      const region = panel.getByRole('region', { name: 'Буквальное покрытие заданных фраз', exact: true });
      await expect(region).toContainText(finding.phrase);
      await expect(region).toContainText(finding.status === 'PHRASE_OBSERVED' ? 'фраза встречена в выбранных сохранённых текстах' : finding.status === 'NOT_ASSESSED' ? 'не оценено' : 'фраза не встречена в частичной выборке сохранённых текстов');
    }
    for (const [name, viewport] of [['desktop', { width: 1440, height: 1100 }], ['mobile', { width: 390, height: 844 }]]) {
      await page.setViewportSize(viewport);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      const file = `website-audit-${name}.png`; await panel.screenshot({ path: path.join(output, file) });
      report.screenshots.push({ file, sha256: digest(await fs.readFile(path.join(output, file))), viewport });
    }
    expect(report.blocked).toEqual([]); expect(report.page_errors).toEqual([]);
    expect(report.responses.slice(authenticatedStart).filter(row => !['GET', 'HEAD', 'OPTIONS'].includes(row.method) || row.status >= 400)).toEqual([]);
    report.source_bindings = bindings; report.criteria = applied.criteria; report.duplicates = applied.duplicates; report.topic_coverage = applied.topic_coverage;
    report.checks.push('normal_form_login', 'exact_api_build_and_source_digest', 'opening_get_without_implicit_criteria', 'edits_do_not_dispatch', 'explicit_criteria_get', 'real_retained_b2_observation_refs', 'exact_api_dom_provenance', 'truthful_partial_literal_age_labels', 'no_business_mutations_or_source_refresh', 'desktop_mobile_no_overflow');
    report.status = 'PASS';
  } catch { report.failure = 'SAFE_AUDIT_BROWSER_EXPECTATION_FAILED'; throw Error(report.failure); }
  finally {
    await context.close(); await browser.close(); report.browser_context_closed = true;
    await fs.writeFile(path.join(output, 'website-audit.json'), JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
  }
});
