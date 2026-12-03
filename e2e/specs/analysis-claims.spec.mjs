/** Deterministic structured verification, real API reads, zero model execution. */
import { test, expect } from '@playwright/test';
import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { installReadOnlyGuard, createReadOnlyPolicy } from '../lib/read-only.mjs';
import { readOnlyBrowserGet, safeAcceptanceError } from '../lib/browser-read.mjs';

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const sha256 = value => createHash('sha256').update(value, 'utf8').digest('hex');
const statuses = { VERIFIED: 'Расчёт подтверждён', REJECTED: 'Утверждение отклонено', INSUFFICIENT_DATA: 'Недостаточно данных' };
const types = { DESCRIPTIVE: 'Описательное', CORRELATION: 'Корреляция', CAUSAL: 'Причинный эффект' };
const metrics = { VIEWS: 'Просмотры', CLICKS: 'Клики' };
const units = { COUNT: '', BOOLEAN: '', COMPARISON: '', PERCENT: '%', RATIO: 'доля', COUNT_PER_PUBLICATION: 'на публикацию' };
const valueText = value => value == null ? 'Нет данных' : String(value);
const identity = row => ({ id: row.id, status: row.status, reviewed_at: row.reviewed_at, reviewed_by_user_id: row.reviewed_by_user_id, evidence_fingerprint: row.evidence_fingerprint, analysis_context_digest: row.analysis_context_digest, input_snapshot_digest: row.input_snapshot_digest, task_id: row.task_id, agent_run_id: row.agent_run_id });
const durableRows = rows => JSON.stringify(rows.map(row => Object.fromEntries(Object.entries(row).filter(([key]) => key !== 'freshness'))));

