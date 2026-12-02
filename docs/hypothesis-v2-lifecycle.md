# Hypothesis V2 lifecycle (ADR 008 / 010 / 012)

This implementation adds human commands to the existing immutable hypothesis
identity/version foundation. It does not publish, dispatch an AI task, accept an
analysis, apply a recommendation, or start an experiment automatically.

## Formulation and identity

`POST /api/v1/campaigns/{campaign_id}/hypotheses` accepts `snapshot`, optional
`source_analysis_id`, and `source` (default `operator`). The snapshot is schema 1:

- Nonempty strings: `audience`, `problem`, `intervention`, `causal_mechanism`,
  `kpi`, `expected_direction`, `expected_effect`, `baseline`, `target`,
  `measurement_window`, `verification_criterion`.
- Explicit arrays of nonempty strings: `assumptions`, `exclusions`,
  `evidence_references`. Empty arrays explicitly state that none are supplied.

PostgreSQL computes the canonical snapshot hash and continues to reject all
UPDATE/DELETE operations on the original identity and version tables. Legacy
rows are not rewritten or silently approved. A complete new formulation is
required before an incomplete imported legacy version can enter review.

`POST .../hypotheses/{id}/versions` requires the same formulation plus
`expected_revision`, `expected_version_id`, `preserves_causal_identity: true`,
and a nonempty `change_summary`. This is an explicit human attestation of the
ADR 012 identity boundary. The application cannot determine semantic causal
equivalence. A different causal idea must use a new identity.

Commands lock Campaign then identity, re-read the projection, and require the
expected revision. Version creation also requires the exact latest version ID.
A competing edit/review returns `409 HYPOTHESIS_STALE_HEAD` rather than silently
overwriting another command. The immutable predecessor chain remains sequential;
multiple proposed versions can coexist and are reviewed individually.

## Review and operational state

`POST .../{id}/versions/{number}/submit|approve|reject` requires
`{expected_revision, comment}`. The review state is derived from append-only
events: DRAFT → SUBMITTED → APPROVED or REJECTED. Rejected/approved formulations
are never edited or silently resubmitted. A new version is a separate command.
Approval records the exact version, canonical hash, human actor, comment,
`SUBJECT_APPROVAL` scope and policy version 1. It is not execution approval.

The first approval selects an approved head and changes DRAFT to PAUSED.
`POST .../{id}/status` explicitly activates it with
`{expected_revision, status: "ACTIVE", comment}`. The head is a UI projection;
existing experiments and decisions retain their original exact subjects when
another version becomes head.

| Current state | Allowed next states |
| --- | --- |
| DRAFT | CLOSED, ARCHIVED |
| ACTIVE | PAUSED, CLOSED, ARCHIVED |
| PAUSED | ACTIVE (approved version required), CLOSED, ARCHIVED |
| CLOSED | ARCHIVED |
| ARCHIVED | None; history is read-only |

CLOSED permits recording the final evaluation of an already approved version.
PAUSED blocks new experiment planning/approval while existing measurements and
cancellation remain possible. An archived Campaign is read-only throughout.

Active default-workspace membership is required, with no global ADMIN bypass.
Both MARKETING_MANAGER and WORKSPACE_ADMIN may perform human subject review and
evaluation as specified in ADR 010. The current policy does not require a second
reviewer. Server `can_edit`/`can_approve` permissions account for membership and
archival; every command separately enforces its state transition.
Each Decision aggregate has mandatory `workspace_id` and `campaign_id`, with a
composite foreign key to that exact version's scope. Supporting head, event,
source and junction records inherit the authorized scope through their nonnull
typed identity/version foreign keys; they are not independently scoped aggregates.
Decision history and its evidence-link queries apply the explicit scope on the
server and load links in batches rather than once per decision.

## Analysis provenance and exact experiments

An optional source analysis must be generated and belong to the same campaign.
The typed relation stores its exact ID, a database-produced frozen JSON snapshot,
canonical snapshot hash, actor and timestamp. The captured status is truthful
at link time: a DRAFT analysis remains labelled DRAFT in that snapshot even if a
later human review changes the source row. Hypothesis approval does not accept
the source analysis. FAILED or ungenerated analyses cannot be sources.

