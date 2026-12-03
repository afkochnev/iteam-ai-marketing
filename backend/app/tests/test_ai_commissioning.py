"""Commissioning never consumes archived queues or sweeps unrelated campaigns."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from kombu import Queue
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.runtime_telemetry import AI_EXECUTION_QUEUE, AI_ISOLATED_QUEUE, LEGACY_AI_QUEUES
from app.models.agent import Agent, AgentStatus
from app.models.agent_run import AgentRunStatus
from app.models.marketing_experiment import ExperimentStatus, MarketingExperiment
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.task import Task, TaskStatus, TaskType
from app.services.agent_run_service import AgentRunService
from app.services.experiment_service import ExperimentService
from app.services.feedback_service import FeedbackService
from app.services.performance_analysis_discovery_service import PerformanceAnalysisDiscoveryService
from app.services.task_dispatcher_service import TaskDispatcherService
from app.services.task_recovery_service import TaskRecoveryService
from app.tests.test_celery_routing import broker_app as routing_broker_app
from app.tests.test_experiments import END, MID
from app.tests.test_experiments import apply as apply_experiment
from app.tests.test_experiments import fixture as experiment_fixture
from app.tests.test_experiments import metric as experiment_metric
from app.tests.test_performance_analysis import fixture as performance_fixture
from app.tests.test_scheduler_recovery import revision_fixture
from app.workers import (
    creative_generation_tasks,
    dispatcher_worker,
    feedback_worker,
    recovery_worker,
)
from app.workers.scheduler_config import build_beat_schedule

broker_app = routing_broker_app


def test_automation_is_off_until_explicitly_enabled(monkeypatch):
    monkeypatch.delenv("AI_AUTOMATION_ENABLED", raising=False)
    config = Settings(_env_file=None)
    assert config.ai_automation_enabled is False
    assert build_beat_schedule("ai", config) == {}


def test_scope_is_parsed_from_environment_and_invalid_ids_fail_closed(monkeypatch):
    campaign_id = uuid4()
    monkeypatch.setenv("AI_AUTOMATION_CAMPAIGN_IDS", f" {campaign_id} ")
    assert Settings(_env_file=None).ai_automation_campaign_ids == (campaign_id,)
    monkeypatch.setenv("AI_AUTOMATION_CAMPAIGN_IDS", "invalid")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("field", ["openai_api_key", "openai_vector_store_id"])
@pytest.mark.parametrize("process", ["control", "scheduler"])
def test_orchestration_rejects_openai_capabilities(process, field):
    config = Settings(
        _env_file=None,
        worker_role="ai_control" if process == "control" else None,
        scheduler_role="ai" if process == "scheduler" else None,
        **{field: "synthetic-private-value"},
    )
    validate = (
        config.validate_worker_capabilities
        if process == "control"
        else config.validate_scheduler_capabilities
    )
    with pytest.raises(RuntimeError, match="OpenAI capability is forbidden") as error:
        validate()
    assert "synthetic-private-value" not in str(error.value)


@pytest.mark.parametrize(
    ("module", "entrypoint"),
    [
        (dispatcher_worker, "_dispatch"),
        (dispatcher_worker, "_discover_performance_analyses"),
        (recovery_worker, "_recover_ai"),
        (creative_generation_tasks, "_recover_in_worker_loop"),
    ],
)
async def test_disabled_control_delivery_does_not_open_database(monkeypatch, module, entrypoint):
    monkeypatch.setattr(settings, "ai_automation_enabled", False)
    engine = Mock(side_effect=AssertionError("Database must not be opened"))
    engine_name = (
        "create_worker_session_factory"
        if module is creative_generation_tasks
        else "create_async_engine"
    )
    monkeypatch.setattr(module, engine_name, engine)
    await getattr(module, entrypoint)()
    engine.assert_not_called()


async def test_scoped_recovery_does_not_touch_global_knowledge_or_creative(monkeypatch):
    monkeypatch.setattr(settings, "ai_automation_enabled", True)
    campaign_ids = (uuid4(),)
    monkeypatch.setattr(settings, "ai_automation_campaign_ids", campaign_ids)
    schedule = build_beat_schedule("ai", settings)
    assert "recover-stale-creative-generation" not in schedule
    context = AsyncMock()
    engine = SimpleNamespace(dispose=AsyncMock())
    monkeypatch.setattr(recovery_worker, "create_async_engine", Mock(return_value=engine))
    monkeypatch.setattr(recovery_worker, "async_sessionmaker", lambda *_a, **_kw: lambda: context)
    recover_tasks = AsyncMock()
    recover_indexing = AsyncMock()
    monkeypatch.setattr(recovery_worker.TaskRecoveryService, "recover_stuck", recover_tasks)
    monkeypatch.setattr(recovery_worker, "recover_stale_indexing", recover_indexing)
    await recovery_worker._recover_ai()
    recover_tasks.assert_awaited_once_with(campaign_ids=campaign_ids)
    recover_indexing.assert_not_awaited()
    create_factory = Mock(side_effect=AssertionError("Global creative recovery is disabled"))
    monkeypatch.setattr(creative_generation_tasks, "create_worker_session_factory", create_factory)
    await creative_generation_tasks._recover_in_worker_loop()
    create_factory.assert_not_called()


def test_new_routing_preserves_archived_ai_messages(broker_app):
    with broker_app.connection_for_write() as connection:
        archives = [
            connection.SimpleQueue(Queue(name, routing_key=name))
            for name in sorted(LEGACY_AI_QUEUES)
        ]
        try:
            for archive in archives:
                archive.put({"historical_marker": archive.queue.name})
            broker_app.send_task("execute_agent_run", args=["new-run"])
            broker_app.send_task("discover_performance_analyses")
            for archive in archives:
                assert archive.qsize() == 1
                message = archive.get(block=False)
                assert message.payload == {"historical_marker": archive.queue.name}
                message.ack()
        finally:
            for archive in archives:
                archive.close()


@pytest.mark.parametrize("isolated", [False, True])
async def test_analyst_enqueue_retains_isolated_execution_boundary(monkeypatch, isolated):
    run = SimpleNamespace(
        id=uuid4(),
        task_id=uuid4(),
        input_data={"isolated_ai_execution": isolated},
        status=AgentRunStatus.QUEUED,
        queue_job_id=None,
    )
    session = AsyncMock()
    session.scalar.side_effect = [run.task_id, run]
    session.get.return_value = SimpleNamespace(task_type=TaskType.ANALYZE_PERFORMANCE)
    service = AgentRunService(session)
    service.repository = SimpleNamespace(update=AsyncMock())
    service.get_run = AsyncMock(return_value=run)
    enqueue = Mock(return_value=SimpleNamespace(id="new-analysis-delivery"))
    monkeypatch.setattr(feedback_worker.generate_feedback_analysis, "apply_async", enqueue)
    await service.enqueue(run)
    enqueue.assert_called_once_with(
        args=[str(run.id)],
        countdown=0,
        queue=AI_ISOLATED_QUEUE if isolated else AI_EXECUTION_QUEUE,
    )


@pytest.mark.integration
async def test_dispatch_scope_leaves_other_campaign_ready_work_untouched(db_session, monkeypatch):
    _, _, _, task = await revision_fixture(db_session)
    enqueue = AsyncMock(side_effect=lambda run, **_kw: run)
    monkeypatch.setattr(AgentRunService, "enqueue", enqueue)
    dispatcher = TaskDispatcherService(db_session)
    assert await dispatcher.dispatch_ready_tasks(campaign_ids=(uuid4(),)) == []
    await db_session.refresh(task)
    assert task.status is TaskStatus.READY
    enqueue.assert_not_awaited()
    assert await dispatcher.dispatch_ready_tasks(campaign_ids=(task.campaign_id,)) == [task.id]
    enqueue.assert_awaited_once()


@pytest.mark.integration
async def test_discovery_scope_does_not_create_other_campaign_analysis(db_session):
    _, campaign, *_ = await performance_fixture(db_session)
    discovery = PerformanceAnalysisDiscoveryService(db_session)
    assert await discovery.discover(campaign_ids=(uuid4(),)) == []
    assert len(await discovery.discover(campaign_ids=(campaign.id,))) == 1


@pytest.mark.integration
@pytest.mark.parametrize("running", [False, True])
async def test_recovery_scope_preserves_unrelated_stale_and_unenqueued_runs(
    db_session, monkeypatch, running
):
    _, _, _, task = await revision_fixture(db_session)
    run = await AgentRunService(db_session).create_queued_run(task.id)
    if running:
        run.status = AgentRunStatus.RUNNING
        run.started_at = datetime.now(UTC) - timedelta(hours=1)
        task.status = TaskStatus.IN_PROGRESS
        await db_session.commit()
    enqueue = Mock(return_value=SimpleNamespace(id="scoped-recovery-delivery"))
    from app.workers.agent_worker import execute_agent_run

    monkeypatch.setattr(execute_agent_run, "apply_async", enqueue)
    recovery = TaskRecoveryService(db_session)
    assert await recovery.recover_stuck(campaign_ids=(uuid4(),)) == []
    await db_session.refresh(run)
    assert run.status is (AgentRunStatus.RUNNING if running else AgentRunStatus.QUEUED)
    enqueue.assert_not_called()
    assert [item.id for item in await recovery.recover_stuck(campaign_ids=(task.campaign_id,))] == [
        run.id
    ]
    if running:
        assert run.status is AgentRunStatus.FAILED
        enqueue.assert_not_called()
    else:
        enqueue.assert_called_once()


@pytest.mark.integration
async def test_completed_outcome_discovery_preserves_cooldown_active_and_campaign_scope(db_session):
    user, campaign, previous, _, action, publications, config = await experiment_fixture(db_session)
    result = await apply_experiment(db_session, user, action, config)
    await experiment_metric(db_session, publications[0], MID, 10)
    await experiment_metric(db_session, publications[1], END, 20)
    experiments = ExperimentService(db_session)
    # This historical trial was approved before the formal evaluation contract.
    # Exercise legacy outcome discovery without issuing a new approval command.
    experiment = await db_session.get(MarketingExperiment, result.artifact_id)
    assert experiment is not None
    experiment.status = ExperimentStatus.APPROVED
    experiment.approved_by_user_id = user.id
    experiment.approved_at = config.experiment_start - timedelta(seconds=1)
    await db_session.commit()
    assert (await experiments.response(experiment)).evaluation_status == "LEGACY_UNASSESSED"
    before = await FeedbackService(db_session)._input_snapshot(campaign.id)
    previous.created_at = datetime.now(UTC) - timedelta(hours=25)
    analyst = Agent(
        name="Commissioning Analyst",
        slug="marketing_analyst",
        role="marketing_analyst",
        system_prompt="Use only supplied evidence",
        model="test-model",
        status=AgentStatus.ACTIVE,
        autonomy_level=1,
        settings={},
    )
    db_session.add(analyst)
    await db_session.commit()
    previous = await FeedbackService(db_session).prepare_analysis(campaign.id)
    previous.status = FeedbackAnalysisStatus.ACCEPTED
    previous.created_at = datetime.now(UTC) - timedelta(hours=25)
    pending = await db_session.get(Task, previous.task_id)
    pending.status = TaskStatus.COMPLETED
    await db_session.commit()
    discovery = PerformanceAnalysisDiscoveryService(db_session)
    # All publication/feedback evidence is already frozen; an unfinished
    # experiment must not occupy the bounded discovery batch.
    assert await discovery.discover() == []
    await experiments.advance(now=END)
    after = await FeedbackService(db_session)._input_snapshot(campaign.id)
    assert before["metrics_snapshot_ids"] == after["metrics_snapshot_ids"]
    assert before["feedback_ids"] == after["feedback_ids"]
    assert after["completed_experiment_ids"] == [str(result.artifact_id)]
    assert await discovery.discover(campaign_ids=(uuid4(),)) == []
    previous.created_at = datetime.now(UTC)
    await db_session.commit()
    assert await discovery.discover() == []  # cooldown still applies to outcome evidence
    previous.created_at = datetime.now(UTC) - timedelta(hours=25)
    pending.status = TaskStatus.READY
    previous.status = FeedbackAnalysisStatus.DRAFT
    await db_session.commit()
    assert await discovery.discover() == []
    previous.status = FeedbackAnalysisStatus.ACCEPTED
    await db_session.commit()
    ids = await discovery.discover(campaign_ids=(campaign.id,))
    assert len(ids) == 1
    analysis = await db_session.get(MarketingFeedbackAnalysis, ids[0])
    assert analysis.input_snapshot["completed_experiment_ids"] == [str(result.artifact_id)]
    assert analysis.evidence_fingerprint != previous.evidence_fingerprint
    # Even after cooldown, an already frozen immutable outcome cannot cause churn.
    analysis.status = FeedbackAnalysisStatus.ACCEPTED
    analysis.created_at = datetime.now(UTC) - timedelta(hours=25)
    await db_session.commit()
    assert await discovery.discover(campaign_ids=(campaign.id,)) == []
