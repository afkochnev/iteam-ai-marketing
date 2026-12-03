"""Executable readers of a frozen, scoped site catalog. No HTTP or CMS write tools."""

import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from agents import RunContextWrapper, function_tool

from app.agents.factory import AgentRuntimeContext
from app.agents.tool_registry import ToolCapability, tool_registry
from app.core.errors import AppError
from app.models.agent_run import ToolCall, ToolCallStatus
from app.services.website_budget_service import WebsiteBudgetService


async def read_frozen_website(
    runtime: AgentRuntimeContext, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    if runtime.session_factory is None:
        raise AppError("WCM_RUN_CONTEXT_REQUIRED", "A durable scoped WCM context is required.", 403)
    async with runtime.session_factory() as session:
        preparation = await WebsiteBudgetService(session).reserve_tool(runtime.agent_run_id, name)
        snapshot = preparation.input_snapshot
        if (
            preparation.task_id != runtime.task_id
            or preparation.campaign_id != runtime.campaign_id
            or preparation.root_budget_id != runtime.wcm_root_budget_id
        ):
            raise AppError(
                "WCM_TOOL_ACCESS_DENIED", "The tool context does not match the durable root.", 403
            )
        if name == "read_content_version":
            if arguments.get("content_version_id") != str(preparation.source_content_version_id):
                raise AppError(
                    "WCM_TOOL_ACCESS_DENIED", "Only the exact approved source may be read.", 403
                )
            result = snapshot["source"]
        elif name == "read_website_site_catalog":
            if arguments.get("site_snapshot_id") != str(preparation.site_snapshot_id):
                raise AppError(
                    "WCM_TOOL_ACCESS_DENIED", "The site snapshot is outside the allowlist.", 403
                )
            result = snapshot["site"]
        elif name == "search_website_pages":
            query, limit = str(arguments.get("query", "")), int(arguments.get("limit", 5))
            if len(query) > 300 or not 1 <= limit <= 10:
                raise AppError(
                    "WCM_SEARCH_LIMIT", "Search must be bounded to ten catalog pages.", 422
                )
            words = query.casefold().split()
            pages = [
                page
                for page in snapshot["site"]["catalog"].get("pages", [])
                if all(
                    word
                    in (str(page.get("title", "")) + " " + str(page.get("excerpt", ""))).casefold()
                    for word in words
                )
            ][:limit]
            result = {
                "site_snapshot_id": str(preparation.site_snapshot_id),
                "query": query,
                "pages": pages,
                "coverage": "FROZEN_PUBLIC_INDEX_ONLY",
            }
        elif name == "read_website_placements":
            result = {"placements": snapshot["placements"], "analytics_status": "NOT_IMPLEMENTED"}
        else:
            raise AppError("WCM_TOOL_ACCESS_DENIED", "Unsupported reader.", 403)
        session.add(
            ToolCall(
                agent_run_id=runtime.agent_run_id,
                tool_name=name,
                arguments=arguments,
                result={
                    "preparation_id": str(preparation.id),
                    "input_digest": preparation.input_digest,
                    "site_snapshot_id": str(preparation.site_snapshot_id),
                    "data": result,
                },
                status=ToolCallStatus.COMPLETED,
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
            )
        )
        await session.commit()
        return cast(dict[str, Any], result)


@function_tool
async def read_website_site_catalog(
    ctx: RunContextWrapper[AgentRuntimeContext], site_snapshot_id: UUID
) -> str:
    return json.dumps(
        await read_frozen_website(
            ctx.context, "read_website_site_catalog", {"site_snapshot_id": str(site_snapshot_id)}
        ),
        ensure_ascii=False,
    )


@function_tool
async def search_website_pages(
    ctx: RunContextWrapper[AgentRuntimeContext], query: str, limit: int = 5
) -> str:
    return json.dumps(
        await read_frozen_website(
            ctx.context, "search_website_pages", {"query": query, "limit": limit}
        ),
        ensure_ascii=False,
    )


@function_tool
async def read_website_placements(ctx: RunContextWrapper[AgentRuntimeContext]) -> str:
    return json.dumps(
        await read_frozen_website(ctx.context, "read_website_placements", {}), ensure_ascii=False
    )


for _name, _handler in (
    ("read_website_site_catalog", read_website_site_catalog),
    ("search_website_pages", search_website_pages),
    ("read_website_placements", read_website_placements),
):
    tool_registry.register(
        _name,
        _handler,
        capability=ToolCapability(
            "Read an authorized immutable website catalog projection",
            ("frozen_website_scope", "durable_wcm_consent"),
        ),
    )
