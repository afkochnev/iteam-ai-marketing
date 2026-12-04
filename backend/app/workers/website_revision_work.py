"""Rich WCM payload support within the existing WordPress revision Worker."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.studio_wordpress import (
    WordPressArticle,
    WordPressError,
    WordPressImage,
    WordPressPost,
    WordPressStudioClient,
    WordPressTarget,
)
from app.models.studio_wordpress import StudioWordPressRevision
from app.models.website_maintenance import WebsiteRevisionProposal
from app.schemas.content_asset import ArticleVersionData, CreativeMediaObject
from app.services.campaign_studio_service import CampaignStudioService
from app.services.studio_website_package import read_website_illustration, website_image_bytes
from app.services.website_maintenance_service import WebsiteMaintenanceService
from app.workers.studio_wordpress_execution import Claim, render_article


@dataclass(frozen=True)
class RevisionMedia:
    version_id: str
    snapshot_hash: str
    image: WordPressImage
    local_media: CreativeMediaObject
    featured: bool


@dataclass(frozen=True)
class WebsiteRevisionWork:
    phase: str
    proposal_id: UUID
    previous: WordPressArticle
    replacement: WordPressArticle
    post_id: int
    post_url: str
    previous_media: tuple[RevisionMedia, ...]
    replacement_media: tuple[RevisionMedia, ...]
    previous_receipts: tuple[dict[str, Any], ...]
    replacement_receipts: tuple[dict[str, Any], ...]


async def media_jobs(
    session: AsyncSession,
    user_id: UUID,
    campaign_id: UUID,
    article: ArticleVersionData,
    prefix: str,
    receipts: tuple[dict[str, Any], ...] = (),
) -> tuple[RevisionMedia, ...]:
    assert article.website is not None
    result = []
    for spec in article.website.illustrations:
        visual = await read_website_illustration(
            CampaignStudioService(session), user_id, campaign_id, spec.asset_version_id
        )
        if visual is None or visual.version.snapshot_hash != spec.snapshot_hash:
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        receipt = next(
            (row for row in receipts if row.get("asset_version_id") == str(spec.asset_version_id)),
            None,
        )
        slug = receipt.get("media_slug") if receipt else None
        image = WordPressImage(
            slug or f"{prefix}-{spec.asset_version_id.hex}",
            visual.media.sha256,
            visual.media.size_bytes,
            spec.alt,
            spec.caption,
        )
        result.append(
            RevisionMedia(
                str(spec.asset_version_id),
                spec.snapshot_hash,
                image,
                visual.media,
                spec.placement == "featured",
            )
        )
    return tuple(result)


async def load_website_revision(
    session: AsyncSession, revision: StudioWordPressRevision, claim: Claim, target: WordPressTarget
) -> WebsiteRevisionWork:
    proposal = await session.get(
        WebsiteRevisionProposal, revision.website_proposal_id, populate_existing=True
    )
    if (
        proposal is None
        or proposal.execution_revision_id != revision.id
        or proposal.placement_id != revision.delivery_id
        or proposal.candidate_version_id != revision.article_version_id
        or revision.expected_revision_id
        != (
            UUID(proposal.snapshot["scope"]["current_revision_id"])
            if proposal.snapshot["scope"]["current_revision_id"]
            else None
        )
    ):
        raise WordPressError("WCM_EXECUTION_SCOPE_CHANGED")
    actor = revision.reconcile_requested_by if claim.reconciliation else revision.requested_by
    if actor is None:
        raise WordPressError("WORDPRESS_APPROVAL_NOT_FOUND")
    service = WebsiteMaintenanceService(session)
    current, _candidate, replacement = await service.validate(
        proposal,
        actor,
        proposal.proposal_hash,
        approved=True,
        lock=False,
        reconciliation=claim.reconciliation,
    )
    if current.target != target:
        raise WordPressError("WORDPRESS_TARGET_CHANGED")
    previous_receipts = tuple(current.media_receipts)
    replacement_receipts = tuple(revision.remote_media or [])
    previous_jobs = await media_jobs(
        session,
        actor,
        proposal.campaign_id,
        current.article,
        f"iteam-{current.delivery.id.hex}",
        previous_receipts,
    )
    replacement_jobs = await media_jobs(
        session,
        actor,
        proposal.campaign_id,
        replacement,
        f"iteam-{revision.id.hex}",
        replacement_receipts,
    )
    if {row.get("asset_version_id") for row in previous_receipts} != {
        job.version_id for job in previous_jobs
    }:
        raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
    previous_urls = {row["asset_version_id"]: row["source_url"] for row in previous_receipts}
    replacement_urls = {row["asset_version_id"]: row["source_url"] for row in replacement_receipts}
    return WebsiteRevisionWork(
        revision.phase,
        proposal.id,
        render_article("", current.article, media_urls=previous_urls),
        render_article("", replacement, media_urls=replacement_urls),
        current.post_id,
        current.post_url,
        previous_jobs,
        replacement_jobs,
        previous_receipts,
        replacement_receipts,
    )


async def verified_media(
    adapter: WordPressStudioClient,
    jobs: tuple[RevisionMedia, ...],
    receipts: tuple[dict[str, Any], ...],
    post_id: int,
) -> tuple[dict[str, str], int]:
    if len(receipts) != len(jobs) or {row.get("asset_version_id") for row in receipts} != {
        job.version_id for job in jobs
    }:
        raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
    urls, featured = {}, 0
    for job in jobs:
        row = next(item for item in receipts if item.get("asset_version_id") == job.version_id)
        if (
            row.get("snapshot_hash") != job.snapshot_hash
            or type(row.get("media_id")) is not int
            or row["media_id"] <= 0
        ):
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        url = await adapter.verified_image_url(job.image, post_id, row["media_id"])
        if url != row.get("source_url"):
            raise WordPressError("WORDPRESS_REMOTE_MEDIA_MISMATCH")
        urls[job.version_id] = url
        if job.featured:
            featured = row["media_id"]
    return urls, featured


async def execute_website_revision(
    adapter: WordPressStudioClient,
    work: WebsiteRevisionWork,
    *,
    reconciliation: bool,
    on_media_observed: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> WordPressPost | None:
    await adapter.verify_actor()
    _previous_urls, previous_featured = await verified_media(
        adapter, work.previous_media, work.previous_receipts, work.post_id
    )
    if work.phase == "image":
        # A partial/unknown upload is reconciled with GET only; missing images never trigger POST.
        await adapter.read_published(work.previous, work.post_id, previous_featured, work.post_url)
        receipts: list[dict[str, Any]] = []
        for job in work.replacement_media:
            remote_id = await adapter.find_image(job.image, work.post_id)
            if remote_id is None:
                if reconciliation:
                    return None
                remote_id = await adapter.upload_image(
                    job.image, work.post_id, await website_image_bytes(job.local_media)
                )
            url = await adapter.verified_image_url(job.image, work.post_id, remote_id)
            receipts.append(
                {
                    "asset_version_id": job.version_id,
                    "snapshot_hash": job.snapshot_hash,
                    "media_id": remote_id,
                    "source_url": url,
                    "media_slug": job.image.slug,
                }
            )
            if on_media_observed is not None:
                await on_media_observed(receipts[-1])
        if not receipts:
            raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
        return WordPressPost(receipts[0]["media_id"], media_receipts=receipts)
    _urls, replacement_featured = await verified_media(
        adapter, work.replacement_media, work.replacement_receipts, work.post_id
    )
    args = (
        work.previous,
        work.replacement,
        work.post_id,
        previous_featured,
        replacement_featured,
        work.post_url,
    )
    return (
        await adapter.find_replacement(*args)
        if reconciliation
        else await adapter.replace_publication(*args)
    )
