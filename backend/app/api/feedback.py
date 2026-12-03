from uuid import UUID

from fastapi import APIRouter, status

from app.api.dependencies import CurrentUser, SessionDependency
from app.core.errors import AppError
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.schemas.feedback import (
    AnalysisReanalysisRequest,
    FeedbackAnalysisResponse,
    FeedbackCreate,
    FeedbackResponse,
)
from app.services.feedback_service import FeedbackService

router = APIRouter(tags=["feedback"])


@router.post(
    "/campaigns/{campaign_id}/feedback",
    response_model=FeedbackResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_feedback(
    campaign_id: UUID,
    payload: FeedbackCreate,
    user: CurrentUser,
    session: SessionDependency,
) -> FeedbackResponse:
    row = await FeedbackService(session).create_feedback(campaign_id, user, payload.model_dump())
    return FeedbackResponse.model_validate(row)


@router.get("/campaigns/{campaign_id}/feedback", response_model=list[FeedbackResponse])
async def list_feedback(
    campaign_id: UUID, _user: CurrentUser, session: SessionDependency
) -> list[FeedbackResponse]:
    return [
        FeedbackResponse.model_validate(row)
        for row in await FeedbackService(session).list_feedback(campaign_id)
    ]


@router.post(
    "/campaigns/{campaign_id}/performance-analysis",
    response_model=FeedbackAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@router.post(
    "/campaigns/{campaign_id}/feedback-analysis",
    response_model=FeedbackAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_feedback_analysis(
    campaign_id: UUID, _user: CurrentUser, session: SessionDependency
) -> FeedbackAnalysisResponse:
    row = await FeedbackService(session).prepare_analysis(
        campaign_id, requested_by_user_id=_user.id
    )
    assert row is not None
    return await FeedbackService(session).response(row)


@router.get(
    "/campaigns/{campaign_id}/performance-analysis", response_model=list[FeedbackAnalysisResponse]
)
@router.get(
    "/campaigns/{campaign_id}/feedback-analysis",
    response_model=list[FeedbackAnalysisResponse],
)
async def list_feedback_analysis(
    campaign_id: UUID, _user: CurrentUser, session: SessionDependency
) -> list[FeedbackAnalysisResponse]:
    service = FeedbackService(session)
    rows = await service.list_analyses(campaign_id)
    current = await service._input_snapshot(campaign_id) if rows else None
    return [await service.response(row, current=current) for row in rows]


@router.get("/feedback-analysis/{analysis_id}", response_model=FeedbackAnalysisResponse)
async def get_feedback_analysis(
    analysis_id: UUID, _user: CurrentUser, session: SessionDependency
) -> FeedbackAnalysisResponse:
    row = await session.get(MarketingFeedbackAnalysis, analysis_id)
    if row is None:
        raise AppError("FEEDBACK_ANALYSIS_NOT_FOUND", "Анализ не найден.", 404)
    return await FeedbackService(session).response(row)


async def _review(
    analysis_id: UUID,
    user: CurrentUser,
    session: SessionDependency,
    decision: FeedbackAnalysisStatus,
) -> FeedbackAnalysisResponse:
    row = await FeedbackService(session).review(analysis_id, user, decision)
    return await FeedbackService(session).response(row)


@router.post("/feedback-analysis/{analysis_id}/accept", response_model=FeedbackAnalysisResponse)
async def accept_feedback_analysis(
    analysis_id: UUID, user: CurrentUser, session: SessionDependency
) -> FeedbackAnalysisResponse:
    return await _review(analysis_id, user, session, FeedbackAnalysisStatus.ACCEPTED)


@router.post("/feedback-analysis/{analysis_id}/reject", response_model=FeedbackAnalysisResponse)
async def reject_feedback_analysis(
    analysis_id: UUID, user: CurrentUser, session: SessionDependency
) -> FeedbackAnalysisResponse:
    return await _review(analysis_id, user, session, FeedbackAnalysisStatus.REJECTED)


@router.post(
    "/performance-analysis/{analysis_id}/retry",
    response_model=FeedbackAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@router.post(
    "/feedback-analysis/{analysis_id}/retry",
    response_model=FeedbackAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_feedback_analysis(
    analysis_id: UUID, _user: CurrentUser, session: SessionDependency
) -> FeedbackAnalysisResponse:
    service = FeedbackService(session)
    return await service.response(await service.retry_analysis(analysis_id))


@router.post(
    "/performance-analysis/{analysis_id}/reanalyze",
    response_model=FeedbackAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@router.post(
    "/feedback-analysis/{analysis_id}/reanalyze",
    response_model=FeedbackAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reanalyze_feedback_analysis(
    analysis_id: UUID,
    payload: AnalysisReanalysisRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> FeedbackAnalysisResponse:
    service = FeedbackService(session)
    row = await service.reanalyze(
        analysis_id,
        user.id,
        expected_context_digest=payload.expected_context_digest,
        expected_evidence_fingerprint=payload.expected_evidence_fingerprint,
        authorize_model_requests=payload.authorize_model_requests,
        max_model_requests=payload.max_model_requests,
    )
    return await service.response(row)
