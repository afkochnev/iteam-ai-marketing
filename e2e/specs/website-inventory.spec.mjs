/** Actual isolated API + ordinary login; no stored cookies, mocks or business mutations. */
import { test, expect, chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { createReadOnlyPolicy } from '../lib/read-only.mjs';

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu;
const digest = value => createHash('sha256').update(value).digest('hex');

test('stored website inventory preserves exact provenance and truthful partial observations', async () => {
  test.skip(process.env.ITEAM_E2E_WCM_INVENTORY !== '1', 'Dedicated nonce-owned inventory lab opt-in only.');
  if (process.env.ITEAM_E2E_ISOLATED !== '1') throw Error('EXPLICIT_DISPOSABLE_INVENTORY_LAB_REQUIRED');
  const campaign = process.env.INVENTORY_LAB_CAMPAIGN_ID || '';
  const nonce = process.env.ITEAM_WCM_B_DISPOSABLE || '';
  const sourceDigest = process.env.INVENTORY_LAB_SOURCE_DIGEST || '';
  const sourceSha = process.env.INVENTORY_LAB_SOURCE_SHA || '';
  if (!uuid.test(campaign) || !/^[0-9a-f]{32}$/u.test(nonce) || !/^[0-9a-f]{64}$/u.test(sourceDigest) || !/^[0-9a-f]{40}$/u.test(sourceSha) || process.env.ITEAM_E2E_STORAGE_STATE) throw Error('EXACT_DISPOSABLE_INVENTORY_SCOPE_REQUIRED');
  let front, api;
  try { front = new URL(process.env.ITEAM_E2E_FRONTEND_URL || ''); api = new URL(process.env.ITEAM_E2E_API_URL || ''); }
  catch { throw Error('EXACT_LOOPBACK_URLS_REQUIRED'); }
  for (const value of [front, api]) {
    if (value.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(value.hostname) || !value.port || ['3000', '8000', '80', '443'].includes(value.port) || Number(value.port) < 1024 || value.username || value.password || value.search || value.hash) throw Error('ISOLATED_LOOPBACK_PORT_REQUIRED');
  }
  if (front.origin === api.origin || front.pathname !== '/' || api.pathname.replace(/\/$/u, '') !== '/api/v1') throw Error('EXACT_FRONTEND_API_ROOT_REQUIRED');
  const email = process.env.INVENTORY_LAB_EMAIL || '', password = process.env.INVENTORY_LAB_PASSWORD || '';
  if (email !== `wcm-b-${nonce.slice(0, 12)}@example.com` || password.length < 24) throw Error('SYNTHETIC_LAB_LOGIN_REQUIRED');
  const output = process.env.ITEAM_E2E_OUTPUT || path.resolve('test-results');
  await fs.mkdir(output, { recursive: true });
  const report = { status: 'FAIL', target: 'DISPOSABLE_SYNTHETIC_ONLY', campaign_id: campaign,
    fixture_type: 'DETERMINISTIC_LOCAL_TRANSPORT_NOT_REAL_CMS_OR_MODEL',
    source_digest: sourceDigest, source_sha: sourceSha,
    api_response_mocks: 0, real_model_calls: 0, cms_http_calls: 0, business_mutations: 0,
    password_or_cookies_or_storage_saved: false, trace_har_created: false, checks: [], screenshots: [] };
  const browser = await chromium.launch({ headless: true,
    ...(process.env.INVENTORY_LAB_CHROMIUM ? { executablePath: process.env.INVENTORY_LAB_CHROMIUM } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block', acceptDownloads: false });
  context.setDefaultTimeout(30000);
  const base = createReadOnlyPolicy({ frontendURL: front.href, apiURL: api.href, allowLogin: true });
  const extra = new Set([`/api/v1/campaigns/${campaign}/website-inventory`, `/api/v1/campaigns/${campaign}/website-maintenance`, `/api/v1/campaigns/${campaign}/website-preparations`, `/api/v1/campaigns/${campaign}/website-site-snapshots`, `/api/v1/campaigns/${campaign}/studio/assets`]);
  const blocked = [], responses = [], errors = [];
  let loginClosed = false;
  const allowed = (raw, method, consume) => {
    let url; try { url = new URL(raw); } catch { return false; }
    if (loginClosed && url.pathname === '/api/v1/auth/login') return false;
    if (url.origin === api.origin && extra.has(url.pathname) && ['GET', 'HEAD', 'OPTIONS'].includes(method) && !url.username && !url.password && !/^[a-z][a-z0-9+.-]*:\/\/[^/?#]*@/iu.test(raw) && !/[\u0000-\u0020\u007f\\]/u.test(raw)) return true;
    return consume ? base.classify(raw, method) : base.explain(raw, method).allowed;
  };
  await context.route('**/*', async route => {
    const request = route.request();
    if (!allowed(request.url(), request.method(), true)) { blocked.push({ method: request.method(), path: '[redacted]' }); await route.abort('blockedbyclient'); return; }
    await route.continue();
  });
  await context.routeWebSocket('**/*', async socket => { blocked.push({ method: 'WEBSOCKET' }); await socket.close({ code: 1008, reason: 'Read-only lab' }); });
  context.on('response', response => {
    const request = response.request(), url = new URL(request.url());
    responses.push({ method: request.method(), path: url.origin === api.origin ? url.pathname : '[frontend]', status: response.status() });
    if (url.origin === api.origin && url.pathname === '/api/v1/auth/login' && request.method() === 'POST' && response.status() === 200) loginClosed = true;
  });
  const page = await context.newPage(); page.on('pageerror', () => errors.push('UNHANDLED_PAGE_ERROR'));
  const get = async suffix => {
    const url = suffix === '/health' ? api.origin + suffix : api.href.replace(/\/$/u, '') + suffix;
    if (!allowed(url, 'GET', false)) throw Error('READ_API_NOT_ALLOWLISTED');
    const value = await page.evaluate(async target => { const response = await fetch(target, { credentials: 'include' }); return { http: response.status, body: await response.json() }; }, url);
    expect(value.http).toBe(200); return value.body;
  };
  try {
    await page.goto(front.origin, { waitUntil: 'domcontentloaded' });
    await page.waitForURL(url => url.pathname === '/login');
    await page.getByLabel('Email', { exact: true }).fill(email);
    await page.getByLabel('Пароль', { exact: true }).fill(password);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await page.getByRole('heading', { name: 'Маркетинг под контролем', exact: true }).waitFor();
    expect((await get('/auth/me')).is_active).toBe(true);
    expect((await get('/health')).build_sha).toBe(sourceSha);
    const authenticatedStart = responses.length;
    const before = await get(`/campaigns/${campaign}/website-inventory`);
    expect(before.complete_inventory).toBe(false); expect(before.external_reads).toBe(0);
    const managed = before.entries.filter(row => row.mapping_state === 'MANAGED_EXACT_BRIDGE');
    const legacy = before.entries.filter(row => row.mapping_state === 'UNVERIFIED');
    expect(managed).toHaveLength(1); expect(legacy.length).toBeGreaterThan(0);
    await page.goto(`${front.origin}/campaigns/${campaign}/studio`, { waitUntil: 'domcontentloaded' });
    const panel = page.getByRole('region', { name: 'Инвентаризация материалов сайта' });
    await expect(panel).toBeVisible(); await expect(panel.getByRole('article')).toHaveCount(before.entries.length);
    await expect(panel).toContainText('Это не полный обход сайта.');
    await expect(panel).toContainText('Тело страниц и доступность ссылок: не наблюдались. Веб-метрики: не реализованы.');
    for (const row of before.entries) {
      const card = panel.getByRole('article', { name: `Материал: ${row.title}`, exact: true });
      await expect(card).toContainText(row.mapping_state === 'MANAGED_EXACT_BRIDGE' ? 'Точная связь с Writer и Studio подтверждена' : 'Источник не подтверждён — только чтение');
      await expect(card.getByRole('button')).toHaveCount(0);
      await card.locator('summary').click();
      expect(JSON.parse(await card.locator('pre').textContent())).toEqual({ source: row.source_ref, preparation: row.preparation_ref, receipt: row.receipt_ref, catalog: row.catalog_ref });
      await card.locator('summary').click();
      expect(row.can_update).toBe(false); expect(row.can_restore).toBe(false);
      for (const link of row.links) expect(link.reachability).toBe('NOT_OBSERVED');
    }
    await Promise.all([page.waitForResponse(response => new URL(response.url()).pathname === `/api/v1/campaigns/${campaign}/website-inventory`), panel.getByRole('button', { name: 'Обновить инвентаризацию', exact: true }).click()]);
    const after = await get(`/campaigns/${campaign}/website-inventory`);
    const stable = value => value.entries.map(row => ({ key: row.key, mapping_state: row.mapping_state, source_ref: row.source_ref, preparation_ref: row.preparation_ref, receipt_ref: row.receipt_ref, catalog_ref: row.catalog_ref, reasons: row.reasons, links: row.links }));
    expect(stable(after)).toEqual(stable(before));
    await expect(panel.getByRole('button', { name: 'Обновить инвентаризацию', exact: true })).toBeEnabled();
    const screenshot = path.join(output, 'website-inventory.png');
    await panel.screenshot({ path: screenshot });
    report.screenshots.push({ file: path.basename(screenshot), sha256: digest(await fs.readFile(screenshot)) });
    expect(blocked).toEqual([]); expect(errors).toEqual([]);
    expect(responses.slice(authenticatedStart).filter(row => !['GET', 'HEAD', 'OPTIONS'].includes(row.method) || row.status >= 400)).toEqual([]);
    report.checks.push('normal_form_login', 'exact_api_build_sha_and_source_digest', 'exact_managed_bridge_and_unverified_legacy', 'partial_coverage_and_unknown_body_links', 'no_update_restore_controls', 'exact_api_dom_provenance', 'get_refresh_preserves_identity', 'no_business_mutations_or_external_requests');
    report.status = 'PASS';
  } catch { report.failure = 'SAFE_INVENTORY_BROWSER_EXPECTATION_FAILED'; throw Error(report.failure); }
  finally {
    report.blocked_requests = blocked; report.page_errors = errors; report.responses = responses;
    await context.close(); await browser.close(); report.browser_context_closed = true;
    await fs.writeFile(path.join(output, 'website-inventory.json'), JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
  }
});
