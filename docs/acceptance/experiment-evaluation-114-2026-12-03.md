# Experiment evaluation #114 — isolated acceptance

Separate change based on published #113. No merge, working migration,
deployment, model request, external publication or real report review is
performed by this acceptance.

## Acceptance criteria

- An owner defines exact baseline/experiment publication cohorts, count metric,
  inclusive enrollment windows, fixed observation age/tolerance, operational
  minima and numeric success threshold. A single-channel descriptive method is
  explicit; calendar overlap, unequal windows and channel pooling are rejected.
- Immutable DRAFT plan revisions have server hashes. Explicit approval names
  the latest plan/hash, records actor/time/criterion attestation and freezes
  baseline raw evidence before experiment enrollment. Planned/scheduled
  experimental publications remain valid inputs at approval.
- Exact server arithmetic separates NULL from zero, refuses undefined percent
  change from zero baseline, requires complete coverage and distinguishes
  `MET`, `NOT_MET`, `INSUFFICIENT_DATA` from technical `COMPLETED`. The deadline
  includes the last publication's agreed measurement age.
- No result claims statistical or causal proof. New conclusive V2 decisions
  require sufficient formal evidence of the exact approved subject. Legacy
  reports, decisions, approval and provenance remain unchanged/readable.
- Database guards preserve plan/approval/result history and approved inputs.
  Competing plan edits, approval and lifecycle completion serialize. Moving
  membership between parent experiments is prohibited even during an
  uncommitted approval.
- Analysis inputs freeze every exact plan revision, approval and result.
  Changes produce `EXPERIMENTS_CHANGED`; no model request is triggered.

Product details: [experiment evaluation contract](../experiment-evaluation-contract.md).

## Backend evidence

Dedicated internal lab `analysis_114_147eb0cc56ad`: real PostgreSQL 17.12,
Redis 8.12 database 15, readonly source mounts, no model keys/workers/scheduler
or external network. Browser fixtures use a separate database/Redis 1.

- New primary regressions: **33 PASS**, migration upgrade/check PASS,
  `run-20261203T131247-6212`.
- Expanded targeted regression: **45 PASS**, including populated migration,
  freshness, API and competing commands, `run-20261203T132836-5021`.
- Final affected integration/migration run: **14 PASS** and one fixture
  preparation error, `run-20261203T133353-3651`. The valid destination-parent
  fixture was corrected; its two-session regression then **1 PASS**,
  `run-20261203T133548-ec36`. The 14 passing cases include positive formal
  MET/NOT_MET hypothesis decisions, insufficient-data service/DB rejection and
  explicit INCONCLUSIVE recording.
- Legacy/AI compatibility: **135 PASS** and one PostgreSQL trigger issue in
  `run-20261203T131744-fbe3`. The trigger was corrected and the affected case
  passed in the 45-case run. These targeted runs overlap and are not a single
  aggregate full-suite count.
- Final Ruff lint, format check (**358 files**) and strict mypy (**214 source
  files**): **PASS**, `run-20261203T133550-5518`.
- Empty-history 0045 downgrade/reupgrade/Alembic check: **PASS**,
  `run-20261203T133340-7b98`. Populated 0044 preservation and refusal to downgrade
  new history are covered by the fresh-schema migration regression.
- Final migration source SHA256:
  `72493f0d4ca5e5df9564898d98a5686ce0c4c254e999375154ea4ba7e0b16a98`.

Final source verification:

- Primary and integration modules executed together after explicit fixture
  registration: **52 PASS**, `run-20261203T135458-b819` (37.12 seconds).
- The five defensive legacy/import-source cases separately: **5 PASS**,
  `run-20261203T135255-013d`: negative counts, valid placement and wrong
  publication/version/channel placements. Independent temporary schemas and
  a separate NullPool control engine avoid shared cleanup and event-loop leaks.
- Updated historical commissioning fixture: **1 PASS**,
  `run-20261203T135257-b688`. It explicitly seeds an already-approved legacy
  experiment; new approval gates remain strict.
- Final production source Ruff/format/mypy **214 source files PASS**,
  `run-20261203T134302-1862`; final Ruff over all backend files, including the
  last test-only fixture fixes: **PASS**, `run-20261203T135440-5a2a`.
- Actual installed definitions of all four new PostgreSQL guard functions,
  their SHA256 values and the matching final migration source hash are retained
  in `run-20261203T133744-a31b`. The browser database received only the exact
  final membership guard function; its four complete synthetic experiment
  responses remained unchanged (`final-browser-guard-refresh.json`).

The initial full local run (`run-20261203T133837-4888`) completed with **1817
PASS, 1 skipped, 1 failure and 10 fixture errors**. It imported the earlier
source before the final defensive guards. The failure was the historical
commissioning fixture still attempting new approval without a plan; the ten
errors were integration fixture registration. The affected cases are covered
by the subsequent 52-case and one-case passing runs above. Their overlap is
not reported as a single successful full run. CI on the exact final published
source remains the full-suite gate.

Evidence directories live under
`analysis-quality-20261203/isolated/analysis_114_147eb0cc56ad/`.

## UI and remaining gates

Final browser acceptance on the restarted isolated API: **4 PASS**,
`browser-114-20261203T135346Z`; three screenshots match the visually reviewed
final UI. Frontend full tests: **450 PASS**, with subsequent focused validation,
types, lint and production build also passing. Browser/independent-review
artifacts are maintained with the release evidence by the coordinating agent.

Independent review seal and exact published-head CI results are recorded
separately. This document does not claim pending CI or a single all-green local
full-suite execution. No working environment action is authorized by these
isolated results.
