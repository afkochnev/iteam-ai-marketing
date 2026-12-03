import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.core.runtime_admission import require_active_runtime

# The CLI must refuse passive admission before importing business dependencies.
if __name__ == "__main__":
    require_active_runtime()

import httpx  # noqa: E402
from sqlalchemy import and_, or_, select, update  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker  # noqa: E402
from sqlalchemy.orm import aliased  # noqa: E402

from app.core.database import async_session_factory  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.integrations.studio_wordpress import (  # noqa: E402
    WordPressArticle,
    WordPressError,
    WordPressImage,
    WordPressPost,
    WordPressStudioClient,
    WordPressTarget,
)
from app.models.studio_wordpress import (  # noqa: E402
    StudioWordPressDelivery,
    StudioWordPressOperation,
    WordPressAction,
    WordPressState,
)
from app.schemas.content_asset import ArticleVersionData, CreativeMediaObject  # noqa: E402
from app.services.campaign_studio_service import CampaignStudioService  # noqa: E402
from app.services.studio_website_package import (  # noqa: E402
    read_approved_website_article,
    read_website_illustration,
    website_image_bytes,
)
from app.services.studio_wordpress import configured_wordpress_target  # noqa: E402
from app.workers.studio_wordpress_execution import (  # noqa: E402
    LEASE_DURATION,
    OPERATION_TIMEOUT,
    Claim,
    render_article,
)
from app.workers.studio_wordpress_revision_worker import run_next_wordpress_revision  # noqa: E402

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Work:
    action: WordPressAction
    article: WordPressArticle
    image: WordPressImage | None
    local_media: CreativeMediaObject | None
    post_id: int | None
    media_id: int
    prepared_media: tuple["PreparedMedia", ...] = ()
    prepared_article: ArticleVersionData | None = None
    media_receipts: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class PreparedMedia:
    version_id: str
    snapshot_hash: str
    image: WordPressImage
    local_media: CreativeMediaObject
    featured: bool


async def _claim(session: AsyncSession, target: WordPressTarget) -> Claim | None:
    operation = StudioWordPressOperation
    delivery = StudioWordPressDelivery
    now = datetime.now(UTC)
    stale_before = now - LEASE_DURATION
    target_filter = (
        delivery.target_url == target.url,
        delivery.target_author_id == target.author_id,
    )
    await session.execute(
        update(operation)
        .where(
            operation.delivery_id.in_(select(delivery.id).where(*target_filter)),
            operation.status == WordPressState.RUNNING,
            operation.started_at <= stale_before,
        )
        .values(
            status=WordPressState.UNKNOWN,
            finished_at=now,
            failure_code="WORDPRESS_WORKER_LOST",
            lease_id=None,
        )
    )
    image_command = aliased(operation)
    image_ready = (
        select(image_command.id)
        .where(
            image_command.delivery_id == delivery.id,
            image_command.action == WordPressAction.IMAGE,
            image_command.status == WordPressState.SUCCEEDED,
        )
        .exists()
    )
    candidate = await session.scalar(
        select(operation)
        .join(delivery, delivery.id == operation.delivery_id)
        .where(
            *target_filter,
            or_(
                operation.action != WordPressAction.PUBLISH,
                delivery.illustration_version_id.is_(None),
                image_ready,
            ),
            or_(
                and_(
                    operation.status == WordPressState.QUEUED,
                    or_(operation.scheduled_for.is_(None), operation.scheduled_for <= now),
                ),
                and_(
                    operation.status == WordPressState.UNKNOWN,
                    operation.reconcile_requested_at.is_not(None),
                    operation.reconcile_finished_at.is_(None),
                    or_(
                        operation.reconcile_started_at.is_(None),
                        operation.reconcile_started_at <= stale_before,
                    ),
                ),
            ),
        )
        .order_by(operation.requested_at, operation.id)
        .limit(1)
        .with_for_update(skip_locked=True, of=operation)
    )
    if candidate is None:
        return None
    token = uuid4()
    candidate.lease_id = token
    reconciliation = candidate.status == WordPressState.UNKNOWN
    if reconciliation:
        candidate.reconcile_started_at = now
    else:
        candidate.status = WordPressState.RUNNING
        candidate.started_at = now
    return Claim(candidate.id, token, reconciliation)


