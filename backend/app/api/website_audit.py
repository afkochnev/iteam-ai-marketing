from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.dependencies import CurrentSnapshotUser, ReadSnapshotSession
from app.schemas.website_audit import WebsiteAuditQuery, WebsiteAuditResponse
from app.services.website_audit_service import WebsiteAuditService

router = APIRouter(tags=["website-audit"])


@router.get("/campaigns/{campaign_id}/website-audit", response_model=WebsiteAuditResponse)
async def read_website_audit(
    campaign_id: UUID,
    criteria: Annotated[WebsiteAuditQuery, Query()],
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
) -> dict[str, Any]:
    """One read-only snapshot of retained facts. Never refreshes the remote source."""
    return await WebsiteAuditService(session).read(user.id, campaign_id, criteria)
