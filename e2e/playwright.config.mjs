import { defineConfig } from '@playwright/test';
import path from 'node:path';

const output = process.env.ITEAM_E2E_OUTPUT || path.resolve('test-results');
export default defineConfig({
  testDir: './specs',
  timeout: 240000,
  expect: { timeout: 20000 },
  workers: 1,
  fullyParallel: false,
  retries: 0,
  outputDir: path.join(output, 'test-artifacts'),
  reporter: [['list'], ['json', { outputFile: path.join(output, 'playwright-results.json') }], ['html', { outputFolder: path.join(output, 'html-report'), open: 'never' }]],
  use: {
    browserName: 'chromium', headless: true,
    viewport: { width: 1440, height: 1000 },
    locale: 'ru-RU', timezoneId: 'Europe/Budapest',
    serviceWorkers: 'block',
    trace: 'off', video: 'off', screenshot: 'off',
  },
});
