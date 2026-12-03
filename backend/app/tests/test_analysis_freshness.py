"""Freshness compares exact inputs without changing historical reports or paying a model."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.database import async_session_factory
from app.core.errors import AppError
from app.models.agent_run import AgentRun
from app.models.campaign_kpi import CampaignKPI, KPIComparison, KPIMetric
from app.models.content import ContentChannel
from app.models.knowledge import KnowledgeItem, KnowledgeSource, KnowledgeSourceStatus
from app.models.knowledge_pack import KnowledgePackItem
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.publication import Publication, PublicationStatus
from app.models.task import Task, TaskStatus
from app.services.analysis_freshness import compare_inputs, freeze_context, sha256
from app.services.feedback_service import FeedbackService
from app.services.performance_analysis_discovery_service import PerformanceAnalysisDiscoveryService
from app.services.performance_evidence import evidence_fingerprint
from app.tests.test_optimization_apply import setup_action
from app.tests.test_performance_analysis import fixture


def inputs():
    return {
        "campaign_id": "campaign",
        "strategy_version": 1,
        "campaign": {
            "goal": "Find customers",
            "strategy": {"audience": "Owners", "steps": ["a", "b"]},
        },
        "campaign_kpis": [
            {"id": "kpi", "metric": "VIEWS", "target_value": "10.00", "is_active": True}
        ],
        "knowledge_context": {
            "available": True,
            "input_versions": [{"id": "item", "digest": "old"}],
            "items": [],
        },
        "publication_metrics_snapshot_ids": ["metric"],
        "marketing_feedback_ids": ["feedback"],
        "completed_experiment_ids": [],
        "completed_experiments": [],
    }


def comparison(old, current):
    return compare_inputs(
        old,
        freeze_context(current),
        digest=old["analysis_context"]["digest"],
        version=1,
        snapshot_digest=sha256(old),
    )


@pytest.mark.parametrize(
    "kind,reason,status",
    [
        ("goal", "GOAL_CHANGED", "CONTEXT_CHANGED"),
        ("strategy", "STRATEGY_CHANGED", "CONTEXT_CHANGED"),
        ("version", "STRATEGY_CHANGED", "CONTEXT_CHANGED"),
        ("kpi", "KPI_CHANGED", "CONTEXT_CHANGED"),
        ("knowledge", "KNOWLEDGE_CHANGED", "CONTEXT_CHANGED"),
        ("metrics", "METRICS_CHANGED", "NEW_EVIDENCE"),
        ("experiments", "EXPERIMENTS_CHANGED", "NEW_EVIDENCE"),
        ("feedback", "FEEDBACK_CHANGED", "NEW_EVIDENCE"),
    ],
)
def test_exact_change_categories_and_independent_evidence_identity(kind, reason, status):
    old = freeze_context(inputs())
    current = deepcopy(old)
    if kind == "goal":
        current["campaign"]["goal"] = "Retain customers"
    elif kind == "strategy":
        current["campaign"]["strategy"]["audience"] = "Managers"
    elif kind == "version":
        current["strategy_version"] += 1
    elif kind == "kpi":
        current["campaign_kpis"][0]["target_value"] = "20"
    elif kind == "knowledge":
        current["knowledge_context"]["input_versions"][0]["digest"] = "new"
    elif kind == "metrics":
        current["publication_metrics_snapshot_ids"].append("new-metric")
    elif kind == "feedback":
        current["marketing_feedback_ids"].append("new-feedback")
    else:
        current["completed_experiment_ids"].append("new-experiment")
    result = comparison(old, current)
    assert result["status"] == status
    assert reason in {item["code"] for item in result["reasons"]}
    assert (evidence_fingerprint(old) == evidence_fingerprint(current)) == (
        status == "CONTEXT_CHANGED"
    )
    assert old == freeze_context(inputs())


def test_canonical_context_ignores_layout_order_and_exact_decimal_representation():
    old = freeze_context(inputs())
    current = deepcopy(old)
    current["campaign"]["goal"] = "  Find\n customers  "
    current["campaign"]["strategy"] = {"steps": ["a", "b"], "audience": " Owners "}
    current["campaign_kpis"][0]["target_value"] = "10"
    current["publication_metrics_snapshot_ids"] = ["metric", "metric"]
    current["campaign"]["name"] = "A decorative rename"
    assert comparison(old, current)["status"] == "CURRENT"
    current["campaign"]["strategy"]["steps"].reverse()
    assert comparison(old, current)["status"] == "CONTEXT_CHANGED"


def test_legacy_and_tampered_snapshots_never_claim_current():
    current = freeze_context(inputs())
    assert (
        compare_inputs(inputs(), current, digest=None, version=None, snapshot_digest=None)["status"]
        == "UNKNOWN"
    )
    old = deepcopy(current)
    old["campaign"]["goal"] = "tampered"
    result = compare_inputs(
        old,
        current,
        digest=current["analysis_context"]["digest"],
        version=1,
        snapshot_digest=sha256(current),
    )
    assert result["reasons"][0]["code"] == "SNAPSHOT_INTEGRITY_UNKNOWN"


async def completed_parent(session):
    user, campaign, *_ = await fixture(session)
    row = await FeedbackService(session).prepare_analysis(campaign.id)
    row.status = FeedbackAnalysisStatus.ACCEPTED
    row.generated_at = row.reviewed_at = datetime.now(UTC)
    row.reviewed_by_user_id = user.id
    row.created_at = datetime.now(UTC) - timedelta(hours=25)
    task = await session.get(Task, row.task_id)
    task.status = TaskStatus.COMPLETED
    await session.commit()
    return user, campaign, row


async def test_context_only_discovery_zero_new_tasks_and_explicit_reanalysis_preserves_history(
    db_session,
):
    user, campaign, original = await completed_parent(db_session)
    old_snapshot = deepcopy(original.input_snapshot)
    old_approval = (original.status, original.reviewed_at, original.reviewed_by_user_id)
    old_fingerprint = original.evidence_fingerprint
    campaign.goal = "A revised business goal"
    await db_session.commit()
    service = FeedbackService(db_session)
    freshness = await service.freshness(original)
    assert freshness["status"] == "CONTEXT_CHANGED" and freshness["reanalysis_allowed"] is True
    assert (await service.prepare_analysis(campaign.id)).id == original.id
    assert await PerformanceAnalysisDiscoveryService(db_session).discover() == []
    assert await db_session.scalar(select(func.count()).select_from(MarketingFeedbackAnalysis)) == 1
    assert await db_session.scalar(select(func.count()).select_from(AgentRun)) == 0
    replacement = await service.reanalyze(
        original.id,
        user.id,
        expected_context_digest=freshness["current_context_digest"],
        expected_evidence_fingerprint=freshness["current_evidence_fingerprint"],
    )
    same = await service.reanalyze(
        original.id,
        user.id,
        expected_context_digest=freshness["current_context_digest"],
        expected_evidence_fingerprint=freshness["current_evidence_fingerprint"],
    )
    assert replacement.id == same.id != original.id
    assert replacement.parent_analysis_id == original.id
    assert replacement.evidence_fingerprint == old_fingerprint
    assert replacement.analysis_context_digest != original.analysis_context_digest
    assert replacement.input_snapshot["campaign"]["goal"] == campaign.goal
    assert original.input_snapshot == old_snapshot
    assert (original.status, original.reviewed_at, original.reviewed_by_user_id) == old_approval
    assert replacement.agent_run_id is None and replacement.status is FeedbackAnalysisStatus.DRAFT
    assert await db_session.scalar(select(func.count()).select_from(AgentRun)) == 0
    assert (await service.freshness(replacement))["status"] == "CURRENT"


async def test_cooldown_and_changed_input_confirmation_fail_closed(db_session):
    user, campaign, original = await completed_parent(db_session)
    original.created_at = datetime.now(UTC)
    campaign.goal = "Changed goal"
    await db_session.commit()
    service = FeedbackService(db_session)
    state = await service.freshness(original)
    assert state["reanalysis_allowed"] is False and state["cooldown_until"] is not None
    with pytest.raises(AppError) as error:
        await service.reanalyze(
            original.id,
            user.id,
            expected_context_digest=state["current_context_digest"],
            expected_evidence_fingerprint=state["current_evidence_fingerprint"],
        )
    assert error.value.code == "ANALYSIS_COOLDOWN"
    await db_session.rollback()
    await db_session.refresh(original)
    await db_session.refresh(user)
    original.created_at = datetime.now(UTC) - timedelta(hours=25)
    await db_session.commit()
    with pytest.raises(AppError) as error:
        await service.reanalyze(
            original.id,
            user.id,
            expected_context_digest="0" * 64,
            expected_evidence_fingerprint=state["current_evidence_fingerprint"],
        )
    assert error.value.code == "ANALYSIS_CONTEXT_CHANGED"
    await db_session.rollback()
    assert await db_session.scalar(select(func.count()).select_from(MarketingFeedbackAnalysis)) == 1


async def test_new_interpretation_input_is_database_immutable(db_session):
    _, campaign, *_ = await fixture(db_session)
    row = await FeedbackService(db_session).prepare_analysis(campaign.id)
    old_snapshot = deepcopy(row.input_snapshot)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                update(MarketingFeedbackAnalysis)
                .where(MarketingFeedbackAnalysis.id == row.id)
                .values(input_snapshot={"tampered": True})
            )
    await db_session.refresh(row)
    assert row.input_snapshot == old_snapshot


async def test_concurrent_reanalysis_is_one_immutable_interpretation(db_session):
    user, campaign, original = await completed_parent(db_session)
    campaign.goal = "Concurrent revised goal"
    await db_session.commit()
    state = await FeedbackService(db_session).freshness(original)

    async def request():
        async with async_session_factory() as session:
            row = await FeedbackService(session).reanalyze(
                original.id,
                user.id,
                expected_context_digest=state["current_context_digest"],
                expected_evidence_fingerprint=state["current_evidence_fingerprint"],
            )
            return row.id

    ids = await asyncio.wait_for(asyncio.gather(request(), request()), timeout=20)
    assert ids[0] == ids[1]
    assert await db_session.scalar(select(func.count()).select_from(MarketingFeedbackAnalysis)) == 2


@pytest.mark.parametrize("kind", ["goal", "strategy", "kpi"])
async def test_stale_accepted_snapshot_blocks_new_use_without_revoking_approval(db_session, kind):
    _, campaign, original = await completed_parent(db_session)
    if kind == "goal":
        campaign.goal = "Changed"
    elif kind == "strategy":
        campaign.strategy = {"audience": "Changed"}
    else:
        db_session.add(
            CampaignKPI(
                campaign_id=campaign.id,
                metric=KPIMetric.VIEWS,
                target_value=10,
                comparison=KPIComparison.GTE,
                period_start=datetime.now(UTC),
                period_end=datetime.now(UTC) + timedelta(days=1),
                is_active=True,
            )
        )
    await db_session.commit()
    with pytest.raises(AppError) as error:
        await FeedbackService(db_session).accepted_snapshot(original.id, campaign.id)
    assert error.value.code == "ANALYSIS_STALE"
    assert original.status is FeedbackAnalysisStatus.ACCEPTED


@pytest.mark.parametrize("kind", ["source_content", "availability", "excerpt"])
async def test_knowledge_revision_or_revocation_is_detected_and_old_excerpts_are_frozen(
    db_session, kind
):
    user, campaign, article, version, *_ = await setup_action(db_session)
    publication = Publication(
        campaign_id=campaign.id,
        content_item_id=article.id,
        content_version_id=version.id,
        channel=ContentChannel.TELEGRAM,
        status=PublicationStatus.PUBLISHED,
        published_at=datetime.now(UTC),
    )
    db_session.add(publication)
    await db_session.commit()
    service = FeedbackService(db_session)
    old = await service._input_snapshot(campaign.id)
    item = await db_session.scalar(select(KnowledgeItem))
    if kind == "source_content":
        item.source_content = b"A new exact source revision beyond any excerpt bound"
    elif kind == "availability":
        source = await db_session.scalar(select(KnowledgeSource))
        source.status = KnowledgeSourceStatus.INACTIVE
    else:
        pack_item = await db_session.scalar(select(KnowledgePackItem))
        pack_item.excerpt = "Changed knowledge excerpt"
    await db_session.commit()
    current = await service._input_snapshot(campaign.id)
    state = comparison(old, current)
    assert state["status"] == "CONTEXT_CHANGED"
    assert "KNOWLEDGE_CHANGED" in {item["code"] for item in state["reasons"]}
    assert old["knowledge_context"]["items"][0]["excerpt"] == "Evidence"


async def test_default_reanalysis_is_blocked_and_explicit_cost_consent_is_bound_to_snapshot(
    db_session,
):
    from app.services.agent_run_service import AgentRunService

    user, campaign, original = await completed_parent(db_session)
    campaign.goal = "Cost-reviewed reinterpretation"
    await db_session.commit()
    service = FeedbackService(db_session)
    state = await service.freshness(original)
    arguments = dict(
        expected_context_digest=state["current_context_digest"],
        expected_evidence_fingerprint=state["current_evidence_fingerprint"],
    )
    row = await service.reanalyze(original.id, user.id, **arguments)
    task = await db_session.get(Task, row.task_id)
    assert task.status is TaskStatus.BLOCKED and row.model_request_limit is None
    assert row.model_requests_used == 0
    # A generic task state change is insufficient consent for a paid call.
    task.status = TaskStatus.READY
    await db_session.commit()
    with pytest.raises(AppError) as error:
        await AgentRunService(db_session).create_queued_run(task.id)
    assert error.value.code == "ANALYSIS_COST_CONSENT_REQUIRED"
    task.status = TaskStatus.BLOCKED
    await db_session.commit()
    same = await service.reanalyze(
        original.id, user.id, **arguments, authorize_model_requests=True, max_model_requests=2
    )
    assert same.id == row.id and same.model_request_limit == 2
    assert same.model_requests_authorized_by_user_id == user.id
    assert same.model_requests_authorized_at is not None
    await db_session.refresh(task)
    assert task.status is TaskStatus.READY
    row.model_requests_used = 2
    row.status = FeedbackAnalysisStatus.FAILED
    task.status = TaskStatus.FAILED
    await db_session.commit()
    with pytest.raises(AppError) as error:
        await service.retry_analysis(row.id)
    assert error.value.code == "ANALYSIS_MODEL_BUDGET_EXHAUSTED"
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                update(MarketingFeedbackAnalysis)
                .where(MarketingFeedbackAnalysis.id == row.id)
                .values(model_requests_used=0)
            )
    same = await service.reanalyze(
        original.id, user.id, **arguments, authorize_model_requests=True, max_model_requests=2
    )
    assert same.model_requests_used == 2
    assert await db_session.scalar(select(func.count()).select_from(AgentRun)) == 0


@pytest.mark.parametrize(
    "authorization,limit,valid",
    [
        (False, None, True),
        (True, 2, True),
        (True, None, False),
        (False, 2, False),
        (True, 3, False),
    ],
)
def test_cost_consent_request_requires_exact_explicit_budget(authorization, limit, valid):
    from pydantic import ValidationError

    from app.schemas.feedback import AnalysisReanalysisRequest

    payload = dict(
        confirm_reanalysis=True,
        expected_context_digest="a" * 64,
        expected_evidence_fingerprint="b" * 64,
        authorize_model_requests=authorization,
        max_model_requests=limit,
    )
    if valid:
        AnalysisReanalysisRequest.model_validate(payload)
    else:
        with pytest.raises(ValidationError):
            AnalysisReanalysisRequest.model_validate(payload)


async def test_legacy_unknown_is_preserved_and_requires_explicit_new_interpretation(db_session):
    user, campaign, *_ = await fixture(db_session)
    service = FeedbackService(db_session)
    snapshot = await service._input_snapshot(campaign.id)
    snapshot.pop("analysis_context")
    original = MarketingFeedbackAnalysis(
        campaign_id=campaign.id,
        status=FeedbackAnalysisStatus.ACCEPTED,
        strategy_version=campaign.strategy_version,
        summary="Old accepted report",
        input_snapshot=snapshot,
        evidence_fingerprint=evidence_fingerprint(snapshot),
        findings=[],
        recommendations=[],
        experiment_ideas=[],
        limitations=[],
        generated_at=datetime.now(UTC),
        created_at=datetime.now(UTC) - timedelta(hours=25),
    )
    db_session.add(original)
    await db_session.commit()
    frozen = deepcopy(original.input_snapshot)
    state = await service.freshness(original)
    assert state["status"] == "UNKNOWN"
    assert (await service.prepare_analysis(campaign.id)).id == original.id
    with pytest.raises(AppError) as error:
        await service.accepted_snapshot(original.id, campaign.id)
    assert error.value.code == "ANALYSIS_FRESHNESS_UNKNOWN"
    replacement = await service.reanalyze(
        original.id,
        user.id,
        expected_context_digest=state["current_context_digest"],
        expected_evidence_fingerprint=state["current_evidence_fingerprint"],
    )
    assert replacement.id != original.id and replacement.parent_analysis_id == original.id
    assert original.input_snapshot == frozen and original.analysis_context_digest is None
    assert original.status is FeedbackAnalysisStatus.ACCEPTED


def test_context_decimal_canonicalization_never_rounds_beyond_28_digits():
    old = inputs()
    old["campaign_kpis"][0]["target_value"] = "1.00000000000000000000000000001"
    frozen = freeze_context(old)
    changed = deepcopy(old)
    changed["campaign_kpis"][0]["target_value"] = "1.00000000000000000000000000002"
    assert comparison(frozen, changed)["status"] == "CONTEXT_CHANGED"
    equivalent = deepcopy(old)
    equivalent["campaign_kpis"][0]["target_value"] += "00"
    assert comparison(frozen, equivalent)["status"] == "CURRENT"


async def test_cancelled_unexecuted_reanalysis_does_not_block_a_new_context(db_session):
    user, campaign, original = await completed_parent(db_session)
    campaign.goal = "First new goal"
    await db_session.commit()
    service = FeedbackService(db_session)
    state = await service.freshness(original)
    child = await service.reanalyze(
        original.id,
        user.id,
        expected_context_digest=state["current_context_digest"],
        expected_evidence_fingerprint=state["current_evidence_fingerprint"],
    )
    task = await db_session.get(Task, child.task_id)
    task.status = TaskStatus.CANCELLED
    child.created_at = datetime.now(UTC) - timedelta(hours=25)
    campaign.goal = "Second new goal"
    await db_session.commit()
    state = await service.freshness(original)
    assert state["reanalysis_allowed"] is True
    second = await service.reanalyze(
        original.id,
        user.id,
        expected_context_digest=state["current_context_digest"],
        expected_evidence_fingerprint=state["current_evidence_fingerprint"],
    )
    assert second.id != child.id
    assert child.status is FeedbackAnalysisStatus.DRAFT and child.generated_at is None


async def test_second_same_version_placement_without_metrics_changes_coverage_context(db_session):
    user, campaign, post, version, *_ = await fixture(db_session)
    first = Publication(
        campaign_id=campaign.id,
        content_item_id=post.id,
        content_version_id=version.id,
        channel=ContentChannel.TELEGRAM,
        status=PublicationStatus.PUBLISHED,
        published_at=datetime.now(UTC),
    )
    db_session.add(first)
    await db_session.commit()
    service = FeedbackService(db_session)
    original = await service.prepare_analysis(campaign.id)
    frozen = deepcopy(original.input_snapshot)
    second = Publication(
        campaign_id=campaign.id,
        content_item_id=post.id,
        content_version_id=version.id,
        channel=ContentChannel.VK,
        status=PublicationStatus.PUBLISHED,
        published_at=datetime.now(UTC),
    )
    db_session.add(second)
    await db_session.commit()
    state = await service.freshness(original)
    assert state["status"] == "CONTEXT_CHANGED"
    assert {item["code"] for item in state["reasons"]} >= {
        "PUBLICATIONS_CHANGED",
        "CALCULATION_INPUTS_CHANGED",
    }
    assert state["current_evidence_fingerprint"] == original.evidence_fingerprint
    assert original.input_snapshot == frozen


async def test_paid_budget_is_reserved_before_io_and_survives_new_runs(db_session, monkeypatch):
    from unittest.mock import Mock

    from app.services.agent_run_service import AgentRunService
    from app.tests.test_performance_analysis import mock_model
    from app.workers import feedback_worker

    user, campaign, original = await completed_parent(db_session)
    campaign.goal = "Explicitly budgeted reinterpretation"
    await db_session.commit()
    service = FeedbackService(db_session)
    state = await service.freshness(original)
    row = await service.reanalyze(
        original.id,
        user.id,
        expected_context_digest=state["current_context_digest"],
        expected_evidence_fingerprint=state["current_evidence_fingerprint"],
        authorize_model_requests=True,
        max_model_requests=2,
    )
    identity = row.id
    calls = []

    async def execute(*args, **kwargs):
        calls.append(True)
        async with async_session_factory() as session:
            reserved = await session.get(MarketingFeedbackAnalysis, identity)
            assert reserved.model_requests_used == len(calls)
        if len(calls) == 1:
            raise RuntimeError("Offline synthetic provider failure")
        return Mock(final_output={})  # A repair would exceed total consent after retry.

    mock_model(monkeypatch, execute)
    run = await AgentRunService(db_session).create_queued_run(row.task_id)
    with pytest.raises(RuntimeError):
        await feedback_worker._generate(run.id)
    await db_session.refresh(row)
    assert row.model_requests_used == 1 and row.status is FeedbackAnalysisStatus.FAILED
    await service.retry_analysis(row.id)
    second_run = await AgentRunService(db_session).create_queued_run(row.task_id)
    with pytest.raises(AppError) as error:
        await feedback_worker._generate(second_run.id)
    assert error.value.code == "ANALYSIS_MODEL_BUDGET_EXHAUSTED"
    await db_session.refresh(row)
    assert len(calls) == row.model_requests_used == 2
    with pytest.raises(AppError) as error:
        await service.retry_analysis(row.id)
    assert error.value.code == "ANALYSIS_MODEL_BUDGET_EXHAUSTED"


@pytest.mark.parametrize("kind", ["interpretation_contract", "unknown_payload_field"])
def test_unknown_contract_or_payload_delta_cannot_be_current(kind):
    frozen = freeze_context(inputs())
    payload = frozen["analysis_context"]["payload"]
    if kind == "interpretation_contract":
        payload[kind] = "an-incompatible-future-contract"
    else:
        payload[kind] = {"a_future_semantic_input": True}
    # The stored report is internally consistent, but this reader cannot
    # interpret the meaning of its contract/field. Fail closed, preserve input.
    frozen["analysis_context"]["digest"] = sha256(payload)
    unchanged = deepcopy(frozen)
    state = comparison(frozen, inputs())
    assert state["status"] == "UNKNOWN"
    assert state["reasons"][0]["code"] == "CONTRACT_CHANGED"
    assert frozen == unchanged
