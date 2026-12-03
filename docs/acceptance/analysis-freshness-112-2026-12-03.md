# Issue 112: analysis freshness acceptance

Base release: `1b824db66a1905cef9d7bf1feafe2b5cad7e2918` / schema `20261202_0042`.
Candidate schema: `20261203_0043`. This is a development candidate; production has not been migrated or deployed.

## Acceptance criteria

| Requirement | Evidence required |
| --- | --- |
| Separate evidence and interpretation identities | Existing evidence fingerprint semantics preserved; versioned canonical context digest; multiple immutable interpretations of one evidence set |
| Exact frozen inputs | Detached snapshots, full content/source hashes, precise decimal KPI values, source revisions and availability, publication placements, calculation inputs and completed experiment results |
| Explain freshness | CURRENT, CONTEXT_CHANGED, NEW_EVIDENCE, UNKNOWN and category-specific reasons from real API to UI; legacy context remains UNKNOWN |
| Preserve history | Previous input, approval, provenance and report unchanged; PostgreSQL immutable-input trigger; populated migration preservation; downgrade refuses loss of interpretations |
| Controlled reanalysis | Explicit current context/evidence preconditions, parent link, concurrency serialization, same identity deduplication and campaign cooldown |
| Protect paid execution | Default BLOCKED task; separate unchecked opt-in for at most two model requests; initiator role and active authorization; cumulative PostgreSQL reservation across repairs/retries/runs; no live model request during acceptance |
| Require current inputs for new use | Historical review retained; stale or unknown source cannot authorize a new hypothesis or optimization application |
| Isolate acceptance | Dedicated PostgreSQL/Redis, internal network, synthetic credentials, no workers, model key or external publishing; browser writes restricted to the isolated campaign |

## Verification record

Frontend: 432 tests in 32 files, TypeScript, ESLint and Next.js production build passed locally. The paid-consent UI test uses a mock callback; it does not invoke a model.

Exact backend, populated migration, real browser, CI and final independent review outcomes are recorded in the PR checks and the local evidence package. Earlier failed checks and preliminary review are preserved. The populated migration verifies legacy approval/input/provenance preservation and refusal to downgrade once a versioned interpretation exists. Offline worker regressions reserve a shared two-request budget before provider I/O and prevent an extra repair after failure/retry.

Local evidence root: `analysis-quality-20261203/`. The source of record for production readiness is `readiness/READINESS-AUDIT.json`, with the existing 94-file working acceptance and 70-file technical seals verified unchanged. Campaign #115 is prepared separately in `campaign-115/` and is not approved or applied by this change.

## Deployment boundary

No production migration, deployment, merge, model execution, recommendation application, external publication or Windows reboot is authorized by this acceptance document. Those actions require the owner's separate decision. AI automation remains disabled and the existing working report remains DRAFT.
