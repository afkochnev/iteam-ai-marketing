from datetime import UTC, datetime
from uuid import UUID

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.errors import AppError
from app.models.studio_wordpress import (
    StudioWordPressOperation,
    StudioWordPressRevision,
    WordPressAction,
    WordPressState,
)
from app.services.studio_website_package import read_approved_website_article
from app.services.studio_wordpress import (
    StudioWordPressService,
    WordPressConfirmation,
    configured_wordpress_target,
)
from app.services.studio_wordpress_cta_state import cta_revision_scope, is_cta_revision
from app.services.studio_wordpress_revisions import WordPressRevisionView
from app.workers.studio_wordpress_execution import has_approved_cta

ACTIVE = (WordPressState.QUEUED, WordPressState.RUNNING, WordPressState.UNKNOWN)


class WordPressDraftCtaConfirmation(WordPressConfirmation):
    command_id: UUID
    expected_revision_id: UUID | None = None
    expected_post_id: int = Field(strict=True, gt=0, le=2**63 - 1)
    expected_snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WordPressDraftCtaView(WordPressConfirmation):
    eligible: bool
    current_revision_id: UUID | None
    draft_post_id: int | None
    snapshot_hash: str
    revisions: list[WordPressRevisionView]


class StudioWordPressDraftCtaService(StudioWordPressService):
    async def cta_status(
        self, user_id: UUID, campaign_id: UUID, version_id: UUID
    ) -> WordPressDraftCtaView:
        target = configured_wordpress_target()
        if target is None:
            raise AppError("WORDPRESS_DISABLED", "WordPress не подключён.", 404)
        version, article = await read_approved_website_article(
            self.studio, user_id, campaign_id, version_id
        )
        delivery = await self._delivery(campaign_id, version_id, target.url)
        operations = []
        revisions = []
        active = False
        if delivery is not None:
            operations = list(
                await self.session.scalars(
                    select(StudioWordPressOperation).where(
                        StudioWordPressOperation.delivery_id == delivery.id
                    )
                )
            )
            revisions = list(
                await self.session.scalars(
                    select(StudioWordPressRevision)
                    .where(*cta_revision_scope(delivery))
                    .order_by(StudioWordPressRevision.requested_at, StudioWordPressRevision.id)
                )
            )
            active = (
                await self.session.scalar(
                    select(StudioWordPressRevision.id).where(
                        StudioWordPressRevision.delivery_id == delivery.id,
                        StudioWordPressRevision.status.in_(ACTIVE),
                    )
                )
            ) is not None
        draft = next((op for op in operations if op.action == WordPressAction.DRAFT), None)
        current = next((r for r in revisions if r.status == WordPressState.SUCCEEDED), None)
        eligible = (
            delivery is not None
            and delivery.target_author_id == target.author_id
            and version.illustration_version_id is None
            and has_approved_cta(article)
            and draft is not None
            and draft.status == WordPressState.SUCCEEDED
            and draft.remote_id is not None
            and not any(op.action != WordPressAction.DRAFT for op in operations)
            and current is None
            and not active
        )
        return WordPressDraftCtaView(
            target_url=target.url,
            target_author_id=str(target.author_id),
            eligible=eligible,
            current_revision_id=current.id if current else None,
            draft_post_id=draft.remote_id if draft else None,
            snapshot_hash=version.snapshot_hash,
            revisions=[
                WordPressRevisionView(
                    id=r.id,
                    article_version_id=r.article_version_id,
                    version_number=version.version_number,
                    title=article.title,
                    mode="update",
                    phase="replace",
                    status=WordPressState(r.status),
                    requested_at=r.requested_at,
                    failure_code=r.failure_code,
                    reconciliation_pending=(
                        r.reconcile_requested_at is not None and r.reconcile_finished_at is None
                    ),
                    reconciliation_finished_at=r.reconcile_finished_at,
                    reconciliation_failure_code=r.reconciliation_failure_code,
                )
                for r in revisions
            ],
        )

    async def request(
        self,
        user_id: UUID,
        campaign_id: UUID,
        version_id: UUID,
        confirmation: WordPressDraftCtaConfirmation,
    ) -> WordPressDraftCtaView:
        target = self._target(confirmation)
        await self.studio.require_campaign_access(user_id, campaign_id, write=True)
        # Serialize with request_publication before inspecting operations/history.
        delivery = await self._require_delivery(campaign_id, version_id, target)
        view = await self.cta_status(user_id, campaign_id, version_id)
        if (
            view.snapshot_hash != confirmation.expected_snapshot_hash
            or view.draft_post_id != confirmation.expected_post_id
        ):
            raise AppError(
                "WORDPRESS_APPROVED_VERSION_MISMATCH", "Обновите черновик и источник.", 409
            )
        existing = await self.session.get(StudioWordPressRevision, confirmation.command_id)
        if existing is not None:
            if (
                not is_cta_revision(existing, delivery)
                or existing.requested_by != user_id
                or confirmation.expected_revision_id is not None
            ):
                raise AppError(
                    "WORDPRESS_REVISION_STALE", "Команда не соответствует черновику.", 409
                )
            return view
        if not view.eligible or confirmation.expected_revision_id != view.current_revision_id:
            raise AppError("WORDPRESS_DRAFT_CTA_NOT_READY", "Исправление CTA недоступно.", 409)
        await self.session.execute(
            insert(StudioWordPressRevision)
            .values(
                id=confirmation.command_id,
                delivery_id=delivery.id,
                expected_revision_id=None,
                article_version_id=version_id,
                mode="update",
                phase="replace",
                status=WordPressState.QUEUED,
                requested_by=user_id,
            )
            .on_conflict_do_nothing(index_elements=[StudioWordPressRevision.id])
        )
        # Check UUID ownership even when a different delivery won a concurrent insert.
        created = await self.session.get(StudioWordPressRevision, confirmation.command_id)
        if (
            created is None
            or not is_cta_revision(created, delivery)
            or created.requested_by != user_id
        ):
            raise AppError("WORDPRESS_REVISION_STALE", "Команда не соответствует черновику.", 409)
        return await self.cta_status(user_id, campaign_id, version_id)

    async def reconcile(
        self,
        user_id: UUID,
        campaign_id: UUID,
        version_id: UUID,
        command_id: UUID,
        confirmation: WordPressConfirmation,
    ) -> WordPressDraftCtaView:
        target = self._target(confirmation)
        await self.studio.require_campaign_access(user_id, campaign_id, write=True)
        delivery = await self._require_delivery(campaign_id, version_id, target)
        await read_approved_website_article(self.studio, user_id, campaign_id, version_id)
        revision = await self.session.get(StudioWordPressRevision, command_id, with_for_update=True)
        if revision is None or not is_cta_revision(revision, delivery):
            raise AppError("WORDPRESS_OPERATION_NOT_FOUND", "Исправление не найдено.", 404)
        if revision.status == WordPressState.UNKNOWN and (
            revision.reconcile_requested_at is None or revision.reconcile_finished_at is not None
        ):
            revision.reconcile_requested_by = user_id
            revision.reconcile_requested_at = datetime.now(UTC)
            revision.reconcile_started_at = None
            revision.reconcile_finished_at = None
            revision.reconciliation_failure_code = None
            await self.session.flush()
        return await self.cta_status(user_id, campaign_id, version_id)
