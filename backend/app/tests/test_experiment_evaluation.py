"""Formal measurements use synthetic sources only and roll back immutable history."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.experiment_evaluation import (
    ExperimentEvaluationApproval,
    ExperimentEvaluationPlan,
    ExperimentEvaluationResult,
)
from app.models.marketing_experiment import ExperimentStatus, MarketingExperiment
from app.models.publication import PublicationStatus
from app.models.publication_metrics import MetricsSource, PublicationMetricsSnapshot
from app.schemas.experiment import (
    ExperimentApproveRequest,
    ExperimentEvaluationCriteria,
    ExperimentEvaluationPlanCreate,
)
from app.services.analysis_freshness import sha256
from app.services.experiment_evaluation_service import summarize_group
from app.services.experiment_service import ExperimentService
from app.tests.test_experiments import apply, counts, fixture

NOW = datetime(2026, 12, 3, 10, tzinfo=UTC)
CRITERIA = {
    "target_age_seconds": 3600,
    "tolerance_seconds": 60,
    "min_baseline_publications": 1,
    "min_experiment_publications": 1,
    "success": {"basis": "ABSOLUTE_DELTA", "operator": "GTE", "threshold": "10"},
}


@pytest.fixture
async def evaluation_session(db_session):
    connection = await db_session.connection()
    async with AsyncSession(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    ) as session:
        yield session
    await db_session.rollback()


@pytest.fixture
async def independent_evaluation_session():
    """An owned schema permits a final delta run beside the public test suite."""
    from sqlalchemy.pool import NullPool

    from app.core.config import settings
    from app.core.database import create_async_engine
    from app.tests.test_hypothesis_lifecycle import isolated_schema

    control_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with AsyncSession(control_engine, expire_on_commit=False) as control:
            async with isolated_schema(control) as (factory, _engine):
                async with factory() as session:
                    yield session
    finally:
        await control_engine.dispose()


async def source(session, publication, value, *, observed=None, received=None):
    observed = observed or publication.published_at + timedelta(hours=1)
    metric = PublicationMetricsSnapshot(
        publication_id=publication.id,
        channel=publication.channel,
        observed_at=observed,
        created_at=received or observed,
        clicks=value,
        source=MetricsSource.MANUAL,
        metadata_={},
    )
    session.add(metric)
    await session.commit()
    return metric


async def setup_formal(session, *, baseline=100, criteria=None):
    user, campaign, _, _, action, pubs, config = await fixture(session)
    artifact = await apply(session, user, action, config)
    row = await session.get(MarketingExperiment, artifact.experiment_id)
    row.baseline_start, row.baseline_end = NOW - timedelta(days=4), NOW - timedelta(days=2)
    row.experiment_start, row.experiment_end = NOW + timedelta(days=1), NOW + timedelta(days=3)
    pubs[0].published_at = NOW - timedelta(days=3)
    pubs[1].published_at = None
    pubs[1].status = PublicationStatus.SCHEDULED
    pubs[1].scheduled_at = NOW + timedelta(days=2)
    await session.commit()
    metric = await source(session, pubs[0], baseline)
    service = ExperimentService(session)
    planned = await service.create_evaluation_plan(
        row.id,
        user,
        ExperimentEvaluationPlanCreate(
            expected_revision=0,
            criteria=criteria or CRITERIA,
            comment="Owner defines descriptive criteria",
        ),
        now=NOW - timedelta(minutes=1),
    )
    plan = planned.evaluation_plans[-1]
    consent = ExperimentApproveRequest(
        expected_plan_id=plan.id,
        expected_plan_hash=plan.plan_hash,
        attests_hypothesis_criterion=True,
    )
    return user, campaign, pubs, row, metric, service, consent


async def complete(session, pubs, row, service, *, value=120, received=None, observed=None):
    pubs[1].status = PublicationStatus.PUBLISHED
    pubs[1].published_at = NOW + timedelta(days=2)
    await session.commit()
    metric = await source(session, pubs[1], value, observed=observed, received=received)
    assert await service.advance(now=row.experiment_end) == [row.id]
    assert (await service.get(row.id)).status is ExperimentStatus.RUNNING
    deadline = row.experiment_end + timedelta(hours=1, seconds=60)
    assert await service.advance(now=deadline) == [row.id]
    result = await service.response(row)
    assert await service.advance(now=deadline + timedelta(days=1)) == []
    return result, metric


@pytest.mark.parametrize(
    "value,outcome", [(120, "MET"), (105, "NOT_MET"), (None, "INSUFFICIENT_DATA")]
)
async def test_planned_publications_approve_measure_and_preserve_sources(
    evaluation_session, value, outcome
):
    session = evaluation_session
    user, _, pubs, row, baseline, service, consent = await setup_formal(session)
    before = await counts(session)
    approved = await service.approve(row.id, user, consent, now=NOW)
    assert approved.status == "APPROVED" and pubs[1].status == "SCHEDULED"
    assert approved.evaluation_approval.baseline_evidence["observations"][0]["snapshot_id"] == str(
        baseline.id
    )
    result, current = await complete(session, pubs, row, service, value=value)
    assert result.status == "COMPLETED" and result.evaluation_outcome == outcome
    assert result.evaluation_result["causal_effect_status"] == "NOT_ESTABLISHED"
    assert result.evaluation_status == "EVALUATED"
    assert await counts(session) == before
    assert result.evaluation_result["source_ids"] == sorted(
        [f"metrics_snapshot:{baseline.id}", f"metrics_snapshot:{current.id}"]
    )
    evidence = result.evaluation_result
    assert evidence["input_digest"] == sha256(evidence["frozen_inputs"])
    assert evidence["result_digest"] == sha256(
        {k: v for k, v in evidence.items() if k != "result_digest"}
    )
    assert (await service.approve(row.id, user)).evaluation_result == evidence


@pytest.mark.parametrize(
    "baseline,basis,expected",
    [
        (0, "ABSOLUTE_DELTA", "MET"),
        (0, "PERCENT_DELTA", "INSUFFICIENT_DATA"),
        (None, "ABSOLUTE_DELTA", "INSUFFICIENT_DATA"),
        (100, "PERCENT_DELTA", "MET"),
    ],
)
async def test_null_zero_and_exact_threshold(evaluation_session, baseline, basis, expected):
    criteria = deepcopy(CRITERIA)
    criteria["success"] = {
        "basis": basis,
        "operator": "GTE",
        "threshold": "20.00000000000000000000000000000",
    }
    user, _, pubs, row, _, service, consent = await setup_formal(
        evaluation_session, baseline=baseline, criteria=criteria
    )
    await service.approve(row.id, user, consent, now=NOW)
    result, _ = await complete(evaluation_session, pubs, row, service)
    assert result.evaluation_outcome == expected
    if baseline == 0:
        assert result.evaluation_result["percent_delta"] is None
    if baseline is None:
        assert result.evaluation_result["groups"]["BASELINE"]["mean"] is None


@pytest.mark.parametrize(
    "observed_delta,received_delta,expected",
    [
        (-1, 0, "INSUFFICIENT_DATA"),
        (0, 0, "MET"),
        (60, 0, "MET"),
        (61, 0, "INSUFFICIENT_DATA"),
        (0, 1, "INSUFFICIENT_DATA"),
    ],
)
async def test_age_inclusive_boundaries_and_receipt_cutoff(
    evaluation_session, observed_delta, received_delta, expected
):
    user, _, pubs, row, _, service, consent = await setup_formal(evaluation_session)
    await service.approve(row.id, user, consent, now=NOW)
    deadline = row.experiment_end + timedelta(hours=1, seconds=60)
    result, _ = await complete(
        evaluation_session,
        pubs,
        row,
        service,
        observed=NOW + timedelta(days=2, hours=1, seconds=observed_delta),
        received=deadline + timedelta(seconds=received_delta),
    )
    assert result.evaluation_outcome == expected


async def test_baseline_frozen_before_late_backdated_or_revised_metrics(evaluation_session):
    user, _, pubs, row, baseline, service, consent = await setup_formal(evaluation_session)
    early = await source(evaluation_session, pubs[0], 999, received=NOW + timedelta(seconds=1))
    await service.approve(row.id, user, consent, now=NOW)
    later = await source(evaluation_session, pubs[0], 888, received=NOW - timedelta(seconds=2))
    await evaluation_session.execute(
        update(PublicationMetricsSnapshot)
        .where(PublicationMetricsSnapshot.id == baseline.id)
        .values(clicks=777)
    )
    await evaluation_session.commit()
    result, _ = await complete(evaluation_session, pubs, row, service)
    assert result.evaluation_result["groups"]["BASELINE"]["mean"] == "100"
    assert str(early.id) not in str(result.evaluation_result)
    assert str(later.id) not in str(result.evaluation_result)


async def test_draft_revisions_and_consent_are_exact(evaluation_session):
    session = evaluation_session
    user, _, _, row, _, service, consent = await setup_formal(session)
    with pytest.raises(AppError, match="revision changed") as error:
        await service.create_evaluation_plan(
            row.id,
            user,
            ExperimentEvaluationPlanCreate(
                expected_revision=0, criteria=CRITERIA, comment="Competing stale edit"
            ),
        )
    assert error.value.code == "EXPERIMENT_PLAN_STALE"
    second = await service.create_evaluation_plan(
        row.id,
        user,
        ExperimentEvaluationPlanCreate(
            expected_revision=1, criteria=CRITERIA, comment="Second immutable plan"
        ),
        now=NOW,
    )
    with pytest.raises(AppError) as error:
        await service.approve(row.id, user, consent, now=NOW)
    assert error.value.code == "EXPERIMENT_PLAN_STALE"
    latest = second.evaluation_plans[-1]
    exact_consent = consent.model_copy(
        update={"expected_plan_id": latest.id, "expected_plan_hash": latest.plan_hash}
    )
    await service.approve(row.id, user, exact_consent, now=NOW)
    with pytest.raises(AppError) as error:
        await service.create_evaluation_plan(
            row.id,
            user,
            ExperimentEvaluationPlanCreate(
                expected_revision=2, criteria=CRITERIA, comment="Forbidden silent revision"
            ),
        )
    assert error.value.code == "EXPERIMENT_PLAN_FROZEN"


@pytest.mark.parametrize("clock", [NOW - timedelta(days=3), NOW + timedelta(days=1)])
async def test_approval_is_pre_start_and_after_baseline_age_window(evaluation_session, clock):
    user, _, _, row, _, service, consent = await setup_formal(evaluation_session)
    with pytest.raises(AppError) as error:
        await service.approve(row.id, user, consent, now=clock)
    assert error.value.code == "EXPERIMENT_APPROVAL_WINDOW"


async def test_no_plan_no_execution_and_manager_authorization(evaluation_session):
    user, _, _, row, _, service, _ = await setup_formal(evaluation_session)
    with pytest.raises(AppError) as error:
        await service.approve(row.id, user)
    assert error.value.code == "EXPERIMENT_PLAN_REQUIRED"
    user.is_active = False
    await evaluation_session.commit()
    with pytest.raises(AppError) as error:
        await service.create_evaluation_plan(
            row.id,
            user,
            ExperimentEvaluationPlanCreate(
                expected_revision=1, criteria=CRITERIA, comment="Unauthorized"
            ),
        )
    assert error.value.code == "FORBIDDEN"


@pytest.mark.parametrize(
    "table,mutation",
    [
        (ExperimentEvaluationPlan, "UPDATE"),
        (ExperimentEvaluationPlan, "DELETE"),
        (ExperimentEvaluationApproval, "DELETE"),
        (ExperimentEvaluationApproval, "UPDATE"),
        (ExperimentEvaluationResult, "DELETE"),
        (ExperimentEvaluationResult, "UPDATE"),
    ],
)
async def test_database_evidence_is_immutable(evaluation_session, table, mutation):
    user, _, pubs, row, _, service, consent = await setup_formal(evaluation_session)
    await service.approve(row.id, user, consent, now=NOW)
    await complete(evaluation_session, pubs, row, service)
    with pytest.raises(IntegrityError):
        async with evaluation_session.begin_nested():
            statement = (
                delete(table)
                if mutation == "DELETE"
                else update(table).values(
                    **(
                        {"revision": 9}
                        if table is ExperimentEvaluationPlan
                        else {"plan_hash": "0" * 64}
                        if table is ExperimentEvaluationApproval
                        else {"result": {}}
                    )
                )
            )
            await evaluation_session.execute(statement)
    assert (await service.response(row)).evaluation_outcome == "MET"


@pytest.mark.parametrize(
    "field,value", [("baseline_end", NOW), ("success_metric", "VIEWS"), ("status", "DRAFT")]
)
async def test_approved_inputs_cannot_be_rewritten(evaluation_session, field, value):
    user, _, _, row, _, service, consent = await setup_formal(evaluation_session)
    await service.approve(row.id, user, consent, now=NOW)
    with pytest.raises(IntegrityError):
        async with evaluation_session.begin_nested():
            await evaluation_session.execute(
                update(MarketingExperiment)
                .where(MarketingExperiment.id == row.id)
                .values(**{field: value})
            )


@pytest.mark.parametrize(
    "threshold", ["1e999999999", "NaN", "Infinity", "-Infinity", "x", "1" * 121]
)
def test_untrusted_threshold_range_is_bounded(threshold):
    data = deepcopy(CRITERIA)
    data["success"]["threshold"] = threshold
    with pytest.raises(ValidationError):
        ExperimentEvaluationCriteria.model_validate(data)


async def test_negative_imported_count_is_preserved_and_insufficient(
    independent_evaluation_session,
):
    evaluation_session = independent_evaluation_session
    user, _, pubs, row, _, service, consent = await setup_formal(evaluation_session, baseline=-10)
    await service.approve(row.id, user, consent, now=NOW)
    response, _ = await complete(evaluation_session, pubs, row, service, value=0)
    result = response.evaluation_result
    assert response.evaluation_outcome == "INSUFFICIENT_DATA"
    baseline = result["groups"]["BASELINE"]["observations"][0]
    assert baseline["raw_value"] == "-10" and baseline["value"] is None
    assert "INVALID_METRIC_VALUE" in {item["code"] for item in result["reasons"]}


@pytest.mark.parametrize("mismatch", [None, "publication", "version", "channel"])
async def test_imported_placement_is_bound_to_exact_source(
    independent_evaluation_session, mismatch
):
    evaluation_session = independent_evaluation_session
    from app.models.content import ContentChannel
    from app.models.publication import (
        LegacyExternalPlacement,
        LegacyPublicationAttempt,
        PublicationClaimEvent,
    )

    session = evaluation_session
    user, _, pubs, row, metric, service, consent = await setup_formal(session)
    channel = ContentChannel.VK if mismatch == "channel" else pubs[0].channel
    stamp = pubs[0].published_at
    claim = PublicationClaimEvent(
        publication_id=pubs[1].id if mismatch == "publication" else pubs[0].id,
        content_version_id=pubs[1].content_version_id
        if mismatch == "version"
        else pubs[0].content_version_id,
        channel=channel,
        claim_digest="a" * 64,
        event_type="legacy.social.claimed",
        schema_version=1,
        delivery_owner="legacy_direct",
        created_at=stamp,
    )
    session.add(claim)
    await session.flush()
    session.add(
        LegacyPublicationAttempt(
            claim_event_id=claim.id,
            status="SUCCEEDED",
            started_at=stamp,
            finished_at=stamp,
            external_id="123",
            provider_target_id="-100",
        )
    )
    await session.flush()
    placement = LegacyExternalPlacement(
        claim_event_id=claim.id,
        channel=channel,
        provider_target_id="-100",
        external_id="123",
        confirmed_at=stamp,
    )
    session.add(placement)
    await session.flush()
    metric.external_placement_id = placement.id
    metric.source = MetricsSource.PROVIDER
    await session.commit()
    later = await source(
        session, pubs[0], 999, observed=pubs[0].published_at + timedelta(hours=1, seconds=30)
    )
    await service.approve(row.id, user, consent, now=NOW)
    response, _ = await complete(session, pubs, row, service)
    result = response.evaluation_result
    observation = result["groups"]["BASELINE"]["observations"][0]
    assert observation["snapshot_id"] == str(metric.id)
    assert observation["raw_value"] == "100"
    assert observation["external_placement_id"] == str(placement.id)
    assert observation["external_placement"]["claim_event_id"] == str(claim.id)
    assert str(later.id) not in str(result)
    assert response.evaluation_outcome == ("INSUFFICIENT_DATA" if mismatch else "MET")
    assert ("INVALID_SOURCE_PLACEMENT" in {item["code"] for item in result["reasons"]}) == bool(
        mismatch
    )


def test_partial_cohort_and_owner_minimum_are_separate_from_power():
    group = summarize_group(
        [
            {"value": "0", "reasons": []},
            {"value": None, "reasons": [{"code": "NULL_VALUE"}]},
        ],
        2,
        "EXPERIMENT",
    )
    assert group["measured_count"] == 1 and group["mean"] == "0"
    assert {item["code"] for item in group["reasons"]} == {
        "NULL_VALUE",
        "MINIMUM_COUNT",
        "INCOMPLETE_COVERAGE",
    }