Existing experiment configuration accepts optional `hypothesis_version_id`.
When supplied it must be the exact current approved version of an ACTIVE
hypothesis in the same campaign. Creation still requires the existing accepted
analysis/approved recommendation and produces only a DRAFT experiment.

An existing unlinked DRAFT experiment can be explicitly bound using
`POST .../{id}/experiments` with
`{expected_revision, version_id, experiment_id, comment}`. This does not start it.
The typed binding and exact approval event are immutable and cannot be changed
by a later version/head. Binding completed legacy experiments retrospectively is
prohibited. Legacy experiments/configurations that omit the new field remain
explicitly unlinked; no historical provenance is invented.

Bound experiment reads, idempotent creation responses, approvals and cancellation
require workspace membership. Mutation authorization is checked after the shared
Campaign → Experiment locks, including a concurrent unlinked-to-bound transition.
Cancellation remains permitted for a member while the hypothesis is paused.

## Decisions and evidence

`POST .../{id}/decisions` accepts:

```json
{
  "expected_revision": 4,
  "version_id": "<exact approved version UUID>",
  "result": "INCONCLUSIVE",
  "criterion": "<exact frozen verification_criterion>",
  "evidence_summary": "Human explanation of the observed evidence",
  "limitations": ["Insufficient observations"],
  "experiment_ids": [],
  "source_analysis_ids": []
}
```

Results are SUPPORTED, NOT_SUPPORTED, INCONCLUSIVE or SUPERSEDED. Every decision
requires an approved exact subject and the unchanged criterion from that version;
a different threshold requires a new version. INCONCLUSIVE requires explicit
limitations. SUPPORTED/NOT_SUPPORTED require at least one COMPLETED experiment
bound to that exact version, not merely to the same campaign. Analysis evidence
must be a frozen typed source of that version.

PostgreSQL freezes the actual completed experiment results and verifies that the
typed decision links match those frozen result IDs. Decisions, their links,
approval/events and source snapshots are append-only. Later experiment result
changes do not rewrite an old decision. Evaluation records no automatic business
action. Criterion fulfilment and causal interpretation remain explicit human
judgements, not a claim of statistical significance by the application.
SUPERSEDED records the human explanation; it does not machine-verify a replacement
identity/version or create one automatically.

## Read compatibility and migration

The original paginated GET and exact-version GET retain their fields, including
`latest_draft_version` (the latest stored version, whose actual review state is
now explicit). A detail GET adds all versions, scoped events, frozen analysis
sources, exact experiments and decision history. Legacy identities without a
projection read as DRAFT/revision 0 using SELECT only. Their first explicit write
creates a projection without modifying the original rows.

Alembic `20261202_0042` adds separate lifecycle tables and triggers after 0041.
It performs no legacy backfill or approval. Empty lifecycle tables can be safely
downgraded while preserving legacy identity/version rows. Downgrade takes locks
and refuses when any new lifecycle/projection/history row exists; rollback never
silently deletes recorded decisions or provenance. Deployment/migration approval
is separate from merging this feature.

The deployed a04 release expects migration 0041. After real lifecycle history
has been recorded, automatically downgrading the schema or returning to that
image would therefore fail its migration-readiness contract. A subsequent,
separately approved deployment package must provide a forward fix or a validated
rollback image that accepts 0042 while retaining all new history. This feature
change does not run a working migration or authorize a deployment.
Readiness compatibility alone is insufficient: a fallback must preserve the V2
membership/activation guards for bound experiments, or demonstrably fence the
affected API and background mutations in a fail-closed way. It must be rehearsed
with populated lifecycle history. No existing fallback image or feature-off
procedure is claimed by this change.

Regression coverage uses fresh isolated PostgreSQL/Redis with fake credentials,
an internal network and no host ports or model calls. Transactional savepoints
and uniquely owned schemas isolate committed concurrency fixtures without
disabling working immutability or deleting working data.