async def _load_work(session: AsyncSession, claim: Claim, target: WordPressTarget) -> Work:
    operation = await session.get(StudioWordPressOperation, claim.operation_id)
    if operation is None or operation.lease_id != claim.lease_id:
        raise WordPressError("WORDPRESS_CLAIM_LOST")
    delivery = await session.get(StudioWordPressDelivery, operation.delivery_id)
    if delivery is None or (delivery.target_url, delivery.target_author_id) != (
        target.url,
        target.author_id,
    ):
        raise WordPressError("WORDPRESS_TARGET_CHANGED")
    user = operation.reconcile_requested_by if claim.reconciliation else operation.requested_by
    if user is None:
        raise WordPressError("WORDPRESS_APPROVAL_NOT_FOUND")
    studio = CampaignStudioService(session)
    await studio.require_campaign_access(user, delivery.campaign_id, write=True)
    from app.services.website_preparation_service import WebsitePreparationService

    await WebsitePreparationService(session).validate_studio_version(
        delivery.article_version_id, target_url=target.url, require_approval=True
    )
    version, article = await read_approved_website_article(
        studio, user, delivery.campaign_id, delivery.article_version_id
    )
    if version.illustration_version_id != delivery.illustration_version_id:
        raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
    slug = f"iteam-{delivery.id.hex}"
    payload = render_article(slug, article)
    action = WordPressAction(operation.action)
    if article.website is not None:
        return await _load_prepared_work(session, studio, user, delivery, action, article, payload)
    if action == WordPressAction.DRAFT:
        return Work(action, payload, None, None, None, 0)

    previous = await session.scalars(
        select(StudioWordPressOperation).where(
            StudioWordPressOperation.delivery_id == delivery.id,
            StudioWordPressOperation.status == WordPressState.SUCCEEDED,
        )
    )
    receipts = {item.action: item.remote_id for item in previous}
    post_id = receipts.get(WordPressAction.DRAFT)
    if post_id is None:
        raise WordPressError("WORDPRESS_DRAFT_REQUIRED")
    visual = await read_website_illustration(
        studio, user, delivery.campaign_id, delivery.illustration_version_id
    )
    if visual is None:
        if action == WordPressAction.IMAGE:
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        return Work(action, payload, None, None, post_id, 0)
    media = visual.media
    image = WordPressImage(f"{slug}-image", media.sha256, media.size_bytes, visual.details.alt_text)
    media_id = receipts.get(WordPressAction.IMAGE) or 0
    if action == WordPressAction.PUBLISH and not media_id:
        raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
    return Work(action, payload, image, media, post_id, media_id)


async def _load_prepared_work(
    session: AsyncSession,
    studio: CampaignStudioService,
    user: UUID,
    delivery: StudioWordPressDelivery,
    action: WordPressAction,
    article: ArticleVersionData,
    payload: WordPressArticle,
) -> Work:
    assert article.website is not None
    media_jobs = []
    for spec in article.website.illustrations:
        visual = await read_website_illustration(
            studio, user, delivery.campaign_id, spec.asset_version_id
        )
        if visual is None or visual.version.snapshot_hash != spec.snapshot_hash:
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        image = WordPressImage(
            f"iteam-{delivery.id.hex}-{spec.asset_version_id.hex}",
            visual.media.sha256,
            visual.media.size_bytes,
            spec.alt,
            spec.caption,
        )
        media_jobs.append(
            PreparedMedia(
                str(spec.asset_version_id),
                spec.snapshot_hash,
                image,
                visual.media,
                spec.placement == "featured",
            )
        )
    if action == WordPressAction.DRAFT:
        return Work(action, payload, None, None, None, 0, tuple(media_jobs), article)
    previous = list(
        await session.scalars(
            select(StudioWordPressOperation).where(
                StudioWordPressOperation.delivery_id == delivery.id,
                StudioWordPressOperation.status == WordPressState.SUCCEEDED,
            )
        )
    )
    draft = next((item for item in previous if item.action == WordPressAction.DRAFT), None)
    if draft is None or draft.remote_id is None:
        raise WordPressError("WORDPRESS_DRAFT_REQUIRED")
    upload = next((item for item in previous if item.action == WordPressAction.IMAGE), None)
    receipts = tuple(upload.remote_media or []) if upload else ()
    if action == WordPressAction.PUBLISH and media_jobs and not receipts:
        raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
    return Work(
        action, payload, None, None, draft.remote_id, 0, tuple(media_jobs), article, receipts
    )


async def _execute(
    adapter: WordPressStudioClient, work: Work, *, reconciliation: bool
) -> WordPressPost | None:
    await adapter.verify_actor()
    if work.prepared_article is not None:
        return await _execute_prepared(adapter, work, reconciliation=reconciliation)
    if work.action == WordPressAction.DRAFT:
        if reconciliation:
            return await adapter.find_draft(work.article)
        return await adapter.create_draft(work.article)
    if work.post_id is None:
        raise WordPressError("WORDPRESS_DRAFT_REQUIRED")
    if work.action == WordPressAction.IMAGE:
        if work.image is None or work.local_media is None:
            raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
        if reconciliation:
            media_id = await adapter.find_image(work.image, work.post_id)
            return WordPressPost(media_id) if media_id is not None else None
        await adapter.read_draft(work.article, work.post_id)
        content = await website_image_bytes(work.local_media)
        return WordPressPost(await adapter.upload_image(work.image, work.post_id, content))
    if work.image is not None:
        await adapter.verify_image(work.image, work.post_id, work.media_id)
    if reconciliation:
        return await adapter.find_publication(work.article, work.post_id, work.media_id)
    await adapter.read_draft(work.article, work.post_id)
    return await adapter.publish(work.article, work.post_id, work.media_id)


