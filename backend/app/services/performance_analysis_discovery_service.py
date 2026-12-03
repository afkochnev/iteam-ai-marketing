from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import String, cast, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import settings
from app.core.errors import AppError
from app.models.campaign import Campaign, CampaignStatus
from app.models.marketing_experiment import ExperimentStatus, MarketingExperiment
from app.models.marketing_feedback import (
    AnalysisTriggerSource,
    FeedbackAnalysisStatus,
    MarketingFeedback,
    MarketingFeedbackAnalysis,
)
from app.models.publication import Publication, PublicationStatus
from app.models.publication_metrics import PublicationMetricsSnapshot
from app.models.task import Task, TaskStatus
from app.services.feedback_service import FeedbackService


class PerformanceAnalysisDiscoveryService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def discover(
        self, *, limit: int = 20, campaign_ids: tuple[UUID, ...] | None = None
    ) -> list[UUID]:
        if limit <= 0:
            return []
        limit = min(limit, 100)
        latest = (
            select(func.max(MarketingFeedbackAnalysis.created_at))
            .where(MarketingFeedbackAnalysis.campaign_id == Campaign.id)
            .correlate(Campaign)
            .scalar_subquery()
        )
        active = (
            select(MarketingFeedbackAnalysis.id)
            .join(Task, Task.id == MarketingFeedbackAnalysis.task_id)
            .where(
                MarketingFeedbackAnalysis.campaign_id == Campaign.id,
                MarketingFeedbackAnalysis.status == FeedbackAnalysisStatus.DRAFT,
                MarketingFeedbackAnalysis.generated_at.is_(None),
                MarketingFeedbackAnalysis.task_id.is_not(None),
                MarketingFeedbackAnalysis.evidence_fingerprint.is_not(None),
                Task.status.not_in([TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED]),
            )
            .exists()
        )
        previous_snapshot = (
            select(MarketingFeedbackAnalysis.input_snapshot)
            .where(MarketingFeedbackAnalysis.campaign_id == Campaign.id)
            .order_by(
                MarketingFeedbackAnalysis.created_at.desc(), MarketingFeedbackAnalysis.id.desc()
            )
            .correlate(Campaign)
            .limit(1)
            .scalar_subquery()
        )
        newer = aliased(PublicationMetricsSnapshot)
        has_newer = (
            select(newer.id)
            .where(
                newer.publication_id == PublicationMetricsSnapshot.publication_id,
                tuple_(newer.observed_at, newer.created_at, newer.id)
                > tuple_(
                    PublicationMetricsSnapshot.observed_at,
                    PublicationMetricsSnapshot.created_at,
                    PublicationMetricsSnapshot.id,
                ),
            )
            .correlate(PublicationMetricsSnapshot)
            .exists()
        )
        metrics = (
            select(PublicationMetricsSnapshot.id)
            .join(Publication, Publication.id == PublicationMetricsSnapshot.publication_id)
            .where(
                Publication.campaign_id == Campaign.id,
                Publication.status == PublicationStatus.PUBLISHED,
                ~has_newer,
                or_(
                    previous_snapshot.is_(None),
                    ~func.coalesce(
                        func.nullif(
                            previous_snapshot["publication_metrics_snapshot_ids"],
                            literal(None, type_=JSONB),
                        ),
                        previous_snapshot["metrics_snapshot_ids"],
                        literal([], type_=JSONB),
                    ).contains(func.jsonb_build_array(cast(PublicationMetricsSnapshot.id, String))),
                ),
            )
            .correlate(Campaign)
            .exists()
        )
        feedback = (
            select(MarketingFeedback.id)
            .where(
                MarketingFeedback.campaign_id == Campaign.id,
                or_(
                    previous_snapshot.is_(None),
                    ~func.coalesce(
                        func.nullif(
                            previous_snapshot["marketing_feedback_ids"], literal(None, type_=JSONB)
                        ),
                        previous_snapshot["feedback_ids"],
                        literal([], type_=JSONB),
                    ).contains(func.jsonb_build_array(cast(MarketingFeedback.id, String))),
                ),
            )
            .correlate(Campaign)
            .exists()
        )
        experiments = (
            select(MarketingExperiment.id)
            .where(
                MarketingExperiment.campaign_id == Campaign.id,
                MarketingExperiment.status == ExperimentStatus.COMPLETED,
                or_(
                    previous_snapshot.is_(None),
                    ~func.coalesce(
                        func.nullif(
                            previous_snapshot["completed_experiment_ids"],
                            literal(None, type_=JSONB),
                        ),
                        literal([], type_=JSONB),
                    ).contains(func.jsonb_build_array(cast(MarketingExperiment.id, String))),
                ),
            )
            .correlate(Campaign)
            .exists()
        )
        cutoff = datetime.now(UTC) - timedelta(hours=settings.optimization_analysis_cooldown_hours)
        # Compare evidence identity, not created_at: a transaction may commit late.
        # Unchanged campaigns do not occupy the bounded discovery batch.
        ids = list(
            await self.session.scalars(
                select(Campaign.id)
                .where(
                    Campaign.status != CampaignStatus.ARCHIVED,
                    ~active,
                    or_(latest.is_(None), latest <= cutoff),
                    or_(metrics, feedback, experiments),
                    *([Campaign.id.in_(campaign_ids)] if campaign_ids is not None else []),
                )
                .order_by(latest.asc().nullsfirst(), Campaign.id)
                .limit(limit)
            )
        )
        await self.session.commit()
        created = []
        for campaign_id in ids:
            try:
                service = FeedbackService(self.session)
                row = await service.prepare_analysis(
                    campaign_id, AnalysisTriggerSource.AUTOMATIC, automatic=True
                )
                if row is not None and service.prepared_new:
                    created.append(row.id)
            except AppError:
                await self.session.rollback()
        return created
