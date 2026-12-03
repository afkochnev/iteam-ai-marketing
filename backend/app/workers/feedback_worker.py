"""One specialized, evidence-validating execution path for durable analyst tasks."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from agents import Agent as SDKAgent
from agents import ModelBehaviorError, OpenAIResponsesModel, RunConfig, Runner
from openai import AsyncOpenAI
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.database import create_async_engine
from app.core.errors import AppError
from app.models.agent import Agent, AgentStatus
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.campaign import Campaign, CampaignStatus
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.task import Task, TaskStatus, TaskType
from app.schemas.feedback import FeedbackAnalystResult
from app.services.activity_log_service import ActivityLogService
from app.services.analysis_claims import verify_claims
from app.services.analysis_response_evidence import (
    parse_model_response,
    record_raw_response,
    record_response_validation,
)
from app.services.feedback_analysis_validation import (
    classify_feedback_analysis_validation_error,
    feedback_analysis_constraints,
    feedback_analysis_repair_instruction,
)
from app.services.feedback_service import FeedbackService
from app.services.performance_analysis_lifecycle import fail_linked_analysis
from app.services.performance_evidence import canonical_json
from app.workers.celery_app import celery_app


@celery_app.task(name="generate_feedback_analysis")  # type: ignore[misc]
def generate_feedback_analysis(run_id: str) -> None:
    asyncio.run(_generate(UUID(run_id)))


@dataclass(frozen=True)
class _AnalystContext:
    run: AgentRun
    task: Task
    agent: Agent | None
    analysis: MarketingFeedbackAnalysis | None


async def _locked_context(
    session: AsyncSession, run_id: UUID, *, claiming: bool
) -> _AnalystContext | None:
    task_id = await session.scalar(select(AgentRun.task_id).where(AgentRun.id == run_id))
    if task_id is None:
        return None
    # Match task editing, dispatcher and enqueue. A stale queued delivery must
    # never lock a run and then wait for the command already held by its editor.
    task = await session.get(Task, task_id, with_for_update=True, populate_existing=True)
    if task is None or (claiming and task.status is not TaskStatus.READY):
        return None
    run = await session.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
    if run is None:
        return None
    agent = await session.get(Agent, run.agent_id, with_for_update=True, populate_existing=True)
    analysis = await session.scalar(
        select(MarketingFeedbackAnalysis)
        .where(MarketingFeedbackAnalysis.agent_run_id == run.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return _AnalystContext(run, task, agent, analysis)


def _is_authorized(context: _AnalystContext, task_status: TaskStatus) -> bool:
    from app.services.analysis_freshness import sha256

    run, task, agent, analysis = (
        context.run,
        context.task,
        context.agent,
        context.analysis,
    )
    return (
        task.status is task_status
        and task.task_type is TaskType.ANALYZE_PERFORMANCE
        and agent is not None
        and agent.status is AgentStatus.ACTIVE
        and agent.slug == "marketing_analyst"
        and task.assigned_agent_id == run.agent_id == agent.id
        and analysis is not None
        and analysis.status is FeedbackAnalysisStatus.DRAFT
        and analysis.task_id == task.id == run.task_id
        and analysis.campaign_id == task.campaign_id == run.campaign_id
        and str(analysis.id) == run.input_data.get("analysis_id")
        and str(analysis.id) == task.input_data.get("analysis_id")
        and analysis.evidence_fingerprint == run.input_data.get("evidence_fingerprint")
        and analysis.evidence_fingerprint == task.input_data.get("evidence_fingerprint")
        and analysis.input_snapshot == run.input_data.get("feedback_snapshot")
        and (
            analysis.parent_analysis_id is None
            or (
                analysis.model_request_limit == 2
                and analysis.model_requests_authorized_by_user_id is not None
                and analysis.model_requests_authorized_at is not None
            )
        )
        and (
            analysis.analysis_context_digest is None
            or (
                analysis.analysis_context_digest == task.input_data.get("analysis_context_digest")
                and analysis.input_snapshot_digest == task.input_data.get("input_snapshot_digest")
                and analysis.input_snapshot_digest == sha256(analysis.input_snapshot)
            )
        )
        and run.input_data.get("executable_tools") == []
    )


async def _reject_authorization(
    session: AsyncSession, context: _AnalystContext, *, claiming: bool
) -> None:
    run, task = context.run, context.task
    run.status = AgentRunStatus.FAILED if claiming else AgentRunStatus.CANCELLED
    run.error_code = "ANALYSIS_CLAIM_INVALID" if claiming else "ANALYSIS_AUTHORIZATION_REVOKED"
    run.error_message = (
        "Связь задачи и замороженного анализа недействительна."
        if claiming
        else "Разрешение на выполнение анализа отозвано."
    )
    run.completed_at = datetime.now(UTC)
    run.output_data = {
        **(run.output_data or {}),
        "final_validation_state": run.error_code,
        "model_request_count": run.request_count,
    }
    accounting = dict(run.input_data.get("model_request_accounting") or {})
    accounting["final_validation_state"] = run.error_code
    run.input_data = {**run.input_data, "model_request_accounting": accounting}
    expected_task = TaskStatus.READY if claiming else TaskStatus.IN_PROGRESS
    if (
        task.status is expected_task
        and task.id == run.task_id
        and task.campaign_id == run.campaign_id
    ):
        task.status = TaskStatus.FAILED if claiming else TaskStatus.CANCELLED
        task.completed_at = run.completed_at
        task.error_message = run.error_message
    # There is no CANCELLED analysis state. Mark only an unfinished DRAFT failed;
    # human ACCEPTED/REJECTED artifacts and terminal task states stay unchanged.
    await fail_linked_analysis(session, run)
    await ActivityLogService(session).record(
        "FEEDBACK_ANALYSIS_AUTHORIZATION_REJECTED",
        operation_key=f"analysis-authorization-rejected:{run.id}",
        campaign_id=run.campaign_id,
        task_id=run.task_id,
        agent_id=run.agent_id,
        metadata={"agent_run_id": str(run.id), "error_code": run.error_code},
    )
    await session.commit()


async def _authorized_context(
    session: AsyncSession, run_id: UUID, *, claiming: bool = False
) -> _AnalystContext | None:
    context = await _locked_context(session, run_id, claiming=claiming)
    expected_run = AgentRunStatus.QUEUED if claiming else AgentRunStatus.RUNNING
    if context is None or context.run.status is not expected_run:
        return None
    # Recheck the archive boundary before every paid request and final write.
    # Do not take a campaign lock after Task/Run: review/retry lock it first.
    campaign = await session.get(Campaign, context.run.campaign_id, populate_existing=True)
    if campaign is None or campaign.status is CampaignStatus.ARCHIVED:
        await _reject_authorization(session, context, claiming=claiming)
        return None
    if context.analysis is not None and context.analysis.parent_analysis_id is not None:
        from app.models.user import User, UserRole

        approved_by = (
            await session.get(
                User, context.analysis.model_requests_authorized_by_user_id, populate_existing=True
            )
            if context.analysis.model_requests_authorized_by_user_id
            else None
        )
        if (
            approved_by is None
            or not approved_by.is_active
            or approved_by.role not in {UserRole.ADMIN, UserRole.MANAGER}
        ):
            await _reject_authorization(session, context, claiming=claiming)
            return None
    expected_task = TaskStatus.READY if claiming else TaskStatus.IN_PROGRESS
    if not _is_authorized(context, expected_task):
        await _reject_authorization(session, context, claiming=claiming)
        return None
    return context


async def _generate(run_id: UUID) -> None:
    loop_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    factory = async_sessionmaker(loop_engine, expire_on_commit=False)
    try:
        async with factory() as session:
            context = await _authorized_context(session, run_id, claiming=True)
            if context is None:
                return
            run, task, analysis = context.run, context.task, context.analysis
            assert analysis is not None
            run.status = AgentRunStatus.RUNNING
            run.started_at = datetime.now(UTC)
            task.status = TaskStatus.IN_PROGRESS
            task.started_at = run.started_at
            snapshot = run.input_data["feedback_snapshot"]
            instructions, model = run.prompt_snapshot, run.model
            await FeedbackService(session).analysis_event(analysis, "FEEDBACK_ANALYSIS_STARTED")
            await session.commit()
        try:
            if not settings.openai_api_key:
                raise AppError("OPENAI_NOT_CONFIGURED", "Модель анализа не настроена.", 503)
            # SDK retries/turns cannot hide requests from our explicit two-request budget.
            client = AsyncOpenAI(
                api_key=settings.openai_api_key,
                timeout=settings.agent_provider_request_timeout_seconds,
                max_retries=0,
            )
            try:
                analyst = SDKAgent(
                    name="Marketing Analyst",
                    instructions=instructions,
                    tools=[],
                    # Preserve the actual text before any parser/schema validator
                    # can discard an invalid response inside the SDK.
                    output_type=None,
                )
                prompt = (
                    "Проанализируй замороженные данные:\n"
                    + canonical_json(snapshot)
                    + feedback_analysis_constraints(snapshot)
                    + "\nReturn raw JSON matching this schema (no Markdown):\n"
                    + canonical_json(FeedbackAnalystResult.model_json_schema())
                )
                result = None
                receipt_id = None
                for attempt in range(2):
                    async with factory() as session:
                        context = await _authorized_context(session, run_id)
                        if context is None:
                            return
                        run = context.run
                        analysis = context.analysis
                        assert analysis is not None
                        if analysis.parent_analysis_id is not None:
                            if (
                                analysis.model_request_limit != 2
                                or analysis.model_requests_used >= 2
                            ):
                                raise AppError(
                                    "ANALYSIS_MODEL_BUDGET_EXHAUSTED",
                                    "Лимит запросов исчерпан.",
                                    409,
                                )
                            # Reserved in PostgreSQL before external I/O, across
                            # all retries/runs. A crash may consume a reservation;
                            # it cannot grant an unaccounted extra request.
                            analysis.model_requests_used += 1
                        run.request_count = (run.request_count or 0) + 1
                        accounting = dict(run.input_data.get("model_request_accounting") or {})
                        accounting.update(
                            logical_generation_attempt_count=1,
                            external_model_request_count=run.request_count,
                            repair_request_count=attempt,
                            sdk_turn_count=run.request_count,
                            last_model_request_at=datetime.now(UTC).isoformat(),
                        )
                        run.input_data = {**run.input_data, "model_request_accounting": accounting}
                        await session.commit()
                    try:
                        receipt_id = None
                        answer = await Runner.run(
                            analyst,
                            prompt,
                            max_turns=1,
                            run_config=RunConfig(
                                model=OpenAIResponsesModel(model=model, openai_client=client),
                                tracing_disabled=True,
                            ),
                        )
                        async with factory() as evidence_session:
                            receipt_id = await record_raw_response(
                                evidence_session,
                                run_id,
                                analysis.id,
                                run.request_count or 0,
                                answer.final_output,
                                provider_responses=(
                                    answer.raw_responses
                                    if isinstance(getattr(answer, "raw_responses", None), list)
                                    else None
                                ),
                            )
                        parsed = parse_model_response(answer.final_output)
                        result = FeedbackAnalystResult.model_validate(parsed)
                        FeedbackService.validate_evidence(snapshot, result)
                        verification = verify_claims(snapshot, result.numeric_claims)
                        async with factory() as evidence_session:
                            await record_response_validation(
                                evidence_session,
                                run_id,
                                receipt_id,
                                stage="STRUCTURED_CLAIMS",
                                status="UNVERIFIED"
                                if (
                                    verification["rejected_count"]
                                    or verification["insufficient_data_count"]
                                )
                                else "VALID",
                                reasons=[
                                    {"claim_id": item["claim_id"], **reason}
                                    for item in verification["claims"]
                                    for reason in item["reasons"]
                                ],
                                verification=verification,
                            )
                        break
                    except (AppError, ModelBehaviorError, ValidationError) as error:
                        failure = classify_feedback_analysis_validation_error(error)
                        async with factory() as evidence_session:
                            if receipt_id is None:
                                receipt_id = await record_raw_response(
                                    evidence_session,
                                    run_id,
                                    analysis.id,
                                    run.request_count or 0,
                                    None,
                                    response_available=False,
                                    error_type="MODEL_BEHAVIOR_ERROR",
                                )
                            await record_response_validation(
                                evidence_session,
                                run_id,
                                receipt_id,
                                stage=failure.validation_stage,
                                status="REJECTED",
                                reasons=[{"code": failure.validation_code.value}],
                            )
                        async with factory() as session:
                            context = await _authorized_context(session, run_id)
                            if context is None:
                                return
                            run = context.run
                            previous = run.output_data or {}
                            failures = list(previous.get("validation_failures", []))
                            failures.append(
                                {
                                    "validation_code": failure.validation_code.value,
                                    "validation_stage": failure.validation_stage,
                                    "attempt_number": attempt + 1,
                                }
                            )
                            run.output_data = {
                                **previous,
                                "validation_failures": failures,
                                "last_validation_code": failure.validation_code.value,
                            }
                            await session.commit()
                        if attempt == 1:
                            raise AppError(
                                "FEEDBACK_ANALYSIS_REPAIR_EXHAUSTED",
                                "Не удалось подтвердить структурированный результат.",
                                422,
                            ) from None
                        prompt += feedback_analysis_repair_instruction(failure)
                    except Exception:
                        async with factory() as evidence_session:
                            if receipt_id is None:
                                receipt_id = await record_raw_response(
                                    evidence_session,
                                    run_id,
                                    analysis.id,
                                    run.request_count or 0,
                                    None,
                                    response_available=False,
                                    error_type="PROVIDER_ERROR",
                                )
                            await record_response_validation(
                                evidence_session,
                                run_id,
                                receipt_id,
                                stage="TRANSPORT",
                                status="REJECTED",
                                reasons=[{"code": "PROVIDER_REQUEST_FAILED"}],
                            )
                        raise
                assert result is not None
            finally:
                await client.close()
            async with factory() as session:
                context = await _authorized_context(session, run_id)
                if context is None:
                    return
                run, task, analysis = context.run, context.task, context.analysis
                assert analysis is not None
                await FeedbackService(session).complete_with_result(
                    analysis.id, run.id, result, raw_response_id=receipt_id
                )
                run.status = AgentRunStatus.COMPLETED
                run.completed_at = datetime.now(UTC)
                run.output_data = {
                    **(run.output_data or {}),
                    "analysis_id": str(analysis.id),
                    "final_validation_state": "COMPLETED_VALIDATED",
                    "model_request_count": run.request_count,
                }
                accounting = dict(run.input_data.get("model_request_accounting") or {})
                accounting["final_validation_state"] = "COMPLETED_VALIDATED"
                run.input_data = {**run.input_data, "model_request_accounting": accounting}
                task.status = TaskStatus.COMPLETED
                task.completed_at = run.completed_at
                task.output_data = {"analysis_id": str(analysis.id)}
                await session.commit()
        except Exception as error:
            async with factory() as session:
                context = await _authorized_context(session, run_id)
                if context is None:
                    return
                run, task = context.run, context.task
                run.status = AgentRunStatus.FAILED
                run.error_code = (
                    error.code if isinstance(error, AppError) else "FEEDBACK_ANALYSIS_FAILED"
                )
                run.error_message = (
                    "Не удалось выполнить анализ. Возможен повтор с тем же evidence."
                )
                run.completed_at = datetime.now(UTC)
                run.output_data = {
                    **(run.output_data or {}),
                    "final_validation_state": run.error_code,
                    "model_request_count": run.request_count,
                }
                accounting = dict(run.input_data.get("model_request_accounting") or {})
                accounting["final_validation_state"] = run.error_code
                run.input_data = {**run.input_data, "model_request_accounting": accounting}
                task.status = TaskStatus.FAILED
                task.completed_at = run.completed_at
                task.error_message = run.error_message
                await fail_linked_analysis(session, run)
                await session.commit()
            raise
    finally:
        await loop_engine.dispose()
