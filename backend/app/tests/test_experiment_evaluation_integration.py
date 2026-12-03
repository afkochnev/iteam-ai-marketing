"""Integration boundaries: exact criteria, freshness, API and competing commands."""

import asyncio
from copy import deepcopy
from datetime import timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.models.content import ContentChannel
from app.models.marketing_experiment import ExperimentStatus, MarketingExperimentPublication
from app.models.publication import PublicationStatus
from app.models.publication_metrics import PublicationMetricsSnapshot
from app.schemas.experiment import ExperimentEvaluationPlanCreate
from app.services.analysis_freshness import compare_inputs, sha256
from app.services.experiment_evaluation_service import ExperimentEvaluationService
from app.services.experiment_service import ExperimentService
from app.services.feedback_service import FeedbackService
from app.services.performance_evidence import evidence_fingerprint
from app.tests.test_experiment_evaluation import (
    CRITERIA,
    NOW,
    complete,
    setup_formal,
    source,
)
from app.tests.test_experiment_evaluation import evaluation_session as shared_evaluation_fixture
from app.tests.test_hypothesis_lifecycle import isolated_schema

evaluation_session = shared_evaluation_fixture


@pytest.mark.parametrize(
    "kind,code",
    [
        ("touch", "EXPERIMENT_WINDOWS_NOT_COMPARABLE"),
        ("duration", "EXPERIMENT_WINDOWS_NOT_COMPARABLE"),
        ("channel", "EXPERIMENT_MIXED_CHANNELS"),
        ("minimum", "EXPERIMENT_MINIMUM_EXCEEDS_COHORT"),
    ],
)
async def test_unsupported_designs_are_explicit(evaluation_session, kind, code):
    user, _, pubs, row, _, service, _ = await setup_formal(evaluation_session)
    data = deepcopy(CRITERIA)
    if kind == "touch":
        row.baseline_end = row.experiment_start
    elif kind == "duration":
        row.experiment_end += timedelta(seconds=1)
    elif kind == "channel":
        pubs[1].channel = ContentChannel.VK
    else:
        data["min_experiment_publications"] = 2
    await evaluation_session.commit()
    with pytest.raises(AppError) as error:
        await service.create_evaluation_plan(
            row.id,
            user,
            ExperimentEvaluationPlanCreate(
                expected_revision=1, criteria=data, comment="Unsupported design"
            ),
        )
    assert error.value.code == code


async def test_no_cherry_picking_later_nonnull_baseline_snapshot(evaluation_session):
    user, _, pubs, row, baseline, service, consent = await setup_formal(evaluation_session)
    await evaluation_session.execute(
        update(PublicationMetricsSnapshot)
        .where(PublicationMetricsSnapshot.id == baseline.id)
        .values(observed_at=pubs[0].published_at + timedelta(hours=1, seconds=10))
    )
    first = await source(evaluation_session, pubs[0], None)
    approved = await service.approve(row.id, user, consent, now=NOW)
    frozen = approved.evaluation_approval.baseline_evidence["observations"][0]
    assert frozen["snapshot_id"] == str(first.id) and frozen["value"] is None
    result, _ = await complete(evaluation_session, pubs, row, service)
    assert result.evaluation_outcome == "INSUFFICIENT_DATA"


async def test_frozen_plan_approval_and_results_change_freshness(evaluation_session):
    user, campaign, pubs, row, _, service, consent = await setup_formal(evaluation_session)
    feedback = FeedbackService(evaluation_session)
    old = await feedback._input_snapshot(campaign.id)
    next_plan = await service.create_evaluation_plan(
        row.id,
        user,
        ExperimentEvaluationPlanCreate(
            expected_revision=1, criteria=CRITERIA, comment="Owner explicitly revised criteria"
        ),
        now=NOW - timedelta(seconds=1),
    )
    changed = await feedback._input_snapshot(campaign.id)
    assert evidence_fingerprint(old) == evidence_fingerprint(changed)
    assert old["experiment_evaluations"][0]["plans"][0]["plan_hash"] == consent.expected_plan_hash

    def compare(before, after):
        result = compare_inputs(
            before,
            after,
            digest=before["analysis_context"]["digest"],
            version=1,
            snapshot_digest=sha256(before),
        )
        assert "EXPERIMENTS_CHANGED" in {item["code"] for item in result["reasons"]}
        assert result["status"] != "CURRENT"

    compare(old, changed)
    latest = next_plan.evaluation_plans[-1]
    consent = consent.model_copy(
        update={"expected_plan_id": latest.id, "expected_plan_hash": latest.plan_hash}
    )
    await service.approve(row.id, user, consent, now=NOW)
    approved = await feedback._input_snapshot(campaign.id)
    compare(changed, approved)
    await complete(evaluation_session, pubs, row, service)
    completed = await feedback._input_snapshot(campaign.id)
    compare(approved, completed)
    frozen = completed["experiment_evaluations"][0]
    assert frozen["evaluation_result"]["outcome"] == "MET"
    assert frozen["approval"]["plan_hash"] == latest.plan_hash
    assert len(old["experiment_evaluations"][0]["plans"]) == 1


