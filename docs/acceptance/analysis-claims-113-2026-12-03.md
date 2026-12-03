# Issue 113: structured claim verification acceptance

Parent: PR #122, head `562bdea7567cdec9895f1d8066f46951d7b1c6a3` / schema `20261203_0043`.
Candidate schema: `20261203_0044`. This candidate has not been merged or deployed to production.

## Acceptance criteria

| Requirement | Evidence required |
| --- | --- |
| Application-owned numerical grounding | Frozen catalog binds calculation IDs to exact source IDs, metric, method, unit, period, coverage and result. Model labels remain UNVERIFIED |
| Arithmetic | Exact bounded numerical parsing, reproducible six-decimal HALF_EVEN calculations, observed sums/ratios and server comparisons; reject invented calculations/sources and incorrect percentages |
| Periods and missing data | Inclusive period boundaries; touching/overlapping or unequal windows cannot masquerade as disjoint comparable periods; explicit baseline/current roles; NULL differs from observed zero; undefined denominators remain insufficient |
| Limits of interpretation | Descriptive snapshot arithmetic is separated from correlation and causal effect. Unsupported correlation/causal claims are rejected. Calendar duration does not establish matched observation age or a marketing effect |
| Honest text status | Summary, findings, recommendations and labels remain free prose requiring human review. Verified arithmetic does not establish their truth |
| Original response preservation | Raw response receipt is committed before parse/schema/application validation; related reasons are preserved; late cancellation preserves already received output; PostgreSQL protects existing journal prefixes and completed verification from replacement |
| Historical preservation | Old reports, review decisions, snapshots and provenance remain unchanged; legacy verification is nullable without invented backfill; populated 0043→0044 migration proof |
| UI | Exact string values, server metric separate from model label, readable reasons/periods/source IDs, legacy/unsupported version notice, inert raw evidence disclosure in task history |
| Isolation | Dedicated PostgreSQL/Redis and browser DB, synthetic credentials, no workers/model key/provider calls/external publications; browser uses real API responses and read-only routing |

## Verification record

Local frontend baseline: 438 tests in 33 files, TypeScript, ESLint and production build passed. Subsequent targeted checks cover display of server metrics, units and period roles without coercing exact numbers to JavaScript Number. Browser traffic guards include a narrowly scoped task knowledge-pack read and reject unscoped reads, extra/duplicate parameters and every business mutation.

Exact backend, populated migration, real browser, CI and independent source review outcomes are recorded in the PR and `analysis-quality-20261203/`. Initial failed runs and review findings are preserved separately from corrected checks. The contract is `docs/analysis-claim-verification-contract.md`.

## Deployment boundary

Production remains on the accepted `1b824db` / schema 0042 release. This development acceptance does not approve a PR merge, production migration/deployment, paid model execution, recommendation application, external publication or Windows reboot. The working analytical report remains DRAFT.
