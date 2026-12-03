# Experiment evaluation contract, version 1 (#114)

This contract adds owner-approved descriptive evaluation to the existing
MarketingHypothesis V2 and experiment lifecycle. It creates no model request,
publication, hypothesis decision, deployment or business action automatically.

## Lifecycle and outcome

`DRAFT -> APPROVED -> RUNNING -> COMPLETED` and cancellation remain technical
states. New formal measurements produce a separate `MET`, `NOT_MET` or
`INSUFFICIENT_DATA` outcome. `COMPLETED` means the agreed collection deadline was
reached and evaluated, including cases with no usable observations.

`MET` means the server-computed descriptive statistic meets the approved
threshold. It does not establish statistical significance, adequate statistical
power, implementation of the proposed intervention, correlation or causality.
`causal_effect_status` is always `NOT_ESTABLISHED`. The initial method is
`SINGLE_CHANNEL_FIXED_AGE_MEAN_V1`; random assignment and causal estimation are
outside its scope.

## Human plan and exact approval

`POST /api/v1/experiments/{id}/evaluation-plans` accepts:

```json
{
  "expected_revision": 0,
  "criteria": {
    "version": 1,
    "method": "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1",
    "target_age_seconds": 86400,
    "tolerance_seconds": 3600,
    "min_baseline_publications": 4,
    "min_experiment_publications": 4,
    "success": {
      "basis": "PERCENT_DELTA",
      "operator": "GTE",
      "threshold": "10"
    }
  },
  "comment": "Owner-defined descriptive measurement policy"
}
```

The numbers above illustrate the format, not a recommended sample size or
threshold. The owner chooses each value. Minima are operational completeness
requirements, never a statistical power calculation. Each group permits 1..100
fixed publications and requires complete valid metric coverage. The minimum
cannot exceed the selected cohort. Success uses exact absolute or percentage
change, with `GTE` or `LTE` and a finite decimal string. Numeric inputs share the
bounded 120-digit/exponent policy of #113 before rational expansion.

Plans are append-only revisions while the experiment is `DRAFT`. The server
freezes the criteria, metric, inclusive enrollment windows, exact publication
IDs/content versions/roles/channels, campaign and optional exact hypothesis
version/hash/verification criterion. PostgreSQL computes the plan hash from its
canonical JSONB representation. A stale expected revision returns 409. This
revision mechanism retains the existing one-experiment-per-source-action rule.

`POST /api/v1/experiments/{id}/approve` requires:

```json
{
  "expected_plan_id": "<latest immutable plan UUID>",
  "expected_plan_hash": "<64 lowercase hex characters>",
  "attests_hypothesis_criterion": true
}
```

Approval records exact plan/hash, actor, time, attestation, measurement deadline
and immutable baseline evidence. Membership/active-hypothesis rules continue to
apply to bound experiments. An active ADMIN or MANAGER is required for plan and
approval commands. Subject approval remains distinct from experiment consent.
The attestation records human agreement that the structured policy expresses
the frozen hypothesis criterion. The application cannot prove that arbitrary
criterion prose and a numeric threshold are semantically equivalent. A changed
hypothesis criterion requires a new hypothesis version and explicit plan review.

Approval rechecks the current plan inputs under Campaign -> Experiment locks.
After approval, database triggers forbid editing the criteria/history,
publication memberships and experiment input fields. There is no API for
silently replacing an approved plan or re-evaluating its result. A new approved
trial requires a separately reviewed recommendation/action; source-action
uniqueness is retained. Cancellation does not erase the approved plan.

## Enrollment and observation policy

Baseline and experiment enrollment windows include both endpoints. New formal
plans require equal durations and `baseline_end < experiment_start`, because a
shared endpoint would overlap. All fixed publications must use one identical
channel. Pooling mixed channels or inventing weights is unsupported; owners can
plan separate channel experiments. The legacy configuration endpoint remains
read-compatible, but unsupported configurations cannot obtain a formal plan.

An observation is the earliest metrics snapshot in the inclusive interval
`[published_at + target_age, published_at + target_age + tolerance]`, ordered by
`observed_at`, then `created_at`, then UUID ascending. The same policy applies to
both groups. Tolerance expresses an explicitly approved range of ages, not an
assertion that all conditions are identical. A later non-NULL or larger value
does not replace the first eligible snapshot. One publication contributes at
most one observation; repeated snapshots are not additional sample units.

