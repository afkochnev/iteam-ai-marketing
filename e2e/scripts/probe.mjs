import { chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { installReadOnlyGuard } from '../lib/read-only.mjs';

const output = process.env.ITEAM_E2E_OUTPUT;
if (!output) throw new Error('ITEAM_E2E_OUTPUT_REQUIRED');
await fs.mkdir(output, { recursive: true });
const report = { platform: process.platform, node: process.version, playwright: '1.65.2', checks: [] };
let browser;
try {
  browser = await chromium.launch({ headless: true });
  report.chromium = browser.version();
  report.executable = chromium.executablePath();
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, serviceWorkers: 'block' });
  const guard = await installReadOnlyGuard(context, { frontendURL: 'http://localhost:3000', apiURL: 'http://localhost:8000/api/v1' });
  const blocked = guard.blocked;
  const page = await context.newPage();
  const response = await page.goto('http://localhost:3000/', { waitUntil: 'domcontentloaded' });
  await page.getByRole('heading', { name: 'Вход', exact: true }).waitFor({ state: 'visible', timeout: 30000 });
  report.checks.push({ name: 'windows_native_chromium_launch', status: 'PASS' });
  report.checks.push({ name: 'javascript_auth_redirect', status: 'PASS', http: response.status(), url: page.url(), title: await page.title(), text: await page.locator('body').innerText() });
  await page.screenshot({ path: path.join(output, 'production-login-empty.png'), fullPage: true });
  report.blocked_requests = blocked;
  if (blocked.length) throw new Error('UNEXPECTED_NETWORK_REQUEST');
  report.status = 'PASS';
} catch (error) {
  report.status = 'FAIL';
  report.error = error instanceof Error ? error.message.replace(/https?:\/\/[^\s]+/g, '[URL]') : 'PROBE_FAILED';
  process.exitCode = 1;
} finally {
  await browser?.close();
  await fs.writeFile(path.join(output, 'windows-browser-probe.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ status: report.status, platform: report.platform, chromium: report.chromium, checks: report.checks.map(check => ({ name: check.name, status: check.status })), error: report.error }));
}