async def _execute_prepared(
    adapter: WordPressStudioClient, work: Work, *, reconciliation: bool
) -> WordPressPost | None:
    assert work.prepared_article is not None
    if work.action == WordPressAction.DRAFT:
        return (
            await adapter.find_draft(work.article)
            if reconciliation
            else await adapter.create_draft(work.article)
        )
    if work.post_id is None:
        raise WordPressError("WORDPRESS_DRAFT_REQUIRED")
    if work.action == WordPressAction.IMAGE:
        await adapter.read_draft(work.article, work.post_id)
        receipts: list[dict[str, Any]] = []
        for job in work.prepared_media:
            remote_id = await adapter.find_image(job.image, work.post_id)
            if remote_id is None:
                if reconciliation:
                    # Preserve UNKNOWN; reconciliation never repeats a write.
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
                }
            )
        if not receipts:
            raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
        return WordPressPost(receipts[0]["media_id"], media_receipts=receipts)
    expected = {job.version_id for job in work.prepared_media}
    if (
        len(work.media_receipts) != len(expected)
        or {row.get("asset_version_id") for row in work.media_receipts} != expected
    ):
        raise WordPressError("WORDPRESS_MEDIA_REQUIRED")
    urls = {}
    featured_id = 0
    for job in work.prepared_media:
        receipt = next(
            row for row in work.media_receipts if row.get("asset_version_id") == job.version_id
        )
        remote_id = receipt.get("media_id")
        if (
            receipt.get("snapshot_hash") != job.snapshot_hash
            or type(remote_id) is not int
            or remote_id <= 0
        ):
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        url = await adapter.verified_image_url(job.image, work.post_id, remote_id)
        if url != receipt.get("source_url"):
            raise WordPressError("WORDPRESS_REMOTE_MEDIA_MISMATCH")
        urls[job.version_id] = url
        if job.featured:
            featured_id = remote_id
    final = render_article(work.article.slug, work.prepared_article, media_urls=urls)
    if reconciliation:
        return await adapter.find_publication(
            final, work.post_id, featured_id, draft_article=work.article
        )
    await adapter.read_draft(work.article, work.post_id)
    return await adapter.publish(final, work.post_id, featured_id)


async def run_next_wordpress_operation(
    sessions: async_sessionmaker[AsyncSession], adapter: WordPressStudioClient
) -> bool:
    async with sessions.begin() as session:
        claim = await _claim(session, adapter.target)
    if claim is None:
        return await run_next_wordpress_revision(sessions, adapter)

    receipt = None
    failure = None
    adapter.write_attempted = False
    try:
        async with asyncio.timeout(OPERATION_TIMEOUT):
            async with sessions() as session:
                work = await _load_work(session, claim, adapter.target)
            if work.prepared_article is not None:

                async def revalidate_before_write() -> None:
                    # Check again after any WordPress read/schema/media I/O,
                    # immediately before each external write in this operation.
                    async with sessions() as session:
                        await _load_work(session, claim, adapter.target)

                adapter.before_write = revalidate_before_write
            receipt = await _execute(adapter, work, reconciliation=claim.reconciliation)
    except (WordPressError, AppError) as error:
        failure = error.code
    except TimeoutError:
        failure = "WORDPRESS_OPERATION_TIMEOUT"
    except Exception:
        failure = "WORDPRESS_OPERATION_ERROR"
        logger.error("Unexpected WordPress operation failure for %s", claim.operation_id)
    finally:
        adapter.before_write = None

    async with sessions.begin() as session:
        operation = await session.get(
            StudioWordPressOperation, claim.operation_id, with_for_update=True
        )
        if operation is not None and operation.lease_id == claim.lease_id:
            operation.lease_id = None
            now = datetime.now(UTC)
            if claim.reconciliation:
                operation.reconcile_finished_at = now
                operation.reconciliation_failure_code = failure
            else:
                operation.finished_at = now
                operation.failure_code = failure
            if receipt is not None:
                operation.status = WordPressState.SUCCEEDED
                operation.remote_id = receipt.id
                operation.remote_url = receipt.url
                operation.remote_media = receipt.media_receipts
            elif not claim.reconciliation:
                operation.status = (
                    WordPressState.UNKNOWN if adapter.write_attempted else WordPressState.FAILED
                )
    return True


def _credentials() -> tuple[str, str]:
    try:
        path = Path(os.environ["STUDIO_WORDPRESS_CREDENTIALS_FILE"])
        payload = json.loads(path.read_text(encoding="utf-8"))
        username = payload["username"]
        password = payload["application_password"]
        if not isinstance(username, str) or not username.strip() or ":" in username:
            raise ValueError
        if not isinstance(password, str) or not password.strip():
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError):
        raise SystemExit("WordPress worker credentials are missing or invalid.") from None
    return username, password


async def _main() -> None:
    require_active_runtime()
    target = configured_wordpress_target()
    if target is None:
        raise SystemExit("WordPress publishing is disabled or the target is not configured.")
    username, password = _credentials()
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        adapter = WordPressStudioClient(client, target, username, password)
        while True:
            if not await run_next_wordpress_operation(async_session_factory, adapter):
                await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(_main())
