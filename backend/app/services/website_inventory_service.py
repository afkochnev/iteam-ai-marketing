"""Read-only inventory assembled from existing confirmed receipts and frozen WCM facts."""

import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.approval import Approval
from app.models.content import ContentItem, ContentVersion
from app.models.content_asset import ContentAssetApproval, ContentAssetVersion
from app.models.studio_wordpress import StudioWordPressRevision
from app.models.website_content import WebsitePreparation, WebsiteSiteSnapshot, WebsiteSourceBridge
from app.models.workspace import DEFAULT_WORKSPACE_ID
from app.services.analysis_freshness import sha256
from app.services.campaign_studio_service import CampaignStudioService
from app.services.studio_wordpress import configured_wordpress_target
from app.services.website_inventory_projection import LIMIT, project_inventory, safe_url, timestamp
from app.services.website_preparation_service import WebsitePreparationService
from app.services.wordpress_page_placement import WordPressPagePlacementService


class WebsiteInventoryService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def read(self, user_id: UUID, campaign_id: UUID) -> dict[str, Any]:
        await CampaignStudioService(self.session).require_campaign_access(user_id, campaign_id)
        configured = configured_wordpress_target()
        target = (
            {
                "origin": configured.url,
                "id": "wp:"
                + sha256({"url": configured.url, "author_id": configured.author_id})[:32],
            }
            if configured
            else None
        )
        reasons: list[str] = []
        snapshot = None
        if target:
            snapshot = await self.session.scalar(
                select(WebsiteSiteSnapshot)
                .where(
                    WebsiteSiteSnapshot.campaign_id == campaign_id,
                    WebsiteSiteSnapshot.server_target_id == target["id"],
                )
                .order_by(WebsiteSiteSnapshot.created_at.desc(), WebsiteSiteSnapshot.id.desc())
                .limit(1)
            )
        catalog = self._catalog(snapshot, target, reasons)
        placement_result = await WordPressPagePlacementService(self.session).read(
            user_id, campaign_id, limit=LIMIT + 1
        )
        placements = placement_result.model_dump(mode="json")["placements"]
        materials: dict[str, dict[str, Any]] = {}
        for placement in placements[:LIMIT]:
            placement["current_confirmed_at"] = placement["published_at"]
            if placement["current_revision_id"]:
                placement["current_confirmed_at"] = await self.session.scalar(
                    select(StudioWordPressRevision.finished_at).where(
                        StudioWordPressRevision.id == UUID(placement["current_revision_id"]),
                        StudioWordPressRevision.delivery_id == UUID(placement["placement_id"]),
                    )
                )
                if placement["current_confirmed_at"]:
                    placement["current_confirmed_at"] = placement[
                        "current_confirmed_at"
                    ].isoformat()
            materials[placement["placement_id"]] = await self._material(
                campaign_id,
                UUID(placement["current_version_id"]),
                placement,
                snapshot,
                target,
                # The placement reader has already proved successful current
                # receipt lineage. Revoked preparation authority does not erase
                # that historical publication or grant a new write decision.
                retained_history=True,
            )
        return project_inventory(
            campaign_id=str(campaign_id),
            target=target,
            placements=placements,
            catalog=catalog,
            materials=materials,
            now=datetime.now(UTC),
            reasons=reasons,
            receipt_limit_reached=placement_result.source_limit_reached,
        )

    @staticmethod
    def _catalog(
        row: WebsiteSiteSnapshot | None,
        target: dict[str, str] | None,
        reasons: list[str],
    ) -> dict[str, Any] | None:
        if row is None or target is None:
            return None
        value = row.snapshot
        if (
            row.origin.rstrip("/") != target["origin"].rstrip("/")
            or row.server_target_id != target["id"]
            or sha256(value) != row.snapshot_hash
            or not isinstance(value, dict)
            or not isinstance(value.get("catalog"), dict)
        ):
            reasons.append("CATALOG_IDENTITY_UNVERIFIED")
            return None
        catalog = value["catalog"]
        pages = catalog.get("pages")
        origin = catalog.get("origin")
        if (
            not isinstance(origin, str)
            or origin.rstrip("/") != target["origin"].rstrip("/")
            or not isinstance(pages, list)
            or timestamp(value.get("observed_at")) is None
        ):
            reasons.append("CATALOG_OBSERVATION_INVALID")
            return None
        valid = []
        for page in pages[: LIMIT + 1]:
            if (
                not isinstance(page, dict)
                or type(page.get("id")) is not int
                or page["id"] <= 0
                or not isinstance(page.get("type"), str)
                or page.get("type") not in {"posts", "pages"}
                or not safe_url(page.get("url"), target["origin"])
                or not isinstance(page.get("title"), str)
            ):
                reasons.append("CATALOG_ENTRY_UNVERIFIED")
                continue
            valid.append(
                {key: page.get(key) for key in ("id", "type", "url", "title", "modified_gmt")}
            )
        return {
            "id": str(row.id),
            "snapshot_hash": row.snapshot_hash,
            "observed_at": value["observed_at"],
            "pages": valid,
            "limit_reached": len(pages) > LIMIT,
        }

    async def _material(
        self,
        campaign_id: UUID,
        version_id: UUID,
        placement: dict[str, Any],
        latest_site: WebsiteSiteSnapshot | None,
        target: dict[str, str] | None,
        *,
        retained_history: bool = False,
    ) -> dict[str, Any]:
        # A current-version lookup is essential: an original version's bridge cannot map a revision.
        bridge = await self.session.scalar(
            select(WebsiteSourceBridge).where(WebsiteSourceBridge.studio_version_id == version_id)
        )
        if bridge is None:
            return {}
        preparation = await self.session.get(WebsitePreparation, bridge.preparation_id)
        version = await self.session.get(ContentAssetVersion, version_id)
        approval = await self.session.get(ContentAssetApproval, version_id)
        if preparation is None or version is None or approval is None:
            return {}
        frozen = preparation.input_snapshot
        if not isinstance(frozen, dict) or not isinstance(frozen.get("source"), dict):
            return {}
        source = frozen.get("source", {})
        source_ref = source.get("source_ref", {})
        if (
            not isinstance(source_ref, dict)
            or not isinstance(frozen.get("site"), dict)
            or not isinstance(source.get("approval_snapshot"), dict)
        ):
            return {}
        site = await self.session.get(WebsiteSiteSnapshot, preparation.site_snapshot_id)
        if (
            site is None
            or not isinstance(site.snapshot, dict)
            or not isinstance(site.snapshot.get("catalog"), dict)
        ):
            return {}
        valid = (
            preparation.campaign_id == campaign_id == version.campaign_id == approval.campaign_id
            and version.workspace_id == approval.workspace_id == DEFAULT_WORKSPACE_ID
            and str(version.kind) == "ARTICLE"
            and (
                preparation.status == "APPROVED"
                or retained_history
                and preparation.status in {"CANCELLED", "SUPERSEDED"}
            )
            and preparation.approved_at is not None
            and preparation.approved_by is not None
            and preparation.studio_version_id == bridge.studio_version_id == version_id
            and preparation.studio_snapshot_hash
            == bridge.studio_snapshot_hash
            == version.snapshot_hash
            == approval.snapshot_hash
            and preparation.preparation_hash == bridge.preparation_hash
            and preparation.source_content_version_id == bridge.source_content_version_id
            and preparation.source_approval_id == bridge.source_approval_id
            and source_ref.get("content_version_id") == str(bridge.source_content_version_id)
            and source_ref.get("approval_id") == str(bridge.source_approval_id)
            and source_ref.get("source_snapshot_hash") == bridge.source_snapshot_hash
            and sha256({key: value for key, value in source.items() if key != "source_ref"})
            == bridge.source_snapshot_hash
            and sha256(frozen) == preparation.input_digest
            and isinstance(preparation.result, dict)
            and preparation.result.get("schema_version") == 1
            and preparation.result.get("sufficient") is True
            and preparation.result.get("article_proposal") == version.payload
            and preparation.result.get("source_ref") == source_ref
            and preparation.result.get("site_ref")
            == {
                "server_target_id": site.server_target_id if site else None,
                "capability_snapshot_id": str(site.id) if site else None,
            }
            and site is not None
            and site.campaign_id == campaign_id
            and placement["site_url"].rstrip("/") == site.origin.rstrip("/")
            and placement.get("server_target_id") == site.server_target_id
            and sha256(site.snapshot) == site.snapshot_hash
            and frozen.get("site")
            == {
                "id": str(site.id),
                "origin": site.origin,
                "server_target_id": site.server_target_id,
                "snapshot_hash": site.snapshot_hash,
                **site.snapshot,
            }
        )
        if not valid:
            return {}
        try:
            support = WebsitePreparationService.support(frozen["site"])
        except (KeyError, TypeError, ValueError, AttributeError):
            return {}
        if (
            sha256(
                {
                    "input_digest": preparation.input_digest,
                    "result": preparation.result,
                    "support": support,
                }
            )
            != preparation.preparation_hash
        ):
            return {}
        current = (
            await self.session.execute(
                select(
                    ContentVersion.content,
                    ContentVersion.structured_content,
                    ContentVersion.content_item_id,
                    ContentVersion.version_number,
                    ContentItem.campaign_id,
                    ContentItem.title,
                    ContentItem.status,
                    ContentItem.current_version_id,
                    ContentItem.content_type,
                    Agent.slug,
                )
                .join(ContentItem, ContentItem.id == ContentVersion.content_item_id)
                .join(Agent, Agent.id == ContentItem.author_agent_id)
                .where(ContentVersion.id == bridge.source_content_version_id)
            )
        ).one_or_none()
        source_approval = await self.session.get(Approval, bridge.source_approval_id)
        if (
            current is None
            or current.campaign_id != campaign_id
            or current.slug != "writer"
            or str(current.content_type) != "ARTICLE"
            or str(current.content_item_id) != source_ref.get("content_item_id")
            or current.version_number != source_ref.get("version_number")
            or current.content != source.get("body")
            or current.structured_content != source.get("structured_content")
            or source_approval is None
            or str(source_approval.object_type) != "CONTENT_ITEM"
            or source_approval.object_id != current.content_item_id
            or source_approval.subject_version != current.version_number
            or source_approval.subject_snapshot != source.get("approval_snapshot")
        ):
            return {}
        reasons = []
        if preparation.status != "APPROVED":
            reasons.append("PREPARATION_NOT_CURRENT")
        if current.current_version_id != bridge.source_content_version_id:
            reasons.append("SOURCE_VERSION_CHANGED")
        if (
            str(current.status) != "APPROVED"
            or str(source_approval.status) != "APPROVED"
            or source_approval.reviewed_by_user_id is None
            or source_approval.resolved_at is None
            or str(source_approval.reviewed_by_user_id) != source.get("approved_by")
            or timestamp(source_approval.resolved_at) != timestamp(source.get("approved_at"))
        ):
            reasons.append("SOURCE_APPROVAL_NOT_CURRENT")
        latest_approval_id = await self.session.scalar(
            select(Approval.id)
            .where(
                Approval.object_type == "CONTENT_ITEM",
                Approval.object_id == current.content_item_id,
                Approval.subject_version == current.version_number,
                Approval.status == "APPROVED",
                Approval.subject_snapshot["content_version_id"].astext
                == str(bridge.source_content_version_id),
            )
            .order_by(Approval.resolved_at.desc().nullslast(), Approval.id)
            .limit(1)
        )
        if latest_approval_id != bridge.source_approval_id:
            reasons.append("SOURCE_APPROVAL_NOT_CURRENT")
        if current.title != source.get("title") or hashlib.sha256(
            current.content.encode("utf-8")
        ).hexdigest() != source_approval.subject_snapshot.get("content_hash"):
            reasons.append("SOURCE_CONTENT_CHANGED")
        if target is None or site.server_target_id != target["id"]:
            reasons.append("TARGET_CHANGED")
        if latest_site is None:
            reasons.append("CATALOG_NOT_OBSERVED")
        elif latest_site.id != site.id:
            reasons.append("CATALOG_OBSERVATION_CHANGED")
        website = version.payload.get("website", {})
        return {
            "mapping_valid": True,
            "reasons": reasons,
            "source_ref": source_ref,
            "preparation_ref": {
                "preparation_id": str(preparation.id),
                "preparation_hash": preparation.preparation_hash,
                "studio_version_id": str(version.id),
                "studio_snapshot_hash": version.snapshot_hash,
            },
            "internal_links": website.get("internal_links", [])
            if isinstance(website, dict)
            else [],
        }
