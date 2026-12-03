/** Historical synthetic service replay, actual API and ordinary UI login. */
import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { installReadOnlyGuard, createReadOnlyPolicy } from '../lib/read-only.mjs';
import { readOnlyBrowserGet, safeAcceptanceError } from '../lib/browser-read.mjs';

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const digest = /^[0-9a-f]{64}$/;
const labels = { MET: 'Критерий выполнен', NOT_MET: 'Критерий не выполнен', INSUFFICIENT_DATA: 'Недостаточно данных' };

test('isolated experiments: frozen criteria, sufficient and insufficient observations, preserved legacy', async ({ browser }) => {
  test.skip(process.env.ITEAM_E2E_ISOLATED !== '1', 'Synthetic evaluation acceptance is isolated only.');
  const campaignId = process.env.ITEAM_E2E_EVALUATION_CAMPAIGN_ID;
  const ids = Object.fromEntries(['MET', 'NOT_MET', 'INSUFFICIENT_DATA', 'LEGACY'].map(outcome => [outcome, process.env[`ITEAM_E2E_EVALUATION_${outcome}_ID`]]));
  if (![campaignId, ...Object.values(ids)].every(value => uuid.test(value || ''))
    || new Set(Object.values(ids)).size !== 4) throw new Error('ISOLATED_EVALUATION_IDENTITIES_REQUIRED');
  const frontendURL = process.env.ITEAM_E2E_FRONTEND_URL || '';
  const apiURL = process.env.ITEAM_E2E_API_URL || '';
  const front = new URL(frontendURL);
  const api = new URL(apiURL);
  for (const url of [front, api]) {
    if (url.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(url.hostname)
      || !url.port || ['80', '443', '3000', '8000'].includes(url.port) || Number(url.port) < 1024
      || url.username || url.password || url.search || url.hash) throw new Error('ISOLATED_EVALUATION_LOOPBACK_REQUIRED');
  }
  if (front.origin === api.origin || front.pathname !== '/' || api.pathname.replace(/\/$/, '') !== '/api/v1') throw new Error('ISOLATED_EVALUATION_FRONTEND_API_SCOPE_REQUIRED');
  if (!process.env.ITEAM_E2E_STORAGE_STATE || process.env.ITEAM_E2E_EMAIL || process.env.ITEAM_E2E_PASSWORD) throw new Error('NORMAL_LOGIN_STATE_WITHOUT_RUNNER_CREDENTIALS_REQUIRED');
  const output = process.env.ITEAM_E2E_OUTPUT || path.resolve('test-results');
  const context = await browser.newContext({ storageState: process.env.ITEAM_E2E_STORAGE_STATE, viewport: { width: 1440, height: 1100 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block' });
  context.setDefaultTimeout(20000);
  context.setDefaultNavigationTimeout(45000);
  const guard = await installReadOnlyGuard(context, { frontendURL, apiURL, allowLogin: false });
  const policy = createReadOnlyPolicy({ frontendURL, apiURL, allowLogin: false });
  const page = await context.newPage();
  const pageErrors = [];
  page.on('pageerror', () => pageErrors.push('UNHANDLED_PAGE_ERROR'));
  const get = relative => readOnlyBrowserGet(page, policy, `${apiURL.replace(/\/$/, '')}${relative}`);
  const report = {
    status: 'FAIL', target: 'isolated-candidate-only', fixture_type: 'DETERMINISTIC_SERVICE_CLOCK_REPLAY_NOT_REAL_MARKETING',
    campaign_id: campaignId, experiment_ids: ids, candidate_sha: process.env.ITEAM_E2E_CANDIDATE_SHA || null,
    normal_authentication: true, model_requests: 0, external_publications: 0, api_response_mocks: 0,
    allowed_mutations: 0, checks: [], screenshots: [], navigation_hidden_for_capture: false, forbidden_requests: guard.blocked,
  };
  const check = (name, details = {}) => report.checks.push({ name, status: 'PASS', ...details });
  await fs.mkdir(output, { recursive: true });
  try {
    await page.goto(`${front.origin}/campaigns/${campaignId}/performance`, { waitUntil: 'domcontentloaded' });
    const before = {};
    for (const [outcome, id] of Object.entries(ids)) before[outcome] = await get(`/experiments/${id}`);
    const legacy = before.LEGACY;
    expect(legacy.status).toBe('COMPLETED');
    expect(legacy.evaluation_status).toBe('LEGACY_UNASSESSED');
    expect(legacy.evaluation_plans).toEqual([]);
    expect(legacy.evaluation_approval).toBeNull();
    expect(legacy.evaluation_result).toBeNull();
    expect(legacy.evaluation_outcome).toBeNull();
    expect(legacy.result_data.legacy_marker).toBe('unchanged');
    const legacyCard = page.locator(`#experiment-${ids.LEGACY}`);
    await expect(legacyCard).toContainText('Прежний эксперимент: формальные критерии не были согласованы; результат не переоценён автоматически.');
    await expect(legacyCard).toContainText('Техническое наблюдение завершено.');
    check('legacy_completed_experiment_remains_explicitly_unassessed');

    for (const outcome of ['MET', 'NOT_MET', 'INSUFFICIENT_DATA']) {
      const row = before[outcome];
      expect(row.campaign_id).toBe(campaignId);
      expect(row.status).toBe('COMPLETED');
      expect(row.evaluation_status).toBe('EVALUATED');
      expect(row.evaluation_outcome).toBe(outcome);
      expect(row.evaluation_plans.map(plan => plan.revision)).toEqual([1, 2]);
      const [oldPlan, plan] = row.evaluation_plans;
      expect(oldPlan.criteria.success.threshold).toBe('99');
      expect(plan.criteria).toEqual({ version: 1, method: 'SINGLE_CHANNEL_FIXED_AGE_MEAN_V1', target_age_seconds: 3600, tolerance_seconds: 60, min_baseline_publications: 2, min_experiment_publications: 2, success: { basis: 'PERCENT_DELTA', operator: 'GTE', threshold: '25' } });
      expect(plan.plan_hash).toMatch(digest);
      expect(oldPlan.plan_hash).toMatch(digest);
      expect(oldPlan.plan_hash).not.toBe(plan.plan_hash);
      const approval = row.evaluation_approval;
      const result = row.evaluation_result;
      expect(approval.plan_id).toBe(plan.id);
      expect(approval.plan_hash).toBe(plan.plan_hash);
      expect(result.plan_id).toBe(plan.id);
      expect(result.plan_hash).toBe(plan.plan_hash);
      expect(result.outcome).toBe(outcome);
      expect(result.causal_effect_status).toBe('NOT_ESTABLISHED');
      expect(result.frozen_inputs.plan_snapshot).toEqual(plan.plan_snapshot);
      expect(result.frozen_inputs.groups).toEqual(result.groups);
      expect(result.groups.BASELINE).toEqual(approval.baseline_evidence);
      expect(result.input_digest).toMatch(digest);
      expect(result.result_digest).toMatch(digest);
      expect(Date.parse(result.groups.BASELINE.receipt_cutoff)).toBe(Date.parse(approval.approved_at));
      expect(Date.parse(plan.created_at)).toBeLessThanOrEqual(Date.parse(approval.approved_at));
      expect(Date.parse(approval.approved_at)).toBeLessThan(Date.parse(row.experiment_start));
      expect(Date.parse(result.evaluated_at)).toBeGreaterThanOrEqual(Date.parse(approval.measurement_deadline));
      const windows = plan.plan_snapshot.windows;
      expect(Date.parse(windows.BASELINE.end)).toBeLessThan(Date.parse(windows.EXPERIMENT.start));
      expect(Date.parse(windows.BASELINE.end) - Date.parse(windows.BASELINE.start)).toBe(Date.parse(windows.EXPERIMENT.end) - Date.parse(windows.EXPERIMENT.start));
      for (const [role, group] of Object.entries(result.groups)) {
        expect(group.eligible_count).toBe(2);
        expect(group.observations).toHaveLength(2);
        const cutoff = role === 'BASELINE' ? approval.approved_at : approval.measurement_deadline;
        for (const observation of group.observations) {
          expect(observation.role).toBe(role);
          expect(observation.channel).toBe('VK');
          expect(observation.age_seconds).toBe('3600');
          expect(Date.parse(observation.received_at)).toBeLessThanOrEqual(Date.parse(cutoff));
          expect(Date.parse(observation.observed_at)).toBeLessThanOrEqual(Date.parse(cutoff));
          expect(result.source_ids).toContain(`metrics_snapshot:${observation.snapshot_id}`);
        }
      }
      expect(result.groups.BASELINE.measured_count).toBe(2);
      expect(result.groups.BASELINE.mean).toBe('100');
      expect(result.groups.BASELINE.exact_mean).toEqual({ numerator: '100', denominator: '1' });
      const card = page.locator(`#experiment-${row.id}`);
      await expect(card).toBeVisible();
      const region = card.locator('section[aria-label="Формальная оценка эксперимента"]');
      await expect(region).toContainText('Техническое наблюдение завершено.');
      await expect(region).toContainText('Маркетинговый результат оценивается отдельно.');
      await expect(region).toContainText('Версия критериев: 2');
      await expect(region).toContainText(plan.plan_hash);
      await expect(region).toContainText('Возраст измерения: 3600 с · допуск: 60 с.');
      await expect(region).toContainText('Минимум публикаций: baseline 2, experiment 2. Покрытие: 100% каждой группы.');
      await expect(region).toContainText('Процентная разница средних ≥ 25%.');
      await expect(region).toContainText('После согласования критерии и baseline не изменяются.');
      const resultRegion = region.locator('[aria-label="Результат формальной оценки"]');
      await expect(resultRegion.locator('strong')).toHaveText(labels[outcome]);
      await expect(resultRegion).toContainText('Причинный эффект не установлен.');
      for (const [role, group] of Object.entries(result.groups)) {
        const groupRow = resultRegion.getByRole('row').filter({ has: page.getByRole('rowheader', { name: role === 'BASELINE' ? 'Baseline' : 'Experiment', exact: true }) });
        await expect(groupRow.locator('td').nth(0)).toHaveText(`${group.measured_count} / ${group.eligible_count}`);
        await expect(groupRow.locator('td').nth(1)).toHaveText(group.mean ?? 'Нет данных');
      }
      for (const [title, expected] of [['Замороженный план и история версий', row.evaluation_plans], ['Зафиксированные данные baseline', approval.baseline_evidence], ['Источники и воспроизводимый расчёт', result]]) {
        const details = region.locator('details').filter({ has: page.getByText(title, { exact: true }) });
        await details.locator('summary').click();
        expect(JSON.parse(await details.locator('pre').textContent())).toEqual(expected);
        await details.locator('summary').click();
      }
      await expect(region.locator('button')).toHaveCount(0);
      await expect(region.locator('input, select, textarea')).toHaveCount(0);
      if (outcome === 'INSUFFICIENT_DATA') {
        expect(result.groups.EXPERIMENT.measured_count).toBe(1);
        expect(result.groups.EXPERIMENT.observations.find(item => item.raw_value === null).value).toBeNull();
        expect(result.reasons.map(reason => reason.code)).toEqual(expect.arrayContaining(['NULL_VALUE', 'MINIMUM_COUNT', 'INCOMPLETE_COVERAGE']));
        const reasons = resultRegion.getByRole('list', { name: 'Причины результата', exact: true });
        for (const reason of result.reasons) await expect(reasons).toContainText(reason.code);
      } else {
        expect(result.groups.EXPERIMENT.measured_count).toBe(2);
        const mean = outcome === 'MET' ? 150 : 110;
        expect(result.groups.EXPERIMENT.mean).toBe(String(mean));
        expect(result.absolute_delta).toBe(String(mean - 100));
        expect(result.percent_delta).toBe(String((mean - 100) / 100 * 100));
        expect(result.reasons).toEqual([]);
      }
      const screenshot = `experiment-evaluation-${outcome.toLowerCase()}.png`;
      await region.screenshot({ path: path.join(output, screenshot), style: 'header.app-topbar, nav, [role="navigation"] { visibility: hidden !important; }' });
      report.screenshots.push(screenshot);
      report.navigation_hidden_for_capture = true;
    }
    check('three_formal_outcomes_render_exact_frozen_sources_age_cutoffs_and_independent_arithmetic');
    check('technical_completion_and_descriptive_criterion_are_separate_from_causality');
    for (const [outcome, id] of Object.entries(ids)) expect(await get(`/experiments/${id}`)).toEqual(before[outcome]);
    report.allowed_mutations = guard.responses.filter(row => !['GET', 'HEAD', 'OPTIONS'].includes(row.method)).length;
    expect(report.allowed_mutations).toBe(0);
    expect(guard.blocked).toEqual([]);
    expect(pageErrors).toEqual([]);
    report.approved_criteria_baseline_and_results_unchanged = true;
    report.legacy_unchanged = true;
    report.status = 'PASS';
    check('read_only_ui_preserves_all_plan_revisions_approvals_results_and_legacy_provenance');
  } catch (error) {
    report.error = safeAcceptanceError(error);
    throw new Error(report.error);
  } finally {
    report.forbidden_requests = guard.blocked;
    report.page_errors = pageErrors;
    await fs.writeFile(path.join(output, 'experiment-evaluation.json'), JSON.stringify(report, null, 2));
    await context.close();
  }
});