@pytest.mark.parametrize("race", ["revision", "approval", "complete"])
async def test_real_postgres_competing_evaluation_commands(db_session, race):
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as setup_session:
            user, _, pubs, row, _, service, consent = await setup_formal(setup_session)
            if race == "complete":
                await service.approve(row.id, user, consent, now=NOW)
                pubs[1].status = PublicationStatus.PUBLISHED
                pubs[1].published_at = NOW + timedelta(days=2)
                await setup_session.commit()
                await source(setup_session, pubs[1], 120)

            async def command():
                async with factory() as session:
                    worker = ExperimentService(session)
                    try:
                        if race == "revision":
                            result = await worker.create_evaluation_plan(
                                row.id,
                                user,
                                ExperimentEvaluationPlanCreate(
                                    expected_revision=1,
                                    criteria=CRITERIA,
                                    comment="Concurrent revision",
                                ),
                                now=NOW,
                            )
                            return result.evaluation_plans[-1].revision
                        if race == "approval":
                            return (await worker.approve(row.id, user, consent, now=NOW)).status
                        return await worker.advance(now=row.experiment_end + timedelta(days=1))
                    except AppError as error:
                        return error.code

            first, second = await asyncio.gather(command(), command())
            if race == "revision":
                assert {first, second} == {2, "EXPERIMENT_PLAN_STALE"}
            elif race == "approval":
                assert first == second == "APPROVED"
            else:
                assert len(first) + len(second) == 1
                assert (await service.response(row)).evaluation_outcome == "MET"


async def test_membership_cannot_move_while_original_approval_is_uncommitted(db_session):
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as first, factory() as second:
            user, _, _, row, _, service, consent = await setup_formal(first)
            from app.models.marketing_experiment import MarketingExperiment
            from app.models.optimization import CampaignOptimizationAction

            action = await first.get(CampaignOptimizationAction, row.source_optimization_action_id)
            clone_action = CampaignOptimizationAction(
                **{
                    column.key: getattr(action, column.key)
                    for column in CampaignOptimizationAction.__table__.columns
                    if column.key
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "position",
                        "source_recommendation_index",
                    }
                },
                position=action.position + 100,
                source_recommendation_index=100,
            )
            first.add(clone_action)
            await first.flush()
            destination = MarketingExperiment(
                **{
                    column.key: getattr(row, column.key)
                    for column in MarketingExperiment.__table__.columns
                    if column.key
                    not in {"id", "created_at", "updated_at", "source_optimization_action_id"}
                },
                source_optimization_action_id=clone_action.id,
            )
            first.add(destination)
            await first.commit()
            locked = await service.locked(row.id)
            # The old parent and its approval are deliberately uncommitted.
            await ExperimentEvaluationService(first).approve(locked, user, consent, now=NOW)
            with pytest.raises(IntegrityError, match="cannot move between parents"):
                async with second.begin_nested():
                    await second.execute(
                        update(MarketingExperimentPublication)
                        .where(MarketingExperimentPublication.experiment_id == row.id)
                        .values(experiment_id=destination.id)
                    )
            locked.status = ExperimentStatus.APPROVED
            locked.approved_by_user_id = user.id
            locked.approved_at = NOW
            await first.commit()
            assert len((await service.response(locked)).publications) == 2


