from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.api.dependencies import CurrentUser, SessionDependency
from app.core.config import settings
from app.core.errors import AppError
from app.core.runtime_telemetry import PROVIDER_METRICS_QUEUE
from app.models.publication import Publication, PublicationStatus
from app.schemas.publication import (
    PublicationCalendarItem,
    PublicationCreate,
    PublicationMetricsInput,
    PublicationMetricsResponse,
    PublicationMetricsSnapshotResponse,
    PublicationPlanContentCancelRequest,
    PublicationPlanContentRescheduleRequest,
    PublicationReconcileNotPublishedRequest,
    PublicationReconcilePublishedRequest,
    PublicationResponse,
    PublicationScheduleRequest,
)
from app.schemas.publication_channel_change import (
    ChannelChangeConfirm,
    ChannelChangePrepare,
    ChannelChangePrepared,
)
from app.schemas.publication_replanning import (
    ReplanningConfirmRequest,
    ReplanningConfirmResponse,
    ReplanningPreviewRequest,
    ReplanningPreviewResponse,
)
from app.services.activity_log_service import ActivityLogService
from app.services.metrics_service import MetricsService
from app.services.publication_channel_change import PublicationChannelChangeService
from app.services.publication_service import PublicationService

router = APIRouter(prefix="/publications", tags=["publications"])


@router.get("/delivery-status")
async def delivery_status(_user: CurrentUser) -> dict[str, str]:
    from app.workers.availability import queue_has_consumer

    available = await queue_has_consumer("publication")
    if available is False:
        return {
            "state": "WORKER_UNAVAILABLE",
            "message": (
                "Исполнитель отправки сейчас не отвечает. План сохранён. "
                "До назначенного времени администратору нужно проверить сервис отправки."
            ),
        }
    return {
        "state": "CHECK_UNAVAILABLE",
        "message": (
            "Проверка недоступна в полном объёме. "
            + (
                "Исполнитель отправки отвечает. "
                if available
                else "Нет ответа от сервиса отправки. "
            )
            + "Доступ к каналу и работа расписания этой проверкой не подтверждаются. "
            "План сохранён; повторно планировать публикацию не нужно."
        ),
    }


@router.get("/{publication_id}/channel-change", response_model=ChannelChangePrepared | None)
async def pending_channel_change(
    publication_id: UUID, _user: CurrentUser, session: SessionDependency
) -> ChannelChangePrepared | None:
    return await PublicationChannelChangeService(session).pending(publication_id)


@router.post("/{publication_id}/channel-change/prepare", response_model=ChannelChangePrepared)
async def prepare_channel_change(
    publication_id: UUID,
    payload: ChannelChangePrepare,
    user: CurrentUser,
    session: SessionDependency,
) -> ChannelChangePrepared:
    return await PublicationChannelChangeService(session).prepare(publication_id, payload, user)


@router.post("/{publication_id}/channel-change/confirm")
async def confirm_channel_change(
    publication_id: UUID,
    payload: ChannelChangeConfirm,
    user: CurrentUser,
    session: SessionDependency,
) -> dict[str, UUID]:
    return {
        "publication_id": await PublicationChannelChangeService(session).confirm(
            publication_id, payload, user
        )
    }


