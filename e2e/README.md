# Browser acceptance

This package is separate from the application frontend and pins Playwright in its own lockfile. Tests run a real Chromium browser and wait for the application's JavaScript and authenticated API responses. No browser API responses are mocked.

## Install

From this directory on Windows:

```powershell
npm.cmd ci
$env:PLAYWRIGHT_BROWSERS_PATH = "$env:LOCALAPPDATA\iTeamBrowserTests\browsers"
npx.cmd playwright install chromium
npm.cmd run test:guards
```

On Linux CI, use `npx playwright install --with-deps chromium`. The browser versions follow the pinned `@playwright/test` package.

## Working release, reads only

Use the ordinary application account. The manual helper opens a separate Chromium window at `http://localhost:3000/login`; the owner enters their credentials in the application form. Existing Chrome profiles and password stores are not read.

```powershell
$env:ITEAM_E2E_STORAGE_STATE = "$env:LOCALAPPDATA\iTeamBrowserTests\private\state.json"
$env:ITEAM_E2E_OUTPUT = "$env:LOCALAPPDATA\iTeamBrowserTests\reports\production"
node scripts/manual-auth.mjs
npm.cmd test
```

The helper records only a normal, short-lived authenticated cookie state. Keep that file private, outside report uploads and version control, and delete it after the run. There is no JWT creation, cookie fabrication, account reset, or use of browser credential databases.

The default production campaign is the previously accepted working campaign. Override `ITEAM_E2E_CAMPAIGN_ID` to test another authorized campaign containing both VK and Telegram publications with measured and unavailable fields. `ITEAM_E2E_FRONTEND_URL` and `ITEAM_E2E_API_URL` default to `http://localhost:3000` and `http://localhost:8000/api/v1`.

## Isolated candidate

Set `ITEAM_E2E_ISOLATED=1`, loopback frontend/API origins on ports different from production, and a dedicated disposable account through `ITEAM_E2E_EMAIL` and `ITEAM_E2E_PASSWORD`. Set the campaign UUID with `ITEAM_E2E_CAMPAIGN_ID`; the fixture must contain VK/TG publications with NULL/zero observations, configured KPI, three generated analyses with accepted recommendations, a completed experiment and a proposed plan.

`npm test` performs ordinary browser-form sign-in before starting Playwright Test. Login has no traces, HAR, screenshots, or Test error-context hooks. The runner passes only temporary private cookie state to the actual test process, removes email/password from that child's environment and deletes the temporary state afterwards. During acceptance, every POST/PUT/PATCH/DELETE is blocked, including login.

The current Windows acceptance stand supplies these variables in memory through `ai-analytics-browser-lab.py run -- node <absolute path to e2e/scripts/run.mjs>`. Its servers use separate PostgreSQL/Redis and have no publication/model credentials or automatic workers. The portable CI fixture/workflow is described under `scripts/acceptance` and `.github/workflows/browser-e2e.yml`; CI data is explicitly deterministic and does not stand in for the separately recorded real-model acceptance.

Authenticated API evidence inside the test runner uses browser `fetch` with the same normal cookies and read-only network guard. Transport, HTTP and JSON errors retain only fixed safe codes; SDK errors and call logs are not copied into reports. Regression checks use a synthetic cookie marker to verify failure diagnostics cannot retain it.

## Assertions and artifacts

- Exact rendered publication/content-version bindings and per-cell measurements are compared with the response actually used by the browser.
- Measured zero differs from absent data. Source and observation time remain visible. Aggregate cards and KPI cards match their API evidence.
- KPI arithmetic is recalculated independently using each KPI's own period/channel; filtered publication views do not silently change that scope.
- Candidate-only checks apply VK/Telegram filters, an empty period and invalid date bounds, then inspect saved AI reports, accepted recommendations, provenance, the completed experiment and pending plan.
- The old working UI can report missing candidate filters/columns as pending deployment. It cannot certify candidate functionality; the isolated candidate run does that separately.

Each run saves screenshots, rendered page text, a JSON assertion report, safe method/origin/path/status diagnostics and Playwright's HTML/JSON reports. No trace/HAR, request headers, request bodies, URL query strings, cookies, or credentials are recorded by the network ledger. The allowlist rejects unsafe GET endpoints such as Director conversation recovery, origin lookalikes, WebSockets and all business writes. Safety contracts are tested with `npm run test:guards`.

Reports may contain internal campaign content. Keep production screenshots and report bodies local; upload only deterministic CI artifacts or a separately reviewed redacted summary.