test('isolated claims: server arithmetic, missing values, causal limits and immutable receipts', async ({ browser }) => {
  test.skip(process.env.ITEAM_E2E_ISOLATED !== '1', 'Synthetic claims acceptance is isolated only.');
  const campaignId = process.env.ITEAM_E2E_CLAIMS_CAMPAIGN_ID;
  const analysisId = process.env.ITEAM_E2E_CLAIMS_ANALYSIS_ID;
  const taskId = process.env.ITEAM_E2E_CLAIMS_TASK_ID;
  const runId = process.env.ITEAM_E2E_CLAIMS_AGENT_RUN_ID;
  const receiptId = process.env.ITEAM_E2E_CLAIMS_RECEIPT_ID;
  const expectedRawHash = process.env.ITEAM_E2E_CLAIMS_RAW_SHA256;
  if (![campaignId, analysisId, taskId, runId, receiptId].every(value => uuid.test(value || ''))
    || !/^[0-9a-f]{64}$/.test(expectedRawHash || '')) throw new Error('ISOLATED_CLAIMS_FIXTURE_IDENTITIES_REQUIRED');
  const frontendURL = process.env.ITEAM_E2E_FRONTEND_URL || '';
  const apiURL = process.env.ITEAM_E2E_API_URL || '';
  const front = new URL(frontendURL);
  const api = new URL(apiURL);
  for (const url of [front, api]) {
    if (url.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(url.hostname)
      || !url.port || ['80', '443', '3000', '8000'].includes(url.port) || Number(url.port) < 1024
      || url.username || url.password || url.search || url.hash) throw new Error('ISOLATED_CLAIMS_NONPRODUCTION_LOOPBACK_REQUIRED');
  }
  if (front.origin === api.origin || front.pathname !== '/' || api.pathname.replace(/\/$/, '') !== '/api/v1') throw new Error('ISOLATED_CLAIMS_FRONTEND_API_SCOPE_REQUIRED');
  if (!process.env.ITEAM_E2E_STORAGE_STATE || process.env.ITEAM_E2E_EMAIL || process.env.ITEAM_E2E_PASSWORD) throw new Error('NORMAL_LOGIN_STATE_WITHOUT_RUNNER_CREDENTIALS_REQUIRED');
  const output = process.env.ITEAM_E2E_OUTPUT || path.resolve('test-results');
  const context = await browser.newContext({ storageState: process.env.ITEAM_E2E_STORAGE_STATE, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block' });
  context.setDefaultTimeout(20000);
  context.setDefaultNavigationTimeout(45000);
  const guard = await installReadOnlyGuard(context, { frontendURL, apiURL, allowLogin: false });
  const policy = createReadOnlyPolicy({ frontendURL, apiURL, allowLogin: false });
  const page = await context.newPage();
  const pageErrors = [];
  page.on('pageerror', () => pageErrors.push('UNHANDLED_PAGE_ERROR'));
  const get = relative => readOnlyBrowserGet(page, policy, `${apiURL.replace(/\/$/, '')}${relative}`);
  const report = {
    status: 'FAIL', target: 'isolated-candidate-only', fixture_type: 'DETERMINISTIC_SERVER_VERIFICATION_NOT_REAL_MODEL',
    campaign_id: campaignId, analysis_id: analysisId, task_id: taskId, agent_run_id: runId,
    candidate_sha: process.env.ITEAM_E2E_CANDIDATE_SHA || null,
    normal_authentication: true, model_requests: 0, external_publications: 0, api_response_mocks: 0,
    allowed_mutations: 0, checks: [], screenshots: [], navigation_hidden_for_capture: false, forbidden_requests: guard.blocked,
  };
  const check = (name, details = {}) => report.checks.push({ name, status: 'PASS', ...details });
  await fs.mkdir(output, { recursive: true });
  try {
    await page.goto(`${front.origin}/campaigns/${campaignId}/performance`, { waitUntil: 'domcontentloaded' });
    const card = page.locator(`#analysis-${analysisId}`);
    await expect(card).toBeVisible();
    await expect(card).toContainText('не ответ реальной модели');
    await expect(card.getByRole('note')).toContainText('не проверен автоматически');
    const before = await get(`/feedback-analysis/${analysisId}`);
    expect(before.status).toBe('DRAFT');
    expect(before.reviewed_at).toBeNull();
    expect(before.reviewed_by_user_id).toBeNull();
    expect(before.task_id).toBe(taskId);
    expect(before.agent_run_id).toBe(runId);
    const frozenBytes = JSON.stringify(before.input_snapshot);
    const originalIdentity = identity(before);
    const verification = before.claim_verification;
    expect(verification.version).toBe(1);
    expect(verification.scope).toBe('STRUCTURED_CALCULATIONS_ONLY');
    expect(verification.free_prose_status).toBe('UNVERIFIED');
    expect(verification.model_response_id).toBe(receiptId);
    expect([verification.verified_count, verification.rejected_count, verification.insufficient_data_count]).toEqual([3, 4, 1]);
    const claims = Object.fromEntries(verification.claims.map(row => [row.claim_id, row]));
    expect(Object.keys(claims).sort()).toEqual(['verified_views', 'zero_clicks', 'null_clicks', 'pct_correct', 'pct_wrong', 'false_causality', 'invented_metric', 'correlation_claim'].sort());
    const region = card.getByRole('region', { name: 'Проверка утверждений', exact: true });
    await expect(region).toContainText('Расчётов подтверждено: 3');
    await expect(region).toContainText('отклонено: 4');
    await expect(region).toContainText('недостаточно данных: 1');
    const table = region.getByRole('table', { name: 'Числовые утверждения и проверка', exact: true });
    await expect(table.getByRole('columnheader', { name: 'Подпись модели — не проверена', exact: true })).toBeVisible();
    const rows = table.locator('tbody tr');
    await expect(rows).toHaveCount(8);
    for (const claim of verification.claims) {
      expect(claim.label_status).toBe('UNVERIFIED');
      const row = rows.filter({ has: page.getByText(claim.label, { exact: true }) });
      await expect(row).toHaveCount(1);
      const cells = row.locator('td');
      await expect(cells.nth(1)).toHaveText(claim.metric ? metrics[claim.metric] || claim.metric : 'Не задан');
      await expect(cells.nth(2)).toHaveText(types[claim.assertion_type]);
      await expect(cells.nth(3)).toHaveText(valueText(claim.asserted_value));
      const displayedUnit = units[claim.unit] ?? claim.unit;
      await expect(cells.nth(4)).toHaveText(`${valueText(claim.computed_value)}${claim.computed_value != null && displayedUnit ? ` ${displayedUnit}` : ''}`);
      await expect(cells.nth(5).locator('strong')).toHaveText(statuses[claim.status]);
      for (const reason of claim.reasons) await expect(cells.nth(5)).toContainText(reason.message);
      const details = row.locator('details');
      await details.locator('summary').click();
      await expect(details).toContainText(`Расчёт: ${claim.calculation_id}`);
      expect(await details.locator('li code').allTextContents()).toEqual(claim.source_ids);
      if (claim.periods.length) {
        await expect(details).toContainText('Окна наблюдения (границы включены):');
        for (const [index, period] of claim.periods.entries()) {
          const label = period.comparison_role === 'BASELINE' ? 'Базовый период' : period.comparison_role === 'CURRENT' ? 'Текущий период' : String(period.role || `Окно ${index + 1}`);
          await expect(details.getByText(`${label}: ${period.start} — ${period.end}${period.channel ? ` · ${period.channel}` : ''}`, { exact: true })).toBeVisible();
        }
      }
      await details.locator('summary').click();
    }
    report.free_prose_unverified = true;
    check('actual_api_server_metric_values_status_counts_sources_and_periods_rendered');

    expect(claims.verified_views.status).toBe('VERIFIED');
    expect(claims.verified_views.metric).toBe('VIEWS');
    expect(claims.verified_views.assertion_type).toBe('DESCRIPTIVE');
    expect(claims.verified_views.computed_value).toBe('120');
    expect(claims.zero_clicks.status).toBe('VERIFIED');
    expect(claims.zero_clicks.computed_value).toBe('0');
    expect(claims.null_clicks.status).toBe('INSUFFICIENT_DATA');
    expect(claims.null_clicks.computed_value).toBeNull();
    expect(claims.null_clicks.reasons.map(row => row.code)).toContain('NULL_VALUE');
    for (const [claim, expected] of [[claims.zero_clicks, 0], [claims.null_clicks, null]]) {
      const snapshotId = claim.source_ids.find(id => id.startsWith('metrics_snapshot:')).slice('metrics_snapshot:'.length);
      expect(before.input_snapshot.claim_metric_sources.find(row => row.id === snapshotId).clicks).toBe(expected);
    }
    expect(claims.pct_correct.status).toBe('VERIFIED');
    expect(claims.pct_correct.computed_value).toBe(String((300 - 200) / 200 * 100));
    expect(claims.pct_wrong.asserted_value).toBe('75');
    expect(claims.pct_wrong.computed_value).toBe('50');
    expect(claims.pct_wrong.status).toBe('REJECTED');
    expect(claims.pct_wrong.reasons.map(row => row.code)).toContain('VALUE_MISMATCH');
    const periods = claims.pct_correct.periods;
    expect(periods).toHaveLength(2);
    const [a, b] = periods.map(row => [Date.parse(row.start), Date.parse(row.end)]);
    expect(a[1] - a[0]).toBe(b[1] - b[0]);
    expect(a[1] - a[0]).toBeGreaterThan(0);
    expect(a[1]).toBeLessThan(b[0]);
    expect(claims.false_causality.status).toBe('REJECTED');
    expect(claims.false_causality.assertion_type).toBe('CAUSAL');
    expect(claims.false_causality.reasons.map(row => row.code)).toContain('CAUSAL_NOT_ESTABLISHED');
    expect(claims.correlation_claim.reasons.map(row => row.code)).toContain('CORRELATION_NOT_ESTABLISHED');
    expect(claims.correlation_claim.assertion_type).toBe('CORRELATION');
    expect(claims.invented_metric.status).toBe('REJECTED');
    expect(claims.invented_metric.metric).toBeNull();
    expect(claims.invented_metric.reasons.map(row => row.code)).toContain('CALCULATION_UNKNOWN');
    check('correct_arithmetic_wrong_percentage_null_zero_and_causal_limits_are_distinct');

    const runBefore = await get(`/agent-runs/${runId}`);
    expect(runBefore.request_count).toBe(0);
    expect(runBefore.model).toBe('deterministic-browser-ci-no-model');
    expect(runBefore.output_data.provider_called).toBe(false);
    const receiptsBefore = runBefore.output_data.model_response_attempts;
    expect(receiptsBefore).toHaveLength(2);
    const original = receiptsBefore.find(row => row.event_type === 'MODEL_RESPONSE');
    const rejected = receiptsBefore.find(row => row.event_type === 'RESPONSE_VALIDATION');
    expect(original.receipt_id).toBe(receiptId);
    expect(original.request_number).toBe(0);
    expect(original.analysis_id).toBe(analysisId);
    expect(original.provider_responses).toEqual([{
      output: { fixture_type: 'DETERMINISTIC_SERVER_VERIFICATION_NOT_REAL_MODEL' },
      response_id: null, usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0 },
    }]);
    expect(sha256(original.raw_response)).toBe(expectedRawHash);
    expect(rejected.receipt_id).toBe(receiptId);
    expect(rejected.status).toBe('REJECTED');
    expect(rejected.reasons.map(row => row.code)).toContain('VALUE_MISMATCH');
    expect(rejected.reasons.map(row => row.code)).toContain('CAUSAL_NOT_ESTABLISHED');
    const receiptsBytes = JSON.stringify(receiptsBefore);
    const legacyCampaign = process.env.ITEAM_E2E_CAMPAIGN_ID;
    let legacyBytes;
    if (uuid.test(legacyCampaign || '') && legacyCampaign !== campaignId) {
      legacyBytes = durableRows(await get(`/campaigns/${legacyCampaign}/feedback-analysis`));
    }
    const screenshot = 'analysis-claims-server-verification.png';
    await card.screenshot({
      path: path.join(output, screenshot),
      style: 'header.app-topbar, nav, [role="navigation"] { visibility: hidden !important; }',
    });
    report.navigation_hidden_for_capture = true;
    report.screenshots.push(screenshot);
    await region.getByRole('link', { name: 'Открыть задачу и журнал исходных ответов', exact: true }).click();
    await page.waitForURL(url => url.pathname === `/tasks/${taskId}`);
    await expect(page.getByRole('heading', { name: 'История запусков', exact: true })).toBeVisible();
    const disclosure = page.locator('details').filter({ has: page.getByText('Исходные ответы модели и причины проверки', { exact: true }) });
    await expect(disclosure).toHaveCount(1);
    await disclosure.locator('summary').click();
    expect(JSON.parse(await disclosure.locator('pre').textContent())).toEqual(receiptsBefore);
    check('task_history_discloses_original_fixture_receipt_and_rejection_reasons_as_inert_json');

    const after = await get(`/feedback-analysis/${analysisId}`);
    const runAfter = await get(`/agent-runs/${runId}`);
    expect(identity(after)).toEqual(originalIdentity);
    expect(durableRows([after])).toBe(durableRows([before]));
    expect(JSON.stringify(after.input_snapshot)).toBe(frozenBytes);
    expect(after.claim_verification).toEqual(verification);
    expect(JSON.stringify(runAfter.output_data.model_response_attempts)).toBe(receiptsBytes);
    expect(runAfter.request_count).toBe(0);
    if (legacyBytes !== undefined) expect(durableRows(await get(`/campaigns/${legacyCampaign}/feedback-analysis`))).toBe(legacyBytes);
    const task = await get(`/tasks/${taskId}`);
    expect(task.status).toBe('COMPLETED');
    expect(task.output_data.provider_calls).toBe(0);
    report.allowed_mutations = guard.responses.filter(row => !['GET', 'HEAD', 'OPTIONS'].includes(row.method)).length;
    expect(report.allowed_mutations).toBe(0);
    expect(guard.blocked).toEqual([]);
    expect(pageErrors).toEqual([]);
    report.original_raw_receipts_unchanged = true;
    report.old_report_status_and_provenance_unchanged = true;
    report.raw_response_sha256 = expectedRawHash;
    report.frozen_snapshot_sha256_before = sha256(frozenBytes);
    report.frozen_snapshot_sha256_after = sha256(JSON.stringify(after.input_snapshot));
    report.legacy_campaign_also_checked = legacyBytes !== undefined;
    report.verified_count = verification.verified_count;
    report.rejected_count = verification.rejected_count;
    report.insufficient_data_count = verification.insufficient_data_count;
    report.status = 'PASS';
    check('draft_status_review_provenance_snapshots_and_original_receipts_unchanged_after_readonly_ui');
  } catch (error) {
    report.error = safeAcceptanceError(error);
    throw new Error(report.error);
  } finally {
    report.forbidden_requests = guard.blocked;
    report.page_errors = pageErrors;
    await fs.writeFile(path.join(output, 'analysis-claims.json'), JSON.stringify(report, null, 2));
    await context.close();
  }
});
