"""An opt-in formatting receipt, stored in the existing immutable revision history."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.studio_wordpress import (
    StudioWordPressDelivery,
    StudioWordPressRevision,
    WordPressState,
)


def cta_revision_scope(
    delivery: StudioWordPressDelivery,
) -> tuple[ColumnElement[bool], ...]:
    # A same-version root revision was not valid in the legacy revision protocol.
    # Reserve precisely this shape for the one-time, approved CTA presentation change.
    return (
        StudioWordPressRevision.delivery_id == delivery.id,
        StudioWordPressRevision.article_version_id == delivery.article_version_id,
        StudioWordPressRevision.expected_revision_id.is_(None),
        StudioWordPressRevision.mode == "update",
        StudioWordPressRevision.phase == "replace",
    )


def is_cta_revision(revision: StudioWordPressRevision, delivery: StudioWordPressDelivery) -> bool:
    return (
        revision.delivery_id == delivery.id
        and revision.article_version_id == delivery.article_version_id
        and revision.expected_revision_id is None
        and revision.mode == "update"
        and revision.phase == "replace"
    )


async def cta_format_applied(session: AsyncSession, delivery: StudioWordPressDelivery) -> bool:
    return (
        await session.scalar(
            select(StudioWordPressRevision.id).where(
                *cta_revision_scope(delivery),
                StudioWordPressRevision.status == WordPressState.SUCCEEDED,
            )
        )
    ) is not None
