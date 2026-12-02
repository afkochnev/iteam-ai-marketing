import { chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { installReadOnlyGuard } from '../lib/read-only.mjs';

const stateFile = process.env.ITEAM_E2E_STORAGE_STATE;
const output = process.env.ITEAM_E2E_OUTPUT;
if (!stateFile || !output || !path.isAbsolute(stateFile)) throw new Error('PRIVATE_STATE_AND_OUTPUT_REQUIRED');
await fs.mkdir(output, { recursive: true });
await fs.mkdir(path.dirname(stateFile), { recursive: true });
const reportFile = path.join(output, 'production-manual-login.json');
const browser = await chromium.launch({ headless: false });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block' });
const guard = await installReadOnlyGuard(context, { frontendURL: 'http://localhost:3000', apiURL: 'http://localhost:8000/api/v1', allowLogin: true });
const blocked = guard.blocked;
let report;
try {
  const page = await context.newPage();
  await page.goto('http://localhost:3000/login', { waitUntil: 'domcontentloaded' });
  await page.getByRole('heading', { name: 'Вход', exact: true }).waitFor({ timeout: 30000 });
  await fs.writeFile(reportFile, JSON.stringify({ status: 'WAITING_FOR_OWNER_LOGIN', normal_authentication: true, no_credentials_recorded: true }, null, 2));
  console.log('WAITING_FOR_OWNER_LOGIN_IN_VISIBLE_CHROMIUM');
  await page.getByRole('heading', { name: 'Маркетинг под контролем', exact: true }).waitFor({ timeout: 30 * 60 * 1000 });
  const response = await context.request.get('http://localhost:8000/api/v1/auth/me');
  if (response.status() !== 200 || blocked.length) throw new Error('NORMAL_SESSION_VERIFICATION_FAILED');
  await context.storageState({ path: stateFile });
  report = { status: 'PASS', normal_ui_login: true, authenticated_user_http: 200, login_requests: guard.policy.loginAttempts, blocked_requests: blocked, state_stored_privately: true, credentials_logged: false };
} catch {
  report = { status: 'AUTH_REQUIRED', normal_ui_login: false, blocked_requests: blocked, credentials_logged: false };
  process.exitCode = 1;
} finally {
  await fs.writeFile(reportFile, JSON.stringify(report, null, 2));
  await browser.close();
  console.log(JSON.stringify({ status: report.status, normal_ui_login: report.normal_ui_login }));
}
