"""One durable root budget, reserved before every WCM model/transport request."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.errors import AppError
from app.models.agent import Agent, AgentStatus, AgentTool
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.task import Task, TaskStatus, TaskType
from app.models.website_content import WebsiteModelBudget, WebsiteModelRequest, WebsitePreparation
from app.services.analysis_freshness import sha256
from app.services.campaign_studio_service import CampaignStudioService
from app.services.website_source_service import approved_website_source

WCM_SLUG = "website_content_manager"
WCM_READERS = (
    "read_content_version",
    "read_website_site_catalog",
    "search_website_pages",
    "read_website_placements",
)


async def agent_settings(session: AsyncSession, agent: Agent) -> dict[str, Any]:
    tools = list(
        await session.scalars(
            select(AgentTool.tool_name)
            .where(AgentTool.agent_id == agent.id, AgentTool.is_enabled.is_(True))
            .order_by(AgentTool.tool_name)
        )
    )
    return {
        "agent_id": str(agent.id),
        "model": agent.model or settings.openai_default_model,
        "prompt": agent.system_prompt,
        "settings_hash": sha256(dict(agent.settings)),
        "tools": sorted(name for name in tools if name in WCM_READERS),
    }


class WebsiteBudgetService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def reject_unfunded_writer_revision(self, task: Task) -> None:
        origin = await self.session.scalar(
            select(WebsitePreparation.id)
            .where(WebsitePreparation.writer_revision_task_id == task.id)
            .limit(1)
        )
        own_root = await self.session.scalar(
            select(WebsitePreparation.id).where(WebsitePreparation.task_id == task.id).limit(1)
        )
        if origin is not None or (
            task.input_data.get("website_preparation_id") and own_root is None
        ):
            raise AppError(
                "WCM_WRITER_COST_CONSENT_REQUIRED",
                "A WCM-derived Writer revision has no independent paid execution authorization.",
                409,
            )

    async def owns_task(self, task: Task) -> bool:
        return (
            bool(task.input_data.get("wcm_root_budget_id"))
            or await self.session.scalar(
                select(WebsiteModelBudget.id).where(WebsiteModelBudget.task_id == task.id).limit(1)
            )
            is not None
        )

    async def validate_task(
        self, task: Task, *, run: AgentRun | None = None, require_running: bool = False
    ) -> tuple[WebsiteModelBudget, WebsitePreparation]:
        budget = await self.session.scalar(
            select(WebsiteModelBudget)
            .where(WebsiteModelBudget.task_id == task.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        preparation = await self.session.scalar(
            select(WebsitePreparation)
            .where(WebsitePreparation.task_id == task.id)
            .execution_options(populate_existing=True)
        )
        if (
            budget is None
            or preparation is None
            or budget.model_request_limit <= 0
            or budget.authorized_at is None
        ):
            raise AppError(
                "WCM_COST_CONSENT_REQUIRED",
                "WCM has no paid-request authority; approve its exact bounded scope first.",
                409,
            )
        if (
            budget.revoked_at is not None
            or preparation.status in {"CANCELLED", "SUPERSEDED"}
            or task.status in {TaskStatus.CANCELLED, TaskStatus.COMPLETED}
            or task.task_type is not TaskType.PREPARE_WEBSITE_CONTENT
        ):
            raise AppError(
                "WCM_AUTHORIZATION_REVOKED",
                "The WCM root intent is cancelled or no longer executable.",
                409,
            )
        if preparation.result is not None:
            raise AppError(
                "WCM_INTENT_TERMINAL",
                "This root already has an immutable result; create a new preparation.",
                409,
            )
        if require_running and (
            task.status is not TaskStatus.IN_PROGRESS
            or run is None
            or run.status is not AgentRunStatus.RUNNING
        ):
            raise AppError("WCM_RUN_NOT_ACTIVE", "The exact WCM run must own the active task.", 409)
        deadline = budget.limits.get("deadline")
        if deadline is None or datetime.fromisoformat(deadline) <= datetime.now(UTC):
            raise AppError(
                "WCM_AUTHORIZATION_EXPIRED", "The bounded WCM authorization has expired.", 409
            )
        if budget.authorized_by is None:
            raise AppError(
                "WCM_COST_CONSENT_REQUIRED", "A current human authorization is required.", 409
            )
        await CampaignStudioService(self.session).require_campaign_access(
            budget.authorized_by, budget.campaign_id, write=True
        )
        agent = await self.session.get(
            Agent, budget.agent_id, options=[selectinload(Agent.tools)], populate_existing=True
        )
        if (
            agent is None
            or agent.status is not AgentStatus.ACTIVE
            or agent.slug != WCM_SLUG
            or task.assigned_agent_id != agent.id
        ):
            raise AppError(
                "WCM_AGENT_UNAVAILABLE", "The authorized WCM agent is inactive or reassigned.", 409
            )
        if (
            await agent_settings(self.session, agent)
            != preparation.input_snapshot["agent_settings"]
        ):
            raise AppError(
                "WCM_SETTINGS_CHANGED",
                "Model, prompt or enabled readers changed; create a new consent scope.",
                409,
            )
        if (
            not budget.model
            or budget.input_digest != preparation.input_digest
            or sha256(preparation.input_snapshot) != budget.input_digest
            or str(preparation.id) != task.input_data.get("website_preparation_id")
            or (
                run is not None
                and (
                    run.agent_id != agent.id
                    or run.task_id != task.id
                    or run.model != budget.model
                    or run.input_data.get("wcm_root_budget_id") != str(budget.id)
                )
            )
        ):
            raise AppError(
                "WCM_SCOPE_CHANGED",
                "The frozen WCM task/model/input identity does not match consent.",
                409,
            )
        source = await approved_website_source(
            self.session, task.campaign_id, preparation.source_content_version_id
        )
        if source != preparation.input_snapshot["source"]:
            raise AppError(
                "WCM_SOURCE_CHANGED", "The exact approved Writer source has changed.", 409
            )
        from app.services.studio_wordpress import configured_wordpress_target

        target = configured_wordpress_target()
        if target is None or target.url.rstrip("/") != preparation.input_snapshot["site"][
            "origin"
        ].rstrip("/"):
            raise AppError("WCM_TARGET_CHANGED", "The configured server target changed.", 409)
        from app.services.website_preparation_service import WebsitePreparationService

        await WebsitePreparationService(self.session).validate_frozen_site(preparation)
        return budget, preparation

    async def for_run(self, run_id: UUID) -> tuple[Task, AgentRun] | None:
        identity = (
            await self.session.execute(
                select(AgentRun.task_id, Agent.slug, Agent.role, AgentRun.input_data)
                .join(Agent, Agent.id == AgentRun.agent_id)
                .where(AgentRun.id == run_id)
            )
        ).one_or_none()
        if identity is None:
            raise AppError("WCM_RUN_NOT_FOUND", "The execution run is not durable.", 409)
        task_id, slug, role, inputs = identity
        task = await self.session.get(Task, task_id, with_for_update=True, populate_existing=True)
        if task is None:
            raise AppError("WCM_RUN_NOT_FOUND", "The exact task/run pair is absent.", 409)
        await self.reject_unfunded_writer_revision(task)
        if (
            slug != WCM_SLUG
            and role != WCM_SLUG
            and not inputs.get("wcm_root_budget_id")
            and not await self.owns_task(task)
        ):
            return None
        run = await self.session.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
        if task is None or run is None:
            raise AppError("WCM_RUN_NOT_FOUND", "The exact task/run pair is absent.", 409)
        return task, run

    async def reserve_request(self, run_id: UUID, payload: Any) -> dict[str, Any] | None:
        pair = await self.for_run(run_id)
        if pair is None:
            return None
        task, run = pair
        budget, _ = await self.validate_task(task, run=run, require_running=True)
        if budget.model_requests_used >= budget.model_request_limit:
            raise AppError(
                "WCM_MODEL_BUDGET_EXHAUSTED",
                "The root request quota is exhausted; retry/repair cannot reset it.",
                409,
            )
        # The HTTP pre-I/O hook checks the actual serialized wire body against
        # this conservative UTF-8-byte ceiling, including SDK schemas/history.
        bound = int(budget.limits.get("max_input_tokens", 0))
        budget.model_requests_used += 1
        self.session.add(
            WebsiteModelRequest(
                root_budget_id=budget.id,
                agent_run_id=run.id,
                ordinal=budget.model_requests_used,
                input_digest=budget.input_digest,
                model=budget.model,
                input_token_bound=bound,
                max_output_tokens=int(budget.limits["max_output_tokens"]),
            )
        )
        result = {
            **budget.limits,
            "root_budget_id": str(budget.id),
            "ordinal": budget.model_requests_used,
        }
        await self.session.commit()
        return result

    async def reserve_tool(self, run_id: UUID, tool_name: str) -> WebsitePreparation:
        pair = await self.for_run(run_id)
        if pair is None:
            raise AppError(
                "WCM_TOOL_ACCESS_DENIED", "This reader requires a WCM execution context.", 403
            )
        task, run = pair
        budget, preparation = await self.validate_task(task, run=run, require_running=True)
        if tool_name not in preparation.input_snapshot["agent_settings"]["tools"]:
            raise AppError(
                "WCM_TOOL_ACCESS_DENIED", "The reader was not granted to this frozen task.", 403
            )
        if budget.tool_calls_used >= int(budget.limits.get("max_tool_calls", 0)):
            raise AppError(
                "WCM_TOOL_BUDGET_EXHAUSTED", "The frozen root tool-call quota is exhausted.", 409
            )
        budget.tool_calls_used += 1
        await self.session.commit()
        return preparation
