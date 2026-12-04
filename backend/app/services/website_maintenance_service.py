"""Explicit public capture and immutable human revision workflow on the existing WP queue."""

import asyncio
import copy
import difflib
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urldefrag, urljoin
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.integrations.studio_wordpress import (
    WordPressError,
    WordPressTarget,
    _VerifiedPage,
    observe_public_wordpress_link,
    read_public_wordpress_article,
)
from app.models.content_asset import ContentAssetVersion
from app.models.studio_wordpress import (
    StudioWordPressDelivery,
    StudioWordPressOperation,
    StudioWordPressRevision,
)
from app.models.website_content import WebsitePreparation, WebsiteSiteSnapshot, WebsiteSourceBridge
from app.models.website_maintenance import WebsiteObservation, WebsiteRevisionProposal
from app.models.workspace import DEFAULT_WORKSPACE_ID
from app.schemas.content_asset import ArticleVersionData
from app.schemas.website_maintenance import (
    WebsiteCurrentScope,
    WebsiteObservationCapture,
    WebsiteProposalIdentity,
    WebsiteRevisionProposalApprove,
    WebsiteRevisionProposalCreate,
    WebsiteRevisionProposalExecute,
)
from app.services.analysis_freshness import sha256
from app.services.campaign_studio_service import CampaignStudioService
from app.services.studio_wordpress import configured_wordpress_target
from app.services.website_inventory_projection import safe_url
from app.services.website_inventory_service import WebsiteInventoryService
from app.services.website_preparation_service import WebsitePreparationService
from app.workers.studio_wordpress_execution import render_article

ACTIVE = ("queued", "running", "unknown")


def failure(code: str, message: str, status: int = 409) -> AppError:
    return AppError(code, message, status)


def normalized_visible(html: str) -> str:
    parser = _VerifiedPage()
    parser.feed(html)
    return " ".join("".join(parser.parts).split())


def article_diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """All changed supported fields, with reproducible text diffs; no semantic model claim."""
    fields = {
        "title": (before.get("title"), after.get("title")),
        "body": (before.get("body"), after.get("body")),
    }
    for key in sorted(set(before.get("website", {})) | set(after.get("website", {}))):
        fields["website." + key] = (
            before.get("website", {}).get(key),
            after.get("website", {}).get(key),
        )
    result = []
    for field, (old, new) in fields.items():
        if old == new:
            continue

        def text(value: Any) -> str:
            return (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
            )

        result.append(
            {
                "field": field,
                "before": old,
                "after": new,
                "unified_diff": "\n".join(
                    difflib.unified_diff(
                        text(old).splitlines(),
                        text(new).splitlines(),
                        fromfile="retained",
                        tofile="proposed",
                        lineterm="",
                    )
                ),
            }
        )
    return result


@dataclass
class PlacementContext:
    target: WordPressTarget
    delivery: StudioWordPressDelivery
    publication: StudioWordPressOperation
    revision: StudioWordPressRevision | None
    version: ContentAssetVersion
    material: dict[str, Any]
    article: ArticleVersionData
    media_receipts: list[dict[str, Any]]

    @property
    def post_id(self) -> int:
        value = self.publication.remote_id
        if value is None or value <= 0:
            raise failure("WCM_PUBLICATION_REQUIRED", "The confirmed post ID is unavailable.")
        return value

    @property
    def post_url(self) -> str:
        value = self.publication.remote_url
        if value is None or not self.target.contains_url(value):
            raise failure("WCM_PUBLICATION_REQUIRED", "The confirmed canonical URL is unavailable.")
        return value

    def scope(self) -> dict[str, Any]:
        return {
            "placement_id": str(self.delivery.id),
            "server_target_id": "wp:"
            + sha256({"url": self.target.url, "author_id": self.target.author_id})[:32],
            "origin": self.target.url,
            "author_id": self.target.author_id,
            "post_id": self.post_id,
            "canonical_url": self.post_url,
            "current_version_id": str(self.version.id),
            "current_hash": self.version.snapshot_hash,
            "current_revision_id": str(self.revision.id) if self.revision else None,
            "publication_operation_id": str(self.publication.id),
            "publication_confirmed_at": self.publication.finished_at.isoformat()
            if self.publication.finished_at
            else None,
            "current_revision_confirmed_at": self.revision.finished_at.isoformat()
            if self.revision and self.revision.finished_at
            else None,
            "current_media_receipts_hash": sha256(self.media_receipts),
        }


class WebsiteMaintenanceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.studio = CampaignStudioService(session)

    async def current(
        self, user_id: UUID, campaign_id: UUID, placement_id: UUID, *, lock: bool = False
    ) -> PlacementContext:
        await self.studio.require_campaign_access(user_id, campaign_id, write=lock)
        target = configured_wordpress_target()
        if target is None:
            raise failure("WCM_TARGET_UNAVAILABLE", "The exact configured target is unavailable.")
        delivery = await self.session.get(
            StudioWordPressDelivery, placement_id, with_for_update=lock, populate_existing=True
        )
        if (
            delivery is None
            or delivery.campaign_id != campaign_id
            or delivery.workspace_id != DEFAULT_WORKSPACE_ID
        ):
            raise failure(
                "WCM_PLACEMENT_NOT_FOUND", "The scoped confirmed placement is unavailable.", 404
            )
        if (delivery.target_url, delivery.target_author_id) != (target.url, target.author_id):
            raise failure("WCM_TARGET_CHANGED", "The placement's exact target changed.")
        publication = await self.session.scalar(
            select(StudioWordPressOperation)
            .where(
                StudioWordPressOperation.delivery_id == placement_id,
                StudioWordPressOperation.action == "publish",
                StudioWordPressOperation.status == "succeeded",
            )
            .execution_options(populate_existing=True)
        )
        if (
            publication is None
            or not publication.remote_id
            or not target.contains_url(publication.remote_url)
        ):
            raise failure(
                "WCM_PUBLICATION_REQUIRED", "A confirmed existing publication is required."
            )
        succeeded = select(StudioWordPressRevision.id).where(
            StudioWordPressRevision.delivery_id == placement_id,
            StudioWordPressRevision.status == "succeeded",
        )
        from sqlalchemy.orm import aliased

        child = aliased(StudioWordPressRevision)
        latest = list(
            await self.session.scalars(
                select(StudioWordPressRevision)
                .where(
                    StudioWordPressRevision.id.in_(succeeded),
                    ~select(child.id)
                    .where(
                        child.delivery_id == placement_id,
                        child.status == "succeeded",
                        child.expected_revision_id == StudioWordPressRevision.id,
                    )
                    .exists(),
                )
                .limit(2)
                .execution_options(populate_existing=True)
            )
        )
        if len(latest) > 1:
            raise failure(
                "WCM_REVISION_CHAIN_UNVERIFIED", "The current revision chain is ambiguous."
            )
        revision = latest[0] if latest else None
        version_id = revision.article_version_id if revision else delivery.article_version_id
        version, article, material = await self.retained(campaign_id, version_id, target)
        receipts = list(revision.remote_media or []) if revision else []
        if revision is None:
            upload = await self.session.scalar(
                select(StudioWordPressOperation).where(
                    StudioWordPressOperation.delivery_id == placement_id,
                    StudioWordPressOperation.action == "image",
                    StudioWordPressOperation.status == "succeeded",
                )
            )
            receipts = list(upload.remote_media or []) if upload else []
        return PlacementContext(
            target, delivery, publication, revision, version, material, article, receipts
        )

    async def retained(
        self, campaign_id: UUID, version_id: UUID, target: WordPressTarget
    ) -> tuple[ContentAssetVersion, ArticleVersionData, dict[str, Any]]:
        """Historical provenance is readable without granting current Writer/source authority."""
        version = await self.session.get(ContentAssetVersion, version_id, populate_existing=True)
        if (
            version is None
            or version.campaign_id != campaign_id
            or version.workspace_id != DEFAULT_WORKSPACE_ID
        ):
            raise failure(
                "WCM_RETAINED_VERSION_UNAVAILABLE", "The exact retained version is unavailable."
            )
        material = await WebsiteInventoryService(self.session)._material(
            campaign_id,
            version_id,
            {
                "site_url": target.url,
                "server_target_id": "wp:"
                + sha256({"url": target.url, "author_id": target.author_id})[:32],
            },
            None,
            None,
            retained_history=True,
        )
        if not material.get("mapping_valid"):
            raise failure(
                "WCM_RETAINED_BRIDGE_UNVERIFIED",
                "An exact retained core/Studio/source bridge is required.",
            )
        article = ArticleVersionData.model_validate(version.payload)
        if article.website is None:
            raise failure("WCM_RICH_PREPARATION_REQUIRED", "Use a typed approved WCM preparation.")
        return version, article, material

    @staticmethod
    def check_scope(context: PlacementContext, payload: WebsiteCurrentScope) -> None:
        if (
            str(payload.expected_current_version_id),
            payload.expected_current_hash,
            str(payload.expected_current_revision_id)
            if payload.expected_current_revision_id
            else None,
        ) != (
            str(context.version.id),
            context.version.snapshot_hash,
            str(context.revision.id) if context.revision else None,
        ):
            raise failure(
                "WCM_CURRENT_REVISION_CHANGED", "Refresh the exact current version/hash/revision."
            )

    async def capture(
        self, user_id: UUID, campaign_id: UUID, payload: WebsiteObservationCapture
    ) -> dict[str, Any]:
        await self.studio.require_campaign_access(user_id, campaign_id, write=True)
        existing = await self.session.scalar(
            select(WebsiteObservation).where(
                WebsiteObservation.campaign_id == campaign_id,
                WebsiteObservation.requested_by == user_id,
                WebsiteObservation.command_id == payload.command_id,
            )
        )
        request = payload.model_dump(mode="json")
        if existing:
            if existing.snapshot.get("request") != request:
                raise failure(
                    "WCM_COMMAND_CONFLICT", "The command is bound to another capture scope."
                )
            return self.observation_response(existing)
        context = await self.current(user_id, campaign_id, payload.placement_id)
        self.check_scope(context, payload)
        site = await self.session.scalar(
            select(WebsiteSiteSnapshot)
            .where(
                WebsiteSiteSnapshot.campaign_id == campaign_id,
                WebsiteSiteSnapshot.server_target_id == context.scope()["server_target_id"],
            )
            .order_by(WebsiteSiteSnapshot.created_at.desc(), WebsiteSiteSnapshot.id.desc())
            .limit(1)
        )
        catalog = WebsiteInventoryService._catalog(
            site, {"origin": context.target.url, "id": context.scope()["server_target_id"]}, []
        )
        catalog_pages = catalog["pages"] if catalog else []
        links = []
        try:
            async with (
                asyncio.timeout(30),
                httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client,
            ):
                body = await read_public_wordpress_article(
                    client,
                    context.target,
                    context.post_id,
                    context.post_url,
                )
                used = 0
                for link in body.pop("links"):
                    try:
                        url = urldefrag(urljoin(context.post_url, link["href"]))[0]
                    except ValueError:
                        url = ""
                    known = next((page for page in catalog_pages if page["url"] == url), None)
                    value = {
                        "url": url
                        if len(url) <= 2048 and safe_url(url, context.target.url)
                        else None,
                        "anchor": link["anchor"],
                        "state": "NOT_OBSERVED",
                        "reason": "OUTSIDE_CATALOG_ALLOWLIST",
                        "http_status": None,
                        "source_ref": None,
                    }
                    if known and site is not None and safe_url(url, context.target.url):
                        value["reason"] = "READ_LIMIT_NOT_AUTHORIZED"
                        value["source_ref"] = {
                            "site_snapshot_id": str(site.id),
                            "snapshot_hash": site.snapshot_hash,
                            "page_id": known["id"],
                            "page_type": known["type"],
                        }
                        if used < payload.link_limit:
                            value.update(
                                await observe_public_wordpress_link(client, context.target, url)
                            )
                            used += 1
                    links.append(value)
        except (WordPressError, httpx.HTTPError, TimeoutError) as error:
            raise failure(
                "WCM_PUBLIC_OBSERVATION_FAILED", "The bounded anonymous public observation failed."
            ) from error
        # A concurrent local update during network I/O invalidates this capture.
        refreshed = await self.current(user_id, campaign_id, payload.placement_id)
        if context.scope() != refreshed.scope():
            raise failure(
                "WCM_CURRENT_REVISION_CHANGED", "The placement changed while observing it."
            )
        urls = {row["asset_version_id"]: row["source_url"] for row in context.media_receipts}
        expected = render_article("", context.article, media_urls=urls)
        body["sha256"] = hashlib.sha256(body["html"].encode("utf-8")).hexdigest()
        body["hash_scheme"] = "SHA256_UTF8_RENDERED_HTML"
        body["retained_text_matches"] = (
            normalized_visible(expected.html) == body["text"] and expected.title == body["title"]
        )
        observed_at = datetime.now(UTC)
        snapshot = {
            "version": 1,
            "request": request,
            "scope": context.scope(),
            "body": body,
            "links": links,
            "source_ref": context.material["source_ref"],
            "observed_at": observed_at.isoformat(),
            "source_refs": [
                {"type": "publication_operation", "id": str(context.publication.id)},
                {
                    "type": "studio_version",
                    "id": str(context.version.id),
                    "hash": context.version.snapshot_hash,
                },
            ],
        }
        identity = uuid4()
        created = await self.session.scalar(
            insert(WebsiteObservation)
            .values(
                id=identity,
                campaign_id=campaign_id,
                placement_id=payload.placement_id,
                requested_by=user_id,
                command_id=payload.command_id,
                snapshot=snapshot,
                observation_hash=sha256(snapshot),
                observed_at=observed_at,
            )
            .on_conflict_do_nothing(index_elements=["campaign_id", "requested_by", "command_id"])
            .returning(WebsiteObservation.id)
        )
        row = (
            await self.session.get(WebsiteObservation, created)
            if created
            else await self.session.scalar(
                select(WebsiteObservation).where(
                    WebsiteObservation.campaign_id == campaign_id,
                    WebsiteObservation.requested_by == user_id,
                    WebsiteObservation.command_id == payload.command_id,
                )
            )
        )
        if row is None or row.snapshot.get("request") != request:
            raise failure(
                "WCM_COMMAND_CONFLICT", "The capture command has another immutable scope."
            )
        await self.session.commit()
        return self.observation_response(row)

    @staticmethod
    def observation_response(row: WebsiteObservation) -> dict[str, Any]:
        scope = row.snapshot["scope"]
        return {
            "id": row.id,
            "campaign_id": row.campaign_id,
            "placement_id": row.placement_id,
            "observation_hash": row.observation_hash,
            "observed_at": row.observed_at,
            "current_version_id": scope["current_version_id"],
            "current_revision_id": scope["current_revision_id"],
            "current_hash": scope["current_hash"],
            "body": row.snapshot["body"],
            "links": row.snapshot["links"],
            "source_ref": row.snapshot["source_ref"],
            "source_refs": row.snapshot["source_refs"],
        }

    async def proposal(
        self, proposal_id: UUID, user_id: UUID, *, lock: bool = False
    ) -> WebsiteRevisionProposal:
        row = await self.session.get(
            WebsiteRevisionProposal, proposal_id, with_for_update=lock, populate_existing=True
        )
        if row is None:
            raise failure("WCM_PROPOSAL_NOT_FOUND", "The proposal is unavailable.", 404)
        await self.studio.require_campaign_access(user_id, row.campaign_id, write=lock)
        return row

    async def proposal_response(self, row: WebsiteRevisionProposal) -> dict[str, Any]:
        revision = (
            await self.session.get(
                StudioWordPressRevision, row.execution_revision_id, populate_existing=True
            )
            if row.execution_revision_id
            else None
        )
        status = (
            str(revision.status).upper()
            if revision
            else "APPROVED"
            if row.approved_at
            else "PROPOSED"
        )
        if row.cancelled_at and (
            revision is None or revision.status not in {"succeeded", "unknown"}
        ):
            status = "CANCELLED"
        return {
            "id": row.id,
            "campaign_id": row.campaign_id,
            "placement_id": row.placement_id,
            "proposal_hash": row.proposal_hash,
            "mode": row.mode,
            "status": status,
            "snapshot": row.snapshot,
            "diff": row.diff,
            "expires_at": row.expires_at,
            "observation_id": row.observation_id,
            "observation_hash": row.snapshot["observation_hash"],
            **{
                key: row.snapshot["request"][key]
                for key in (
                    "expected_current_version_id",
                    "expected_current_revision_id",
                    "expected_current_hash",
                    "candidate_preparation_id",
                    "expected_candidate_preparation_hash",
                    "expected_candidate_studio_hash",
                )
            },
            "candidate_preparation_hash": row.snapshot["request"][
                "expected_candidate_preparation_hash"
            ],
            "candidate_studio_hash": row.snapshot["request"]["expected_candidate_studio_hash"],
            "source_ref": row.snapshot["source_ref"],
            "candidate_source_ref": row.snapshot["candidate_source_ref"],
            "approved_by": row.approved_by,
            "approved_at": row.approved_at,
            "approval_snapshot": row.approval_snapshot,
            "cancelled_at": row.cancelled_at,
            "execution_revision_id": row.execution_revision_id,
            "execution_status": str(revision.status).upper() if revision else None,
            "execution_evidence": revision.website_result_evidence or [] if revision else [],
            "created_at": row.created_at,
            "failure_code": revision.failure_code if revision else None,
        }

    async def create(
        self, user_id: UUID, campaign_id: UUID, payload: WebsiteRevisionProposalCreate
    ) -> dict[str, Any]:
        await self.studio.require_campaign_access(user_id, campaign_id, write=True)
        request = payload.model_dump(mode="json")
        existing = await self.session.scalar(
            select(WebsiteRevisionProposal).where(
                WebsiteRevisionProposal.campaign_id == campaign_id,
                WebsiteRevisionProposal.requested_by == user_id,
                WebsiteRevisionProposal.command_id == payload.command_id,
            )
        )
        if existing:
            if existing.snapshot.get("request") != request:
                raise failure("WCM_COMMAND_CONFLICT", "The command is bound to another proposal.")
            return await self.proposal_response(existing)
        current = await self.current(user_id, campaign_id, payload.placement_id, lock=True)
        self.check_scope(current, payload)
        observation = await self.session.get(WebsiteObservation, payload.observation_id)
        if (
            observation is None
            or observation.campaign_id != campaign_id
            or observation.placement_id != payload.placement_id
            or observation.snapshot.get("scope") != current.scope()
            or sha256(observation.snapshot) != observation.observation_hash
            or datetime.now(UTC) - observation.observed_at > timedelta(hours=1)
        ):
            raise failure(
                "WCM_OBSERVATION_STALE", "Capture the exact current placement within the last hour."
            )
        if not observation.snapshot["body"].get("retained_text_matches"):
            raise failure(
                "WCM_REMOTE_CONTENT_CHANGED",
                "The public text differs from retained provenance; resolve the drift first.",
            )
        candidate = await self.session.get(WebsitePreparation, payload.candidate_preparation_id)
        if (
            candidate is None
            or candidate.campaign_id != campaign_id
            or candidate.status
            not in (
                {"APPROVED", "CANCELLED", "SUPERSEDED"}
                if payload.mode == "restore"
                else {"APPROVED"}
            )
            or candidate.preparation_hash != payload.expected_candidate_preparation_hash
            or candidate.studio_snapshot_hash != payload.expected_candidate_studio_hash
            or not candidate.studio_version_id
        ):
            raise failure("WCM_CANDIDATE_CHANGED", "Choose the exact approved preparation/hash.")
        version, article, material = await self.retained(
            campaign_id, candidate.studio_version_id, current.target
        )
        if (
            material["source_ref"]["content_item_id"]
            != current.material["source_ref"]["content_item_id"]
        ):
            raise failure(
                "WCM_ARTICLE_LINEAGE_CHANGED",
                "Only the same exact core ContentItem may update this placement.",
            )
        assert article.website is not None and current.article.website is not None
        if version.id == current.version.id or article.website.slug != current.article.website.slug:
            raise failure(
                "WCM_PERMALINK_OR_VERSION_CHANGED",
                "Choose another exact version without changing the published permalink.",
            )
        if payload.mode == "restore":
            was_published = (
                candidate.studio_version_id == current.delivery.article_version_id
                or await self.session.scalar(
                    select(StudioWordPressRevision.id)
                    .where(
                        StudioWordPressRevision.delivery_id == current.delivery.id,
                        StudioWordPressRevision.article_version_id == candidate.studio_version_id,
                        StudioWordPressRevision.status == "succeeded",
                    )
                    .limit(1)
                )
                is not None
            )
            if not was_published:
                raise failure(
                    "WCM_RESTORE_HISTORY_REQUIRED",
                    "Restore only an exact version previously published by this delivery.",
                )
        else:
            await WebsitePreparationService(self.session).validate_studio_version(
                version.id, target_url=current.target.url, require_approval=True
            )
        snapshot = {
            "version": 1,
            "campaign_id": str(campaign_id),
            "request": request,
            "scope": current.scope(),
            "observation_hash": observation.observation_hash,
            "source_ref": current.material["source_ref"],
            "candidate_source_ref": material["source_ref"],
            "current_payload": copy.deepcopy(current.version.payload),
            "candidate_payload": copy.deepcopy(version.payload),
            "candidate_version_id": str(version.id),
            "current_preparation_ref": current.material["preparation_ref"],
            "candidate_preparation_ref": material["preparation_ref"],
            "historical_source_requires_new_approval": payload.mode == "restore",
        }
        diff = article_diff(current.version.payload, version.payload)
        if not diff:
            raise failure(
                "WCM_NO_CHANGE", "The prepared article contains no changed supported fields."
            )
        expires = datetime.now(UTC) + timedelta(hours=24)
        digest = sha256({"snapshot": snapshot, "diff": diff, "expires_at": expires.isoformat()})
        identity = uuid4()
        created = await self.session.scalar(
            insert(WebsiteRevisionProposal)
            .values(
                id=identity,
                campaign_id=campaign_id,
                placement_id=payload.placement_id,
                observation_id=observation.id,
                source_content_item_id=UUID(material["source_ref"]["content_item_id"]),
                current_version_id=current.version.id,
                candidate_version_id=version.id,
                requested_by=user_id,
                command_id=payload.command_id,
                mode=payload.mode,
                snapshot=snapshot,
                diff=diff,
                proposal_hash=digest,
                expires_at=expires,
            )
            .on_conflict_do_nothing(index_elements=["campaign_id", "requested_by", "command_id"])
            .returning(WebsiteRevisionProposal.id)
        )
        row = (
            await self.session.get(WebsiteRevisionProposal, created)
            if created
            else await self.session.scalar(
                select(WebsiteRevisionProposal).where(
                    WebsiteRevisionProposal.campaign_id == campaign_id,
                    WebsiteRevisionProposal.requested_by == user_id,
                    WebsiteRevisionProposal.command_id == payload.command_id,
                )
            )
        )
        if row is None or row.snapshot.get("request") != request:
            raise failure(
                "WCM_COMMAND_CONFLICT", "The proposal command has another immutable scope."
            )
        await self.session.commit()
        return await self.proposal_response(row)

    async def validate(
        self,
        row: WebsiteRevisionProposal,
        user_id: UUID,
        expected_hash: str,
        *,
        approved: bool = False,
        lock: bool = True,
        reconciliation: bool = False,
    ) -> tuple[PlacementContext, ContentAssetVersion, ArticleVersionData]:
        scope, request = row.snapshot["scope"], row.snapshot["request"]
        if (
            row.mode != request["mode"]
            or str(row.campaign_id) != row.snapshot.get("campaign_id")
            or str(row.placement_id) != scope["placement_id"]
            or str(row.current_version_id) != scope["current_version_id"]
            or str(row.candidate_version_id) != row.snapshot["candidate_version_id"]
            or str(row.observation_id) != request["observation_id"]
            or str(row.source_content_item_id)
            != row.snapshot["candidate_source_ref"]["content_item_id"]
            or row.snapshot["source_ref"]["content_item_id"]
            != row.snapshot["candidate_source_ref"]["content_item_id"]
        ):
            raise failure(
                "WCM_PROPOSAL_SCOPE_CHANGED", "Proposal columns and immutable scope disagree."
            )
        if (
            row.proposal_hash != expected_hash
            or sha256(
                {
                    "snapshot": row.snapshot,
                    "diff": row.diff,
                    "expires_at": row.expires_at.isoformat(),
                }
            )
            != row.proposal_hash
        ):
            raise failure("WCM_PROPOSAL_HASH_CHANGED", "The exact proposal/hash is required.")
        if not reconciliation and (row.cancelled_at or row.expires_at <= datetime.now(UTC)):
            raise failure(
                "WCM_PROPOSAL_CANCELLED_OR_EXPIRED",
                "The proposal was cancelled or its scope expired.",
            )
        if approved and (row.approved_at is None or row.approved_by is None):
            raise failure(
                "WCM_NEW_PROPOSAL_APPROVAL_REQUIRED",
                "A new exact human proposal approval is required.",
            )
        if approved and row.approval_snapshot != {
            "proposal_hash": row.proposal_hash,
            "actor_id": str(row.approved_by),
            "approved_at": row.approved_at.isoformat() if row.approved_at else None,
            "acknowledges_diff": True,
            "acknowledges_historical_source": row.mode == "restore",
        }:
            raise failure(
                "WCM_NEW_PROPOSAL_APPROVAL_REQUIRED",
                "The exact new scoped approval proof is required.",
            )
        current = await self.current(user_id, row.campaign_id, row.placement_id, lock=lock)
        if current.scope() != row.snapshot["scope"]:
            raise failure(
                "WCM_CURRENT_REVISION_CHANGED", "The current receipt/revision/hash changed."
            )
        if (
            current.material["source_ref"] != row.snapshot["source_ref"]
            or current.material["preparation_ref"] != row.snapshot["current_preparation_ref"]
        ):
            raise failure(
                "WCM_RETAINED_BRIDGE_CHANGED", "The retained source/prepared bridge changed."
            )
        candidate, article, material = await self.retained(
            row.campaign_id, row.candidate_version_id, current.target
        )
        if (
            candidate.payload != row.snapshot["candidate_payload"]
            or material["source_ref"] != row.snapshot["candidate_source_ref"]
            or material["preparation_ref"] != row.snapshot["candidate_preparation_ref"]
        ):
            raise failure("WCM_CANDIDATE_CHANGED", "The exact prepared/source hashes changed.")
        if row.mode == "update" and not reconciliation:
            await WebsitePreparationService(self.session).validate_studio_version(
                candidate.id, target_url=current.target.url, require_approval=True
            )
        if row.approved_by and not reconciliation:
            await self.studio.require_campaign_access(row.approved_by, row.campaign_id, write=True)
        return current, candidate, article

    async def approve(
        self, user_id: UUID, proposal_id: UUID, payload: WebsiteRevisionProposalApprove
    ) -> dict[str, Any]:
        row = await self.proposal(proposal_id, user_id, lock=True)
        await self.validate(row, user_id, payload.expected_proposal_hash)
        if payload.acknowledges_historical_source != (row.mode == "restore"):
            raise failure(
                "WCM_RESTORE_ACKNOWLEDGEMENT_REQUIRED",
                "Review and explicitly acknowledge the exact historical source for restore.",
            )
        if row.approved_at is None:
            row.approved_by, row.approved_at = user_id, datetime.now(UTC)
            row.approval_snapshot = {
                "proposal_hash": row.proposal_hash,
                "actor_id": str(user_id),
                "approved_at": row.approved_at.isoformat(),
                "acknowledges_diff": True,
                "acknowledges_historical_source": payload.acknowledges_historical_source,
            }
        await self.session.commit()
        return await self.proposal_response(row)

    async def execute(
        self, user_id: UUID, proposal_id: UUID, payload: WebsiteRevisionProposalExecute
    ) -> dict[str, Any]:
        row = await self.proposal(proposal_id, user_id, lock=True)
        requested_scope = (
            str(payload.expected_current_version_id),
            payload.expected_current_hash,
            str(payload.expected_current_revision_id)
            if payload.expected_current_revision_id
            else None,
        )
        frozen_scope = row.snapshot["scope"]
        if requested_scope != (
            frozen_scope["current_version_id"],
            frozen_scope["current_hash"],
            frozen_scope["current_revision_id"],
        ):
            raise failure("WCM_EXECUTION_CONFLICT", "Keep the exact approved current scope.")
        if row.execution_revision_id:
            if (
                row.execution_revision_id != payload.command_id
                or row.proposal_hash != payload.expected_proposal_hash
            ):
                raise failure(
                    "WCM_EXECUTION_CONFLICT", "The proposal already has an execution command."
                )
            response = await self.proposal_response(row)
            await self.session.commit()  # Release the successful command's FOR UPDATE lock.
            return response
        current, candidate, article = await self.validate(
            row, user_id, payload.expected_proposal_hash, approved=True
        )
        self.check_scope(current, payload)
        active = await self.session.scalar(
            select(StudioWordPressRevision.id)
            .where(
                StudioWordPressRevision.delivery_id == row.placement_id,
                StudioWordPressRevision.status.in_(ACTIVE),
            )
            .limit(1)
        )
        existing_command = await self.session.get(StudioWordPressRevision, payload.command_id)
        if active is not None or existing_command is not None:
            raise failure(
                "WCM_REVISION_ACTIVE_OR_COMMAND_CONFLICT",
                "Resolve the existing revision before a new execution.",
            )
        assert article.website is not None
        revision = StudioWordPressRevision(
            id=payload.command_id,
            delivery_id=row.placement_id,
            expected_revision_id=current.revision.id if current.revision else None,
            article_version_id=candidate.id,
            mode=row.mode,
            phase="image" if article.website.illustrations else "replace",
            status="queued",
            requested_by=user_id,
            website_proposal_id=row.id,
            remote_media=[] if not article.website.illustrations else None,
        )
        self.session.add(revision)
        await self.session.flush()
        row.execution_revision_id = revision.id
        await self.session.commit()
        return await self.proposal_response(row)

    async def cancel(
        self, user_id: UUID, proposal_id: UUID, payload: WebsiteProposalIdentity
    ) -> dict[str, Any]:
        row = await self.proposal(proposal_id, user_id, lock=True)
        if row.proposal_hash != payload.expected_proposal_hash:
            raise failure("WCM_PROPOSAL_HASH_CHANGED", "The exact proposal/hash is required.")
        if row.cancelled_at is not None:
            response = await self.proposal_response(row)
            await self.session.commit()  # Idempotency must not retain command row locks.
            return response
        revision = (
            await self.session.get(
                StudioWordPressRevision, row.execution_revision_id, with_for_update=True
            )
            if row.execution_revision_id
            else None
        )
        if revision and revision.status in {"succeeded", "failed"}:
            raise failure(
                "WCM_EXECUTION_TERMINAL", "Completed execution history cannot be cancelled."
            )
        if row.cancelled_at is None:
            row.cancelled_by, row.cancelled_at = user_id, datetime.now(UTC)
        if revision and revision.status == "queued":
            # The revision guard must observe this revocation in the same
            # transaction, before cyclic-FK unit-of-work ordering updates it.
            await self.session.flush([row])
            now = datetime.now(UTC)
            revision.status, revision.started_at, revision.finished_at = "failed", now, now
            revision.failure_code = "WCM_PROPOSAL_CANCELLED"
        await self.session.commit()
        return await self.proposal_response(row)

    async def reconcile(
        self, user_id: UUID, proposal_id: UUID, payload: WebsiteProposalIdentity
    ) -> dict[str, Any]:
        row = await self.proposal(proposal_id, user_id, lock=True)
        if row.proposal_hash != payload.expected_proposal_hash or row.execution_revision_id is None:
            raise failure(
                "WCM_EXECUTION_REQUIRED",
                "Choose the exact existing execution for read-only reconciliation.",
            )
        revision = await self.session.get(
            StudioWordPressRevision, row.execution_revision_id, with_for_update=True
        )
        if (
            revision
            and revision.status == "unknown"
            and (revision.reconcile_requested_at is None or revision.reconcile_finished_at)
        ):
            revision.reconcile_requested_by, revision.reconcile_requested_at = (
                user_id,
                datetime.now(UTC),
            )
            revision.reconcile_started_at, revision.reconcile_finished_at = None, None
            revision.reconciliation_failure_code = None
        await self.session.commit()
        return await self.proposal_response(row)

    async def listing(
        self, user_id: UUID, campaign_id: UUID, placement_id: UUID | None = None
    ) -> dict[str, Any]:
        await self.studio.require_campaign_access(user_id, campaign_id)
        observations = select(WebsiteObservation).where(
            WebsiteObservation.campaign_id == campaign_id
        )
        proposals = select(WebsiteRevisionProposal).where(
            WebsiteRevisionProposal.campaign_id == campaign_id
        )
        restore_ids = []
        if placement_id:
            current = await self.current(user_id, campaign_id, placement_id)
            observations = observations.where(WebsiteObservation.placement_id == placement_id)
            proposals = proposals.where(WebsiteRevisionProposal.placement_id == placement_id)
            ids = select(StudioWordPressRevision.article_version_id).where(
                StudioWordPressRevision.delivery_id == placement_id,
                StudioWordPressRevision.status == "succeeded",
            )
            restore_ids = list(
                await self.session.scalars(
                    select(WebsiteSourceBridge.preparation_id)
                    .join(
                        WebsitePreparation,
                        WebsitePreparation.id == WebsiteSourceBridge.preparation_id,
                    )
                    .where(
                        WebsitePreparation.campaign_id == campaign_id,
                        (WebsiteSourceBridge.studio_version_id.in_(ids))
                        | (
                            WebsiteSourceBridge.studio_version_id
                            == current.delivery.article_version_id
                        ),
                    )
                    .limit(100)
                )
            )
        obs_rows = await self.session.scalars(
            observations.order_by(
                WebsiteObservation.created_at.desc(), WebsiteObservation.id
            ).limit(100)
        )
        prop_rows = await self.session.scalars(
            proposals.order_by(
                WebsiteRevisionProposal.created_at.desc(), WebsiteRevisionProposal.id
            ).limit(100)
        )
        return {
            "version": 1,
            "campaign_id": campaign_id,
            "observations": [self.observation_response(row) for row in obs_rows],
            "proposals": [await self.proposal_response(row) for row in prop_rows],
            "restore_candidate_preparation_ids": restore_ids,
            "capabilities": {"capture": True, "update": True, "restore": True, "live_model": False},
            "limitations": [
                "Bounded stored history; public reads occur only after capture POST.",
                "Remote text drift blocks execution until reviewed source mapping is resolved.",
            ],
        }