@router.post("/campaign/{campaign_id}/replanning-confirm", response_model=ReplanningConfirmResponse)
async def replanning_confirm(
    campaign_id: UUID,
    payload: ReplanningConfirmRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> ReplanningConfirmResponse:
    from app.services.publication_replanning_confirmation import confirm_replanning

    return await confirm_replanning(session, campaign_id, payload, user)


@router.post("/campaign/{campaign_id}/replanning-preview")
async def replanning_preview(
    campaign_id: UUID,
    payload: "ReplanningPreviewRequest",
    _user: CurrentUser,
    session: SessionDependency,
) -> "ReplanningPreviewResponse":
    from datetime import UTC

    from sqlalchemy import select

    from app.models.campaign import Campaign, CampaignStatus
    from app.models.content import ContentItem, ContentStatus
    from app.services.publication_replanning import ScheduleSnapshot, preview_replanning

    campaign = await session.get(Campaign, campaign_id)
    if campaign is None or campaign.status is CampaignStatus.ARCHIVED:
        raise AppError("CAMPAIGN_NOT_ACTIVE", "Выберите действующую кампанию.", 409)
    rows = (
        await session.execute(
            select(Publication, ContentItem)
            .join(ContentItem, ContentItem.id == Publication.content_item_id)
            .where(Publication.campaign_id == campaign_id)
        )
    ).all()
    snapshots = [
        ScheduleSnapshot(
            publication_id=row.id,
            content_version_id=row.content_version_id,
            channel=row.channel.value,
            status=row.status.value,
            scheduled_at=row.scheduled_at,
            updated_at=row.updated_at,
            blocked=(
                row.execution_token is not None
                or content.status is not ContentStatus.APPROVED
                or row.failure_code
                in {"VK_RECONCILIATION_REQUIRED", "TELEGRAM_RECONCILIATION_REQUIRED"}
            ),
        )
        for row, content in rows
    ]
    ids = {row.publication_id for row in snapshots}
    if any(change.publication_id not in ids for change in payload.changes):
        raise AppError("PUBLICATION_NOT_FOUND", "Публикация не найдена в этой кампании.", 404)
    return preview_replanning(payload, snapshots, now=datetime.now(UTC))


@router.post("", response_model=PublicationResponse, status_code=status.HTTP_201_CREATED)
async def create_publication(
    payload: PublicationCreate, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    return await PublicationService(session).create(payload, user)


@router.post(
    "/plan-content/{content_id}/schedule",
    response_model=PublicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def schedule_plan_content(
    content_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    return await PublicationService(session).schedule_content(content_id, user)


@router.post(
    "/plan-content/{content_id}/cancel",
    response_model=PublicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def cancel_overdue_plan_content(
    content_id: UUID,
    payload: PublicationPlanContentCancelRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationResponse:
    return await PublicationService(session).cancel_overdue_plan_content(
        content_id, user, reason=payload.reason
    )


@router.post(
    "/plan-content/{content_id}/reschedule",
    response_model=PublicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def reschedule_overdue_plan_content(
    content_id: UUID,
    payload: PublicationPlanContentRescheduleRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationResponse:
    return await PublicationService(session).reschedule_overdue_plan_content(
        content_id,
        payload.scheduled_at,
        user,
        reason=payload.reason,
    )


@router.get("/campaign/{campaign_id}", response_model=list[PublicationResponse])
async def list_campaign_publications(
    campaign_id: UUID, _user: CurrentUser, session: SessionDependency
) -> list[PublicationResponse]:
    return await PublicationService(session).list_campaign(campaign_id)


@router.get("/campaign/{campaign_id}/calendar", response_model=list[PublicationCalendarItem])
async def campaign_publication_calendar(
    campaign_id: UUID,
    _user: CurrentUser,
    session: SessionDependency,
    from_at: Annotated[datetime, Query(alias="from")],
    to_at: Annotated[datetime, Query(alias="to")],
) -> list[PublicationCalendarItem]:
    return await PublicationService(session).calendar(campaign_id, from_at, to_at)


@router.get("/{publication_id}", response_model=PublicationResponse)
async def get_publication(
    publication_id: UUID, _user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    return await PublicationService(session).get(publication_id)


@router.post("/{publication_id}/approve", response_model=PublicationResponse)
async def approve_publication(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    return await PublicationService(session).approve(publication_id, user)


@router.post("/{publication_id}/schedule", response_model=PublicationResponse)
async def schedule_publication(
    publication_id: UUID,
    payload: PublicationScheduleRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationResponse:
    return await PublicationService(session).schedule(publication_id, payload.scheduled_at, user)


@router.post("/{publication_id}/replan", response_model=PublicationResponse)
async def replan_publication(
    publication_id: UUID,
    payload: PublicationScheduleRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationResponse:
    return await PublicationService(session).replan(publication_id, payload.scheduled_at, user)


@router.post("/{publication_id}/cancel", response_model=PublicationResponse)
async def cancel_publication(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    return await PublicationService(session).cancel(publication_id, user)


@router.post(
    "/{publication_id}/replace-scheduled-version",
    response_model=PublicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def replace_scheduled_publication_version(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    return await PublicationService(session).replace_scheduled_version(publication_id, user)


@router.post(
    "/{publication_id}/publish-now",
    response_model=PublicationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def publish_now(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    publication = await PublicationService(session).claim_for_publish(publication_id, user)
    row = await session.get(Publication, publication.id)
    if row is None or row.execution_token is None:
        raise AppError(
            "PUBLICATION_CLAIM_INVALID", "Не удалось подтвердить владение попыткой.", 409
        )
    if publication.channel.value == "VK":
        from app.workers.vk_worker import publish_vk_publication

        publish_vk_publication.apply_async(
            args=[str(publication.id), row.execution_token], queue="publication"
        )
    else:
        from app.workers.telegram_worker import publish_telegram_publication

        publish_telegram_publication.apply_async(
            args=[str(publication.id), row.execution_token], queue="publication"
        )
    return publication


@router.post(
    "/{publication_id}/canary-retry",
    response_model=PublicationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_exact_vk_canary(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    publication = await PublicationService(session).claim_canary_retry(publication_id, user)
    row = await session.get(Publication, publication.id)
    if row is None or row.execution_token is None:
        raise AppError(
            "PUBLICATION_CLAIM_INVALID", "Не удалось подтвердить владение попыткой.", 409
        )
    from app.workers.vk_worker import publish_vk_publication

    # A queue failure leaves the durable claim consumed; never resubmit blindly.
    publish_vk_publication.apply_async(
        args=[str(publication.id), row.execution_token], queue="publication"
    )
    return publication


@router.post(
    "/{publication_id}/canary-retry-v2",
    response_model=PublicationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_exact_vk_canary_v2(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    publication = await PublicationService(session).claim_canary_retry(
        publication_id, user, new_authorization=True
    )
    row = await session.get(Publication, publication.id)
    if row is None or row.execution_token is None:
        raise AppError(
            "PUBLICATION_CLAIM_INVALID", "Не удалось подтвердить владение попыткой.", 409
        )
    from app.workers.vk_worker import publish_vk_publication

    # A queue failure leaves the durable claim consumed; never resubmit blindly.
    publish_vk_publication.apply_async(
        args=[str(publication.id), row.execution_token], queue="publication"
    )
    return publication


@router.post(
    "/{publication_id}/retry",
    response_model=PublicationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_publication(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    service = PublicationService(session)
    publication = await service._locked(publication_id)
    if publication.status is not PublicationStatus.FAILED or publication.failure_code not in {
        "TELEGRAM_RATE_LIMIT",
        "TELEGRAM_PROVIDER_TIMEOUT",
        "TELEGRAM_PROVIDER_ERROR",
        "VK_RATE_LIMIT",
        "VK_PROVIDER_ERROR",
        "PUBLICATION_RECONCILED_NOT_PUBLISHED",
    }:
        raise AppError(
            "PUBLICATION_NOT_RETRYABLE", "Публикацию нельзя повторить автоматически.", 409
        )
    if publication.retry_count >= settings.publication_max_retries:
        raise AppError("PUBLICATION_RETRY_EXHAUSTED", "Лимит повторных публикаций исчерпан.", 409)
    if (publication.channel.value == "TELEGRAM" and not settings.telegram_publishing_enabled) or (
        publication.channel.value == "VK" and not settings.vk_publishing_enabled
    ):
        raise AppError("PUBLICATION_PROVIDER_DISABLED", "Провайдер публикации отключён.", 409)
    if await service.has_canary_retry(publication_id):
        raise AppError("VK_CANARY_RETRY_CONSUMED", "Однократная canary уже запрошена.", 409)
    previous_failure = publication.failure_code
    publication.status = PublicationStatus.APPROVED
    publication.execution_token = None
    publication.failure_code = None
    publication.failure_message = None
    await ActivityLogService(session).record(
        "PUBLICATION_RETRY_SCHEDULED",
        operation_key=f"publication-retry:{publication.id}:{publication.retry_count + 1}",
        campaign_id=publication.campaign_id,
        user_id=user.id,
        content_item_id=publication.content_item_id,
        metadata={"publication_id": str(publication.id), "failure_code": previous_failure},
    )
    await session.commit()
    claimed = await service.claim_for_publish(publication_id, user)
    row = await session.get(Publication, claimed.id)
    if row is None or row.execution_token is None:
        raise AppError(
            "PUBLICATION_CLAIM_INVALID", "Не удалось подтвердить владение попыткой.", 409
        )
    if claimed.channel.value == "VK":
        from app.workers.vk_worker import publish_vk_publication

        publish_vk_publication.apply_async(
            args=[str(claimed.id), row.execution_token], queue="publication"
        )
    else:
        from app.workers.telegram_worker import publish_telegram_publication

        publish_telegram_publication.apply_async(
            args=[str(claimed.id), row.execution_token], queue="publication"
        )
    return claimed


@router.post(
    "/{publication_id}/reconcile/published",
    response_model=PublicationResponse,
)
async def reconcile_published(
    publication_id: UUID,
    payload: PublicationReconcilePublishedRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationResponse:
    return await PublicationService(session).reconcile_published(
        publication_id,
        user,
        external_id=payload.external_id,
        external_url=payload.external_url,
        published_at=payload.published_at,
        note=payload.note,
    )


@router.post(
    "/{publication_id}/reconcile/not-published",
    response_model=PublicationResponse,
)
async def reconcile_not_published(
    publication_id: UUID,
    payload: PublicationReconcileNotPublishedRequest,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationResponse:
    return await PublicationService(session).reconcile_not_published(
        publication_id, user, note=payload.note
    )


@router.post(
    "/{publication_id}/recover-stuck",
    response_model=PublicationResponse,
)
async def recover_stuck_publication(
    publication_id: UUID, user: CurrentUser, session: SessionDependency
) -> PublicationResponse:
    publication = await PublicationService(session).recover_one_stuck(publication_id)
    return await PublicationService(session)._response(publication)


@router.get("/{publication_id}/metrics", response_model=PublicationMetricsResponse)
async def publication_metrics(
    publication_id: UUID, _user: CurrentUser, session: SessionDependency
) -> PublicationMetricsResponse:
    return PublicationMetricsResponse.model_validate(
        await MetricsService(session).publication_metrics(publication_id)
    )


@router.post(
    "/{publication_id}/metrics",
    response_model=PublicationMetricsSnapshotResponse,
    status_code=status.HTTP_201_CREATED,
)
async def record_publication_metrics(
    publication_id: UUID,
    payload: PublicationMetricsInput,
    user: CurrentUser,
    session: SessionDependency,
) -> PublicationMetricsSnapshotResponse:
    values = payload.model_dump(exclude={"observed_at", "note"})
    return PublicationMetricsSnapshotResponse.model_validate(
        await MetricsService(session).record_manual(
            publication_id, user, observed_at=payload.observed_at, values=values, note=payload.note
        )
    )


@router.post(
    "/{publication_id}/metrics/sync",
    response_model=PublicationMetricsResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_publication_metrics(
    publication_id: UUID, _user: CurrentUser, session: SessionDependency
) -> PublicationMetricsResponse:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise AppError("PUBLICATION_NOT_FOUND", "Публикация не найдена.", 404)
    if publication.status is not PublicationStatus.PUBLISHED:
        raise AppError(
            "METRICS_PUBLICATION_NOT_PUBLISHED",
            "Метрики доступны только для опубликованного контента.",
            409,
        )
    from app.workers.metrics_worker import sync_publication_metrics as task

    task.apply_async(args=[str(publication_id)], queue=PROVIDER_METRICS_QUEUE)
    return PublicationMetricsResponse.model_validate(
        await MetricsService(session).publication_metrics(publication_id)
    )
