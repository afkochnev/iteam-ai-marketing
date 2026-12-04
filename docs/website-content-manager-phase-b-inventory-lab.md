# Root-run isolated inventory acceptance

This procedure is prepared for the release coordinator. It has not been executed by the development actor. No existing working/private files, credentials, Docker containers, networks or volumes are inputs. Host validation is separate: the pure/mocked service/review tests and frontend checks do not replace these PostgreSQL/Playwright checks.

`scripts/acceptance/prepare_wcm_inventory_lab.py` performs only Git/filesystem preparation. Run it once from the reviewed branch, naming a new sibling public directory:

```powershell
python scripts/acceptance/prepare_wcm_inventory_lab.py --output ../wcm-inventory-lab-NEW --api-port 18047 --frontend-port 13047
```

It copies only public Git source files, omits ignored dependencies/private state, records every byte/hash and a deterministic source digest, and emits `LAB-PLAN.json` with a fresh 128-bit nonce. If Docker reports exhausted default address pools, preserve that failure; after a root read-only overlap check, a new preparation can explicitly select `--network-subnet <private IPv4 CIDR>`. The helper validates /16 through /28 private scope and makes no overlap claim or automatic retry; no existing network is deleted. The new directory grants Aleksandr inherited Modify; no existing/private ACL is touched. Preserve this plan and its hash. Development may continue in another worktree while this source copy remains frozen.

The plan contains explicit argument arrays for each Docker command. Root executes those arrays without a shell. Before creation, fail if any exact nonce resource name exists. Every generated Docker array explicitly selects `desktop-linux`. PostgreSQL and Redis use the exact current 0046 rehearsal image IDs embedded in the helper; inspect those IDs and require an exact match. Resolve the newly built test image ID and replace `<TEST_IMAGE_ID>` with that exact ID. Build/inspect the test image first and verify its nonce/source labels. The test image declares `PYTHONPATH=/app/backend` for absolute seed-script imports and installs pinned `requirements-dev.lock`, including pytest and pytest-asyncio; it is deliberately distinct from the production Dockerfile/image, which contains no test dependencies.

Execute `create_internal_network` and capture its returned ID. Verify `Internal=true` and `iteam.wcm-b.nonce=<nonce>`. Replace `<NETWORK_ID>` using only that captured ID. Execute `postgres` and `redis`, capture both returned container IDs, and inspect their exact IDs/labels/network IDs. PG data uses a new container tmpfs; Redis has persistence disabled. Neither publishes a port. Use the captured PG ID for readiness. All later exec must recheck exact ID and nonce label. A name match alone is insufficient.

Execute the plan's migration and pytest commands. Migration targets only `wcm_b_<nonce>_test`; pytest's advertised runtime database is a different unused name and its explicit test database ends `_test`. Redis DB1/DB2 are nonce-owned and nonzero. No worker/scheduler process runs. The selected tests cover pure semantics, exact target/source/bridge regressions, real PostgreSQL read-only snapshot and HTTP/RBAC checks, Stage A source gates and the existing revision adapter. Save exit codes and sanitized output. A compile pass is not a pytest pass.

Execute `seed_browser` and save its JSON as `BROWSER-SEED.json`. The seeder refuses non-test URLs, wrong nonce hosts/database/Redis IDs, query/fragment overrides, enabled automation/publishers and credentials. Its synthetic transport performs no HTTP. It uses existing preparation approvals, Studio draft/publication requests and the real Worker queue/claim/lease/pre-write/terminal sequence; it never inserts a succeeded operation or disables a trigger. The generated receipts are explicitly local synthetic evidence and do not claim a real CMS roundtrip. Its JSON contains campaign/email and business row counts/hashes, never the synthetic password.

Execute `api`, capture its exact container ID, and verify the same labels/internal network. It publishes only the chosen high localhost port. Use the frozen source's frontend and e2e lockfiles with `npm ci`; these dependency installs/builds are test preparation and do not contact a CMS/model. Build the frozen frontend with `NEXT_PUBLIC_API_URL=http://localhost:<api_port>/api/v1`, then start that build on `127.0.0.1:<frontend_port>`. Start the helper hidden and retain its exact process handle for graceful termination; do not kill processes by a broad name/port filter.

Run the new Playwright file directly; the existing `e2e/scripts/run.mjs` storage-state runner is not used:

```text
node <frozen-source>/e2e/node_modules/@playwright/test/cli.js test specs/website-inventory.spec.mjs --config playwright.config.mjs
```

