"""Analyst cancellation is durable across paid requests and late responses."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import event, select

from app.core.database import async_session_factory, engine
from app.core.errors import AppError
from app.models.activity import ActivityLog
from app.models.agent import Agent, AgentStatus
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.campaign import Campaign, CampaignStatus
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.task import Task, TaskStatus
from app.services.agent_run_service import AgentRunService
from app.services.feedback_service import FeedbackService
from app.services.task_service import TaskService
from app.tests.test_performance_analysis import append_feedback, fixture, mock_model, result
from app.workers import feedback_worker


async def queued_analysis(session):
    _, campaign, *_ = await fixture(session)
    analysis = await FeedbackService(session).prepare_analysis(campaign.id)
    run = await AgentRunService(session).create_queued_run(analysis.task_id)
    return analysis, run


@pytest.mark.parametrize("response", ["valid", "invalid_schema", "invalid_evidence", "error"])
async def test_cancel_during_request_never_repairs_or_replaces_terminal_task(
    db_session, monkeypatch, response
):
    analysis, run = await queued_analysis(db_session)
    run_id, task_id, analysis_id = run.id, run.task_id, analysis.id
    requests = []

    async def provider(*_args, **_kwargs):
        requests.append(True)
        async with async_session_factory() as session:
            if len(requests) == 1:
                await TaskService(session).cancel_task(task_id)
        if response == "error" or len(requests) > 1:
            raise RuntimeError("synthetic provider failure after cancellation")
        output = (
            {}
            if response == "invalid_schema"
            else result(analysis, invalid=response == "invalid_evidence")
        )
        return Mock(final_output=output)

    mock_model(monkeypatch, provider)
    try:
        await feedback_worker._generate(run_id)
    except RuntimeError:
        # The regression must inspect the durable terminal state even when the
        # old worker re-raises a synthetic provider failure after cancellation.
        pass
    await db_session.rollback()
    stored_task = await db_session.get(Task, task_id, populate_existing=True)
    stored_run = await db_session.get(AgentRun, run_id, populate_existing=True)
    stored_analysis = await db_session.get(
        MarketingFeedbackAnalysis, analysis_id, populate_existing=True
    )
    assert stored_task.status is TaskStatus.CANCELLED
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert stored_run.completed_at is not None
    assert len(requests) == 1
    assert stored_analysis.generated_at is None
    assert stored_analysis.status is FeedbackAnalysisStatus.FAILED


@pytest.mark.parametrize("legacy", [False, True])
async def test_cancelled_before_claim_preserves_old_queued_history_noop(
    db_session, monkeypatch, legacy
):
    analysis, run = await queued_analysis(db_session)
    run_id, task_id, analysis_id = run.id, run.task_id, analysis.id
    if legacy:
        run.input_data = {}
        await db_session.commit()
    await TaskService(db_session).cancel_task(task_id)
    provider = Mock(side_effect=AssertionError("Cancelled queued work reached model"))
    monkeypatch.setattr(feedback_worker.Runner, "run", provider)
    await feedback_worker._generate(run_id)
    await db_session.rollback()
    stored_task = await db_session.get(Task, task_id, populate_existing=True)
    stored_run = await db_session.get(AgentRun, run_id, populate_existing=True)
    stored_analysis = await db_session.get(
        MarketingFeedbackAnalysis, analysis_id, populate_existing=True
    )
    assert stored_task.status is TaskStatus.CANCELLED
    assert stored_run.status is AgentRunStatus.QUEUED and stored_run.started_at is None
    assert stored_analysis.status is FeedbackAnalysisStatus.DRAFT
    provider.assert_not_called()


@pytest.mark.parametrize("terminal", [TaskStatus.COMPLETED, TaskStatus.FAILED])
@pytest.mark.parametrize("response", ["valid", "invalid_schema", "error"])
async def test_late_response_preserves_recovery_or_other_terminal_task(
    db_session, monkeypatch, terminal, response
):
    analysis, run = await queued_analysis(db_session)
    run_id, task_id = run.id, run.task_id
    finished_at = datetime.now(UTC)
    requests = []

    async def provider(*_args, **_kwargs):
        requests.append(True)
        async with async_session_factory() as session:
            task = await session.get(Task, task_id)
            task.status = terminal
            task.completed_at = finished_at
            task.error_message = "preserve terminal recovery outcome"
            task.output_data = {"terminal_owner": "other operation"}
            await session.commit()
        if response == "error":
            raise RuntimeError("synthetic late provider error")
        return Mock(final_output={} if response == "invalid_schema" else result(analysis))

    mock_model(monkeypatch, provider)
    await feedback_worker._generate(run_id)
    await db_session.rollback()
    stored_task = await db_session.get(Task, task_id, populate_existing=True)
    stored_run = await db_session.get(AgentRun, run_id, populate_existing=True)
    assert stored_task.status is terminal and stored_task.completed_at == finished_at
    assert stored_task.error_message == "preserve terminal recovery outcome"
    assert stored_task.output_data == {"terminal_owner": "other operation"}
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert stored_run.completed_at is not None and len(requests) == 1


@pytest.mark.parametrize("boundary", ["first_request", "repair_request"])
async def test_cancellation_between_authorization_gates_blocks_next_paid_request(
    db_session, monkeypatch, boundary
):
    analysis, run = await queued_analysis(db_session)
    run_id, task_id = run.id, run.task_id
    gate_reached, release_gate = asyncio.Event(), asyncio.Event()
    original = feedback_worker._authorized_context
    gate_count, requests = 0, []

    async def gated(session, identity, *, claiming=False):
        nonlocal gate_count
        gate_count += 1
        # Claim, first request, invalid-result audit, then repair request.
        if gate_count == (2 if boundary == "first_request" else 4):
            gate_reached.set()
            await release_gate.wait()
        return await original(session, identity, claiming=claiming)

    async def provider(*_args, **_kwargs):
        requests.append(True)
        return Mock(final_output={})

    mock_model(monkeypatch, provider)
    monkeypatch.setattr(feedback_worker, "_authorized_context", gated)
    work = asyncio.create_task(feedback_worker._generate(run_id))
    try:
        await asyncio.wait_for(gate_reached.wait(), timeout=5)
        async with async_session_factory() as session:
            await TaskService(session).cancel_task(task_id)
        release_gate.set()
        await asyncio.wait_for(work, timeout=5)
    finally:
        release_gate.set()
        if not work.done():
            work.cancel()
            with suppress(asyncio.CancelledError):
                await work
    await db_session.rollback()
    stored = await db_session.get(AgentRun, run_id, populate_existing=True)
    assert stored.status is AgentRunStatus.CANCELLED
    assert stored.request_count == len(requests) == (0 if boundary == "first_request" else 1)
    assert (
        await db_session.get(Task, task_id, populate_existing=True)
    ).status is TaskStatus.CANCELLED


@pytest.mark.parametrize("response", ["valid", "invalid_schema", "error"])
@pytest.mark.parametrize(
    "withdrawal",
    ["agent_inactive", "assignment", "task_identity", "snapshot", "tools", "archived", "rejected"],
)
async def test_durable_identity_withdrawal_denies_repair_and_late_result(
    db_session, monkeypatch, response, withdrawal
):
    analysis, run = await queued_analysis(db_session)
    run_id, task_id, analysis_id = run.id, run.task_id, analysis.id
    requests = []

    async def provider(*_args, **_kwargs):
        requests.append(True)
        assert len(requests) == 1, "withdrawn authorization allowed another paid request"
        async with async_session_factory() as session:
            if withdrawal == "agent_inactive":
                agent = await session.get(Agent, run.agent_id)
                agent.status = AgentStatus.INACTIVE
            elif withdrawal == "assignment":
                task = await session.get(Task, task_id)
                task.assigned_agent_id = None
            elif withdrawal == "task_identity":
                task = await session.get(Task, task_id)
                task.input_data = {**task.input_data, "analysis_id": "withdrawn"}
            elif withdrawal in {"snapshot", "tools"}:
                current = await session.get(AgentRun, run_id)
                current.input_data = {
                    **current.input_data,
                    **(
                        {"feedback_snapshot": {}}
                        if withdrawal == "snapshot"
                        else {"executable_tools": ["publish"]}
                    ),
                }
            elif withdrawal == "archived":
                campaign = await session.get(Campaign, run.campaign_id)
                campaign.status = CampaignStatus.ARCHIVED
            else:
                current_analysis = await session.get(MarketingFeedbackAnalysis, analysis_id)
                current_analysis.status = FeedbackAnalysisStatus.REJECTED
            await session.commit()
        if response == "error":
            raise RuntimeError("synthetic provider failure after withdrawal")
        return Mock(final_output={} if response == "invalid_schema" else result(analysis))

    mock_model(monkeypatch, provider)
    await feedback_worker._generate(run_id)
    # Duplicate delivery cannot re-emit rejection or resurrect the run.
    await feedback_worker._generate(run_id)
    await db_session.rollback()
    stored_run = await db_session.get(AgentRun, run_id, populate_existing=True)
    stored_task = await db_session.get(Task, task_id, populate_existing=True)
    stored_analysis = await db_session.get(
        MarketingFeedbackAnalysis, analysis_id, populate_existing=True
    )
    assert stored_run.status is AgentRunStatus.CANCELLED and stored_run.completed_at is not None
    assert stored_run.error_code == "ANALYSIS_AUTHORIZATION_REVOKED"
    assert stored_run.output_data["final_validation_state"] == "ANALYSIS_AUTHORIZATION_REVOKED"
    assert (
        stored_run.input_data["model_request_accounting"]["final_validation_state"]
        == "ANALYSIS_AUTHORIZATION_REVOKED"
    )
    assert stored_task.status is TaskStatus.CANCELLED and len(requests) == 1
    assert stored_analysis.generated_at is None
    assert stored_analysis.status is (
        FeedbackAnalysisStatus.REJECTED
        if withdrawal == "rejected"
        else FeedbackAnalysisStatus.FAILED
    )
    events = list(
        (
            await db_session.scalars(
                select(ActivityLog).where(
                    ActivityLog.operation_key == f"analysis-authorization-rejected:{run_id}"
                )
            )
        ).all()
    )
    assert len(events) == 1
    assert events[0].metadata_["error_code"] == "ANALYSIS_AUTHORIZATION_REVOKED"


async def test_analyst_claim_locks_task_before_run(db_session):
    _, run = await queued_analysis(db_session)
    run_id, task_id = run.id, run.task_id
    attempted_task = asyncio.Event()

    def observe(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM tasks" in statement and "FOR UPDATE" in statement:
            attempted_task.set()

    async with async_session_factory() as holder, async_session_factory() as worker:
        await holder.scalar(select(Task).where(Task.id == task_id).with_for_update())
        event.listen(engine.sync_engine, "before_cursor_execute", observe)
        work = asyncio.create_task(
            feedback_worker._authorized_context(worker, run_id, claiming=True)
        )
        try:
            await asyncio.wait_for(attempted_task.wait(), timeout=5)
            assert await asyncio.wait_for(
                holder.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update()),
                timeout=5,
            )
            await holder.commit()
            assert await asyncio.wait_for(work, timeout=5)
            await worker.rollback()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe)
            if not work.done():
                work.cancel()
                with suppress(asyncio.CancelledError):
                    await work


@pytest.mark.parametrize("operation", ["retry", "review"])
async def test_retry_and_review_allow_worker_finalization_and_foreign_key_audit(
    db_session, operation
):
    user, campaign, *_ = await fixture(db_session)
    analysis = await FeedbackService(db_session).prepare_analysis(campaign.id)
    run = await AgentRunService(db_session).create_queued_run(analysis.task_id)
    run_id, analysis_id = run.id, analysis.id
    task = await db_session.get(Task, run.task_id)
    task.status, run.status = TaskStatus.IN_PROGRESS, AgentRunStatus.RUNNING
    await db_session.commit()
    attempted_child = asyncio.Event()
    campaign_locks = []

    def observe(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM campaigns" in statement and "FOR " in statement:
            campaign_locks.append(statement)
        table = "FROM tasks" if operation == "retry" else "FROM marketing_feedback_analyses"
        if table in statement and "FOR UPDATE" in statement:
            attempted_child.set()

    async with async_session_factory() as worker, async_session_factory() as reviewer:
        context = await feedback_worker._authorized_context(worker, run_id)
        assert context is not None

        async def change():
            try:
                service = FeedbackService(reviewer)
                if operation == "retry":
                    await service.retry_analysis(analysis_id)
                else:
                    await service.review(analysis_id, user, FeedbackAnalysisStatus.REJECTED)
            except AppError as error:
                await reviewer.rollback()
                return error.code
            return "REVIEWED"

        event.listen(engine.sync_engine, "before_cursor_execute", observe)
        changing = asyncio.create_task(change())
        try:
            await asyncio.wait_for(attempted_child.wait(), timeout=5)
            assert len(campaign_locks) == 1
            assert "FOR NO KEY UPDATE" in campaign_locks[0]
            # A campaign FOR UPDATE would deadlock this real ActivityLog FK
            # insertion against retry/review waiting on our child lock.
            await asyncio.wait_for(
                FeedbackService(worker).complete_with_result(
                    analysis_id,
                    run_id,
                    feedback_worker.FeedbackAnalystResult.model_validate(result(analysis)),
                ),
                timeout=5,
            )
            context.run.status = AgentRunStatus.COMPLETED
            context.task.status = TaskStatus.COMPLETED
            await worker.commit()
            assert await asyncio.wait_for(changing, timeout=5) == (
                "ANALYSIS_NOT_FAILED" if operation == "retry" else "REVIEWED"
            )
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe)
            if not changing.done():
                changing.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await changing


async def test_new_evidence_preparation_allows_worker_agent_and_campaign_foreign_keys(db_session):
    user, campaign, *_ = await fixture(db_session)
    analysis = await FeedbackService(db_session).prepare_analysis(campaign.id)
    run = await AgentRunService(db_session).create_queued_run(analysis.task_id)
    run_id, analysis_id, campaign_id = run.id, analysis.id, campaign.id
    task = await db_session.get(Task, run.task_id)
    task.status, run.status = TaskStatus.IN_PROGRESS, AgentRunStatus.RUNNING
    await db_session.commit()
    await append_feedback(db_session, campaign, user)
    attempted_insert = asyncio.Event()
    campaign_locks = []

    def observe(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM campaigns" in statement and "FOR " in statement:
            campaign_locks.append(statement)
        if "INSERT INTO tasks" in statement:
            attempted_insert.set()

    async with async_session_factory() as worker, async_session_factory() as producer:
        context = await feedback_worker._authorized_context(worker, run_id)
        assert context is not None
        event.listen(engine.sync_engine, "before_cursor_execute", observe)
        preparing = asyncio.create_task(FeedbackService(producer).prepare_analysis(campaign_id))
        try:
            # The new Task's FK check waits on the worker's Agent lock. The
            # worker's audit FK must still be allowed through the parent lock.
            await asyncio.wait_for(attempted_insert.wait(), timeout=5)
            await asyncio.wait_for(
                FeedbackService(worker).complete_with_result(
                    analysis_id,
                    run_id,
                    feedback_worker.FeedbackAnalystResult.model_validate(result(analysis)),
                ),
                timeout=5,
            )
            context.run.status = AgentRunStatus.COMPLETED
            context.task.status = TaskStatus.COMPLETED
            await worker.commit()
            prepared = await asyncio.wait_for(preparing, timeout=5)
            assert prepared.id != analysis_id and prepared.task_id != task.id
            assert prepared.evidence_fingerprint != analysis.evidence_fingerprint
            assert len(campaign_locks) == 1 and "FOR NO KEY UPDATE" in campaign_locks[0]
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe)
            if not preparing.done():
                preparing.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await preparing
