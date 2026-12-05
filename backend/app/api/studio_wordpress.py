from uuid import UUID

from fastapi import APIRouter, Response

from app.api.dependencies import (
    CurrentSnapshotUser,
    CurrentUser,
    ReadSnapshotSession,
    SessionDependency,
)
from app.models.studio_wordpress import WordPressAction
from app.services.studio_wordpress import (
    StudioWordPressService,
    WordPressConfirmation,
    WordPressDeliveryView,
    WordPressPublicationConfirmation,
)
from app.services.studio_wordpress_draft_cta import (
    StudioWordPressDraftCtaService,
    WordPressDraftCtaConfirmation,
    WordPressDraftCtaView,
)
from app.services.studio_wordpress_revisions import (
    StudioWordPressRevisionService,
    WordPressRevisionConfirmation,
    WordPressRevisionsView,
)

router = APIRouter(
    prefix="/campaigns/{campaign_id}/studio/versions/{version_id}/wordpress",
    tags=["studio-wordpress"],
)


@router.get("/draft-cta", response_model=WordPressDraftCtaView)
async def wordpress_draft_cta_status(
    campaign_id: UUID,
    version_id: UUID,
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
    response: Response,
) -> WordPressDraftCtaView:
    response.headers["Cache-Control"] = "private, no-store"
    return await StudioWordPressDraftCtaService(session).cta_status(
        user.id, campaign_id, version_id
    )


@router.post("/draft-cta", response_model=WordPressDraftCtaView)
async def request_wordpress_draft_cta(
    campaign_id: UUID,
    version_id: UUID,
    confirmation: WordPressDraftCtaConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressDraftCtaView:
    result = await StudioWordPressDraftCtaService(session).request(
        user.id, campaign_id, version_id, confirmation
    )
    await session.commit()
    return result


@router.post("/draft-cta/{command_id}/reconcile", response_model=WordPressDraftCtaView)
async def reconcile_wordpress_draft_cta(
    campaign_id: UUID,
    version_id: UUID,
    command_id: UUID,
    confirmation: WordPressConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressDraftCtaView:
    result = await StudioWordPressDraftCtaService(session).reconcile(
        user.id, campaign_id, version_id, command_id, confirmation
    )
    await session.commit()
    return result


@router.get("", response_model=WordPressDeliveryView)
async def wordpress_status(
    campaign_id: UUID,
    version_id: UUID,
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
    response: Response,
) -> WordPressDeliveryView:
    response.headers["Cache-Control"] = "private, no-store"
    return await StudioWordPressService(session).status(user.id, campaign_id, version_id)


@router.post("/draft", response_model=WordPressDeliveryView)
async def request_wordpress_draft(
    campaign_id: UUID,
    version_id: UUID,
    confirmation: WordPressConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressDeliveryView:
    result = await StudioWordPressService(session).request_draft(
        user.id, campaign_id, version_id, confirmation
    )
    await session.commit()
    return result


@router.post("/publish", response_model=WordPressDeliveryView)
async def request_wordpress_publication(
    campaign_id: UUID,
    version_id: UUID,
    confirmation: WordPressPublicationConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressDeliveryView:
    result = await StudioWordPressService(session).request_publication(
        user.id, campaign_id, version_id, confirmation
    )
    await session.commit()
    return result


@router.post("/{action}/reconcile", response_model=WordPressDeliveryView)
async def request_wordpress_reconciliation(
    campaign_id: UUID,
    version_id: UUID,
    action: WordPressAction,
    confirmation: WordPressConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressDeliveryView:
    result = await StudioWordPressService(session).request_reconciliation(
        user.id, campaign_id, version_id, action, confirmation
    )
    await session.commit()
    return result


@router.get("/revisions", response_model=WordPressRevisionsView)
async def wordpress_revisions_status(
    campaign_id: UUID,
    version_id: UUID,
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
    response: Response,
) -> WordPressRevisionsView:
    response.headers["Cache-Control"] = "private, no-store"
    return await StudioWordPressRevisionService(session).revision_status(
        user.id, campaign_id, version_id
    )


@router.post("/revisions", response_model=WordPressRevisionsView)
async def request_wordpress_revision(
    campaign_id: UUID,
    version_id: UUID,
    confirmation: WordPressRevisionConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressRevisionsView:
    result = await StudioWordPressRevisionService(session).request_revision(
        user.id, campaign_id, version_id, confirmation
    )
    await session.commit()
    return result


@router.post("/revisions/{command_id}/reconcile", response_model=WordPressRevisionsView)
async def request_wordpress_revision_reconciliation(
    campaign_id: UUID,
    version_id: UUID,
    command_id: UUID,
    confirmation: WordPressConfirmation,
    user: CurrentUser,
    session: SessionDependency,
) -> WordPressRevisionsView:
    result = await StudioWordPressRevisionService(session).request_revision_reconciliation(
        user.id, campaign_id, version_id, command_id, confirmation
    )
    await session.commit()
    return result
