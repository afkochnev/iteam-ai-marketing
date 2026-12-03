"""Owner-approved descriptive measurements. No provider, significance or causal inference."""

from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.experiment_evaluation import (
    ExperimentEvaluationApproval,
    ExperimentEvaluationPlan,
    ExperimentEvaluationResult,
)
from app.models.hypothesis import HypothesisVersion
from app.models.hypothesis_lifecycle import HypothesisExperiment
from app.models.marketing_experiment import ExperimentStatus, MarketingExperiment
from app.models.publication import (
    LegacyExternalPlacement,
    Publication,
    PublicationClaimEvent,
    PublicationStatus,
)
from app.models.publication_metrics import PublicationMetricsSnapshot
from app.models.user import User, UserRole
from app.schemas.experiment import (
    ExperimentApproveRequest,
    ExperimentEvaluationCriteria,
    ExperimentEvaluationPlanCreate,
)
from app.services.analysis_claims import decimal_value, exact, required_exact
from app.services.analysis_freshness import sha256

METHOD = "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1"
MESSAGES = {
    "NOT_PUBLISHED": "Publication has not been published.",
    "OUTSIDE_ENROLLMENT_WINDOW": "Publication is outside the approved inclusive enrollment window.",
    "SOURCE_CHANGED": "The exact approved content version has changed.",
    "CHANNEL_MISMATCH": "The observation does not belong to the approved single channel.",
    "NO_AGE_MATCH": "No snapshot meets the approved age window and receipt cutoff.",
    "NULL_VALUE": "A missing metric is not zero.",
    "NUMERIC_RANGE_UNSUPPORTED": "The metric exceeds the supported exact numeric range.",
    "INVALID_METRIC_VALUE": "A count metric cannot be negative.",
    "INVALID_SOURCE_PLACEMENT": (
        "The source placement does not match the exact publication/version/channel."
    ),
    "MINIMUM_COUNT": "The owner-approved minimum publication count was not reached.",
    "INCOMPLETE_COVERAGE": "Every approved publication must have a valid metric.",
    "ZERO_BASELINE": "Percentage change from a zero baseline is undefined.",
}


def issue(code: str, **scope: str) -> dict[str, str]:
    return {"code": code, "message": MESSAGES[code], **scope}


