from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.integrations.studio_wordpress import WordPressTarget
from app.models.content_asset import ContentAssetApproval, ContentAssetKind, ContentAssetVersion
from app.models.studio_wordpress import (
    StudioWordPressDelivery,
    StudioWordPressOperation,
    StudioWordPressRevision,
    WordPressAction,
    WordPressState,
)
from app.models.website_maintenance import WebsiteRevisionProposal
from app.models.workspace import DEFAULT_WORKSPACE_ID
from app.schemas.publication import CampaignWordPressPerformanceResponse, WordPressPagePlacement
from app.services.analysis_freshness import sha256
from app.services.campaign_studio_service import CampaignStudioService


class WordPressPagePlacementService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def read(
        self, user_id: UUID, campaign_id: UUID, *, limit: int | None = None
    ) -> CampaignWordPressPerformanceResponse:
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 101):
            raise ValueError("Bounded placement limit must be between 1 and 101")
        await CampaignStudioService(self.session).require_campaign_access(user_id, campaign_id)

        delivery = StudioWordPressDelivery
        publish = StudioWordPressOperation
        revision = StudioWordPressRevision
        child = aliased(StudioWordPressRevision)
        original = aliased(ContentAssetVersion)
        current = aliased(ContentAssetVersion)
        has_successful_child = (
            select(child.id)
            .where(
                child.delivery_id == revision.delivery_id,
                child.expected_revision_id == revision.id,
                child.status == WordPressState.SUCCEEDED,
            )
            .correlate(revision)
            .exists()
        )
        typed_website_lineage = (
            select(WebsiteRevisionProposal.id)
            .where(
                WebsiteRevisionProposal.id == revision.website_proposal_id,
                WebsiteRevisionProposal.placement_id == delivery.id,
                WebsiteRevisionProposal.campaign_id == delivery.campaign_id,
                WebsiteRevisionProposal.candidate_version_id == current.id,
                WebsiteRevisionProposal.execution_revision_id == revision.id,
            )
            .correlate(delivery, revision, current)
            .exists()
        )

        statement = (
            select(
                delivery.id.label("placement_id"),
                delivery.target_url.label("site_url"),
                delivery.target_author_id.label("author_id"),
                publish.remote_id.label("post_id"),
                publish.remote_url.label("canonical_url"),
                original.asset_id.label("article_asset_id"),
                original.id.label("original_version_id"),
                current.id.label("current_version_id"),
                current.version_number.label("current_version_number"),
                current.payload["title"].astext.label("current_title"),
                revision.id.label("current_revision_id"),
                publish.finished_at.label("published_at"),
            )
            .select_from(delivery)
            .join(publish, publish.delivery_id == delivery.id)
            .join(original, original.id == delivery.article_version_id)
            .outerjoin(
                revision,
                and_(
                    revision.delivery_id == delivery.id,
                    revision.status == WordPressState.SUCCEEDED,
                    ~has_successful_child,
                ),
            )
            .join(
                current,
                and_(
                    current.id == func.coalesce(revision.article_version_id, original.id),
                    or_(current.asset_id == original.asset_id, typed_website_lineage),
                    current.workspace_id == delivery.workspace_id,
                    current.campaign_id == delivery.campaign_id,
                    current.kind == ContentAssetKind.ARTICLE,
                ),
            )
            .join(ContentAssetApproval, ContentAssetApproval.version_id == current.id)
            .where(
                delivery.workspace_id == DEFAULT_WORKSPACE_ID,
                delivery.campaign_id == campaign_id,
                original.kind == ContentAssetKind.ARTICLE,
                publish.action == WordPressAction.PUBLISH,
                publish.status == WordPressState.SUCCEEDED,
                publish.remote_id > 0,
                publish.remote_url.is_not(None),
                publish.finished_at.is_not(None),
            )
            .order_by(publish.finished_at.desc(), delivery.id)
        )
        if limit is not None:
            statement = statement.limit(limit)
        rows = list(await self.session.execute(statement))
        placements = []
        for row in rows:
            target = WordPressTarget.from_config(row.site_url, row.author_id)
            if target is None or not target.contains_url(row.canonical_url):
                continue
            placements.append(
                WordPressPagePlacement(
                    placement_id=row.placement_id,
                    site_url=target.url,
                    server_target_id="wp:"
                    + sha256({"url": target.url, "author_id": target.author_id})[:32],
                    post_id=str(row.post_id),
                    canonical_url=row.canonical_url,
                    article_asset_id=row.article_asset_id,
                    original_version_id=row.original_version_id,
                    current_version_id=row.current_version_id,
                    current_version_number=row.current_version_number,
                    current_title=row.current_title,
                    current_revision_id=row.current_revision_id,
                    published_at=row.published_at,
                )
            )
        return CampaignWordPressPerformanceResponse(
            placements=placements,
            source_limit_reached=limit is not None and len(rows) >= limit,
        )
