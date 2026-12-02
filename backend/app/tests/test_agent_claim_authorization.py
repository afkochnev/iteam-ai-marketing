"""Queue-to-claim authorization must survive ordinary API edits and old runs."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory, engine
from app.core.errors import AppError
from app.models.activity import ActivityLog
from app.models.agent import AgentStatus, AgentTool
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.task import Task, TaskStatus
from app.models.user import UserRole
from app.schemas.agent import AgentToolUpdate, AgentUpdate
from app.schemas.task import TaskCreate, TaskUpdate
from app.services.agent_run_service import AgentRunService
from app.services.agent_runner_service import AgentRunnerService
from app.services.agent_service import AgentService
from app.services.campaign_service import CampaignService
from app.services.feedback_service import FeedbackService
from app.services.task_recovery_service import TaskRecoveryService
from app.services.task_service import TaskService
from app.tests.test_agent_runtime import runtime_fixture
from app.tests.test_performance_analysis import fixture as analyst_fixture
from app.tests.test_smm_integration import smm_fixture
from app.workers.agent_worker import _execute, execute_agent_run


async def no_model(*_args: object, **_kwargs: object) -> None:
    pytest.fail("Rejected claim reached the model runner")


async def assert_rejected(session: AsyncSession, run_id, task_id) -> None:
    run = await session.get(AgentRun, run_id, populate_existing=True)
    task = await session.get(Task, task_id, populate_existing=True)
    assert run is not None and task is not None
    assert run.status is AgentRunStatus.FAILED
    assert run.error_code == "AGENT_CLAIM_INVALID"
    assert run.started_at is None and not run.request_count
    assert task.status is TaskStatus.FAILED
    assert task.started_at is None
    assert (
        await session.scalar(
            select(func.count())
            .select_from(ActivityLog)
            .where(ActivityLog.operation_key == f"agent-claim-rejected:{run.id}")
        )
        == 1
    )


async def test_normal_api_reassignment_after_queue_never_calls_model(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    owner, original, _, task = await runtime_fixture(db_session)
    _, replacement, _, _ = await runtime_fixture(db_session)
    owner.role = UserRole.MANAGER
    await db_session.commit()
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run_id, task_id, original_id = run.id, task.id, original.id
    assert (
        await client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password"})
    ).status_code == 200
    edited = await client.patch(
        f"/api/v1/tasks/{task.id}", json={"assigned_agent_id": str(replacement.id)}
    )
    assert edited.status_code == 200
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)
    assert (await db_session.get(AgentRun, run_id)).agent_id == original_id
    # Duplicate delivery does not consume another model request or audit row.
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)


async def test_agent_deactivated_after_queue_never_calls_model(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, agent, _, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run_id, task_id = run.id, task.id
    await AgentService(db_session).update_agent(agent.id, AgentUpdate(status=AgentStatus.INACTIVE))
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)


async def test_campaign_archived_after_queue_never_calls_model(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, campaign, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run_id, task_id = run.id, task.id
    await CampaignService(db_session).archive_campaign(campaign.id)
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)


@pytest.mark.parametrize("field", ["input_data", "requires_approval", "title", "description"])
async def test_queued_input_or_approval_edit_never_calls_model(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run_id, task_id = run.id, task.id
    value = {
        "input_data": {"source_content_version_id": str(uuid4())},
        "requires_approval": True,
        "title": "A different queued instruction",
        "description": "Use a different source",
    }[field]
    changes = {field: value}
    await TaskService(db_session).update_task(task.id, TaskUpdate.model_validate(changes))
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)


async def test_task_run_campaign_mismatch_never_calls_model(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    _, _, different_campaign, _ = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run.campaign_id = different_campaign.id
    await db_session.commit()
    run_id, task_id = run.id, task.id
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)


async def test_queued_tools_cannot_gain_grants_and_current_revocation_wins(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, agent, _, task = await runtime_fixture(db_session)
    retained = AgentTool(agent_id=agent.id, tool_name="read_knowledge_pack", is_enabled=True)
    revoked = AgentTool(agent_id=agent.id, tool_name="search_knowledge", is_enabled=True)
    added = AgentTool(agent_id=agent.id, tool_name="read_content_version", is_enabled=False)
    missing = AgentTool(agent_id=agent.id, tool_name="unimplemented-tool", is_enabled=True)
    db_session.add_all([retained, revoked, added, missing])
    await db_session.commit()
    run = await AgentRunService(db_session).create_queued_run(task.id)
    assert set(run.input_data["executable_tools"]) == {"read_knowledge_pack", "search_knowledge"}
    await AgentService(db_session).update_tool(
        agent.id, revoked.id, AgentToolUpdate(is_enabled=False)
    )
    await AgentService(db_session).update_tool(agent.id, added.id, AgentToolUpdate(is_enabled=True))
    claimed = await AgentRunService(db_session).claim(run.id)
    assert claimed is not None
    assert claimed[0].enabled_tool_names == ["read_knowledge_pack"]
    assert claimed[2].agent_id == agent.id


@pytest.mark.parametrize("invalid", [None, "search_knowledge", [1]])
async def test_invalid_frozen_tool_contract_never_calls_model(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, invalid
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run.input_data = {**run.input_data, "executable_tools": invalid}
    await db_session.commit()
    run_id, task_id = run.id, task.id
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    await assert_rejected(db_session, run_id, task_id)


@pytest.mark.parametrize("legacy", [False, True])
async def test_valid_generic_and_legacy_runs_keep_their_contract(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, agent, campaign, task = await runtime_fixture(db_session)
    db_session.add(AgentTool(agent_id=agent.id, tool_name="search_knowledge", is_enabled=True))
    await db_session.commit()
    service = AgentRunService(db_session)
    run = await service.create_queued_run(task.id)
    if legacy:
        run.input_data = {
            key: value
            for key, value in run.input_data.items()
            if key not in {"executable_tools", "task_execution_snapshot"}
        }
        await db_session.commit()
    claimed = await service.claim(run.id)
    assert claimed is not None
    snapshot, text, context, _ = claimed
    assert snapshot.enabled_tool_names == ["search_knowledge"]
    assert snapshot.prompt == "Runtime prompt" and snapshot.model == "test-model"
    assert text == run.input_data["text"]
    assert (context.agent_id, context.task_id, context.campaign_id) == (
        agent.id,
        task.id,
        campaign.id,
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_valid_smm_and_legacy_runs_keep_only_approved_article_tool(
    db_session: AsyncSession, legacy: bool
) -> None:
    task, _, version = await smm_fixture(db_session)
    db_session.add(
        AgentTool(agent_id=task.assigned_agent_id, tool_name="search_knowledge", is_enabled=True)
    )
    await db_session.commit()
    service = AgentRunService(db_session)
    run = await service.create_queued_run(task.id)
    if legacy:
        run.input_data = {
            key: value
            for key, value in run.input_data.items()
            if key not in {"executable_tools", "task_execution_snapshot"}
        }
        await db_session.commit()
    claimed = await service.claim(run.id)
    assert claimed is not None
    assert claimed[0].enabled_tool_names == ["read_content_version"]
    assert claimed[2].allowed_content_version_ids == (version.id,)


async def test_generic_misdelivery_preserves_specialized_analyst_run(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, campaign, *_ = await analyst_fixture(db_session)
    row = await FeedbackService(db_session).prepare_analysis(
        campaign.id, requested_by_user_id=user.id
    )
    run = await AgentRunService(db_session).create_queued_run(row.task_id)
    run_id, task_id, row_id = run.id, row.task_id, row.id
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    run = await db_session.get(AgentRun, run_id, populate_existing=True)
    task = await db_session.get(Task, task_id, populate_existing=True)
    row = await db_session.get(MarketingFeedbackAnalysis, row_id, populate_existing=True)
    assert run.status is AgentRunStatus.QUEUED and run.started_at is None
    assert task.status is TaskStatus.READY
    assert row.status is FeedbackAnalysisStatus.DRAFT


async def test_generic_misdelivery_preserves_specialized_planner_run(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    run.input_data = {"publication_plan_snapshot": {}}
    await db_session.commit()
    run_id, task_id = run.id, task.id
    monkeypatch.setattr(AgentRunnerService, "run", no_model)
    await _execute(run_id)
    run = await db_session.get(AgentRun, run_id, populate_existing=True)
    task = await db_session.get(Task, task_id, populate_existing=True)
    assert run.status is AgentRunStatus.QUEUED and run.started_at is None
    assert task.status is TaskStatus.READY


async def test_stale_ready_editor_cannot_change_running_assignment(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    _, replacement, _, _ = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    task_id, replacement_id = task.id, replacement.id
    assert task.status is TaskStatus.READY
    async with async_session_factory() as worker_session:
        assert await AgentRunService(worker_session).claim(run.id)
    # db_session still caches the old READY object; update must reread under lock.
    assert task.status is TaskStatus.READY
    with pytest.raises(AppError) as error:
        await TaskService(db_session).update_task(
            task_id, TaskUpdate(assigned_agent_id=replacement_id)
        )
    assert error.value.code == "TASK_NOT_EDITABLE"
    await db_session.rollback()


@pytest.mark.parametrize("operation", ["add", "remove"])
async def test_stale_dependency_editor_cannot_reset_running_task(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, campaign, task = await runtime_fixture(db_session)
    dependency = await TaskService(db_session).create_task(
        TaskCreate(campaign_id=campaign.id, title="Completed dependency")
    )
    dependency.status = TaskStatus.COMPLETED
    await db_session.commit()
    if operation == "remove":
        await TaskService(db_session).add_dependency(task.id, dependency.id)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    task_id, dependency_id = task.id, dependency.id
    async with async_session_factory() as worker_session:
        assert await AgentRunService(worker_session).claim(run.id)
    assert task.status is TaskStatus.READY
    with pytest.raises(AppError) as error:
        if operation == "add":
            await TaskService(db_session).add_dependency(task_id, dependency_id)
        else:
            await TaskService(db_session).remove_dependency(task_id, dependency_id)
    assert error.value.code == "TASK_NOT_EDITABLE"
    await db_session.rollback()
    assert (
        await db_session.get(Task, task_id, populate_existing=True)
    ).status is TaskStatus.IN_PROGRESS


async def test_generic_claim_matches_smm_task_then_run_lock_order(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    task_id, run_id = task.id, run.id
    attempted_task_lock = asyncio.Event()

    def observe_task_lock(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM tasks" in statement and "FOR UPDATE" in statement:
            attempted_task_lock.set()

    async with async_session_factory() as smm_session, async_session_factory() as worker_session:
        # The specialized DB SMM adapter prepares work under Task -> AgentRun.
        await smm_session.scalar(select(Task).where(Task.id == task_id).with_for_update())
        event.listen(engine.sync_engine, "before_cursor_execute", observe_task_lock)
        claiming = asyncio.create_task(AgentRunService(worker_session).claim(run_id))
        try:
            await asyncio.wait_for(attempted_task_lock.wait(), timeout=5)
            # With Run -> Task this waits on the worker, which is already waiting
            # on our Task lock: a real PostgreSQL deadlock, with no timing sleeps.
            locked_run = await asyncio.wait_for(
                smm_session.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update()),
                timeout=5,
            )
            assert locked_run is not None
            await smm_session.commit()
            claimed = await asyncio.wait_for(claiming, timeout=5)
            assert claimed is not None
            assert claimed[2].agent_run_id == run_id
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe_task_lock)
            if not claiming.done():
                claiming.cancel()
                with suppress(asyncio.CancelledError):
                    await claiming


@pytest.mark.parametrize("busy_row", ["task", "run"])
async def test_recovery_skips_either_locked_boundary_and_redelivers_once(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, busy_row: str
) -> None:
    task, campaign, _ = await smm_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    task_id, run_id, campaign_id = task.id, run.id, campaign.id
    broker_calls: list[str] = []

    def unavailable_broker(**_options):
        broker_calls.append("unexpected")
        # On the old Run-only recovery lock this reaches enqueue's Task lock,
        # waiting on the other transaction instead of skipping the busy task.
        raise RuntimeError("deterministic unavailable test broker")

    monkeypatch.setattr(execute_agent_run, "apply_async", unavailable_broker)
    async with async_session_factory() as holder, async_session_factory() as recovering:
        if busy_row == "task":
            await holder.scalar(select(Task).where(Task.id == task_id).with_for_update())
        else:
            await holder.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
        recovered = await asyncio.wait_for(
            TaskRecoveryService(recovering).recover_unenqueued_optimization_runs(
                campaign_ids=(campaign_id,)
            ),
            timeout=5,
        )
        assert recovered == [] and broker_calls == []
        # A skipped candidate must leave neither boundary held by recovery.
        # NOWAIT proves this while the independent holder still owns its row.
        async with async_session_factory() as probe:
            if busy_row == "task":
                assert await probe.scalar(
                    select(AgentRun).where(AgentRun.id == run_id).with_for_update(nowait=True)
                )
            else:
                assert await probe.scalar(
                    select(Task).where(Task.id == task_id).with_for_update(nowait=True)
                )
        await holder.commit()

        def accepted_broker(**_options):
            broker_calls.append("accepted")
            return SimpleNamespace(id="recovered-once")

        monkeypatch.setattr(execute_agent_run, "apply_async", accepted_broker)
        recovered = await TaskRecoveryService(recovering).recover_unenqueued_optimization_runs(
            campaign_ids=(campaign_id,)
        )
        assert [item.id for item in recovered] == [run_id]
        assert recovered[0].queue_job_id == "recovered-once"
        assert (
            await TaskRecoveryService(recovering).recover_unenqueued_optimization_runs(
                campaign_ids=(campaign_id,)
            )
            == []
        )
        assert broker_calls == ["accepted"]


async def test_direct_enqueue_broker_failure_matches_smm_lock_order(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, _, _, task = await runtime_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    task_id, run_id = task.id, run.id
    attempted_task_lock = asyncio.Event()
    broker_calls: list[str] = []

    def unavailable_broker(**_options):
        broker_calls.append("failed")
        raise RuntimeError("deterministic unavailable test broker")

    def observe_task_lock(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM tasks" in statement and "FOR UPDATE" in statement:
            attempted_task_lock.set()

    monkeypatch.setattr(execute_agent_run, "apply_async", unavailable_broker)
    async with async_session_factory() as smm_session, async_session_factory() as producer:
        await smm_session.scalar(select(Task).where(Task.id == task_id).with_for_update())
        event.listen(engine.sync_engine, "before_cursor_execute", observe_task_lock)

        async def send() -> str:
            try:
                await AgentRunService(producer).enqueue(run)
            except AppError as error:
                return error.code
            pytest.fail("Expected the synthetic broker failure")

        sending = asyncio.create_task(send())
        try:
            await asyncio.wait_for(attempted_task_lock.wait(), timeout=5)
            # The producer may wait on our Task, but cannot already own Run.
            assert await asyncio.wait_for(
                smm_session.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update()),
                timeout=5,
            )
            assert broker_calls == []
            await smm_session.commit()
            assert await asyncio.wait_for(sending, timeout=5) == "QUEUE_ENQUEUE_FAILED"
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe_task_lock)
            if not sending.done():
                sending.cancel()
                with suppress(asyncio.CancelledError):
                    await sending
    failed = await db_session.get(AgentRun, run_id, populate_existing=True)
    unchanged_task = await db_session.get(Task, task_id, populate_existing=True)
    assert failed.status is AgentRunStatus.FAILED
    assert failed.error_code == "QUEUE_ENQUEUE_FAILED"
    assert unchanged_task.status is TaskStatus.READY
    assert broker_calls == ["failed"]
