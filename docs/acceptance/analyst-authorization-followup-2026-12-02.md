# Specialized analyst: cancellation and authorization boundaries

This narrow follow-up addresses a production-admission blocker found after PR #109 merged at `65ccb251e590804205a9ebbd26beeb8e3cc6e530`. Production was not switched to that candidate.

When a user cancelled an in-flight performance analysis, the old worker checked only AgentRun.RUNNING before its repair request. An invalid answer could therefore cause another paid request after cancellation, and exception cleanup could overwrite Task.CANCELLED with FAILED. A valid late answer preserved the cancelled Task but left its AgentRun RUNNING.

The worker now rechecks the current task, run, analyst, campaign and frozen analysis identity at each request, repair and finalization boundary. Revoked execution terminates the owned running run and unfinished analysis while preserving terminal Task states and human-reviewed analyses. A cancelled queued delivery remains a no-op, including historical queued records; the fix neither replays nor deletes them. It does not abort an already dispatched HTTP request.

Worker locks follow Task → Run → Agent → Analysis. Analysis retry acquires Task before Analysis. Preparation, retry and review use PostgreSQL FOR NO KEY UPDATE for the campaign parent: this still serializes campaign mutations while allowing the worker's audit INSERT to acquire its foreign-key KEY SHARE lock. FOR UPDATE previously allowed real parent/child deadlocks during concurrent preparation/retry/review and worker finalization, including a new Task's foreign key referencing the analyst.

The regression suite uses separate PostgreSQL/Redis and deterministic model callbacks and database barriers. It covers cancellation with valid, invalid-schema, invalid-evidence and failing responses; queued legacy no-op; authority changes between execution boundaries; duplicate delivery; and concurrent editing/preparation/retry/review. Four cancellation regressions failed against the unchanged base, and three additional tests reproduced actual PostgreSQL deadlocks before the parent-lock fix. No real model or production database is used.

Final local validation: all 39 new regressions and 147 existing relevant cases passed (186 total). Alembic upgrade, Ruff, formatting and mypy passed. Two compose-only environment cases were explicitly excluded because the source-test dependency image lacks Docker CLI; the complete GitHub CI suite must cover them before merge.

Routing, public API schemas, role grants, provider credentials, the two-request analyst budget and historical queues are unchanged. Existing signed-image commissioning evidence remains a baseline; the corrected commit requires its own CI, owner merge approval, signed images and focused isolated admission checks before production deployment.

The specialized analyst's request accounting does not provide persisted token/USD usage or a monetary hard cap. Its per-request timeout is separate from the generic runner's outer timeout. These limitations are not changed by this authorization fix.
