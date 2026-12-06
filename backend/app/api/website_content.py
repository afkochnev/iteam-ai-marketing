from typing import Any
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.api.dependencies import (
    CurrentSnapshotUser,
    CurrentUser,
    ReadSnapshotSession,
    SessionDependency,
)
from app.core.config import settings
from app.models.website_content import WebsitePreparation, WebsiteSiteSnapshot
from app.schemas.website_content import (
    WebsiteModelConsent,
    WebsitePreparationApprove,
    WebsitePreparationCreate,
    WebsitePreparationRebind,
    WebsitePreparationResponse,
)
from app.schemas.website_inventory import WebsiteInventoryResponse
from app.services.website_inventory_service import WebsiteInventoryService
from app.services.website_preparation_service import WebsitePreparationService

router = APIRouter(tags=["website-content-manager"])


@router.get("/campaigns/{campaign_id}/website-inventory", response_model=WebsiteInventoryResponse)
async def read_website_inventory(
    campaign_id: UUID, user: CurrentSnapshotUser, session: ReadSnapshotSession
) -> dict[str, Any]:
    """One read-only PostgreSQL snapshot; no live catalog/model/CMS I/O."""
    return await WebsiteInventoryService(session).read(user.id, campaign_id)


@router.get("/website-preparations/{preparation_id}/preview", response_class=HTMLResponse)
async def preview_preparation(
    preparation_id: UUID, user: CurrentUser, session: SessionDependency
) -> HTMLResponse:
    html = await WebsitePreparationService(session).preview(preparation_id, user)
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": (
                "default-src 'none'; img-src 'self'; style-src 'none'; "
                "frame-ancestors 'self' " + settings.frontend_url
            ),
        },
    )


def site_response(row: WebsiteSiteSnapshot) -> dict[str, Any]:
    return {
        "id": row.id,
        "server_target_id": row.server_target_id,
        "origin": row.origin,
        "snapshot_hash": row.snapshot_hash,
        "snapshot": row.snapshot,
        "created_at": row.created_at,
    }


@router.get("/campaigns/{campaign_id}/website-site-snapshots")
async def list_site_snapshots(
    campaign_id: UUID, user: CurrentUser, session: SessionDependency
) -> list[dict[str, Any]]:
    service = WebsitePreparationService(session)
    await service.studio.require_campaign_access(user.id, campaign_id)
    rows = await session.scalars(
        select(WebsiteSiteSnapshot)
        .where(WebsiteSiteSnapshot.campaign_id == campaign_id)
        .order_by(WebsiteSiteSnapshot.created_at.desc())
        .limit(100)
    )
    return [site_response(row) for row in rows]


@router.post("/campaigns/{campaign_id}/website-site-snapshots/capture")
async def capture_site_snapshot(
    campaign_id: UUID, user: CurrentUser, session: SessionDependency
) -> dict[str, Any]:
    return site_response(await WebsitePreparationService(session).capture_site(user, campaign_id))


@router.get(
    "/campaigns/{campaign_id}/website-preparations", response_model=list[WebsitePreparationResponse]
)
async def list_preparations(
    campaign_id: UUID, user: CurrentUser, session: SessionDependency
) -> list[WebsitePreparationResponse]:
    service = WebsitePreparationService(session)
    await service.studio.require_campaign_access(user.id, campaign_id)
    rows = list(
        await session.scalars(
            select(WebsitePreparation)
            .where(WebsitePreparation.campaign_id == campaign_id)
            .order_by(WebsitePreparation.created_at.desc(), WebsitePreparation.id)
            .limit(100)
        )
    )
    return [await service.response(row) for row in rows]


@router.post(
    "/campaigns/{campaign_id}/website-preparations", response_model=WebsitePreparationResponse
)
async def create_preparation(
    campaign_id: UUID,
    payload: WebsitePreparationCreate,
    user: CurrentUser,
    session: SessionDependency,
) -> WebsitePreparationResponse:
    service = WebsitePreparationService(session)
    return await service.response(await service.create(user, campaign_id, payload))


@router.get("/website-preparations/{preparation_id}", response_model=WebsitePreparationResponse)
async def get_preparation(
    preparation_id: UUID, user: CurrentUser, session: SessionDependency
) -> WebsitePreparationResponse:
    service = WebsitePreparationService(session)
    return await service.response(await service.get(preparation_id, user))


@router.post(
    "/website-preparations/{preparation_id}/authorize", response_model=WebsitePreparationResponse
)
async def authorize_preparation(
    preparation_id: UUID,
    payload: WebsiteModelConsent,
    user: CurrentUser,
    session: SessionDependency,
) -> WebsitePreparationResponse:
    return await WebsitePreparationService(session).authorize(preparation_id, user, payload)


@router.post(
    "/website-preparations/{preparation_id}/approve", response_model=WebsitePreparationResponse
)
async def approve_preparation(
    preparation_id: UUID,
    payload: WebsitePreparationApprove,
    user: CurrentUser,
    session: SessionDependency,
) -> WebsitePreparationResponse:
    return await WebsitePreparationService(session).approve(preparation_id, user, payload)


@router.post(
    "/website-preparations/{preparation_id}/cancel", response_model=WebsitePreparationResponse
)
async def cancel_preparation(
    preparation_id: UUID, user: CurrentUser, session: SessionDependency
) -> WebsitePreparationResponse:
    return await WebsitePreparationService(session).cancel(preparation_id, user)


@router.post(
    "/website-preparations/{preparation_id}/rebind", response_model=WebsitePreparationResponse
)
async def rebind_preparation(
    preparation_id: UUID,
    payload: WebsitePreparationRebind,
    user: CurrentUser,
    session: SessionDependency,
) -> WebsitePreparationResponse:
    return await WebsitePreparationService(session).rebind(preparation_id, user, payload)
