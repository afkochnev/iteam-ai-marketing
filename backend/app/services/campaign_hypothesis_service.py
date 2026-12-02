from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.selectable import ScalarSelect

from app.core.errors import AppError
from app.models.campaign import Campaign, CampaignStatus
from app.models.hypothesis import HypothesisVersion, MarketingHypothesis
from app.models.hypothesis_lifecycle import (
    HypothesisEvent,
    HypothesisHead,
    HypothesisReviewStatus,
    HypothesisStatus,
)
from app.models.workspace import DEFAULT_WORKSPACE_ID, Workspace, WorkspaceMembership, WorkspaceRole
from app.schemas.hypothesis import (
    CampaignHypothesesResponse,
    CampaignHypothesisItem,
    HypothesisVersionResponse,
)


class CampaignHypothesisService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_for_campaign(
        self, user_id: UUID, campaign_id: UUID, *, limit: int, offset: int
    ) -> CampaignHypothesesResponse:
        workspace_id, as_of, role, campaign_status = await self._campaign_scope(
            user_id, campaign_id
        )
        can_edit = campaign_status is not CampaignStatus.ARCHIVED
        can_approve = can_edit and role in {
            WorkspaceRole.WORKSPACE_ADMIN,
            WorkspaceRole.MARKETING_MANAGER,
        }
        scope = (
            MarketingHypothesis.workspace_id == workspace_id,
            MarketingHypothesis.campaign_id == campaign_id,
        )
        total = await self.session.scalar(
            select(func.count()).select_from(MarketingHypothesis).where(*scope)
        )
        response = CampaignHypothesesResponse(
            items=[],
            total=total or 0,
            limit=limit,
            offset=offset,
            as_of=as_of,
            can_edit=can_edit,
            can_approve=can_approve,
        )
        if offset >= response.total:
            return response

        page = (
            select(MarketingHypothesis)
            .where(*scope)
            .order_by(MarketingHypothesis.created_at.desc(), MarketingHypothesis.id.desc())
            .limit(limit)
            .offset(offset)
            .subquery()
        )
        root = aliased(MarketingHypothesis, page)
        latest_draft_version_id = (
            select(HypothesisVersion.id)
            .where(
                HypothesisVersion.hypothesis_id == root.id,
                HypothesisVersion.workspace_id == workspace_id,
                HypothesisVersion.campaign_id == campaign_id,
            )
            .order_by(HypothesisVersion.version_number.desc())
            .limit(1)
            .correlate(root)
            .scalar_subquery()
        )
        rows = await self.session.execute(
            select(root, HypothesisVersion, HypothesisHead, self.review_query(HypothesisVersion.id))
            .select_from(root)
            .outerjoin(HypothesisVersion, HypothesisVersion.id == latest_draft_version_id)
            .outerjoin(HypothesisHead, HypothesisHead.hypothesis_id == root.id)
            .order_by(root.created_at.desc(), root.id.desc())
        )
        response.items = [
            CampaignHypothesisItem(
                id=hypothesis.id,
                created_at=hypothesis.created_at,
                latest_draft_version=HypothesisVersionResponse.model_validate(version).model_copy(
                    update={"review_status": HypothesisReviewStatus(review or "DRAFT")}
                )
                if version is not None
                else None,
                status=HypothesisStatus(head.status) if head else HypothesisStatus.DRAFT,
                revision=head.revision if head else 0,
                approved_version_id=head.approved_version_id if head else None,
                can_edit=can_edit and (head is None or head.status != "ARCHIVED"),
                can_approve=can_approve and (head is None or head.status != "ARCHIVED"),
            )
            for hypothesis, version, head, review in rows.tuples()
        ]
        return response

    async def get_version(
        self, user_id: UUID, campaign_id: UUID, hypothesis_id: UUID, version_number: int
    ) -> HypothesisVersionResponse:
        workspace_id, _, _role, _status = await self._campaign_scope(user_id, campaign_id)
        version = await self.session.scalar(
            select(HypothesisVersion).where(
                HypothesisVersion.workspace_id == workspace_id,
                HypothesisVersion.campaign_id == campaign_id,
                HypothesisVersion.hypothesis_id == hypothesis_id,
                HypothesisVersion.version_number == version_number,
            )
        )
        if version is None:
            raise AppError("HYPOTHESIS_VERSION_NOT_FOUND", "Версия гипотезы не найдена.", 404)
        review = await self.session.scalar(select(self.review_query(version.id)))
        return HypothesisVersionResponse.model_validate(version).model_copy(
            update={"review_status": HypothesisReviewStatus(review or "DRAFT")}
        )

    @staticmethod
    def review_query(version_id: UUID | InstrumentedAttribute[UUID]) -> ScalarSelect[str]:
        return (
            select(HypothesisEvent.event_type)
            .where(
                HypothesisEvent.version_id == version_id,
                HypothesisEvent.event_type.in_(("SUBMITTED", "APPROVED", "REJECTED")),
            )
            .order_by(HypothesisEvent.revision.desc())
            .limit(1)
            .correlate(HypothesisVersion)
            .scalar_subquery()
        )

    async def _campaign_scope(
        self, user_id: UUID, campaign_id: UUID
    ) -> tuple[UUID, datetime, WorkspaceRole, CampaignStatus]:
        result = await self.session.execute(
            select(Workspace.id, func.now(), WorkspaceMembership.role)
            .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
            .where(
                Workspace.id == DEFAULT_WORKSPACE_ID,
                Workspace.is_default.is_(True),
                Workspace.is_active.is_(True),
                WorkspaceMembership.user_id == user_id,
                WorkspaceMembership.is_active.is_(True),
                WorkspaceMembership.role.in_(
                    (WorkspaceRole.WORKSPACE_ADMIN, WorkspaceRole.MARKETING_MANAGER)
                ),
            )
        )
        scope = result.one_or_none()
        if scope is None:
            raise AppError("FORBIDDEN", "Недостаточно прав.", 403)
        # Existing campaigns are implicitly scoped to this sole legacy workspace.
        campaign_status = await self.session.scalar(
            select(Campaign.status).where(Campaign.id == campaign_id)
        )
        if campaign_status is None:
            raise AppError("CAMPAIGN_NOT_FOUND", "Кампания не найдена.", 404)
        workspace_id, as_of, role = scope
        return workspace_id, as_of, role, campaign_status
