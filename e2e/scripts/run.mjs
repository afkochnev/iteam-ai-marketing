/** Normal UI sign-in is deliberately outside Test's trace/error snapshot hooks. */
import { chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { installReadOnlyGuard } from '../lib/read-only.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const isolated = process.env.ITEAM_E2E_ISOLATED === '1';
const output = process.env.ITEAM_E2E_OUTPUT || path.join(root, 'test-results');
await fs.mkdir(output, { recursive: true });
let temporary;
let stateFile = process.env.ITEAM_E2E_STORAGE_STATE;
let browser;
let loginGuard;
let code = 1;
let phase = 'configuration';
const progress = async value => {
  phase = value;
  await fs.writeFile(path.join(output, 'setup-progress.json'), JSON.stringify({ phase, at: new Date().toISOString(), credentials_logged: false }));
};
try {
  if (isolated) {
    const frontend = new URL(process.env.ITEAM_E2E_FRONTEND_URL || '');
    const api = new URL(process.env.ITEAM_E2E_API_URL || '');
    if (!['localhost', '127.0.0.1'].includes(frontend.hostname) || !['localhost', '127.0.0.1'].includes(api.hostname) || frontend.port === '3000' || api.port === '8000') throw new Error('ISOLATED_LOOPBACK_TARGET_REQUIRED');
    if (!process.env.ITEAM_E2E_EMAIL || !process.env.ITEAM_E2E_PASSWORD) throw new Error('ISOLATED_CREDENTIALS_REQUIRED');
    await progress('browser_launch');
    browser = await chromium.launch({ headless: true, timeout: 45000 });
    await progress('browser_context');
    const context = await browser.newContext({ locale: 'ru-RU', timezoneId: 'Europe/Budapest', serviceWorkers: 'block' });
    context.setDefaultTimeout(20000);
    const guard = await installReadOnlyGuard(context, { frontendURL: frontend.href, apiURL: api.href, allowLogin: true });
    loginGuard = guard;
    const page = await context.newPage();
    await progress('login_navigation');
    // The root redirects only after the actual client auth check. Waiting for
    // that redirect avoids filling a server-rendered form before hydration.
    await page.goto(`${frontend.origin}/`, { waitUntil: 'domcontentloaded' });
    await page.waitForURL(url => url.pathname === '/login', { timeout: 45000 });
    await page.getByRole('heading', { name: 'Вход', exact: true }).waitFor();
    await progress('normal_login_form');
    await page.getByLabel('Email', { exact: true }).fill(process.env.ITEAM_E2E_EMAIL);
    await page.getByLabel('Пароль', { exact: true }).fill(process.env.ITEAM_E2E_PASSWORD);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    await progress('authenticated_dashboard');
    await page.getByRole('heading', { name: 'Маркетинг под контролем', exact: true }).waitFor({ timeout: 45000 });
    const me = await context.request.get(`${api.href.replace(/\/$/, '')}/auth/me`, { timeout: 20000 });
    if (me.status() !== 200 || guard.blocked.length) throw new Error('NORMAL_UI_LOGIN_NOT_VERIFIED');
    temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'iteam-browser-auth-'));
    await progress('private_normal_cookie_state');
    stateFile = path.join(temporary, 'state.json');
    await context.storageState({ path: stateFile });
    await fs.chmod(stateFile, 0o600);
    await fs.writeFile(path.join(output, 'normal-ui-login.json'), JSON.stringify({ status: 'PASS', method: 'normal_browser_form', http_only_cookie_received: (await context.cookies()).some(cookie => cookie.httpOnly), auth_me_http: 200, login_requests: guard.policy.loginAttempts, credentials_recorded: false, trace_har_enabled: false }, null, 2));
    await browser.close(); browser = undefined;
  } else if (!stateFile) {
    throw new Error('NORMAL_OWNER_LOGIN_STATE_REQUIRED_RUN_MANUAL_AUTH');
  }
  const childEnv = { ...process.env, ITEAM_E2E_STORAGE_STATE: stateFile };
  await progress('test_runner');
  delete childEnv.ITEAM_E2E_EMAIL;
  delete childEnv.ITEAM_E2E_PASSWORD;
  const child = spawn(process.execPath, [fileURLToPath(new URL('../node_modules/@playwright/test/cli.js', import.meta.url)), 'test', '--config', path.join(root, 'playwright.config.mjs'), ...process.argv.slice(2)], { cwd: root, env: childEnv, stdio: 'inherit' });
  code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('exit', value => resolve(value ?? 1)); });
} catch (error) {
  // Do not retain the SDK error/call log while a password may be in the form.
  console.error('BROWSER_ACCEPTANCE_SETUP_FAILED_NO_CREDENTIALS_LOGGED');
  let detail = String(error?.message || 'Unknown error').split('\n')[0];
  for (const secret of [process.env.ITEAM_E2E_PASSWORD, process.env.ITEAM_E2E_EMAIL]) if (secret) detail = detail.replaceAll(secret, '[REDACTED]');
  detail = detail.replace(/[A-Za-z0-9_.-]{32,}/g, '[REDACTED]');
  const authStatus = (loginGuard?.responses || []).filter(row => row.path === '/api/v1/auth/login' || row.path === '/api/v1/auth/me');
  await fs.writeFile(path.join(output, 'setup-error.json'), JSON.stringify({ status: 'FAIL', code: 'NORMAL_AUTH_OR_RUNNER_SETUP_FAILED', phase, detail, auth_status: authStatus, error_type: error?.constructor?.name || 'Error', system_code: /^[A-Z0-9_]+$/.test(error?.code || '') ? error.code : undefined, credentials_logged: false }));
} finally {
  await browser?.close();
  if (temporary) {
    const resolved = path.resolve(temporary);
    const expectedRoot = path.resolve(os.tmpdir()) + path.sep;
    if (!resolved.startsWith(expectedRoot) || !path.basename(resolved).startsWith('iteam-browser-auth-')) throw new Error('AUTH_TEMP_SCOPE_MISMATCH');
    await fs.unlink(path.join(resolved, 'state.json')).catch(() => {});
    await fs.rmdir(resolved).catch(() => {});
  }
}
process.exitCode = code;
