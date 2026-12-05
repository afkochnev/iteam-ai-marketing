from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.studio_wordpress import WordPressArticle, WordPressError
from app.models.studio_wordpress import (
    StudioWordPressDelivery,
    StudioWordPressOperation,
    StudioWordPressRevision,
    WordPressAction,
    WordPressState,
)
from app.services.campaign_studio_service import CampaignStudioService
from app.services.studio_website_package import read_approved_website_article
from app.services.studio_wordpress_cta_state import cta_format_applied, is_cta_revision
from app.workers.studio_wordpress_execution import Claim, has_approved_cta, render_article


@dataclass(frozen=True)
class DraftCtaWork:
    previous: WordPressArticle
    replacement: WordPressArticle
    post_id: int


async def load_draft_cta_work(
    session: AsyncSession,
    claim: Claim,
    revision: StudioWordPressRevision,
    delivery: StudioWordPressDelivery,
) -> DraftCtaWork:
    if not is_cta_revision(revision, delivery):
        raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
    user = revision.reconcile_requested_by if claim.reconciliation else revision.requested_by
    if user is None:
        raise WordPressError("WORDPRESS_APPROVAL_NOT_FOUND")
    studio = CampaignStudioService(session)
    await studio.require_campaign_access(user, delivery.campaign_id, write=True)
    version, article = await read_approved_website_article(
        studio, user, delivery.campaign_id, delivery.article_version_id
    )
    if (
        version.illustration_version_id is not None
        or delivery.illustration_version_id is not None
        or not has_approved_cta(article)
    ):
        raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
    operations = list(
        await session.scalars(
            select(StudioWordPressOperation).where(
                StudioWordPressOperation.delivery_id == delivery.id,
            )
        )
    )
    draft = next((op for op in operations if op.action == WordPressAction.DRAFT), None)
    if (
        draft is None
        or draft.status != WordPressState.SUCCEEDED
        or draft.remote_id is None
        or any(op.action != WordPressAction.DRAFT for op in operations)
        or await cta_format_applied(session, delivery)
    ):
        raise WordPressError("WORDPRESS_DRAFT_CTA_NOT_READY")
    slug = f"iteam-{delivery.id.hex}"
    return DraftCtaWork(
        render_article(slug, article),
        render_article(slug, article, link_cta=True),
        draft.remote_id,
    )
