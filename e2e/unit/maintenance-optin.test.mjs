/** Real Test-runner regression: shared Browser CI must skip this distinct nonce scenario. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const cli = fileURLToPath(new URL('../node_modules/@playwright/test/cli.js', import.meta.url));

async function run(environment) {
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'wcm-maintenance-optin-'));
  try {
    const config = path.join(temporary, 'config.mjs');
    await fs.writeFile(config, 'export default ' + JSON.stringify({
      testDir: path.join(root, 'specs'), testMatch: 'website-maintenance.spec.mjs', workers: 1,
      reporter: 'line', outputDir: path.join(temporary, 'artifacts'), timeout: 10000,
      use: { trace: 'off', screenshot: 'off', video: 'off' },
    }) + ';\n');
    const safe = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/TOKEN|SECRET|PASSWORD|CREDENTIAL|API_KEY|PRIVATE_KEY|^ITEAM_|^MAINTENANCE_|DATABASE_URL|REDIS_URL|^OPENAI_/iu.test(key)));
    const result = spawnSync(process.execPath, [cli, 'test', '--config', config], {
      cwd: root, env: { ...safe, CI: '1', PLAYWRIGHT_BROWSERS_PATH: path.join(temporary, 'no-browsers'), ...environment },
      encoding: 'utf8', timeout: 30000, windowsHide: true,
    });
    return { status: result.status, output: result.stdout + result.stderr };
  } finally {
    const resolved = await fs.realpath(temporary), parent = await fs.realpath(os.tmpdir());
    assert.ok(resolved.startsWith(parent + path.sep) && path.basename(resolved).startsWith('wcm-maintenance-optin-'));
    await fs.rm(resolved, { recursive: true, force: true });
  }
}

test('ordinary isolated Browser CI with a runner storage-state value skips the maintenance lab', async () => {
  const result = await run({ ITEAM_E2E_ISOLATED: '1', ITEAM_E2E_STORAGE_STATE: 'synthetic-state-that-must-not-be-read.json' });
  assert.equal(result.status, 0, result.output);
  assert.match(result.output, /1 skipped/u);
  assert.doesNotMatch(result.output, /EXACT_DISPOSABLE|browserType.launch|Executable doesn't exist/u);
});

test('explicit maintenance opt-in with missing disposable scope fails before launching a browser', async () => {
  const result = await run({ ITEAM_E2E_WCM_MAINTENANCE: '1', ITEAM_E2E_ISOLATED: '1' });
  assert.equal(result.status, 1);
  assert.match(result.output, /EXACT_DISPOSABLE_MAINTENANCE_SCOPE_REQUIRED/u);
  assert.doesNotMatch(result.output, /browserType.launch|Executable doesn't exist/u);
});

test('explicit opt-in cannot quietly skip without the isolated flag', async () => {
  const result = await run({ ITEAM_E2E_WCM_MAINTENANCE: '1' });
  assert.equal(result.status, 1);
  assert.match(result.output, /EXACT_DISPOSABLE_MAINTENANCE_SCOPE_REQUIRED/u);
});

test('malformed URL configuration fails with a safe code without exposing its contents', async () => {
  const result = await run({ ITEAM_E2E_WCM_MAINTENANCE: '1', ITEAM_E2E_ISOLATED: '1',
    MAINTENANCE_LAB_CAMPAIGN_ID: '00000000-0000-0000-0000-000000000001',
    MAINTENANCE_LAB_PLACEMENT_ID: '00000000-0000-0000-0000-000000000002',
    MAINTENANCE_LAB_ORIGINAL_PREPARATION_ID: '00000000-0000-0000-0000-000000000003',
    MAINTENANCE_LAB_CANDIDATE_PREPARATION_ID: '00000000-0000-0000-0000-000000000004', ITEAM_WCM_B2_DISPOSABLE: 'a'.repeat(32),
    MAINTENANCE_LAB_SOURCE_DIGEST: 'b'.repeat(64), MAINTENANCE_LAB_SOURCE_SHA: 'c'.repeat(40),
    ITEAM_E2E_FRONTEND_URL: 'invalid synthetic-private-url-value', ITEAM_E2E_API_URL: 'invalid',
  });
  assert.equal(result.status, 1);
  assert.match(result.output, /EXACT_LOOPBACK_URLS_REQUIRED/u);
  assert.doesNotMatch(result.output, /synthetic-private-url-value|browserType.launch/u);
});