@pytest.mark.parametrize(
    "value,outcome,decision",
    [
        (120, "MET", "SUPPORTED"),
        (105, "NOT_MET", "NOT_SUPPORTED"),
        (None, "INSUFFICIENT_DATA", "INCONCLUSIVE"),
    ],
)
async def test_exact_hypothesis_formal_decision_evidence(
    evaluation_session, value, outcome, decision
):
    from app.models.hypothesis_lifecycle import HypothesisDecision, HypothesisDecisionResult
    from app.models.workspace import (
        DEFAULT_WORKSPACE_ID,
        Workspace,
        WorkspaceMembership,
        WorkspaceRole,
    )
    from app.schemas.hypothesis import HypothesisDecisionCreate, HypothesisStatusCommand
    from app.services.hypothesis_lifecycle_service import HypothesisLifecycleService
    from app.tests.test_hypothesis_lifecycle import approved

    session = evaluation_session
    user, campaign, pubs, row, _, experiment_service, _ = await setup_formal(session)
    workspace = await session.get(Workspace, DEFAULT_WORKSPACE_ID)
    if workspace is None:
        session.add(
            Workspace(
                id=DEFAULT_WORKSPACE_ID, name="Formal measurement", slug="formal", is_default=True
            )
        )
        await session.flush()
    session.add(
        WorkspaceMembership(
            workspace_id=DEFAULT_WORKSPACE_ID, user_id=user.id, role=WorkspaceRole.MARKETING_MANAGER
        )
    )
    await session.commit()
    hypotheses = HypothesisLifecycleService(session)
    detail = await approved(session, user, campaign)
    version = detail.versions[0]
    detail = await hypotheses.set_status(
        campaign.id,
        detail.id,
        user,
        HypothesisStatusCommand(
            expected_revision=detail.revision, status="ACTIVE", comment="Explicit activation"
        ),
    )
    await hypotheses.bind_experiment(campaign.id, version.id, row, user)
    await session.commit()
    revised = await experiment_service.create_evaluation_plan(
        row.id,
        user,
        ExperimentEvaluationPlanCreate(
            expected_revision=1, criteria=CRITERIA, comment="Exact approved hypothesis criterion"
        ),
        now=NOW,
    )
    plan = revised.evaluation_plans[-1]
    from app.schemas.experiment import ExperimentApproveRequest

    consent = ExperimentApproveRequest(
        expected_plan_id=plan.id,
        expected_plan_hash=plan.plan_hash,
        attests_hypothesis_criterion=True,
    )
    await experiment_service.approve(row.id, user, consent, now=NOW)
    result, _ = await complete(session, pubs, row, experiment_service, value=value)
    assert result.evaluation_outcome == outcome
    detail = await hypotheses.detail(user.id, campaign.id, detail.id)
    payload = HypothesisDecisionCreate(
        expected_revision=detail.revision,
        version_id=version.id,
        result=decision,
        criterion=version.snapshot["verification_criterion"],
        evidence_summary="Human assessment, not causal proof",
        limitations=["Descriptive observations only"],
        experiment_ids=[row.id],
    )
    if outcome == "INSUFFICIENT_DATA":
        with pytest.raises(AppError) as error:
            await hypotheses.record_decision(
                campaign.id,
                detail.id,
                user,
                payload.model_copy(update={"result": HypothesisDecisionResult.SUPPORTED}),
            )
        assert error.value.code == "HYPOTHESIS_DECISION_INSUFFICIENT_EVIDENCE"
        with pytest.raises(IntegrityError, match="requires sufficient formal"):
            async with session.begin_nested():
                _, head = await hypotheses._locked(user, campaign.id, detail.id, detail.revision)
                event = await hypotheses._event(
                    head,
                    user,
                    "DECISION_RECORDED",
                    "Invalid conclusive result",
                    version_id=version.id,
                )
                session.add(
                    HypothesisDecision(
                        version_id=version.id,
                        workspace_id=DEFAULT_WORKSPACE_ID,
                        campaign_id=campaign.id,
                        event_id=event.id,
                        result="SUPPORTED",
                        criterion=payload.criterion,
                        evidence_summary=payload.evidence_summary,
                        limitations=payload.limitations,
                        experiment_results={str(row.id): {}},
                        recorded_by=user.id,
                    )
                )
                await session.flush()
    recorded = await hypotheses.record_decision(campaign.id, detail.id, user, payload)
    assert recorded.decisions[0].result == decision
    assert (
        recorded.decisions[0].experiment_results[str(row.id)]["result_data"]["evaluation_outcome"]
        == outcome
    )


async def test_api_plan_revision_and_explicit_consent(client, evaluation_session):
    from app.core.config import settings
    from app.core.database import get_db_session
    from app.main import app
    from app.services.auth_service import AuthService

    async def override():
        yield evaluation_session

    app.dependency_overrides[get_db_session] = override
    user, _, _, row, _, _, _ = await setup_formal(evaluation_session)
    path = f"/api/v1/experiments/{row.id}"
    assert (await client.post(path + "/evaluation-plans", json={})).status_code == 401
    client.cookies.set(settings.auth_cookie_name, AuthService.create_access_token(user))
    assert (await client.post(path + "/approve")).status_code == 409
    response = await client.post(
        path + "/evaluation-plans",
        json={"expected_revision": 1, "criteria": CRITERIA, "comment": "Human API revision"},
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["evaluation_plans"]) == 2
    assert (
        await client.post(
            path + "/evaluation-plans",
            json={"expected_revision": 1, "criteria": CRITERIA, "comment": "Stale edit"},
        )
    ).status_code == 409
    latest = response.json()["evaluation_plans"][-1]
    assert (
        await client.post(
            path + "/approve",
            json={
                "expected_plan_id": latest["id"],
                "expected_plan_hash": latest["plan_hash"],
                "attests_hypothesis_criterion": False,
            },
        )
    ).status_code == 422