def aware_clock(now: datetime | None) -> datetime:
    value = now or datetime.now(UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Evaluation clock must be timezone-aware")
    return value


def age_duration(criteria: ExperimentEvaluationCriteria) -> timedelta:
    return timedelta(seconds=criteria.target_age_seconds + criteria.tolerance_seconds)


def summarize_group(observations: list[dict[str, Any]], minimum: int, role: str) -> dict[str, Any]:
    values = [required_exact(item["value"]) for item in observations if item["value"] is not None]
    mean = sum(values, Fraction()) / len(values) if values else None
    reasons = [reason for item in observations for reason in item["reasons"]]
    if len(values) < minimum:
        reasons.append(issue("MINIMUM_COUNT", role=role))
    if len(values) != len(observations):
        reasons.append(issue("INCOMPLETE_COVERAGE", role=role))
    return {
        "eligible_count": len(observations),
        "measured_count": len(values),
        "mean": decimal_value(mean) if mean is not None else None,
        "exact_mean": (
            {"numerator": str(mean.numerator), "denominator": str(mean.denominator)}
            if mean is not None
            else None
        ),
        "observations": observations,
        "reasons": reasons,
    }


def group_mean(group: dict[str, Any]) -> Fraction | None:
    value = group["exact_mean"]
    return Fraction(int(value["numerator"]), int(value["denominator"])) if value else None


class ExperimentEvaluationService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def authorize(self, row: MarketingExperiment, user: User) -> None:
        from app.services.hypothesis_lifecycle_service import HypothesisLifecycleService

        await HypothesisLifecycleService(self.session).authorize_bound_experiment(row, user)
        actor = await self.session.get(User, user.id, populate_existing=True)
        if (
            actor is None
            or not actor.is_active
            or actor.role not in {UserRole.ADMIN, UserRole.MANAGER}
        ):
            raise AppError(
                "FORBIDDEN", "An active marketing manager must approve the criteria.", 403
            )

    async def plans(self, experiment_id: UUID) -> list[ExperimentEvaluationPlan]:
        return list(
            await self.session.scalars(
                select(ExperimentEvaluationPlan)
                .where(ExperimentEvaluationPlan.experiment_id == experiment_id)
                .order_by(ExperimentEvaluationPlan.revision)
            )
        )

    async def snapshot(
        self, row: MarketingExperiment, criteria: ExperimentEvaluationCriteria
    ) -> dict[str, Any]:
        from app.services.experiment_service import ExperimentService

        links = await ExperimentService(self.session).links(row)
        if (
            row.baseline_end >= row.experiment_start
            or row.baseline_end - row.baseline_start != row.experiment_end - row.experiment_start
        ):
            raise AppError(
                "EXPERIMENT_WINDOWS_NOT_COMPARABLE",
                "Inclusive enrollment windows need equal durations and a strict gap.",
                422,
            )
        members = []
        for link in links:
            publication = await self.session.get(
                Publication, link.publication_id, populate_existing=True, with_for_update=True
            )
            if (
                publication is None
                or publication.campaign_id != row.campaign_id
                or publication.content_version_id != link.content_version_id
            ):
                raise AppError(
                    "EXPERIMENT_SOURCE_CHANGED", "Exact publication source changed.", 409
                )
            members.append(
                {
                    "publication_id": str(link.publication_id),
                    "content_version_id": str(link.content_version_id),
                    "role": link.role.value,
                    "channel": publication.channel.value,
                }
            )
        if len({member["channel"] for member in members}) != 1:
            raise AppError(
                "EXPERIMENT_MIXED_CHANNELS", "This method requires one identical channel.", 422
            )
        for role, minimum in [
            ("BASELINE", criteria.min_baseline_publications),
            ("EXPERIMENT", criteria.min_experiment_publications),
        ]:
            if sum(member["role"] == role for member in members) < minimum:
                raise AppError(
                    "EXPERIMENT_MINIMUM_EXCEEDS_COHORT",
                    "The approved minimum exceeds the fixed publication cohort.",
                    422,
                )
        binding = await self.session.get(HypothesisExperiment, row.id)
        subject = None
        if binding:
            version = await self.session.get(HypothesisVersion, binding.version_id)
            assert version is not None
            subject = {
                "version_id": str(version.id),
                "snapshot_hash": version.snapshot_hash,
                "verification_criterion": version.snapshot["verification_criterion"],
            }
        return {
            "version": 1,
            "experiment_id": str(row.id),
            "campaign_id": str(row.campaign_id),
            "metric": row.success_metric.value,
            "criteria": criteria.model_dump(mode="json"),
            "hypothesis_subject": subject,
            "windows": {
                "BASELINE": {
                    "start": row.baseline_start.isoformat(),
                    "end": row.baseline_end.isoformat(),
                },
                "EXPERIMENT": {
                    "start": row.experiment_start.isoformat(),
                    "end": row.experiment_end.isoformat(),
                },
            },
            "publications": members,
        }

    async def create_plan(
        self,
        row: MarketingExperiment,
        user: User,
        payload: ExperimentEvaluationPlanCreate,
        *,
        now: datetime | None = None,
    ) -> ExperimentEvaluationPlan:
        await self.authorize(row, user)
        if row.status is not ExperimentStatus.DRAFT:
            raise AppError(
                "EXPERIMENT_PLAN_FROZEN", "Only a DRAFT can receive a new plan revision.", 409
            )
        plans = await self.plans(row.id)
        revision = plans[-1].revision if plans else 0
        if payload.expected_revision != revision:
            raise AppError("EXPERIMENT_PLAN_STALE", "The evaluation plan revision changed.", 409)
        plan = ExperimentEvaluationPlan(
            experiment_id=row.id,
            revision=revision + 1,
            plan_snapshot=await self.snapshot(row, payload.criteria),
            comment=payload.comment,
            created_by=user.id,
            created_at=aware_clock(now),
        )
        self.session.add(plan)
        await self.session.flush()
        await self.session.refresh(plan)
        return plan

    async def freeze_group(
        self, plan: ExperimentEvaluationPlan, role: str, *, cutoff: datetime
    ) -> dict[str, Any]:
        snapshot = plan.plan_snapshot
        criteria = ExperimentEvaluationCriteria.model_validate(snapshot["criteria"])
        window = snapshot["windows"][role]
        start, end = datetime.fromisoformat(window["start"]), datetime.fromisoformat(window["end"])
        observations = []
        for member in snapshot["publications"]:
            if member["role"] != role:
                continue
            publication = await self.session.get(
                Publication, UUID(member["publication_id"]), populate_existing=True
            )
            assert publication is not None
            codes = []
            if (
                publication.status is not PublicationStatus.PUBLISHED
                or publication.published_at is None
            ):
                codes.append("NOT_PUBLISHED")
            elif not start <= publication.published_at <= end:
                codes.append("OUTSIDE_ENROLLMENT_WINDOW")
            if str(publication.content_version_id) != member["content_version_id"]:
                codes.append("SOURCE_CHANGED")
            if publication.channel.value != member["channel"]:
                codes.append("CHANNEL_MISMATCH")
            metric = None
            if not codes:
                assert publication.published_at is not None
                lower = publication.published_at + timedelta(seconds=criteria.target_age_seconds)
                upper = lower + timedelta(seconds=criteria.tolerance_seconds)
                metric = await self.session.scalar(
                    select(PublicationMetricsSnapshot)
                    .where(
                        PublicationMetricsSnapshot.publication_id == publication.id,
                        PublicationMetricsSnapshot.observed_at >= lower,
                        PublicationMetricsSnapshot.observed_at <= upper,
                        PublicationMetricsSnapshot.created_at <= cutoff,
                        PublicationMetricsSnapshot.observed_at <= cutoff,
                    )
                    .order_by(
                        PublicationMetricsSnapshot.observed_at,
                        PublicationMetricsSnapshot.created_at,
                        PublicationMetricsSnapshot.id,
                    )
                    .limit(1)
                )
                if metric is None:
                    codes.append("NO_AGE_MATCH")
                elif metric.channel.value != member["channel"]:
                    codes.append("CHANNEL_MISMATCH")
            raw_value = getattr(metric, snapshot["metric"].lower()) if metric else None
            value = exact(raw_value)
            placement_evidence = None
            if metric is not None and metric.external_placement_id is not None:
                placement_match = (
                    await self.session.execute(
                        select(LegacyExternalPlacement, PublicationClaimEvent)
                        .join(
                            PublicationClaimEvent,
                            PublicationClaimEvent.id == LegacyExternalPlacement.claim_event_id,
                        )
                        .where(LegacyExternalPlacement.id == metric.external_placement_id)
                    )
                ).one_or_none()
                if placement_match is None:
                    codes.append("INVALID_SOURCE_PLACEMENT")
                else:
                    placement, claim = placement_match
                    placement_evidence = {
                        "id": str(placement.id),
                        "claim_event_id": str(claim.id),
                        "publication_id": str(claim.publication_id),
                        "content_version_id": str(claim.content_version_id),
                        "channel": placement.channel.value,
                        "claim_channel": claim.channel.value,
                        "provider_target_id": placement.provider_target_id,
                        "external_id": placement.external_id,
                        "confirmed_at": placement.confirmed_at.isoformat(),
                    }
                    if (
                        str(claim.publication_id) != member["publication_id"]
                        or str(claim.content_version_id) != member["content_version_id"]
                        or claim.channel.value != member["channel"]
                        or placement.channel.value != member["channel"]
                    ):
                        codes.append("INVALID_SOURCE_PLACEMENT")
            if value is not None and value < 0:
                codes.append("INVALID_METRIC_VALUE")
            if metric is not None and not codes:
                if raw_value is None:
                    codes.append("NULL_VALUE")
                elif value is None:
                    codes.append("NUMERIC_RANGE_UNSUPPORTED")
            delta = (
                metric.observed_at - publication.published_at
                if metric and publication.published_at
                else None
            )
            seconds = (
                (
                    Fraction(delta.days * 86400 + delta.seconds)
                    + Fraction(delta.microseconds, 1000000)
                )
                if delta is not None
                else None
            )
            observations.append(
                {
                    **member,
                    "snapshot_id": str(metric.id) if metric else None,
                    "external_placement_id": str(metric.external_placement_id)
                    if metric is not None and metric.external_placement_id
                    else None,
                    "external_placement": placement_evidence,
                    "value": decimal_value(value) if value is not None and not codes else None,
                    "raw_value": str(raw_value) if raw_value is not None else None,
                    "published_at": publication.published_at.isoformat()
                    if publication.published_at
                    else None,
                    "observed_at": metric.observed_at.isoformat() if metric else None,
                    "received_at": metric.created_at.isoformat() if metric else None,
                    "age_seconds": decimal_value(seconds) if seconds is not None else None,
                    "reasons": [
                        issue(code, publication_id=str(publication.id), role=role) for code in codes
                    ],
                }
            )
        minimum = (
            criteria.min_baseline_publications
            if role == "BASELINE"
            else criteria.min_experiment_publications
        )
        return summarize_group(observations, minimum, role)

    async def approve(
        self,
        row: MarketingExperiment,
        user: User,
        payload: ExperimentApproveRequest | None,
        *,
        now: datetime,
    ) -> ExperimentEvaluationApproval:
        await self.authorize(row, user)
        if payload is None:
            raise AppError(
                "EXPERIMENT_PLAN_REQUIRED",
                "Approve an exact owner-defined evaluation plan first.",
                409,
            )
        plans = await self.plans(row.id)
        plan = plans[-1] if plans else None
        if (
            plan is None
            or plan.id != payload.expected_plan_id
            or plan.plan_hash != payload.expected_plan_hash
        ):
            raise AppError(
                "EXPERIMENT_PLAN_STALE", "Approve the exact latest plan ID and hash.", 409
            )
        criteria = ExperimentEvaluationCriteria.model_validate(plan.plan_snapshot["criteria"])
        if await self.snapshot(row, criteria) != plan.plan_snapshot:
            raise AppError(
                "EXPERIMENT_PLAN_SOURCE_CHANGED", "The plan sources or subject changed.", 409
            )
        if not row.baseline_end + age_duration(criteria) <= now < row.experiment_start:
            raise AppError(
                "EXPERIMENT_APPROVAL_WINDOW",
                "Baseline measurement must close before pre-start approval.",
                409,
            )
        if plan.created_at > now:
            raise AppError(
                "EXPERIMENT_PLAN_CHRONOLOGY", "A plan must exist before its approval.", 409
            )
        baseline = await self.freeze_group(plan, "BASELINE", cutoff=now)
        baseline["attests_hypothesis_criterion"] = payload.attests_hypothesis_criterion
        baseline["receipt_cutoff"] = now.isoformat()
        baseline["input_digest"] = sha256(baseline)
        approval = ExperimentEvaluationApproval(
            experiment_id=row.id,
            plan_id=plan.id,
            plan_hash=plan.plan_hash,
            approved_by=user.id,
            approved_at=now,
            measurement_deadline=row.experiment_end + age_duration(criteria),
            baseline_evidence=baseline,
        )
        self.session.add(approval)
        await self.session.flush()
        return approval

    async def evaluate(
        self, row: MarketingExperiment, approval: ExperimentEvaluationApproval, *, now: datetime
    ) -> dict[str, Any]:
        if now < approval.measurement_deadline:
            raise AppError(
                "EXPERIMENT_MEASUREMENT_OPEN", "The approved measurement window is still open.", 409
            )
        plan = await self.session.get(ExperimentEvaluationPlan, approval.plan_id)
        assert plan is not None
        criteria = ExperimentEvaluationCriteria.model_validate(plan.plan_snapshot["criteria"])
        groups = {
            "BASELINE": approval.baseline_evidence,
            "EXPERIMENT": await self.freeze_group(
                plan, "EXPERIMENT", cutoff=approval.measurement_deadline
            ),
        }
        baseline, experiment = group_mean(groups["BASELINE"]), group_mean(groups["EXPERIMENT"])
        delta = experiment - baseline if baseline is not None and experiment is not None else None
        percent = (
            delta / baseline * 100
            if delta is not None and baseline is not None and baseline != 0
            else None
        )
        reasons = [reason for group in groups.values() for reason in group["reasons"]]
        selected = delta if criteria.success.basis == "ABSOLUTE_DELTA" else percent
        if criteria.success.basis == "PERCENT_DELTA" and baseline == 0:
            reasons.append(issue("ZERO_BASELINE"))
        outcome = "INSUFFICIENT_DATA"
        if not reasons and selected is not None:
            threshold = required_exact(criteria.success.threshold)
            met = (
                selected >= threshold
                if criteria.success.operator == "GTE"
                else selected <= threshold
            )
            outcome = "MET" if met else "NOT_MET"
        inputs = {
            "plan_snapshot": plan.plan_snapshot,
            "plan_hash": plan.plan_hash,
            "groups": groups,
        }
        result = {
            "version": 1,
            "outcome": outcome,
            "causal_effect_status": "NOT_ESTABLISHED",
            "method": METHOD,
            "plan_id": str(plan.id),
            "plan_hash": plan.plan_hash,
            "evaluated_at": now.isoformat(),
            "measurement_deadline": approval.measurement_deadline.isoformat(),
            "groups": groups,
            "absolute_delta": decimal_value(delta) if delta is not None else None,
            "percent_delta": decimal_value(percent) if percent is not None else None,
            "criterion_value": decimal_value(selected) if selected is not None else None,
            "threshold": criteria.success.threshold,
            "reasons": reasons,
            "source_ids": sorted(
                {
                    f"metrics_snapshot:{item['snapshot_id']}"
                    for group in groups.values()
                    for item in group["observations"]
                    if item["snapshot_id"]
                }
            ),
            "input_digest": sha256(inputs),
            "frozen_inputs": inputs,
            "limitations": [
                "Descriptive comparison only; meeting a threshold is not proof of causal effect.",
                "Owner-selected sample minima are not statistical power or significance.",
            ],
        }
        result["result_digest"] = sha256(result)
        self.session.add(
            ExperimentEvaluationResult(experiment_id=row.id, plan_id=plan.id, result=result)
        )
        await self.session.flush()
        return result
