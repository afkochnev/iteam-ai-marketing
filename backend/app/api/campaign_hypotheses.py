from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query

from app.api.dependencies import (
    CurrentSnapshotUser,
    CurrentUser,
    ReadSnapshotSession,
    SessionDependency,
)
from app.schemas.hypothesis import (
    CampaignHypothesesResponse,
    HypothesisCommand,
    HypothesisCreate,
    HypothesisDecisionCreate,
    HypothesisDetail,
    HypothesisExperimentLink,
    HypothesisStatusCommand,
    HypothesisVersionCreate,
    HypothesisVersionResponse,
)
from app.services.campaign_hypothesis_service import CampaignHypothesisService
from app.services.hypothesis_lifecycle_service import HypothesisLifecycleService

router = APIRouter(prefix="/campaigns/{campaign_id}/hypotheses", tags=["campaign-hypotheses"])


@router.get("", response_model=CampaignHypothesesResponse)
async def list_campaign_hypotheses(
    campaign_id: UUID,
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CampaignHypothesesResponse:
    return await CampaignHypothesisService(session).list_for_campaign(
        user.id, campaign_id, limit=limit, offset=offset
    )


@router.get("/{hypothesis_id}/versions/{version_number}", response_model=HypothesisVersionResponse)
async def get_campaign_hypothesis_version(
    campaign_id: UUID,
    hypothesis_id: UUID,
    version_number: Annotated[int, Path(ge=1, le=2_147_483_647)],
    user: CurrentSnapshotUser,
    session: ReadSnapshotSession,
) -> HypothesisVersionResponse:
    return await CampaignHypothesisService(session).get_version(
        user.id, campaign_id, hypothesis_id, version_number
    )


@router.post("", response_model=HypothesisDetail, status_code=201)
async def create_hypothesis(
    campaign_id: UUID, payload: HypothesisCreate, user: CurrentUser, session: SessionDependency
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).create(campaign_id, user, payload)


@router.get("/{hypothesis_id}", response_model=HypothesisDetail)
async def get_hypothesis(
    campaign_id: UUID, hypothesis_id: UUID, user: CurrentSnapshotUser, session: ReadSnapshotSession
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).detail(user.id, campaign_id, hypothesis_id)


@router.post("/{hypothesis_id}/versions", response_model=HypothesisDetail, status_code=201)
async def create_hypothesis_version(
    campaign_id: UUID,
    hypothesis_id: UUID,
    payload: HypothesisVersionCreate,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).create_version(
        campaign_id, hypothesis_id, user, payload
    )


@router.post("/{hypothesis_id}/versions/{version_number}/submit", response_model=HypothesisDetail)
async def submit_hypothesis_version(
    campaign_id: UUID,
    hypothesis_id: UUID,
    version_number: Annotated[int, Path(ge=1, le=2_147_483_647)],
    payload: HypothesisCommand,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).review(
        campaign_id, hypothesis_id, version_number, user, "SUBMITTED", payload
    )


@router.post("/{hypothesis_id}/versions/{version_number}/approve", response_model=HypothesisDetail)
async def approve_hypothesis_version(
    campaign_id: UUID,
    hypothesis_id: UUID,
    version_number: Annotated[int, Path(ge=1, le=2_147_483_647)],
    payload: HypothesisCommand,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).review(
        campaign_id, hypothesis_id, version_number, user, "APPROVED", payload
    )


@router.post("/{hypothesis_id}/versions/{version_number}/reject", response_model=HypothesisDetail)
async def reject_hypothesis_version(
    campaign_id: UUID,
    hypothesis_id: UUID,
    version_number: Annotated[int, Path(ge=1, le=2_147_483_647)],
    payload: HypothesisCommand,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).review(
        campaign_id, hypothesis_id, version_number, user, "REJECTED", payload
    )


@router.post("/{hypothesis_id}/status", response_model=HypothesisDetail)
async def change_hypothesis_status(
    campaign_id: UUID,
    hypothesis_id: UUID,
    payload: HypothesisStatusCommand,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).set_status(
        campaign_id, hypothesis_id, user, payload
    )


@router.post("/{hypothesis_id}/decisions", response_model=HypothesisDetail, status_code=201)
async def record_hypothesis_decision(
    campaign_id: UUID,
    hypothesis_id: UUID,
    payload: HypothesisDecisionCreate,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).record_decision(
        campaign_id, hypothesis_id, user, payload
    )


@router.post("/{hypothesis_id}/experiments", response_model=HypothesisDetail, status_code=201)
async def link_hypothesis_experiment(
    campaign_id: UUID,
    hypothesis_id: UUID,
    payload: HypothesisExperimentLink,
    user: CurrentUser,
    session: SessionDependency,
) -> HypothesisDetail:
    return await HypothesisLifecycleService(session).link_experiment(
        campaign_id, hypothesis_id, user, payload
    )
