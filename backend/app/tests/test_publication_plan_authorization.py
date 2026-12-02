"""Durable planner commands may be withdrawn through ordinary application APIs."""

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory, engine
from app.models.agent import Agent, AgentStatus
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.publication_plan import PublicationPlan, PublicationPlanItem, PublicationPlanStatus
from app.models.task import Task, TaskStatus
from app.models.user import User
from app.schemas.agent import AgentUpdate
from app.schemas.task import TaskUpdate
from app.services.agent_service import AgentService
from app.services.campaign_service import CampaignService
from app.services.publication_plan_service import PublicationPlanService
from app.services.task_service import TaskService
from app.tests.test_publication_plan import _planner_fixture, _planner_result
from app.workers import publication_plan_worker


def _install_worker(
    monkeypatch: pytest.MonkeyPatch,
    provider: Callable[..., Awaitable[object]],
    on_close: Callable[[], Awaitable[None]] | None = None,
) -> None:
    class FakeClient:
        async def close(self) -> None:
            if on_close is not None:
                await on_close()

    monkeypatch.setattr(publication_plan_worker, "AsyncOpenAI", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(
        publication_plan_worker,
        "create_worker_session_factory",
        lambda: (engine, async_session_factory),
    )
    monkeypatch.setattr(
        publication_plan_worker, "OpenAIResponsesModel", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(publication_plan_worker.Runner, "run", provider)
    monkeypatch.setattr(publication_plan_worker.settings, "openai_api_key", "test-only")


async def _stored(session: AsyncSession, run_id: UUID, plan_id: UUID):
    await session.rollback()
    run = await session.get(AgentRun, run_id, populate_existing=True)
    plan = await session.get(PublicationPlan, plan_id, populate_existing=True)
    assert run is not None and plan is not None
    task = await session.get(Task, run.task_id, populate_existing=True)
    assert task is not None
    item_count = await session.scalar(
        select(func.count())
        .select_from(PublicationPlanItem)
        .where(PublicationPlanItem.publication_plan_id == plan_id)
    )
    return run, task, plan, item_count


@pytest.mark.integration
@pytest.mark.parametrize(
    "withdrawal",
    [
        "cancel",
        "inactive_agent",
        "reassignment",
        "edited_command",
        "rejected_plan",
        "archived_campaign",
        "legacy_missing_authorization",
        "missing_snapshot",
        "mismatched_snapshot_campaign",
    ],
)
async def test_planner_withdrawn_before_claim_never_calls_model(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, withdrawal: str
) -> None:
    run, plan, _version = await _planner_fixture(db_session)
    if withdrawal == "cancel":
        await TaskService(db_session).cancel_task(run.task_id)
    elif withdrawal == "inactive_agent":
        await AgentService(db_session).update_agent(
            run.agent_id, AgentUpdate(status=AgentStatus.INACTIVE)
        )
    elif withdrawal == "reassignment":
        smm = await db_session.scalar(select(Agent).where(Agent.slug == "smm_manager"))
        assert smm is not None
        await TaskService(db_session).update_task(run.task_id, TaskUpdate(assigned_agent_id=smm.id))
    elif withdrawal == "edited_command":
        await TaskService(db_session).update_task(
            run.task_id, TaskUpdate(input_data={"publication_plan": True, "changed": True})
        )
    elif withdrawal == "rejected_plan":
        user = await db_session.scalar(select(User))
        assert user is not None
        await PublicationPlanService(db_session).transition(
            plan.id, user, PublicationPlanStatus.REJECTED
        )
    elif withdrawal == "archived_campaign":
        await CampaignService(db_session).archive_campaign(run.campaign_id)
    else:
        if withdrawal == "legacy_missing_authorization":
            # A pre-upgrade planner run has no durable task snapshot. It is
            # retained but not silently admitted as a newly authorized command.
            run.input_data = {
                "publication_plan_snapshot": run.input_data["publication_plan_snapshot"]
            }
        elif withdrawal == "missing_snapshot":
            run.input_data = {
                "publication_plan_authorization": run.input_data["publication_plan_authorization"]
            }
        else:
            run.input_data = {
                **run.input_data,
                "publication_plan_snapshot": {
                    **run.input_data["publication_plan_snapshot"],
                    "campaign_id": str(uuid4()),
                },
            }
        await db_session.commit()
    calls = []

    async def forbidden_provider(*_args, **_kwargs):
        calls.append(True)
        raise AssertionError("withdrawn planner command reached model")

    _install_worker(monkeypatch, forbidden_provider)
    await publication_plan_worker._run(run.id)
    stored_run, task, stored_plan, count = await _stored(db_session, run.id, plan.id)
    assert calls == []
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert stored_run.error_code == "PUBLICATION_PLAN_AUTHORIZATION_REVOKED"
    assert task.status is (TaskStatus.CANCELLED if withdrawal == "cancel" else TaskStatus.READY)
    expected_plan = (
        PublicationPlanStatus.REJECTED
        if withdrawal == "rejected_plan"
        else PublicationPlanStatus.DRAFT
    )
    assert stored_plan.status is expected_plan
    assert count == 0


@pytest.mark.integration
@pytest.mark.parametrize("response", ["valid", "invalid_schema", "invalid_editorial", "error"])
async def test_planner_cancellation_during_request_prevents_repair_and_results(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, response: str
) -> None:
    run, plan, version = await _planner_fixture(db_session)
    calls = []

    async def provider(*_args, **_kwargs):
        calls.append(True)
        async with async_session_factory() as session:
            await TaskService(session).cancel_task(run.task_id)
        if response == "error":
            raise RuntimeError("synthetic provider failure")
        output = (
            {}
            if response == "invalid_schema"
            else _planner_result(uuid4(), topic="Материал версии f74cd0e0")
            if response == "invalid_editorial"
            else _planner_result(version.id)
        )
        return SimpleNamespace(final_output=output)

    _install_worker(monkeypatch, provider)
    await publication_plan_worker._run(run.id)
    stored_run, task, stored_plan, count = await _stored(db_session, run.id, plan.id)
    assert len(calls) == 1
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert task.status is TaskStatus.CANCELLED
    assert stored_plan.status is PublicationPlanStatus.DRAFT
    assert count == 0
    assert task.output_data == {}


@pytest.mark.integration
async def test_planner_agent_deactivation_after_first_request_prevents_repair(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, plan, _version = await _planner_fixture(db_session)
    calls = []

    async def provider(*_args, **_kwargs):
        calls.append(True)
        async with async_session_factory() as session:
            await AgentService(session).update_agent(
                run.agent_id, AgentUpdate(status=AgentStatus.INACTIVE)
            )
        return SimpleNamespace(final_output=_planner_result(uuid4()))

    _install_worker(monkeypatch, provider)
    await publication_plan_worker._run(run.id)
    stored_run, task, stored_plan, count = await _stored(db_session, run.id, plan.id)
    assert len(calls) == 1
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert task.status is TaskStatus.CANCELLED
    assert stored_plan.status is PublicationPlanStatus.DRAFT
    assert count == 0


@pytest.mark.integration
@pytest.mark.parametrize("close_raises", [False, True])
async def test_planner_cancel_before_finalize_is_preserved_in_success_and_failure_paths(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, close_raises: bool
) -> None:
    run, plan, version = await _planner_fixture(db_session)
    calls = []

    async def provider(*_args, **_kwargs):
        calls.append(True)
        return SimpleNamespace(final_output=_planner_result(version.id))

    async def cancel_before_finalize():
        async with async_session_factory() as session:
            await TaskService(session).cancel_task(run.task_id)
        if close_raises:
            raise RuntimeError("synthetic close failure")

    _install_worker(monkeypatch, provider, cancel_before_finalize)
    await publication_plan_worker._run(run.id)
    stored_run, task, stored_plan, count = await _stored(db_session, run.id, plan.id)
    assert len(calls) == 1
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert task.status is TaskStatus.CANCELLED
    assert stored_plan.status is PublicationPlanStatus.DRAFT
    assert count == 0
    assert task.output_data == {}


@pytest.mark.integration
@pytest.mark.parametrize("withdrawal", ["cancel", "reject_plan_in_other_session"])
async def test_planner_cancelled_before_enqueue_does_not_publish_or_overwrite_cancellation(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, withdrawal: str
) -> None:
    run, plan, _version = await _planner_fixture(db_session)
    if withdrawal == "cancel":
        await TaskService(db_session).cancel_task(run.task_id)
    else:
        # The producer's identity map still has DRAFT after this committed
        # rejection. Enqueue must lock and refresh the artifact before publishing.
        async with async_session_factory() as session:
            user = await session.scalar(select(User))
            assert user is not None
            await PublicationPlanService(session).transition(
                plan.id, user, PublicationPlanStatus.REJECTED
            )
    calls = []

    def forbidden_enqueue(*_args, **_kwargs):
        calls.append(True)
        raise RuntimeError("synthetic broker failure")

    monkeypatch.setattr(
        publication_plan_worker.generate_publication_plan, "apply_async", forbidden_enqueue
    )
    await PublicationPlanService(db_session).enqueue_generation(plan, run)
    stored_run, task, stored_plan, count = await _stored(db_session, run.id, plan.id)
    assert calls == []
    assert stored_run.status is AgentRunStatus.CANCELLED
    assert task.status is (TaskStatus.CANCELLED if withdrawal == "cancel" else TaskStatus.READY)
    assert stored_plan.status is (
        PublicationPlanStatus.DRAFT if withdrawal == "cancel" else PublicationPlanStatus.REJECTED
    )
    assert count == 0


@pytest.mark.integration
async def test_planner_misdelivered_run_without_artifact_is_noop(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, plan, _version = await _planner_fixture(db_session)
    await db_session.delete(plan)
    await db_session.commit()
    calls = []

    async def forbidden_provider(*_args, **_kwargs):
        calls.append(True)
        raise AssertionError("unrelated run reached planner model")

    _install_worker(monkeypatch, forbidden_provider)
    await publication_plan_worker._run(run.id)
    await db_session.rollback()
    stored_run = await db_session.get(AgentRun, run.id, populate_existing=True)
    task = await db_session.get(Task, run.task_id, populate_existing=True)
    assert calls == []
    assert stored_run is not None and stored_run.status is AgentRunStatus.QUEUED
    assert task is not None and task.status is TaskStatus.READY