Baseline measurement must close by approval:
`baseline_end + target_age + tolerance <= approved_at < experiment_start`.
The baseline query includes only snapshots received (`created_at`) and observed
by approval. The complete raw selection, including NULLs and reasons, is copied
into immutable approval evidence. Subsequent metric edits or late backdated
rows cannot rewrite that baseline.

Experimental publications may still be planned/scheduled at approval. The
membership and exact version are frozen before the enrollment window. Actual
publication status/date/channel/version are validated when measured. The final
deadline is `experiment_end + target_age + tolerance`, allowing the last
enrolled publication its agreed measurement age. Experimental sources must be
observed and received by that deadline even if the scheduler runs later.
Unpublished, moved, replaced or out-of-window publications remain in the
declared denominator with explicit exclusion reasons; they are not silently
dropped to obtain a successful result.

## Calculation, insufficiency and reproducibility

The server calculates the arithmetic mean of the selected raw count metric for
each group, then `experiment_mean - baseline_mean`, optionally divided by
baseline and multiplied by 100. No caller-supplied derived mean, delta or success
result is trusted. Exact rational values are used for threshold comparison;
six-place HALF_EVEN decimal strings are presentation only. Exact mean
numerator/denominator and frozen raw observations are retained. The existing
raw metric allowlist is used; units are counts per publication, and percentage
change is expressed in percent, not percentage points.

Missing metric (`NULL`) differs from a measured zero. Any excluded/NULL source,
incomplete coverage or unmet owner minimum makes the formal outcome
`INSUFFICIENT_DATA`. Percentage change from zero baseline is undefined and also
insufficient for a percentage criterion; an absolute criterion can still be
evaluated. Available partial descriptive means may be shown, but never turn an
incomplete trial into `MET` or `NOT_MET`.

Selected legacy/imported negative counts are retained with `INVALID_METRIC_VALUE`
and produce insufficient data. A non-NULL external placement is checked through
its claim against the exact publication, content version and channel; mismatch
produces `INVALID_SOURCE_PLACEMENT`, retaining the raw value and placement identity
instead of substituting a later snapshot. Existing source rows are not rewritten.

Results preserve plan ID/hash, exact source IDs, frozen publication/source facts,
actual ages, receipt cutoff, coverage counts, arithmetic method/version,
threshold, reasons, input digest and result digest. Re-running the calculation
over the retained inputs is reproducible. Source authentication and the truth
of arbitrary human/model prose remain outside this arithmetic contract.

## Hypothesis decisions, analysis freshness and legacy

Hypothesis decisions remain explicit human commands about an exact approved
version and unchanged criterion. A new `SUPPORTED`/`NOT_SUPPORTED` decision needs
at least one linked formal `MET` or `NOT_MET` measurement of that exact subject.
The application does not choose the decision or claim causal proof. Legacy and
insufficient evidence can be retained in an `INCONCLUSIVE` decision with
limitations. Old decisions and their frozen evidence are unchanged.

Analysis snapshots include all immutable plan revisions, approval/baseline and
formal result evidence, including DRAFT plan revisions. Changes produce the
`EXPERIMENTS_CHANGED` freshness reason without model dispatch. Interpretation
contract `marketing-analysis-context-v3-experiment-evaluation` prevents older
snapshots from being labelled CURRENT under the expanded input contract.
Evidence fingerprint rules and the explicit model-consent/budget gates do not
change. Historical reports, acceptance and provenance are not rewritten.

Existing approved/running experiments continue the legacy descriptive collector
and remain `LEGACY_UNASSESSED` with no invented formal outcome. Completed legacy
results remain readable without backfill. Any DRAFT that now seeks approval
must first obtain and explicitly approve a formal plan. Already-approved
approval retries remain idempotent and do not manufacture a plan.

Migration `20261203_0045` adds three empty immutable history tables and guard
functions/triggers. It does not rewrite existing report, experiment or decision
rows. Downgrade takes locks and refuses if any new plan/approval/result history
exists. Testing uses disposable PostgreSQL schemas or outer transaction
savepoints; production guards are never disabled for cleanup. Running a working
migration or deployment requires separate approval.
