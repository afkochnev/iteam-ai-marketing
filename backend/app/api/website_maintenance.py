from typing import Any
from uuid import UUID

from fastapi import APIRouter

from app.api.dependencies import (
    CurrentSnapshotUser,
    CurrentUser,
    ReadSnapshotSession,
    SessionDependency,
)
from app.schemas.website_maintenance import (
    WebsiteObservationCapture,
    WebsiteProposalIdentity,
    WebsiteRevisionProposalApprove,
    WebsiteRevisionProposalCreate,
    WebsiteRevisionProposalExecute,
)
from app.services.website_maintenance_service import WebsiteMaintenanceService

router = APIRouter(tags=["website-maintenance"])


@router.get("/campaigns/{campaign_id}/website-maintenance")
async def list_maintenance(
    campaign_id: UUID,
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
    placement_id: UUID | None = None,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).listing(user.id, campaign_id, placement_id)


@router.post("/campaigns/{campaign_id}/website-observations/capture")
async def capture_observation(
    campaign_id: UUID,
    payload: WebsiteObservationCapture,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).capture(user.id, campaign_id, payload)


@router.post("/campaigns/{campaign_id}/website-revision-proposals")
async def create_proposal(
    campaign_id: UUID,
    payload: WebsiteRevisionProposalCreate,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).create(user.id, campaign_id, payload)


@router.get("/website-revision-proposals/{proposal_id}")
async def read_proposal(
    proposal_id: UUID, user: CurrentSnapshotUser, session: ReadSnapshotSession
) -> dict[str, Any]:
    service = WebsiteMaintenanceService(session)
    return await service.proposal_response(await service.proposal(proposal_id, user.id))


@router.post("/website-revision-proposals/{proposal_id}/approve")
async def approve_proposal(
    proposal_id: UUID,
    payload: WebsiteRevisionProposalApprove,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).approve(user.id, proposal_id, payload)


@router.post("/website-revision-proposals/{proposal_id}/execute")
async def execute_proposal(
    proposal_id: UUID,
    payload: WebsiteRevisionProposalExecute,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).execute(user.id, proposal_id, payload)


@router.post("/website-revision-proposals/{proposal_id}/cancel")
async def cancel_proposal(
    proposal_id: UUID,
    payload: WebsiteProposalIdentity,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).cancel(user.id, proposal_id, payload)


@router.post("/website-revision-proposals/{proposal_id}/reconcile")
async def reconcile_proposal(
    proposal_id: UUID,
    payload: WebsiteProposalIdentity,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, Any]:
    return await WebsiteMaintenanceService(session).reconcile(user.id, proposal_id, payload)
