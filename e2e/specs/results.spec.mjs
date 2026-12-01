import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { installReadOnlyGuard, createReadOnlyPolicy } from '../lib/read-only.mjs';

const frontendURL = process.env.ITEAM_E2E_FRONTEND_URL || 'http://localhost:3000';
const apiURL = process.env.ITEAM_E2E_API_URL || 'http://localhost:8000/api/v1';
const isolated = process.env.ITEAM_E2E_ISOLATED === '1';
const campaignId = process.env.ITEAM_E2E_CAMPAIGN_ID || '96ff146e-50ae-4168-8cd7-ca111a3517c5';
const output = process.env.ITEAM_E2E_OUTPUT || path.resolve('test-results');
const metricLabels = { views: 'Просмотры', impressions: 'Показы', reactions: 'Реакции', likes: 'Лайки', comments: 'Комментарии', shares: 'Репосты', clicks: 'Клики', subscribers: 'Подписчики' };
const textValue = value => value == null ? 'Нет данных' : String(value);
const performancePath = `/api/v1/campaigns/${campaignId}/performance`;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

test('real browser: Results metrics, evidence, KPI, filters and analytics', async ({ browser }, testInfo) => {
  if (!uuid.test(campaignId)) throw new Error('CAMPAIGN_UUID_REQUIRED');
  const front = new URL(frontendURL);
  const api = new URL(apiURL);
  if (!['localhost', '127.0.0.1'].includes(front.hostname) || !['localhost', '127.0.0.1'].includes(api.hostname)) throw new Error('LOCAL_TEST_ORIGINS_REQUIRED');
  if (isolated && (front.port === '3000' || api.port === '8000')) throw new Error('ISOLATED_TARGET_MUST_NOT_BE_PRODUCTION');
  if (!process.env.ITEAM_E2E_STORAGE_STATE || process.env.ITEAM_E2E_EMAIL || process.env.ITEAM_E2E_PASSWORD) throw new Error('TEST_REQUIRES_NORMAL_LOGIN_STATE_WITHOUT_CREDENTIALS_IN_RUNNER');
  const options = { viewport: { width: 1440, height: 1000 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block' };
  options.storageState = process.env.ITEAM_E2E_STORAGE_STATE;
  const context = await browser.newContext(options);
  context.setDefaultTimeout(20000);
  context.setDefaultNavigationTimeout(45000);
  const guard = await installReadOnlyGuard(context, { frontendURL, apiURL, allowLogin: false });
  const policy = createReadOnlyPolicy({ frontendURL, apiURL });
  const page = await context.newPage();
  const pageErrors = [];
  page.on('pageerror', () => pageErrors.push('UNHANDLED_PAGE_ERROR'));
  const report = { target: isolated ? 'isolated-candidate' : 'production-readonly', status: 'RUNNING', normal_authentication: true, browser: browser.version(), candidate_sha: process.env.ITEAM_E2E_CANDIDATE_SHA || null, campaign_id: campaignId, checks: [], screenshots: [], forbidden_requests: guard.blocked, errors: pageErrors };
  await fs.mkdir(output, { recursive: true });
  const check = (name, details = {}) => report.checks.push({ name, status: 'PASS', ...details });
  const saveShot = async (name, locator) => {
    const file = path.join(output, `${name}.png`);
    if (locator) await locator.screenshot({ path: file });
    else await page.screenshot({ path: file, fullPage: true, mask: [page.locator('.dashboard-user')] });
    report.screenshots.push(path.basename(file));
  };
  const apiGet = async relative => {
    const url = `${apiURL.replace(/\/$/, '')}${relative}`;
    const allowed = policy.classify(url, 'GET');
    if (!allowed) throw new Error('API_READ_OUTSIDE_ALLOWLIST');
    const response = await context.request.get(url);
    expect(response.status(), `GET ${new URL(url).pathname}`).toBe(200);
    return response.json();
  };
  const waitPerformance = () => page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.origin === api.origin && url.pathname === performancePath && response.request().method() === 'GET' && response.status() === 200;
  });
  const verifyKpiCards = async performance => {
    const goals = page.locator('#goals');
    for (const kpi of performance.kpis || []) {
      const period = await page.evaluate(row => `Период: ${new Date(row.period_start).toLocaleString()} — ${new Date(row.period_end).toLocaleString()}`, kpi);
      const target = `Цель: ${kpi.comparison === 'GTE' ? '≥' : '≤'} ${kpi.target_value} · Факт:`;
      const matching = goals.locator('article').filter({ has: page.getByRole('heading', { name: `${kpi.metric} · ${kpi.channel || 'Все каналы'}`, exact: true }) }).filter({ hasText: period }).filter({ hasText: target });
      await expect(matching.first()).toBeVisible();
      // Identical configurations can legitimately have different IDs. Every
      // matching card must still show the same deterministic observation.
      for (const card of await matching.all()) {
        await expect.poll(async () => (await card.locator('p').first().innerText()).split('· Факт: ')[1]?.trim()).toBe(textValue(kpi.observed_value));
        await expect(card).toContainText(`Покрытие: ${kpi.observed_publication_count}/${kpi.eligible_publication_count}`);
        await expect(card.getByText(kpi.target_met == null ? 'недостаточно данных' : kpi.target_met ? 'достигнута' : 'не достигнута', { exact: true })).toBeVisible();
      }
    }
  };
  const verifyRows = async performance => {
    const table = page.getByRole('table', { name: 'Эффективность публикаций' });
    await expect(table).toBeVisible();
    const headers = await table.locator('thead th').allTextContents();
    const rows = table.locator('tbody tr');
    await expect(rows).toHaveCount(performance.publications.length);
    let zero = 0, missing = 0;
    for (const [index, pub] of performance.publications.entries()) {
      const row = rows.nth(index);
      await expect(row.locator(`td[title="${pub.content_version_id}"]`)).toHaveCount(1);
      await expect(row.locator('td').nth(1)).toHaveText(pub.channel);
      const anchor = row.locator('td').first().locator('a');
      await expect(anchor).toHaveAttribute('href', new RegExp(`/content/${pub.content_item_id}(#publication)?$`));
      if (isolated) await expect(anchor).toHaveAttribute('title', pub.publication_id);
      for (const [field, label] of Object.entries(metricLabels)) {
        const col = headers.indexOf(label);
        if (col < 0) { if (isolated) throw new Error(`METRIC_COLUMN_MISSING_${field}`); continue; }
        const value = pub[field] ?? pub.metrics?.[field] ?? null;
        await expect(row.locator('td').nth(col)).toHaveText(textValue(value));
        if (value === 0) zero++;
        if (value == null) missing++;
      }
      const source = headers.indexOf('Источник');
      await expect(row.locator('td').nth(source)).toContainText(pub.source || pub.metrics?.source || 'Нет данных');
      await expect(row.locator('td').nth(headers.indexOf('Время наблюдения'))).toHaveText(pub.observed_at || pub.metrics?.observed_at || 'Нет данных');
    }
    const results = page.locator('#results');
    const cards = results.locator('.metric-card');
    for (const [label, expected] of [['Опубликовано', performance.total_published], ['С метриками', performance.with_metrics], ['Просмотры', performance.totals.views], ['Лайки', performance.totals.likes]]) {
      const card = cards.filter({ has: page.getByText(label, { exact: true }) });
      await expect(card).toHaveCount(1);
      await expect(card.locator('strong')).toHaveText(textValue(expected));
    }
    await verifyKpiCards(performance);
    return { table, headers, zero, missing };
  };
  try {
    await test.step('Normal authorization and JavaScript dashboard', async () => {
      await page.goto(`${frontendURL}/`, { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { name: 'Маркетинг под контролем', exact: true })).toBeVisible();
      const user = await apiGet('/auth/me');
      expect(user.is_active).toBe(true);
      check('normal_authenticated_dashboard_after_javascript', { role: user.role });
      await saveShot('dashboard-after-javascript');
    });
    let performance;
    await test.step('Publication metrics rendered from the actual browser response', async () => {
      const promise = waitPerformance();
      await page.goto(`${frontendURL}/campaigns/${campaignId}/performance`, { waitUntil: 'domcontentloaded' });
      performance = await (await promise).json();
      const rows = await verifyRows(performance);
      expect(rows.zero).toBeGreaterThan(0); expect(rows.missing).toBeGreaterThan(0);
      expect(new Set(performance.publications.map(row => row.channel))).toEqual(new Set(['VK', 'TELEGRAM']));
      if (!isolated) {
        for (const channel of ['VK', 'TELEGRAM']) expect(performance.publications.some(row => row.channel === channel && row.metrics?.source === 'PROVIDER')).toBe(true);
      }
      report.performance = performance;
      report.visible_metric_columns = rows.headers;
      check('rendered_publication_version_bindings_metrics_source_and_time', { publications: performance.total_published, with_metrics: performance.with_metrics, measured_zero_cells: rows.zero, missing_cells: rows.missing });
      await saveShot('results-metrics-and-kpi');
      await rows.table.evaluate(table => { table.parentElement.scrollLeft = table.parentElement.scrollWidth; });
      await saveShot('results-source-and-observed-time', rows.table);
      await rows.table.evaluate(table => { table.parentElement.scrollLeft = 0; });
    });
    await test.step('Independent KPI arithmetic in each configured period and channel', async () => {
      for (const kpi of performance.kpis || []) {
        const query = new URLSearchParams({ from: kpi.period_start, to: kpi.period_end });
        if (kpi.channel) query.set('channel', kpi.channel);
        const evidence = await apiGet(`/campaigns/${campaignId}/performance?${query}`);
        const fields = kpi.metric === 'CTR' ? ['clicks', 'impressions'] : kpi.metric === 'ENGAGEMENT_RATE' ? ['reactions', 'comments', 'shares', 'impressions'] : [kpi.metric.toLowerCase()];
        const complete = evidence.publications.filter(row => fields.every(field => row[field] != null) && (fields.length === 1 || row.impressions > 0));
        const expected = !complete.length ? null : fields.length === 1 ? complete.reduce((sum, row) => sum + row[fields[0]], 0) : complete.reduce((sum, row) => sum + fields.slice(0, -1).reduce((n, field) => n + row[field], 0), 0) / complete.reduce((sum, row) => sum + row.impressions, 0);
        expect(kpi.observed_publication_count).toBe(complete.length);
        expect(kpi.eligible_publication_count).toBe(evidence.publications.length);
        if (expected == null) expect(kpi.observed_value).toBeNull();
        else expect(Number(kpi.observed_value)).toBeCloseTo(expected, 9);
      }
      check('kpi_values_and_coverage_from_own_periods', { count: performance.kpis?.length || 0 });
    });
    const filters = page.getByRole('form', { name: 'Фильтры результатов' });
    if (isolated) {
      await test.step('VK/Telegram filters, empty period, invalid bounds and stable KPI scope', async () => {
        await expect(filters).toBeVisible();
        for (const channel of ['VK', 'TELEGRAM']) {
          await page.getByRole('combobox', { name: 'Канал результатов', exact: true }).selectOption(channel);
          const promise = waitPerformance();
          await page.getByRole('button', { name: 'Применить фильтры', exact: true }).click();
          const filtered = await (await promise).json();
          expect(filtered.publications.length).toBeGreaterThan(0);
          expect(filtered.publications.every(row => row.channel === channel)).toBe(true);
          expect(filtered.kpis).toEqual(performance.kpis);
          await verifyRows(filtered);
          await saveShot(`results-filter-${channel.toLowerCase()}`);
        }
        await page.getByLabel('Публикации с (местное время)', { exact: true }).fill('2020-01-01T00:00');
        await page.getByLabel('Публикации по (местное время)', { exact: true }).fill('2020-01-02T00:00');
        const promise = waitPerformance();
        await page.getByRole('button', { name: 'Применить фильтры', exact: true }).click();
        const empty = await (await promise).json();
        expect(empty.total_published).toBe(0); expect(Object.values(empty.totals).every(value => value === null)).toBe(true);
        await verifyRows(empty);
        await saveShot('results-empty-period');
        await page.getByLabel('Публикации с (местное время)', { exact: true }).fill('2020-01-03T00:00');
        await expect(page.getByRole('button', { name: 'Применить фильтры', exact: true })).toBeDisabled();
        await expect(filters.getByRole('alert')).toContainText('Начало периода');
        check('candidate_channel_period_invalid_filters_and_independent_kpi_scope');
        const fresh = waitPerformance();
        await page.reload({ waitUntil: 'domcontentloaded' });
        await verifyRows(await (await fresh).json());
      });
      await test.step('Saved reports, accepted recommendations and experiment results', async () => {
        const analyses = await apiGet(`/campaigns/${campaignId}/performance-analysis`);
        const generated = analyses.filter(row => row.generated_at && row.summary);
        expect(generated.length).toBeGreaterThanOrEqual(3);
        for (const analysis of generated) {
          const card = page.locator(`#analysis-${analysis.id}`);
          await expect(card).toContainText(analysis.summary);
          for (const recommendation of analysis.recommendations) await expect(card).toContainText(`Рекомендация: ${recommendation.recommendation}`);
        }
        const proposals = await apiGet(`/campaigns/${campaignId}/optimization-proposals`);
        expect(proposals.length).toBeGreaterThan(0);
        const acceptedIds = new Set(generated.filter(row => row.status === 'ACCEPTED').map(row => row.id));
        const proposal = proposals.find(row => acceptedIds.has(row.feedback_analysis_id) && row.actions?.length);
        expect(proposal).toBeTruthy();
        const action = proposal.actions[0];
        const actionCard = page.locator(`#action-${action.id}`);
        await expect(actionCard).toContainText(action.reason);
        await actionCard.getByRole('button', { name: 'Почему предложено?', exact: true }).click();
        await expect(actionCard.getByRole('region', { name: 'Почему предложено изменение' })).toBeVisible();
        await expect(actionCard.getByRole('heading', { name: 'Исходная рекомендация', exact: true })).toBeVisible();
        const experiments = await apiGet(`/campaigns/${campaignId}/experiments`);
        const completed = experiments.filter(row => row.status === 'COMPLETED');
        expect(completed.length).toBeGreaterThan(0);
        for (const experiment of completed) {
          const card = page.locator(`#experiment-${experiment.id}`);
          await expect(card).toContainText('Статус: Завершён');
          await expect(card).toContainText(experiment.result_summary);
          for (const link of experiment.publications) await expect(card).toContainText(link.content_version_id);
        }
        report.analysis_ids = generated.map(row => row.id);
        report.experiment_ids = completed.map(row => row.id);
        await saveShot('real-ai-analysis-recommendations-experiments');
        check('saved_ai_reports_recommendations_and_completed_experiment_visible');
        const plans = await apiGet(`/campaigns/${campaignId}/publication-plans`);
        expect(plans.some(plan => plan.status === 'WAITING_APPROVAL' && plan.feedback_analysis_id)).toBe(true);
        await page.goto(`${frontendURL}/campaigns/${campaignId}/plan`, { waitUntil: 'domcontentloaded' });
        await expect(page.getByText('Точная версия источника:', { exact: false }).first()).toBeVisible();
        await saveShot('real-plan-correction-waiting-approval');
        check('stored_plan_correction_visible_with_exact_source_version');
      });
    } else {
      report.candidate_features_not_yet_deployed = { filters: await filters.count() === 0, missing_columns: ['Лайки', 'Подписчики'].filter(label => !report.visible_metric_columns.includes(label)) };
      check('working_release_existing_results_browser_acceptance');
    }
    expect(guard.blocked).toEqual([]);
    expect(pageErrors).toEqual([]);
    report.status = 'PASS';
    await fs.writeFile(path.join(output, 'rendered-page-text.txt'), await page.locator('body').innerText());
  } catch (error) {
    report.status = 'FAIL';
    let message = error instanceof Error ? error.message : 'BROWSER_ACCEPTANCE_FAILED';
    for (const secret of [process.env.ITEAM_E2E_PASSWORD, process.env.ITEAM_E2E_EMAIL]) if (secret) message = message.replaceAll(secret, '[REDACTED]');
    report.error = message;
    if (!page.url().includes('/login')) await saveShot('failure-after-authentication').catch(() => {});
    throw new Error(message);
  } finally {
    report.forbidden_requests = guard.blocked;
    report.http_diagnostics = guard.responses;
    await fs.writeFile(path.join(output, 'browser-acceptance.json'), JSON.stringify(report, null, 2));
    await context.close();
  }
});
