"""Synthetic WCM scopes and deterministic SDK-reader replay, never provider calls."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from agents.tool_context import ToolContext

from app.agents import social_tools, website_tools
from app.core.config import settings
from app.models.agent import Agent, AgentStatus, AgentTool
from app.models.approval import Approval, ApprovalObjectType, ApprovalStatus
from app.models.campaign import Campaign, CampaignStatus
from app.models.content import ContentItem, ContentStatus, ContentType, ContentVersion
from app.models.task import Task, TaskStatus, TaskType
from app.models.user import User, UserRole
from app.models.workspace import DEFAULT_WORKSPACE_ID, Workspace, WorkspaceMembership, WorkspaceRole
from app.schemas.website_content import (
    WebsiteContentPreparationResult,
    WebsiteModelConsent,
    WebsitePreparationCreate,
)
from app.services.agent_run_service import AgentRunService
from app.services.agent_runner_service import RuntimeResult
from app.services.website_budget_service import WCM_READERS, WebsiteBudgetService
from app.services.website_preparation_service import WebsitePreparationService


async def seed_scope(session):
    workspace = await session.get(Workspace, DEFAULT_WORKSPACE_ID)
    if workspace is None:
        session.add(
            Workspace(id=DEFAULT_WORKSPACE_ID, name="WCM synthetic", slug="wcm", is_default=True)
        )
        await session.flush()
    user = User(
        email=f"{uuid4()}@example.test",
        password_hash="synthetic",
        full_name="WCM owner",
        role=UserRole.MANAGER,
        is_active=True,
    )
    session.add(user)
    await session.flush()
    session.add(
        WorkspaceMembership(
            workspace_id=DEFAULT_WORKSPACE_ID, user_id=user.id, role=WorkspaceRole.MARKETING_MANAGER
        )
    )
    campaign = Campaign(
        name="Synthetic WCM Stage A",
        goal="Explain a verified service",
        status=CampaignStatus.ACTIVE,
        created_by=user.id,
    )
    writer = Agent(
        name="Writer",
        slug="writer",
        role="content_writer",
        model=None,
        status=AgentStatus.ACTIVE,
        autonomy_level=2,
        system_prompt="Fixture Writer, never executed.",
        settings={},
    )
    wcm = Agent(
        name="Website Content Manager",
        slug="website_content_manager",
        role="website_content_manager",
        model=None,
        status=AgentStatus.ACTIVE,
        autonomy_level=2,
        system_prompt="Read the four frozen sources, then prepare JSON. No CMS writes.",
        settings={},
    )
    session.add_all([campaign, writer, wcm])
    await session.flush()
    session.add_all(
        [AgentTool(agent_id=wcm.id, tool_name=name, is_enabled=True) for name in WCM_READERS]
    )
    source_task = Task(
        campaign_id=campaign.id,
        assigned_agent_id=writer.id,
        task_type=TaskType.WRITE_ARTICLE,
        title="Approved source",
        status=TaskStatus.COMPLETED,
        input_data={},
        output_data={},
    )
    session.add(source_task)
    await session.flush()
    title = "Evidence-based service"
    body = (
        title + "\n\nA measured service helps teams explain their actual process.\n\n"
        "Observed evidence\n\nOnly retained sources support these expert statements.\n\n"
        "Заключение\n\nHuman review remains necessary for every proposed publication."
    )
    item = ContentItem(
        campaign_id=campaign.id,
        source_task_id=source_task.id,
        content_type=ContentType.ARTICLE,
        title=title,
        status=ContentStatus.APPROVED,
        author_agent_id=writer.id,
        metadata_={},
    )
    session.add(item)
    await session.flush()
    version = ContentVersion(
        content_item_id=item.id,
        version_number=1,
        content=body,
        structured_content={
            "title": title,
            "lead": "A measured service helps teams explain their actual process.",
            "sections": [
                {
                    "key": "evidence",
                    "heading": "Observed evidence",
                    "body_markdown": "Only retained sources support these expert statements.",
                }
            ],
            "conclusion": "Human review remains necessary for every proposed publication.",
            "cta": "Read our existing service page",
        },
        created_by_agent_id=writer.id,
    )
    session.add(version)
    await session.flush()
    item.current_version_id = version.id
    source_task.output_data = {
        "content_version_id": str(version.id),
        "content_item_id": str(item.id),
    }
    approval = Approval(
        object_type=ApprovalObjectType.CONTENT_ITEM,
        object_id=item.id,
        subject_version=1,
        status=ApprovalStatus.APPROVED,
        requested_by_agent_id=writer.id,
        reviewed_by_user_id=user.id,
        resolved_at=datetime.now(UTC),
        metadata_={},
        subject_snapshot={
            "content_version_id": str(version.id),
            "title": title,
            "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        },
    )
    session.add(approval)
    await session.commit()
    from app.integrations.studio_wordpress import WEBSITE_WORKER_FIELDS

    origin = settings.studio_wordpress_url
    catalog = {
        "origin": origin,
        "capabilities": {
            "verification": "DECLARED_BY_SITE",
            "write_verification": "UNVERIFIED",
            "schema_fields": [
                "title",
                "content",
                "slug",
                "excerpt",
                "categories",
                "tags",
                "featured_media",
                "meta",
            ],
            "meta_properties": ["_yoast_wpseo_title", "_yoast_wpseo_metadesc"],
            "media_schema_fields": ["alt_text", "caption"],
            "worker_fields": list(WEBSITE_WORKER_FIELDS),
            "verified_fields": [],
        },
        "categories": [{"id": 1, "name": "Service", "slug": "service"}],
        "tags": [{"id": 2, "name": "Evidence", "slug": "evidence"}],
        "pages": [
            {
                "id": 10,
                "url": origin + "/existing/",
                "title": "Existing service",
                "excerpt": "Known public page",
                "modified_gmt": "2026-12-01T10:00:00",
            }
        ],
        "media": [],
    }
    service = WebsitePreparationService(session)
    site = await service.store_site_snapshot(user, campaign.id, catalog)
    preparation = await service.create(
        user,
        campaign.id,
        WebsitePreparationCreate(
            source_content_version_id=version.id,
            site_snapshot_id=site.id,
            command_id=uuid4(),
            brief="Prepare the exact approved source, no semantic rewrite.",
        ),
    )
    return SimpleNamespace(
        user=user,
        campaign=campaign,
        writer=writer,
        wcm=wcm,
        source_task=source_task,
        item=item,
        version=version,
        approval=approval,
        site=site,
        service=service,
        preparation=preparation,
        session=session,
    )


def result_payload(scope):
    frozen = scope.preparation.input_snapshot
    source = frozen["source"]
    return {
        "schema_version": 1,
        "source_ref": source["source_ref"],
        "site_ref": {
            "server_target_id": scope.site.server_target_id,
            "capability_snapshot_id": str(scope.site.id),
        },
        "sufficient": True,
        "article_proposal": {
            "title": source["title"],
            "body": source["body"],
            "website": {
                "version": 1,
                "seo_title": "A verified service",
                "meta_description": "A careful description of our service.",
                "excerpt": "Retained evidence and human review.",
                "slug": "verified-service",
                "category_ids": [1],
                "tag_ids": [2],
                "blocks": [{"key": "main", "kind": "paragraph", "text": source["body"]}],
                "illustrations": [],
                "internal_links": [
                    {
                        "page_id": 10,
                        "url": scope.site.origin + "/existing/",
                        "anchor": "retained sources",
                        "block_key": "main",
                    }
                ],
                "cta": {
                    "text": source["structured_content"]["cta"],
                    "url": scope.site.origin + "/existing/",
                },
            },
        },
        "placement_proposal": None,
        "source_refs": [
            {
                "proposal_path": "/article_proposal/website/category_ids/0",
                "source_version_id": str(scope.version.id),
                "source_id": "category:1",
            },
            {
                "proposal_path": "/article_proposal/website/tag_ids/0",
                "source_version_id": str(scope.version.id),
                "source_id": "tag:2",
            },
            {
                "proposal_path": "/article_proposal/website/internal_links/0",
                "source_version_id": str(scope.version.id),
                "source_id": "page:10",
            },
        ],
        "content_change": {
            "classification": "PRESENTATION_ONLY",
            "requires_writer_revision": False,
            "change_summary": [],
        },
        "gaps": [],
        "warnings": [],
        "limitations": ["Free prose requires human review; no causal claims."],
    }


async def authorize(scope, *, limit=2):
    body = WebsiteModelConsent(
        expected_input_digest=scope.preparation.input_digest,
        expected_model=scope.preparation.input_snapshot["agent_settings"]["model"],
        max_model_requests=limit,
        max_input_tokens=131072,
        max_output_tokens=4096,
        max_tool_calls=8,
        deadline=datetime.now(UTC) + timedelta(hours=1),
        acknowledges_potential_cost=True,
    )
    await scope.service.authorize(scope.preparation.id, scope.user, body)
    return body


async def claim(scope, factory):
    run_service = AgentRunService(scope.session, factory)
    run = await run_service.create_queued_run(scope.preparation.task_id)
    claimed = await run_service.claim(run.id)
    assert claimed is not None
    scope.run, scope.runtime_snapshot, scope.context = run, claimed[0], claimed[2]
    return claimed


async def reserve(scope, factory):
    async with factory() as session:
        return await WebsiteBudgetService(session).reserve_request(
            scope.run.id, {"synthetic_request": True}
        )


async def read_four(scope):
    calls = [
        (social_tools.read_content_version, {"content_version_id": str(scope.version.id)}),
        (website_tools.read_website_site_catalog, {"site_snapshot_id": str(scope.site.id)}),
        (website_tools.search_website_pages, {"query": "service", "limit": 5}),
        (website_tools.read_website_placements, {}),
    ]
    for tool, arguments in calls:
        context = ToolContext(
            context=scope.context,
            tool_name=tool.name,
            tool_call_id="synthetic-" + tool.name,
            tool_arguments=json.dumps(arguments),
        )
        result = await tool.on_invoke_tool(context, json.dumps(arguments))
        assert "error" not in result.casefold(), result


async def finish(scope, factory, payload=None):
    payload = payload or result_payload(scope)
    WebsiteContentPreparationResult.model_validate(payload)
    await AgentRunService(scope.session, factory).finish_success(
        scope.run.id,
        RuntimeResult(
            output_data=payload,
            request_count=2,
            input_tokens=100,
            output_tokens=100,
            total_tokens=200,
            trace_id=None,
        ),
    )
    await scope.session.refresh(scope.preparation)
    return await scope.service.response(scope.preparation)