Working directory is the frozen `e2e` directory. Supply only the plan's synthetic login values plus `ITEAM_E2E_ISOLATED=1`, `ITEAM_E2E_WCM_INVENTORY=1`, the nonce, loopback frontend/API URLs, `INVENTORY_LAB_CAMPAIGN_ID`/`INVENTORY_LAB_EMAIL` from the seed JSON, a fresh `ITEAM_E2E_OUTPUT`, `INVENTORY_LAB_SOURCE_DIGEST`, `INVENTORY_LAB_SOURCE_SHA=source_head`, and `INVENTORY_LAB_CHROMIUM` pointing to the existing approved local Chromium runtime. Do not set `ITEAM_E2E_STORAGE_STATE`. The spec requires the manifest digest and verifies the API's actual `/health` build SHA, owns one nonpersistent context, submits the ordinary login form, routes every browser request through the read-only fence, compares actual API provenance with the DOM, refreshes via GET only, saves one synthetic panel screenshot, and closes the context. No response mocks, stored cookies, HAR, trace, model calls or business mutations are used.

Execute `post_browser_readonly` and require exact equality of every business table count/hash with `BROWSER-SEED.json`. The check itself uses a repeatable-read/read-only transaction. Require Playwright status PASS, zero blocked/page errors/unexpected HTTP or mutation requests, the exact source digest, and inspect the saved screenshot. Preserve failures and use a new nonce/output for another attempt.

Retain the owned API/PG/Redis containers and internal network after acceptance and on failure. Do not remove anything on failure. One-shot `--rm` test containers are allowed only after their output and exit status have been persisted. Record the exact frontend process handle and owned Docker IDs/labels for a later explicit cleanup decision; no Docker prune, wildcard removal, shared-review containers, working private mounts or volume reuse is allowed. Keep `LAB-PLAN.json` and all generated operational environment/login values local; public PR/evidence may contain source hashes, sanitized results and review receipts, but no operational/login values while the lab is up.

This validates the first inventory slice. Scoped body/link observations, immutable update proposals/diffs and approved update/restore execution are subsequent B work and require their own contract and isolated tests.


## Windows internal-network compatibility and ordinary CI

The accepted first run found that Windows Docker Desktop kept the API internal but did not expose its requested loopback port. Do not solve that by adding an external Docker network. The parameterized `scripts/acceptance/inventory_loopback_proxy.py` can provide temporary root-run localhost ingress through fixed Docker exec:

```text
python scripts/acceptance/inventory_loopback_proxy.py --container-id <captured API ID> --network-id <captured internal network ID> --image-id <captured test image ID> --nonce <lab nonce> --source-digest <image source digest> --source-sha <image build SHA> --campaign-id <seed campaign ID> --port <unused high loopback port> --output <new local receipt directory>
```

Root starts the helper hidden and retains its exact process handle/stdin. It verifies the nonce/name/image/source/internal network and absence of mounts before forwarding, probes the exact API build, binds only 127.0.0.1, and permits approved read routes plus at most five ordinary login POSTs. Director recovery GET, business mutations, encoded aliases, other campaign routes and arbitrary upstreams are denied. Request/response headers and login bodies stay in RAM/stdin; no shell, cookies export or header logging is used. Frontend lifecycle remains a separate exact owned child. Send the exact stdin line `{"command":"close"}` to close this ingress; it never deletes Docker resources. Started and closed receipts are separate files. The unit tests use projected fake Docker metadata/transport and make no Docker or network calls.

The standalone inventory browser spec is deliberately opt-in. Ordinary Browser CI uses its own synthetic fixtures and a storage-state runner; with no `ITEAM_E2E_WCM_INVENTORY=1`, this separate nonce scenario is skipped before configuration/login/browser launch. When explicitly enabled, a missing disposable flag, nonce, source hash or unsafe URL fails closed. Real Test-runner subprocess regressions exercise both paths without launching a browser; the CI safety job runs these regressions. This skip does not replace the separately recorded desktop/mobile actual-API acceptance.

The original accepted source remains 4fc7acb and all original failures remain evidence. Later harness-only source binds the permanent import setup, optional explicit subnet, safe Windows ingress, broader all-public-table fingerprints and dedicated opt-in. Its runtime product files must be byte-identical to the accepted source and its new HEAD requires fresh remote CI. [The acceptance summary](acceptance/website-inventory-2026-12-04.md) keeps the desktop nine-table and mobile 65-table scopes separate.
