from uuid import UUID

from fastapi import APIRouter

from app.api.dependencies import CurrentUser, SessionDependency
from app.schemas.experiment import (
    ExperimentApproveRequest,
    ExperimentCreate,
    ExperimentEvaluationPlanCreate,
    ExperimentResponse,
)
from app.services.experiment_service import ExperimentService
from app.services.hypothesis_lifecycle_service import HypothesisLifecycleService

router = APIRouter(tags=["experiments"])


@router.get("/campaigns/{campaign_id}/experiments", response_model=list[ExperimentResponse])
async def list_experiments(
    campaign_id: UUID, user: CurrentUser, session: SessionDependency
) -> list[ExperimentResponse]:
    rows = await ExperimentService(session).list_for_campaign(campaign_id)
    if any(row.hypothesis_version_id is not None for row in rows):
        await HypothesisLifecycleService(session).read._campaign_scope(user.id, campaign_id)
    return rows


@router.post("/campaigns/{campaign_id}/experiments", response_model=ExperimentResponse)
async def create_experiment(
    campaign_id: UUID, payload: ExperimentCreate, user: CurrentUser, session: SessionDependency
) -> ExperimentResponse:
    return await ExperimentService(session).create_from_action(campaign_id, user, payload)


@router.get("/experiments/{experiment_id}", response_model=ExperimentResponse)
async def get_experiment(
    experiment_id: UUID, user: CurrentUser, session: SessionDependency
) -> ExperimentResponse:
    service = ExperimentService(session)
    row = await service.get(experiment_id)
    response = await service.response(row)
    await HypothesisLifecycleService(session).authorize_bound_experiment(row, user)
    return response


@router.post("/experiments/{experiment_id}/approve", response_model=ExperimentResponse)
async def approve_experiment(
    experiment_id: UUID,
    user: CurrentUser,
    session: SessionDependency,
    payload: ExperimentApproveRequest | None = None,
) -> ExperimentResponse:
    return await ExperimentService(session).approve(experiment_id, user, payload)


@router.post("/experiments/{experiment_id}/evaluation-plans", response_model=ExperimentResponse)
async def create_evaluation_plan(
    experiment_id: UUID,
    payload: ExperimentEvaluationPlanCreate,
    user: CurrentUser,
    session: SessionDependency,
) -> ExperimentResponse:
    return await ExperimentService(session).create_evaluation_plan(experiment_id, user, payload)


@router.post("/experiments/{experiment_id}/cancel", response_model=ExperimentResponse)
async def cancel_experiment(
    experiment_id: UUID, user: CurrentUser, session: SessionDependency
) -> ExperimentResponse:
    return await ExperimentService(session).cancel(experiment_id, user)
