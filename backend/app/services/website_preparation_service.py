"""Server-owned WCM preparation and exact core-to-Studio provenance; no model writes."""

import copy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.agent import Agent, AgentStatus
from app.models.agent_run import AgentRun, ToolCall, ToolCallStatus
from app.models.campaign import Campaign
from app.models.content_asset import ContentAssetApproval, ContentAssetKind, ContentAssetVersion
from app.models.task import Task, TaskStatus, TaskType
from app.models.user import User
from app.models.website_content import (
    WebsiteModelBudget,
    WebsiteModelRequest,
    WebsitePreparation,
    WebsiteSiteSnapshot,
    WebsiteSourceBridge,
)
from app.schemas.content_asset import ArticleVersionData
from app.schemas.website_content import (
    WebsiteContentPreparationResult,
    WebsiteModelConsent,
    WebsitePreparationApprove,
    WebsitePreparationCreate,
    WebsitePreparationRebind,
    WebsitePreparationResponse,
)
from app.services.analysis_freshness import sha256
from app.services.campaign_studio_service import CampaignStudioService
from app.services.website_budget_service import (
    WCM_READERS,
    WCM_SLUG,
    WebsiteBudgetService,
    agent_settings,
)
from app.services.website_source_service import approved_website_source, visible_text


class WebsitePreparationService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.studio = CampaignStudioService(session)

    async def get(
        self, preparation_id: UUID, user: User, *, lock: bool = False
    ) -> WebsitePreparation:
        row = await self.session.get(WebsitePreparation, preparation_id)
        if row is None:
            raise AppError("WCM_PREPARATION_NOT_FOUND", "Website preparation not found.", 404)
        await self.studio.require_campaign_access(user.id, row.campaign_id, write=lock)
        if lock:
            await self.session.get(Task, row.task_id, with_for_update=True, populate_existing=True)
            row = await self.session.get(
                WebsitePreparation, preparation_id, with_for_update=True, populate_existing=True
            )
            assert row is not None
        return row

    async def response(self, row: WebsitePreparation) -> WebsitePreparationResponse:
        await self.session.refresh(row)
        budget = await self.session.get(
            WebsiteModelBudget, row.root_budget_id, populate_existing=True
        )
        task = await self.session.get(Task, row.task_id, populate_existing=True)
        assert budget is not None and task is not None
        status = "RUNNING" if task.status is TaskStatus.IN_PROGRESS else row.status
        if row.result is None and task.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}:
            status = task.status.value
        return WebsitePreparationResponse(
            id=row.id,
            task_id=row.task_id,
            root_budget_id=budget.id,
            campaign_id=row.campaign_id,
            source_ref=row.input_snapshot["source"]["source_ref"],
            site_ref={
                "server_target_id": row.input_snapshot["site"]["server_target_id"],
                "capability_snapshot_id": row.site_snapshot_id,
            },
            input_digest=row.input_digest,
            source_snapshot=row.input_snapshot["source"],
            parent_preparation_id=row.parent_preparation_id,
            model=budget.model,
            status=status,
            model_request_limit=budget.model_request_limit,
            model_requests_used=budget.model_requests_used,
            tool_calls_used=budget.tool_calls_used,
            authorized_by=budget.authorized_by,
            authorized_at=budget.authorized_at,
            budget_limits=budget.limits,
            revoked_at=budget.revoked_at,
            result=row.result,
            preparation_hash=row.preparation_hash,
            studio_version_id=row.studio_version_id,
            studio_snapshot_hash=row.studio_snapshot_hash,
            writer_revision_task_id=row.writer_revision_task_id,
            approved_by=row.approved_by,
            approved_at=row.approved_at,
            support=self.support(row.input_snapshot["site"]),
            created_at=row.created_at,
        )

    @staticmethod
    def support(site: dict[str, Any]) -> dict[str, Any]:
        capabilities = site["catalog"].get("capabilities", {})
        schema_fields = set(capabilities.get("schema_fields", []))
        meta = set(capabilities.get("meta_properties", []))
        media_fields = set(capabilities.get("media_schema_fields", []))
        workers = set(capabilities.get("worker_fields", []))
        verified = set(capabilities.get("verified_fields", []))
        mapping = {
            "title": "title",
            "body": "content",
            "formatting": "content",
            "internal_links": "content",
            "cta": "content",
            "slug": "slug",
            "excerpt": "excerpt",
            "category_ids": "categories",
            "tag_ids": "tags",
            "illustrations": "featured_media",
            "alt": "alt_text",
            "caption": "caption",
            "seo_title": "meta._yoast_wpseo_title",
            "meta_description": "meta._yoast_wpseo_metadesc",
        }
        fields = {}
        for field, remote in mapping.items():
            declared = (
                remote.split(".", 1)[1] in meta
                if remote.startswith("meta.")
                else (
                    remote in media_fields
                    if remote in {"alt_text", "caption"}
                    else remote in schema_fields
                )
            )
            fields[field] = {
                "state": "VERIFIED_ON_TEST_SITE"
                if remote in verified
                else "DECLARED_BY_SITE"
                if declared and remote in workers
                else "PROPOSAL_ONLY"
                if declared
                else "UNSUPPORTED",
                "worker_field": remote,
                "capability_source": site["snapshot_hash"],
                "reason": "Target read schema is distinct from verified write/readback support.",
            }
        return {
            "fields": fields,
            "web_metrics": {"state": "NOT_IMPLEMENTED", "phase": "C"},
            "write_verification": capabilities.get("write_verification", "UNVERIFIED"),
        }

    async def capture_site(self, user: User, campaign_id: UUID) -> WebsiteSiteSnapshot:
        from app.integrations.studio_wordpress import WordPressError, read_public_wordpress_catalog
        from app.services.studio_wordpress import configured_wordpress_target

        await self.studio.require_campaign_access(user.id, campaign_id, write=True)
        target = configured_wordpress_target()
        if target is None:
            raise AppError(
                "WCM_TARGET_UNAVAILABLE", "Configure an exact server WordPress target first.", 409
            )
        try:
            async with httpx.AsyncClient(
                timeout=10, follow_redirects=False, trust_env=False
            ) as client:
                catalog = await read_public_wordpress_catalog(client, target, limit=20)
        except (WordPressError, httpx.HTTPError):
            raise AppError(
                "WCM_CATALOG_UNAVAILABLE",
                "The bounded public site catalog could not be verified.",
                409,
            ) from None
        return await self.store_site_snapshot(user, campaign_id, catalog)

    async def store_site_snapshot(
        self, user: User, campaign_id: UUID, catalog: dict[str, Any]
    ) -> WebsiteSiteSnapshot:
        """Internal adapter/fixture boundary, never accepts model/caller support flags via HTTP."""
        from app.services.studio_wordpress import configured_wordpress_target

        await self.studio.require_campaign_access(user.id, campaign_id, write=True)
        target = configured_wordpress_target()
        if target is None or catalog.get("origin", "").rstrip("/") != target.url.rstrip("/"):
            raise AppError(
                "WCM_TARGET_CHANGED", "The catalog must belong to the configured target.", 409
            )
        rows = list(
            await self.session.scalars(
                select(ContentAssetVersion)
                .join(
                    ContentAssetApproval, ContentAssetApproval.version_id == ContentAssetVersion.id
                )
                .where(
                    ContentAssetVersion.campaign_id == campaign_id,
                    ContentAssetVersion.kind == ContentAssetKind.ILLUSTRATION,
                )
                .order_by(ContentAssetVersion.created_at.desc(), ContentAssetVersion.id)
                .limit(50)
            )
        )
        images = [
            {
                "asset_version_id": str(v.id),
                "snapshot_hash": v.snapshot_hash,
                "alt": v.payload.get("alt_text"),
                "caption": v.payload.get("caption"),
                "usage_rights": v.payload.get("usage_rights"),
                "variants": v.payload.get("variants", []),
            }
            for v in rows
        ]
        frozen = {
            "catalog": copy.deepcopy(catalog),
            "media_assets": images,
            "observed_at": datetime.now(UTC).isoformat(),
        }
        row = WebsiteSiteSnapshot(
            campaign_id=campaign_id,
            origin=target.url,
            server_target_id="wp:"
            + sha256({"url": target.url, "author_id": target.author_id})[:32],
            snapshot=frozen,
            snapshot_hash=sha256(frozen),
            created_by=user.id,
        )
        self.session.add(row)
        await self.session.commit()
        return row

    async def create(
        self,
        user: User,
        campaign_id: UUID,
        payload: WebsitePreparationCreate,
        *,
        parent: WebsitePreparation | None = None,
        commit: bool = True,
    ) -> WebsitePreparation:
        await self.studio.require_campaign_access(user.id, campaign_id, write=True)
        await self.session.get(Campaign, campaign_id, with_for_update=True, populate_existing=True)
        existing = await self.session.scalar(
            select(WebsitePreparation).where(
                WebsitePreparation.campaign_id == campaign_id,
                WebsitePreparation.requested_by == user.id,
                WebsitePreparation.command_id == payload.command_id,
            )
        )
        if existing is not None:
            if (
                existing.source_content_version_id != payload.source_content_version_id
                or existing.site_snapshot_id != payload.site_snapshot_id
                or existing.input_snapshot["brief"] != payload.brief
            ):
                raise AppError(
                    "WCM_COMMAND_CONFLICT",
                    "The command ID already names a different frozen intent.",
                    409,
                )
            return existing
        source = await approved_website_source(
            self.session, campaign_id, payload.source_content_version_id
        )
        if (
            payload.expected_source_hash
            and payload.expected_source_hash != source["source_ref"]["source_snapshot_hash"]
        ):
            raise AppError("WCM_SOURCE_CHANGED", "The expected source snapshot hash changed.", 409)
        site = await self.session.get(WebsiteSiteSnapshot, payload.site_snapshot_id)
        if (
            site is None
            or site.campaign_id != campaign_id
            or sha256(site.snapshot) != site.snapshot_hash
        ):
            raise AppError(
                "WCM_SITE_SCOPE_INVALID", "Select an exact site snapshot from this campaign.", 409
            )
        await self.validate_site(site)
        agent = await self.session.scalar(
            select(Agent).where(Agent.slug == WCM_SLUG).with_for_update()
        )
        if agent is None or agent.status is not AgentStatus.ACTIVE:
            raise AppError(
                "WCM_AGENT_UNAVAILABLE", "Website Content Manager is missing or inactive.", 409
            )
        config = await agent_settings(self.session, agent)
        if not set(WCM_READERS).issubset(config["tools"]):
            raise AppError(
                "WCM_READERS_UNAVAILABLE",
                "Enable the four actual WCM readers before preparation.",
                409,
            )
        from app.services.wordpress_page_placement import WordPressPagePlacementService

        placements = (
            await WordPressPagePlacementService(self.session).read(user.id, campaign_id)
        ).model_dump(mode="json")["placements"]
        preparation_id, root_id = uuid4(), uuid4()
        frozen = {
            "version": 1,
            "source": source,
            "site": {
                "id": str(site.id),
                "origin": site.origin,
                "server_target_id": site.server_target_id,
                "snapshot_hash": site.snapshot_hash,
                **copy.deepcopy(site.snapshot),
            },
            "placements": placements,
            "agent_settings": config,
            "brief": payload.brief,
            "parent_preparation_id": str(parent.id) if parent else None,
        }
        input_digest = sha256(frozen)
        task = Task(
            campaign_id=campaign_id,
            assigned_agent_id=agent.id,
            task_type=TaskType.PREPARE_WEBSITE_CONTENT,
            title="Prepare approved article for website",
            description=payload.brief,
            status=TaskStatus.BLOCKED,
            requires_approval=True,
            error_message="WCM_COST_CONSENT_REQUIRED",
            input_data={
                "website_preparation_id": str(preparation_id),
                "wcm_root_budget_id": str(root_id),
            },
            output_data={},
        )
        self.session.add(task)
        await self.session.flush()
        budget = WebsiteModelBudget(
            id=root_id,
            task_id=task.id,
            campaign_id=campaign_id,
            agent_id=agent.id,
            input_digest=input_digest,
            model=config["model"],
            limits={},
            model_request_limit=0,
            model_requests_used=0,
            tool_calls_used=0,
        )
        self.session.add(budget)
        await self.session.flush()
        row = WebsitePreparation(
            id=preparation_id,
            task_id=task.id,
            root_budget_id=root_id,
            campaign_id=campaign_id,
            source_content_version_id=payload.source_content_version_id,
            source_approval_id=UUID(source["source_ref"]["approval_id"]),
            site_snapshot_id=site.id,
            requested_by=user.id,
            command_id=payload.command_id,
            input_snapshot=frozen,
            input_digest=input_digest,
            status="BLOCKED",
            parent_preparation_id=parent.id if parent else None,
        )
        self.session.add(row)
        await self.session.flush()
        if commit:
            await self.session.commit()
        return row

    async def authorize(
        self, preparation_id: UUID, user: User, payload: WebsiteModelConsent
    ) -> WebsitePreparationResponse:
        row = await self.get(preparation_id, user, lock=True)
        budget = await self.session.get(
            WebsiteModelBudget, row.root_budget_id, with_for_update=True, populate_existing=True
        )
        assert budget is not None
        if (
            payload.expected_input_digest != row.input_digest
            or payload.expected_model != budget.model
            or not budget.model
        ):
            raise AppError(
                "WCM_CONSENT_SCOPE_CHANGED",
                "Model/input digest must match the exact frozen intent.",
                409,
            )
        if row.result is not None or row.status in {"CANCELLED", "SUPERSEDED"}:
            raise AppError(
                "WCM_INTENT_TERMINAL", "Create a new root intent for a new preparation.", 409
            )
        if budget.authorized_at is not None:
            if (
                budget.model_request_limit != payload.max_model_requests
                or budget.limits
                != payload.model_dump(
                    mode="json",
                    exclude={
                        "expected_input_digest",
                        "expected_model",
                        "acknowledges_potential_cost",
                        "max_model_requests",
                    },
                )
            ):
                raise AppError(
                    "WCM_CONSENT_IMMUTABLE",
                    "An existing root consent cannot be expanded or reset.",
                    409,
                )
            return await self.response(row)
        if (
            payload.expected_input_digest != row.input_digest
            or payload.expected_model != budget.model
            or not budget.model
        ):
            raise AppError(
                "WCM_CONSENT_SCOPE_CHANGED",
                "Model/input digest must match the exact frozen intent.",
                409,
            )
        source = await approved_website_source(
            self.session, row.campaign_id, row.source_content_version_id
        )
        if source != row.input_snapshot["source"]:
            raise AppError("WCM_SOURCE_CHANGED", "The approved source changed.", 409)
        await self.validate_frozen_site(row)
        agent = await self.session.get(Agent, budget.agent_id, populate_existing=True)
        if (
            agent is None
            or await agent_settings(self.session, agent) != row.input_snapshot["agent_settings"]
        ):
            raise AppError(
                "WCM_SETTINGS_CHANGED",
                "Agent configuration changed; prepare a new exact consent scope.",
                409,
            )
        now = datetime.now(UTC)
        if not now < payload.deadline <= now + timedelta(hours=24):
            raise AppError("WCM_CONSENT_DEADLINE", "Choose a future deadline within 24 hours.", 422)
        budget.model_request_limit = payload.max_model_requests
        budget.authorized_by, budget.authorized_at = user.id, now
        budget.limits = payload.model_dump(
            mode="json",
            exclude={
                "expected_input_digest",
                "expected_model",
                "acknowledges_potential_cost",
                "max_model_requests",
            },
        )
        task = await self.session.get(Task, row.task_id)
        assert task is not None
        task.status, task.error_message, row.status = TaskStatus.READY, None, "READY"
        await self.session.commit()
        return await self.response(row)

    def validate_result(
        self, row: WebsitePreparation, result: WebsiteContentPreparationResult
    ) -> bool:
        source, site = row.input_snapshot["source"], row.input_snapshot["site"]
        if (
            result.source_ref.model_dump(mode="json") != source["source_ref"]
            or result.site_ref.capability_snapshot_id != row.site_snapshot_id
            or result.site_ref.server_target_id != site["server_target_id"]
        ):
            raise AppError(
                "WCM_RESULT_SCOPE_MISMATCH",
                "Model source/site identity does not match server-selected inputs.",
                422,
            )
        if not result.sufficient:
            return False
        article = result.article_proposal
        assert article is not None
        metadata, catalog = article.website, site["catalog"]
        allowed_categories = {item["id"] for item in catalog.get("categories", [])}
        allowed_tags = {item["id"] for item in catalog.get("tags", [])}
        if (
            not metadata.category_ids
            or not set(metadata.category_ids) <= allowed_categories
            or not set(metadata.tag_ids) <= allowed_tags
        ):
            raise AppError(
                "WCM_TAXONOMY_OUTSIDE_CATALOG",
                "Select explicit nonempty captured categories and known tags.",
                422,
            )
        pages = {item["id"]: item for item in catalog.get("pages", [])}
        blocks = {block.key: block for block in metadata.blocks}
        anchors: set[tuple[str, str]] = set()
        intervals: dict[str, list[tuple[int, int]]] = {}
        for link in metadata.internal_links:
            block = blocks.get(link.block_key)
            texts = [block.text] if block and block.kind != "list" else block.items if block else []
            if (
                link.page_id not in pages
                or pages[link.page_id]["url"] != link.url
                or sum(text.count(link.anchor) for text in texts) != 1
                or (link.block_key, link.anchor) in anchors
            ):
                raise AppError(
                    "WCM_LINK_OUTSIDE_CATALOG",
                    "Links need exact catalog IDs/URLs and one existing anchor.",
                    422,
                )
            if any(
                key == link.block_key and (anchor in link.anchor or link.anchor in anchor)
                for key, anchor in anchors
            ):
                raise AppError(
                    "WCM_AMBIGUOUS_LINK", "Overlapping link anchors are not supported.", 422
                )
            combined = "\n".join(texts)
            start = combined.index(link.anchor)
            end = start + len(link.anchor)
            if any(
                start < right and left < end for left, right in intervals.get(link.block_key, [])
            ):
                raise AppError(
                    "WCM_AMBIGUOUS_LINK", "Overlapping link intervals are not supported.", 422
                )
            intervals.setdefault(link.block_key, []).append((start, end))
            anchors.add((link.block_key, link.anchor))
        if (
            metadata.cta
            and metadata.cta.url is not None
            and metadata.cta.url not in {page["url"] for page in pages.values()}
        ):
            raise AppError(
                "WCM_CTA_OUTSIDE_CATALOG",
                "CTA destination must be an exact captured internal URL.",
                422,
            )
        images = {item["asset_version_id"]: item for item in site.get("media_assets", [])}
        if sum(media.placement == "featured" for media in metadata.illustrations) > 1:
            raise AppError(
                "WCM_MULTIPLE_FEATURED_MEDIA", "Only one featured image is supported.", 422
            )
        for media in metadata.illustrations:
            known = images.get(str(media.asset_version_id))
            if (
                known is None
                or known["snapshot_hash"] != media.snapshot_hash
                or (media.placement == "inline" and media.after_block_key not in blocks)
            ):
                raise AppError(
                    "WCM_MEDIA_OUTSIDE_CATALOG",
                    "Media needs exact approved asset bytes/hash and a known block.",
                    422,
                )
        known_sections = {
            item.get("key") for item in source["structured_content"].get("sections", [])
        }
        known_ids = {f"category:{key}" for key in allowed_categories} | {
            f"tag:{key}" for key in allowed_tags
        }
        known_ids |= {f"page:{key}" for key in pages} | {f"asset:{key}" for key in images}
        for ref in result.source_refs:
            if (
                ref.source_version_id != row.source_content_version_id
                or (
                    ref.source_section_key is not None
                    and ref.source_section_key not in known_sections
                )
                or (ref.source_id is not None and ref.source_id not in known_ids)
            ):
                raise AppError(
                    "WCM_SOURCE_REFERENCE_UNKNOWN",
                    "Proposal provenance is outside the frozen source/catalog.",
                    422,
                )
        required_refs = [
            (f"/article_proposal/website/category_ids/{i}", f"category:{key}")
            for i, key in enumerate(metadata.category_ids)
        ]
        required_refs += [
            (f"/article_proposal/website/tag_ids/{i}", f"tag:{key}")
            for i, key in enumerate(metadata.tag_ids)
        ]
        required_refs += [
            (f"/article_proposal/website/illustrations/{i}", f"asset:{media.asset_version_id}")
            for i, media in enumerate(metadata.illustrations)
        ]
        required_refs += [
            (f"/article_proposal/website/internal_links/{i}", f"page:{link.page_id}")
            for i, link in enumerate(metadata.internal_links)
        ]
        if not set(required_refs) <= {
            (ref.proposal_path, ref.source_id) for ref in result.source_refs
        }:
            raise AppError(
                "WCM_CATALOG_PROVENANCE_REQUIRED",
                "Each taxonomy/media/link suggestion needs its exact catalog reference.",
                422,
            )
        if not result.source_refs:
            raise AppError(
                "WCM_SOURCE_REFERENCE_REQUIRED",
                "The proposal must identify its frozen source references.",
                422,
            )
        if result.placement_proposal:
            placement = result.placement_proposal
            try:
                ZoneInfo(placement.display_timezone)
            except ZoneInfoNotFoundError:
                raise AppError(
                    "WCM_TIMEZONE_INVALID", "Choose a known display timezone.", 422
                ) from None
            if placement.server_target_id != site["server_target_id"] or (
                placement.suggested_at_utc
                and placement.suggested_at_utc.utcoffset() != timedelta(0)
            ):
                raise AppError(
                    "WCM_PLACEMENT_SCOPE_INVALID",
                    "Placement is only a UTC proposal for the exact target.",
                    422,
                )
        flat = "\n".join(
            text
            for block in metadata.blocks
            for text in (block.items if block.kind == "list" else [block.text])
        )
        if visible_text(flat) != visible_text(article.body):
            raise AppError(
                "WCM_INCONSISTENT_PREPARED_BODY",
                "Rendered blocks and the canonical article body must contain the same text.",
                422,
            )
        source_cta = source["structured_content"].get("cta", "")
        return (
            visible_text(article.title) != visible_text(source["title"])
            or visible_text(article.body) != visible_text(source["body"])
            or visible_text(metadata.cta.text if metadata.cta else "") != visible_text(source_cta)
            or result.content_change.requires_writer_revision
        )

    async def process_result(self, run: AgentRun, task: Task, output: dict[str, Any]) -> None:
        row = await self.session.scalar(
            select(WebsitePreparation)
            .where(WebsitePreparation.task_id == task.id)
            .with_for_update()
        )
        if row is None:
            raise AppError("WCM_PREPARATION_REQUIRED", "Use the server-prepared WCM task.", 409)
        if row.result is not None:
            return
        await WebsiteBudgetService(self.session).validate_task(task, run=run)
        if (
            await self.session.scalar(
                select(WebsiteModelRequest.id)
                .where(
                    WebsiteModelRequest.agent_run_id == run.id,
                    WebsiteModelRequest.root_budget_id == row.root_budget_id,
                )
                .limit(1)
            )
            is None
        ):
            raise AppError(
                "WCM_REQUEST_RESERVATION_REQUIRED",
                "The result must belong to a durable pre-I/O request reservation.",
                409,
            )
        calls = list(
            await self.session.scalars(
                select(ToolCall).where(
                    ToolCall.agent_run_id == run.id,
                    ToolCall.status == ToolCallStatus.COMPLETED,
                    ToolCall.tool_name.in_(WCM_READERS),
                )
            )
        )
        if not set(WCM_READERS) <= {call.tool_name for call in calls} or any(
            (call.result or {}).get("input_digest") != row.input_digest for call in calls
        ):
            raise AppError(
                "WCM_SOURCES_NOT_READ",
                "All four actual readers must confirm this exact frozen scope.",
                422,
            )
        result = WebsiteContentPreparationResult.model_validate(output)
        substantive = self.validate_result(row, result)
        await self.save_result(row, result, substantive, run_id=run.id)
        task.output_data = {
            "website_preparation_id": str(row.id),
            "preparation_hash": row.preparation_hash,
            "studio_version_id": str(row.studio_version_id) if row.studio_version_id else None,
            "status": row.status,
        }
        task.status = (
            TaskStatus.WAITING_APPROVAL if row.status == "PREPARED" else TaskStatus.BLOCKED
        )
        task.error_message = None if row.status == "PREPARED" else row.status

    async def save_result(
        self,
        row: WebsitePreparation,
        result: WebsiteContentPreparationResult,
        substantive: bool,
        *,
        run_id: UUID | None,
    ) -> None:
        result.content_change.classification = (
            "SUBSTANTIVE_PROPOSED" if substantive else "PRESENTATION_ONLY"
        )
        result.content_change.requires_writer_revision = substantive
        row.result = result.model_dump(mode="json")
        row.preparation_hash = sha256(
            {
                "input_digest": row.input_digest,
                "result": row.result,
                "support": self.support(row.input_snapshot["site"]),
            }
        )
        if not result.sufficient:
            row.status = "INSUFFICIENT_SOURCE"
            return
        if substantive:
            from app.services.content_revision_service import prepare_content_revision

            user = await self.session.get(User, row.requested_by)
            assert user is not None
            revision = await prepare_content_revision(
                self.session,
                UUID(row.input_snapshot["source"]["content_item_id"]),
                user,
                "Website proposal requires Writer approval. Exact candidate: "
                + str(row.result["article_proposal"]),
                provenance={
                    "website_preparation_id": str(row.id),
                    "preparation_hash": row.preparation_hash,
                },
            )
            revision.status, revision.error_message = (
                TaskStatus.BLOCKED,
                "WCM_WRITER_COST_CONSENT_REQUIRED",
            )
            row.writer_revision_task_id, row.status = revision.id, "SUBSTANTIVE_PROPOSED"
            return
        article = result.article_proposal
        assert article is not None
        await self.validate_media(row.campaign_id, article.website.illustrations)
        featured = next(
            (media for media in article.website.illustrations if media.placement == "featured"),
            article.website.illustrations[0] if article.website.illustrations else None,
        )
        studio_version = await self.studio._add_version(
            row.requested_by,
            row.campaign_id,
            ContentAssetKind.ARTICLE,
            ArticleVersionData(title=article.title, body=article.body, website=article.website),
            asset_id=None,
            expected_current_version_id=None,
            source_version_id=None,
            illustration_version_id=featured.asset_version_id if featured else None,
        )
        row.studio_version_id, row.studio_snapshot_hash, row.status = (
            studio_version.id,
            studio_version.snapshot_hash,
            "PREPARED",
        )
        await self.session.flush()
        self.session.add(
            WebsiteSourceBridge(
                preparation_id=row.id,
                source_content_version_id=row.source_content_version_id,
                source_approval_id=row.source_approval_id,
                source_snapshot_hash=row.input_snapshot["source"]["source_ref"][
                    "source_snapshot_hash"
                ],
                studio_version_id=studio_version.id,
                studio_snapshot_hash=studio_version.snapshot_hash,
                preparation_hash=row.preparation_hash,
                agent_run_id=run_id,
                actor_id=row.requested_by,
            )
        )
        await self.session.flush()

    async def validate_media(self, campaign_id: UUID, media: list[Any]) -> None:
        for item in media:
            version = await self.session.get(
                ContentAssetVersion, item.asset_version_id, populate_existing=True
            )
            approval = await self.session.get(ContentAssetApproval, item.asset_version_id)
            if (
                version is None
                or approval is None
                or version.kind != ContentAssetKind.ILLUSTRATION
                or version.campaign_id != campaign_id
                or version.snapshot_hash != item.snapshot_hash
                or approval.snapshot_hash != item.snapshot_hash
            ):
                raise AppError(
                    "WCM_MEDIA_APPROVAL_CHANGED",
                    "Every image needs its exact scoped approved asset/hash.",
                    409,
                )

    async def validate_studio_version(
        self, version_id: UUID, *, target_url: str | None = None, require_approval: bool = False
    ) -> WebsitePreparation | None:
        version = await self.session.get(ContentAssetVersion, version_id, populate_existing=True)
        if version is None or version.payload.get("website") is None:
            return None
        bridge = await self.session.scalar(
            select(WebsiteSourceBridge).where(WebsiteSourceBridge.studio_version_id == version_id)
        )
        row = (
            await self.session.get(
                WebsitePreparation, bridge.preparation_id, populate_existing=True
            )
            if bridge
            else None
        )
        if (
            row is None
            or bridge is None
            or row.status not in {"PREPARED", "APPROVED"}
            or row.studio_version_id != version.id
            or row.studio_snapshot_hash != version.snapshot_hash
            or bridge.studio_snapshot_hash != version.snapshot_hash
            or bridge.preparation_hash != row.preparation_hash
            or row.result is None
            or version.payload != row.result["article_proposal"]
        ):
            raise AppError(
                "WCM_STUDIO_BRIDGE_REQUIRED",
                "This rich Studio version lacks its exact admissible WCM bridge.",
                409,
            )
        source = await approved_website_source(
            self.session, row.campaign_id, row.source_content_version_id
        )
        if source != row.input_snapshot["source"] or source["source_ref"]["approval_id"] != str(
            bridge.source_approval_id
        ):
            raise AppError(
                "WCM_SOURCE_CHANGED",
                "The exact Writer source approval/hash is no longer current.",
                409,
            )
        await self.validate_frozen_site(row)
        if target_url and target_url.rstrip("/") != row.input_snapshot["site"]["origin"].rstrip(
            "/"
        ):
            raise AppError(
                "WCM_TARGET_CHANGED",
                "Execution target does not match the approved preparation.",
                409,
            )
        result = WebsiteContentPreparationResult.model_validate(row.result)
        assert result.article_proposal is not None
        if self.validate_result(row, result):
            raise AppError(
                "WCM_WRITER_REVISION_REQUIRED",
                "Substantive text cannot execute under an old Writer approval.",
                409,
            )
        await self.validate_media(row.campaign_id, result.article_proposal.website.illustrations)
        if require_approval:
            approval = await self.session.get(ContentAssetApproval, version.id)
            if (
                row.approved_at is None
                or approval is None
                or approval.snapshot_hash != row.studio_snapshot_hash
            ):
                raise AppError(
                    "WCM_PREPARATION_APPROVAL_REQUIRED",
                    "Approve the exact full prepared Studio snapshot first.",
                    409,
                )
            if any(
                field["state"] in {"UNSUPPORTED", "PROPOSAL_ONLY"}
                for field in self.support(row.input_snapshot["site"])["fields"].values()
            ):
                raise AppError(
                    "WCM_CAPABILITY_PARTIAL",
                    "Required website fields are not supported by this frozen catalog/worker.",
                    409,
                )
        return row

    async def validate_site(self, site: WebsiteSiteSnapshot) -> None:
        from app.services.studio_wordpress import configured_wordpress_target

        target = configured_wordpress_target()
        expected = (
            "wp:" + sha256({"url": target.url, "author_id": target.author_id})[:32]
            if target
            else None
        )
        latest = await self.session.scalar(
            select(WebsiteSiteSnapshot.id)
            .where(
                WebsiteSiteSnapshot.campaign_id == site.campaign_id,
                WebsiteSiteSnapshot.server_target_id == site.server_target_id,
            )
            .order_by(WebsiteSiteSnapshot.created_at.desc(), WebsiteSiteSnapshot.id.desc())
            .limit(1)
        )
        if (
            target is None
            or site.origin.rstrip("/") != target.url.rstrip("/")
            or site.server_target_id != expected
            or latest != site.id
            or sha256(site.snapshot) != site.snapshot_hash
        ):
            raise AppError(
                "WCM_SITE_SNAPSHOT_CHANGED",
                "The exact current server target/catalog snapshot changed.",
                409,
            )

    async def validate_frozen_site(self, row: WebsitePreparation) -> None:
        site = await self.session.get(
            WebsiteSiteSnapshot, row.site_snapshot_id, populate_existing=True
        )
        if site is None or site.snapshot_hash != row.input_snapshot["site"]["snapshot_hash"]:
            raise AppError("WCM_SITE_SNAPSHOT_CHANGED", "The frozen site identity changed.", 409)
        await self.validate_site(site)

    async def approve(
        self, preparation_id: UUID, user: User, payload: WebsitePreparationApprove
    ) -> WebsitePreparationResponse:
        row = await self.get(preparation_id, user, lock=True)
        if (
            row.preparation_hash != payload.expected_preparation_hash
            or row.studio_version_id != payload.expected_studio_version_id
            or row.studio_snapshot_hash != payload.expected_studio_hash
        ):
            raise AppError(
                "WCM_PREPARATION_CHANGED", "Approve the exact prepared/Studio IDs and hashes.", 409
            )
        await self.validate_studio_version(payload.expected_studio_version_id)
        if row.approved_at is None:
            await self.studio.approve(user.id, row.campaign_id, payload.expected_studio_version_id)
            row.approved_by, row.approved_at, row.status = user.id, datetime.now(UTC), "APPROVED"
            task = await self.session.get(Task, row.task_id)
            assert task is not None
            task.status, task.completed_at = TaskStatus.COMPLETED, datetime.now(UTC)
            await self.session.commit()
        return await self.response(row)

    async def cancel(self, preparation_id: UUID, user: User) -> WebsitePreparationResponse:
        row = await self.get(preparation_id, user, lock=True)
        budget = await self.session.get(
            WebsiteModelBudget, row.root_budget_id, with_for_update=True
        )
        task = await self.session.get(Task, row.task_id)
        assert budget is not None and task is not None
        if row.status != "CANCELLED":
            budget.revoked_at = budget.revoked_at or datetime.now(UTC)
            row.status, task.status = "CANCELLED", TaskStatus.CANCELLED
            task.completed_at = datetime.now(UTC)
            await self.session.commit()
        return await self.response(row)

    async def rebind(
        self, preparation_id: UUID, user: User, payload: WebsitePreparationRebind
    ) -> WebsitePreparationResponse:
        old = await self.get(preparation_id, user, lock=True)
        existing = await self.session.scalar(
            select(WebsitePreparation).where(
                WebsitePreparation.campaign_id == old.campaign_id,
                WebsitePreparation.requested_by == user.id,
                WebsitePreparation.command_id == payload.command_id,
            )
        )
        if existing is not None:
            if (
                existing.parent_preparation_id == old.id
                and existing.source_content_version_id == payload.new_source_content_version_id
            ):
                return await self.response(existing)
            raise AppError(
                "WCM_COMMAND_CONFLICT", "Rebind command ID already refers to another intent.", 409
            )
        if (
            old.status != "SUBSTANTIVE_PROPOSED"
            or old.result is None
            or old.preparation_hash != payload.expected_preparation_hash
        ):
            raise AppError(
                "WCM_REBIND_NOT_ALLOWED",
                "Rebind only an exact substantive proposal to its approved Writer revision.",
                409,
            )
        source = await approved_website_source(
            self.session, old.campaign_id, payload.new_source_content_version_id
        )
        article = old.result["article_proposal"]
        if (
            payload.new_source_content_version_id == old.source_content_version_id
            or source["content_item_id"] != old.input_snapshot["source"]["content_item_id"]
            or visible_text(source["body"]) != visible_text(article["body"])
            or visible_text(source["title"]) != visible_text(article["title"])
        ):
            raise AppError(
                "WCM_WRITER_REVISION_MISMATCH",
                "Only the exact newly approved Writer content matching this proposal can rebind.",
                409,
            )
        new = await self.create(
            user,
            old.campaign_id,
            WebsitePreparationCreate(
                source_content_version_id=payload.new_source_content_version_id,
                site_snapshot_id=old.site_snapshot_id,
                brief=old.input_snapshot["brief"],
                command_id=payload.command_id,
            ),
            parent=old,
            commit=False,
        )
        copied = copy.deepcopy(old.result)
        copied["source_ref"] = source["source_ref"]
        for ref in copied["source_refs"]:
            ref["source_version_id"] = str(new.source_content_version_id)
        copied["content_change"] = {
            "classification": "PRESENTATION_ONLY",
            "requires_writer_revision": False,
            "change_summary": [
                "Exact newly approved Writer revision rebound without a model request."
            ],
        }
        result = WebsiteContentPreparationResult.model_validate(copied)
        if self.validate_result(new, result):
            raise AppError(
                "WCM_WRITER_REVISION_MISMATCH",
                "The new Writer approval does not cover every proposed visible change.",
                409,
            )
        if new.result is None:
            await self.save_result(new, result, False, run_id=None)
        new_task = await self.session.get(Task, new.task_id)
        if new_task is not None:
            new_task.status = TaskStatus.WAITING_APPROVAL
            new_task.error_message = None
        old.status = "SUPERSEDED"
        await self.session.commit()
        return await self.response(new)

    async def preview(self, preparation_id: UUID, user: User) -> str:
        from html import escape

        from app.schemas.website_metadata import WebsiteMetadata
        from app.workers.studio_wordpress_execution import render_article

        row = await self.get(preparation_id, user)
        if row.result is None or row.result.get("article_proposal") is None:
            raise AppError(
                "WCM_PREVIEW_NOT_READY", "A saved proposal is required for preview.", 409
            )
        article = row.result["article_proposal"]
        metadata = WebsiteMetadata.model_validate(article["website"])
        paths = {
            str(media.asset_version_id): f"/api/v1/campaigns/{row.campaign_id}/studio/versions/"
            f"{media.asset_version_id}/media/website"
            for media in metadata.illustrations
        }
        urls = {key: "https://preview.invalid" + path for key, path in paths.items()}
        rendered = render_article(
            metadata.slug,
            ArticleVersionData(title=article["title"], body=article["body"], website=metadata),
            media_urls=urls,
        )
        html = rendered.html
        for key, path in paths.items():
            html = html.replace(f'src="{urls[key]}"', f'src="{path}"')
        return (
            "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
            f"<title>{escape(metadata.seo_title)}</title><meta name='description' "
            f"content='{escape(metadata.meta_description, quote=True)}'>"
            f"</head><body><h1>{escape(article['title'])}</h1>{html}</body></html>"
        )
