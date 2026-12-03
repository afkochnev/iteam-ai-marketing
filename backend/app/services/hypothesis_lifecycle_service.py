"""Human hypothesis commands; these never enqueue work or apply recommendations."""

from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.campaign import Campaign, CampaignStatus
from app.models.hypothesis import HypothesisVersion, MarketingHypothesis
from app.models.hypothesis_lifecycle import (
    HypothesisAnalysisSource,
    HypothesisDecision,
    HypothesisDecisionAnalysis,
    HypothesisDecisionExperiment,
    HypothesisDecisionResult,
    HypothesisEvent,
    HypothesisExperiment,
    HypothesisHead,
    HypothesisReviewStatus,
    HypothesisStatus,
)
from app.models.marketing_experiment import ExperimentStatus, MarketingExperiment
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.user import User
from app.models.workspace import WorkspaceRole
from app.schemas.hypothesis import (
    HypothesisCommand,
    HypothesisCreate,
    HypothesisDecisionCreate,
    HypothesisDecisionResponse,
    HypothesisDetail,
    HypothesisEventResponse,
    HypothesisExperimentLink,
    HypothesisExperimentResponse,
    HypothesisSnapshot,
    HypothesisSourceAnalysisResponse,
    HypothesisStatusCommand,
    HypothesisVersionCreate,
    HypothesisVersionResponse,
)
from app.services.activity_log_service import ActivityLogService
from app.services.campaign_hypothesis_service import CampaignHypothesisService


class HypothesisLifecycleService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.read = CampaignHypothesisService(session)

    @staticmethod
    def _typed_snapshot(version: HypothesisVersion) -> HypothesisSnapshot:
        try:
            return HypothesisSnapshot.model_validate(version.snapshot)
        except ValidationError:
            raise AppError(
                "HYPOTHESIS_FORMULATION_INCOMPLETE",
                "Историческая формулировка неполна. Создайте полную новую версию; "
                "исходная история сохранится.",
                422,
                {"version_id": str(version.id)},
            ) from None

    async def _authorize(self, user: User, campaign_id: UUID, *, approve: bool = False) -> UUID:
        workspace_id, _, role, _status = await self.read._campaign_scope(user.id, campaign_id)
        if not user.is_active or role not in {
            WorkspaceRole.WORKSPACE_ADMIN,
            WorkspaceRole.MARKETING_MANAGER,
        }:
            raise AppError("FORBIDDEN", "Недостаточно прав для согласования гипотезы.", 403)
        campaign = await self.session.get(
            Campaign, campaign_id, with_for_update=True, populate_existing=True
        )
        if campaign is None or campaign.status is CampaignStatus.ARCHIVED:
            raise AppError(
                "CAMPAIGN_ARCHIVED", "Архивная кампания доступна только для чтения.", 409
            )
        # A normal command may have waited for a Campaign lock. Re-check the
        # membership and user after that wait, not from its earlier read/cache.
        workspace_id, _, _role, _status = await self.read._campaign_scope(user.id, campaign_id)
        if await self.session.scalar(select(User.is_active).where(User.id == user.id)) is not True:
            raise AppError("FORBIDDEN", "Пользователь деактивирован.", 403)
        return workspace_id

    async def _root(
        self, workspace_id: UUID, campaign_id: UUID, hypothesis_id: UUID, *, lock: bool = False
    ) -> MarketingHypothesis:
        query = select(MarketingHypothesis).where(
            MarketingHypothesis.id == hypothesis_id,
            MarketingHypothesis.workspace_id == workspace_id,
            MarketingHypothesis.campaign_id == campaign_id,
        )
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        root = await self.session.scalar(query)
        if root is None:
            raise AppError("HYPOTHESIS_NOT_FOUND", "Гипотеза не найдена в кампании.", 404)
        return root

    async def _locked(
        self,
        user: User,
        campaign_id: UUID,
        hypothesis_id: UUID,
        revision: int,
        *,
        approve: bool = False,
    ) -> tuple[MarketingHypothesis, HypothesisHead]:
        workspace_id = await self._authorize(user, campaign_id, approve=approve)
        root = await self._root(workspace_id, campaign_id, hypothesis_id, lock=True)
        head = await self.session.get(HypothesisHead, root.id, populate_existing=True)
        if head is None:
            # Legacy roots stay byte-identical. Only an explicit write adopts a
            # projection; reads remain SELECT-only and report revision zero.
            latest = await self.session.scalar(
                select(HypothesisVersion.id)
                .where(HypothesisVersion.hypothesis_id == root.id)
                .order_by(HypothesisVersion.version_number.desc())
                .limit(1)
            )
            head = HypothesisHead(
                hypothesis_id=root.id, revision=0, status="DRAFT", latest_version_id=latest
            )
            self.session.add(head)
            await self.session.flush()
        if head.revision != revision:
            raise AppError(
                "HYPOTHESIS_STALE_HEAD",
                "Гипотеза изменилась. Обновите данные перед командой.",
                409,
                {"current_revision": head.revision},
            )
        return root, head

    @staticmethod
    def _editable(head: HypothesisHead) -> None:
        if head.status in {"CLOSED", "ARCHIVED"}:
            raise AppError(
                "HYPOTHESIS_CLOSED",
                "Завершённая или архивная гипотеза не принимает новые версии и согласования.",
                409,
            )

    async def _version(
        self,
        root: MarketingHypothesis,
        *,
        version_id: UUID | None = None,
        number: int | None = None,
    ) -> HypothesisVersion:
        filters = [HypothesisVersion.hypothesis_id == root.id]
        filters.append(
            HypothesisVersion.id == version_id
            if version_id is not None
            else HypothesisVersion.version_number == number
        )
        version = await self.session.scalar(select(HypothesisVersion).where(*filters))
        if version is None:
            raise AppError(
                "HYPOTHESIS_VERSION_NOT_FOUND", "Точная версия гипотезы не найдена.", 404
            )
        return version

    async def _review(self, version_id: UUID) -> HypothesisReviewStatus:
        value = await self.session.scalar(
            select(HypothesisEvent.event_type)
            .where(
                HypothesisEvent.version_id == version_id,
                HypothesisEvent.event_type.in_(("SUBMITTED", "APPROVED", "REJECTED")),
            )
            .order_by(HypothesisEvent.revision.desc())
            .limit(1)
        )
        return HypothesisReviewStatus(value or "DRAFT")

    async def _event(
        self,
        head: HypothesisHead,
        user: User,
        event_type: str,
        comment: str,
        *,
        version_id: UUID | None = None,
        data: dict[str, Any] | None = None,
        updates: dict[str, Any] | None = None,
    ) -> HypothesisEvent:
        event = HypothesisEvent(
            hypothesis_id=head.hypothesis_id,
            version_id=version_id,
            revision=head.revision + 1,
            event_type=event_type,
            actor_id=user.id,
            comment=comment,
            data=data or {},
        )
        self.session.add(event)
        await self.session.flush()
        head.revision = event.revision
        for key, value in (updates or {}).items():
            setattr(head, key, value)
        await self.session.flush()
        root = await self.session.get(MarketingHypothesis, head.hypothesis_id)
        assert root is not None
        await ActivityLogService(self.session).record(
            f"HYPOTHESIS_{event_type}",
            operation_key=f"hypothesis-event:{event.id}",
            campaign_id=root.campaign_id,
            user_id=user.id,
            metadata={
                "hypothesis_id": str(root.id),
                "version_id": str(version_id) if version_id else None,
                "event_id": str(event.id),
                "revision": event.revision,
            },
        )
        return event

    async def _source(
        self, version: HypothesisVersion, user: User, analysis_id: UUID | None
    ) -> None:
        if analysis_id is None:
            return
        analysis = await self.session.get(
            MarketingFeedbackAnalysis, analysis_id, populate_existing=True
        )
        if (
            analysis is None
            or analysis.campaign_id != version.campaign_id
            or analysis.generated_at is None
            or analysis.status is FeedbackAnalysisStatus.FAILED
        ):
            raise AppError(
                "HYPOTHESIS_ANALYSIS_INVALID", "Требуется сформированный анализ этой кампании.", 422
            )
        from app.services.feedback_service import FeedbackService

        await FeedbackService(self.session).require_current(analysis)
        self.session.add(
            HypothesisAnalysisSource(
                version_id=version.id, analysis_id=analysis_id, linked_by=user.id
            )
        )
        await self.session.flush()

    async def create(
        self, campaign_id: UUID, user: User, payload: HypothesisCreate
    ) -> HypothesisDetail:
        workspace_id = await self._authorize(user, campaign_id)
        root = MarketingHypothesis(workspace_id=workspace_id, campaign_id=campaign_id)
        self.session.add(root)
        await self.session.flush()
        head = HypothesisHead(hypothesis_id=root.id, status="DRAFT", revision=0)
        self.session.add(head)
        await self.session.flush()
        version = HypothesisVersion(
            hypothesis_id=root.id,
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            version_number=1,
            schema_version=1,
            snapshot=payload.snapshot.model_dump(),
            source=payload.source,
            created_by=user.id,
        )
        self.session.add(version)
        await self.session.flush()
        await self._source(version, user, payload.source_analysis_id)
        await self._event(
            head,
            user,
            "CREATED",
            "Создана причинная маркетинговая гипотеза.",
            version_id=version.id,
            updates={"latest_version_id": version.id},
        )
        await self.session.commit()
        return await self.detail(user.id, campaign_id, root.id)

    async def create_version(
        self, campaign_id: UUID, hypothesis_id: UUID, user: User, payload: HypothesisVersionCreate
    ) -> HypothesisDetail:
        root, head = await self._locked(user, campaign_id, hypothesis_id, payload.expected_revision)
        self._editable(head)
        if head.latest_version_id != payload.expected_version_id:
            raise AppError("HYPOTHESIS_STALE_VERSION", "Последняя версия изменилась.", 409)
        prior = await self._version(root, version_id=payload.expected_version_id)
        version = HypothesisVersion(
            hypothesis_id=root.id,
            workspace_id=root.workspace_id,
            campaign_id=campaign_id,
            version_number=prior.version_number + 1,
            supersedes_version_id=prior.id,
            schema_version=1,
            snapshot=payload.snapshot.model_dump(),
            source=payload.source,
            created_by=user.id,
        )
        self.session.add(version)
        await self.session.flush()
        await self._source(version, user, payload.source_analysis_id)
        await self._event(
            head,
            user,
            "VERSION_CREATED",
            payload.change_summary,
            version_id=version.id,
            data={
                "preserves_causal_identity": payload.preserves_causal_identity,
                "supersedes_version_id": str(prior.id),
            },
            updates={"latest_version_id": version.id},
        )
        await self.session.commit()
        return await self.detail(user.id, campaign_id, hypothesis_id)

    async def review(
        self,
        campaign_id: UUID,
        hypothesis_id: UUID,
        number: int,
        user: User,
        command: str,
        payload: HypothesisCommand,
    ) -> HypothesisDetail:
        root, head = await self._locked(
            user,
            campaign_id,
            hypothesis_id,
            payload.expected_revision,
            approve=command != "SUBMITTED",
        )
        self._editable(head)
        version = await self._version(root, number=number)
        self._typed_snapshot(version)
        state = await self._review(version.id)
        expected = "DRAFT" if command == "SUBMITTED" else "SUBMITTED"
        if state != expected:
            raise AppError(
                "HYPOTHESIS_REVIEW_TRANSITION", "Состояние версии не допускает эту команду.", 409
            )
        updates: dict[str, Any] = {}
        if command == "APPROVED":
            updates["approved_version_id"] = version.id
            if head.status == "DRAFT":
                # Approval is formulation approval only. Activation is an
                # explicit separate command, never external execution consent.
                updates["status"] = "PAUSED"
        await self._event(
            head,
            user,
            command,
            payload.comment,
            version_id=version.id,
            data={
                "snapshot_hash": version.snapshot_hash,
                "scope": "SUBJECT_APPROVAL",
                "policy_version": 1,
            },
            updates=updates,
        )
        await self.session.commit()
        return await self.detail(user.id, campaign_id, hypothesis_id)

    async def set_status(
        self, campaign_id: UUID, hypothesis_id: UUID, user: User, payload: HypothesisStatusCommand
    ) -> HypothesisDetail:
        _, head = await self._locked(user, campaign_id, hypothesis_id, payload.expected_revision)
        target = payload.status.value
        transitions = {
            "DRAFT": {"CLOSED", "ARCHIVED"},
            "ACTIVE": {"PAUSED", "CLOSED", "ARCHIVED"},
            "PAUSED": {"ACTIVE", "CLOSED", "ARCHIVED"},
            "CLOSED": {"ARCHIVED"},
            "ARCHIVED": set(),
        }
        if target not in transitions[head.status] or (
            target == "ACTIVE" and head.approved_version_id is None
        ):
            raise AppError(
                "HYPOTHESIS_STATUS_TRANSITION", "Недопустимый переход operational lifecycle.", 409
            )
        await self._event(
            head,
            user,
            "ACTIVATED" if target == "ACTIVE" else target,
            payload.comment,
            version_id=head.approved_version_id,
            data={"previous_status": head.status, "status": target},
            updates={"status": target},
        )
        await self.session.commit()
        return await self.detail(user.id, campaign_id, hypothesis_id)

    async def bind_experiment(
        self,
        campaign_id: UUID,
        version_id: UUID,
        experiment: MarketingExperiment,
        user: User,
        *,
        expected_revision: int | None = None,
        comment: str = "Эксперимент фиксирует точную одобренную версию.",
    ) -> None:
        """Caller holds Campaign first; then root, then Experiment (same global order)."""
        version = await self.session.get(HypothesisVersion, version_id)
        if version is None or version.campaign_id != campaign_id:
            raise AppError("HYPOTHESIS_VERSION_NOT_FOUND", "Версия не принадлежит кампании.", 422)
        await self._authorize(user, campaign_id)
        await self._root(version.workspace_id, campaign_id, version.hypothesis_id, lock=True)
        head = await self.session.get(HypothesisHead, version.hypothesis_id, populate_existing=True)
        if head is None or head.status != "ACTIVE" or head.approved_version_id != version.id:
            raise AppError(
                "HYPOTHESIS_NOT_ACTIVE",
                "Для нового эксперимента требуется активная точная одобренная версия.",
                409,
            )
        if expected_revision is not None and head.revision != expected_revision:
            raise AppError("HYPOTHESIS_STALE_HEAD", "Гипотеза изменилась.", 409)
        existing = await self.session.get(HypothesisExperiment, experiment.id)
        if existing is not None:
            if existing.version_id != version_id:
                raise AppError(
                    "HYPOTHESIS_EXPERIMENT_IMMUTABLE",
                    "Эксперимент уже связан с другой точной версией.",
                    409,
                )
            return
        if experiment.campaign_id != campaign_id or experiment.status is not ExperimentStatus.DRAFT:
            raise AppError(
                "HYPOTHESIS_EXPERIMENT_INVALID",
                "Связать можно только DRAFT-эксперимент этой кампании.",
                422,
            )
        approval = await self.session.scalar(
            select(HypothesisEvent.id)
            .where(
                HypothesisEvent.version_id == version.id, HypothesisEvent.event_type == "APPROVED"
            )
            .order_by(HypothesisEvent.revision.desc())
            .limit(1)
        )
        assert approval is not None
        self.session.add(
            HypothesisExperiment(
                experiment_id=experiment.id,
                version_id=version.id,
                approval_event_id=approval,
                linked_by=user.id,
            )
        )
        await self.session.flush()
        await self._event(
            head,
            user,
            "EXPERIMENT_LINKED",
            comment,
            version_id=version.id,
            data={"experiment_id": str(experiment.id), "approval_event_id": str(approval)},
        )

    async def link_experiment(
        self, campaign_id: UUID, hypothesis_id: UUID, user: User, payload: HypothesisExperimentLink
    ) -> HypothesisDetail:
        root, _ = await self._locked(user, campaign_id, hypothesis_id, payload.expected_revision)
        version = await self._version(root, version_id=payload.version_id)
        experiment = await self.session.get(
            MarketingExperiment, payload.experiment_id, with_for_update=True, populate_existing=True
        )
        if experiment is None:
            raise AppError("EXPERIMENT_NOT_FOUND", "Эксперимент не найден.", 404)
        await self.bind_experiment(
            campaign_id,
            version.id,
            experiment,
            user,
            expected_revision=payload.expected_revision,
            comment=payload.comment,
        )
        await self.session.commit()
        return await self.detail(user.id, campaign_id, hypothesis_id)

    async def authorize_experiment_start(self, experiment: MarketingExperiment, user: User) -> None:
        """Existing measurements continue when paused; approving new work does not."""
        link = await self.session.get(HypothesisExperiment, experiment.id)
        if link is None:
            return  # Explicit legacy compatibility; no invented hypothesis.
        await self._authorize(user, experiment.campaign_id)
        version = await self.session.get(HypothesisVersion, link.version_id)
        assert version is not None
        await self._root(
            version.workspace_id, experiment.campaign_id, version.hypothesis_id, lock=True
        )
        head = await self.session.get(HypothesisHead, version.hypothesis_id, populate_existing=True)
        if (
            head is None
            or head.status != "ACTIVE"
            or await self._review(version.id) is not HypothesisReviewStatus.APPROVED
        ):
            raise AppError(
                "HYPOTHESIS_NOT_ACTIVE",
                "Новый запуск эксперимента требует активной одобренной гипотезы.",
                409,
            )

    async def authorize_bound_experiment(self, experiment: MarketingExperiment, user: User) -> None:
        """Membership also protects cancellation and reads; pausing never blocks stopping."""
        if await self.session.get(HypothesisExperiment, experiment.id) is not None:
            await self.read._campaign_scope(user.id, experiment.campaign_id)
            if (
                await self.session.scalar(select(User.is_active).where(User.id == user.id))
                is not True
            ):
                raise AppError("FORBIDDEN", "Недостаточно прав.", 403)

    async def record_decision(
        self, campaign_id: UUID, hypothesis_id: UUID, user: User, payload: HypothesisDecisionCreate
    ) -> HypothesisDetail:
        root, head = await self._locked(
            user, campaign_id, hypothesis_id, payload.expected_revision, approve=True
        )
        if head.status == "ARCHIVED":
            raise AppError(
                "HYPOTHESIS_ARCHIVED", "Архивная гипотеза доступна только для чтения.", 409
            )
        version = await self._version(root, version_id=payload.version_id)
        self._typed_snapshot(version)
        if payload.criterion != version.snapshot["verification_criterion"]:
            raise AppError(
                "HYPOTHESIS_DECISION_CRITERION_MISMATCH",
                "Критерий решения должен точно совпадать с одобренной версией. "
                "Изменение критерия требует новой версии.",
                422,
            )
        if await self._review(version.id) is not HypothesisReviewStatus.APPROVED:
            raise AppError(
                "HYPOTHESIS_NOT_APPROVED",
                "Решение относится только к точной одобренной версии.",
                409,
            )
        results: dict[str, Any] = {}
        sufficient_evidence = False
        for experiment_id in sorted(payload.experiment_ids):
            link = await self.session.get(HypothesisExperiment, experiment_id)
            experiment = await self.session.get(
                MarketingExperiment, experiment_id, with_for_update=True, populate_existing=True
            )
            if (
                link is None
                or link.version_id != version.id
                or experiment is None
                or experiment.status is not ExperimentStatus.COMPLETED
            ):
                raise AppError(
                    "HYPOTHESIS_DECISION_EXPERIMENT_INVALID",
                    "Evidence требует COMPLETED-эксперимент именно этой версии.",
                    422,
                )
            results[str(experiment_id)] = {
                "status": experiment.status.value,
                "result_summary": experiment.result_summary,
                "limitations": experiment.limitations,
                "result_data": experiment.result_data,
                "success_metric": experiment.success_metric.value,
            }
            from app.models.experiment_evaluation import ExperimentEvaluationResult

            formal = await self.session.get(ExperimentEvaluationResult, experiment_id)
            sufficient_evidence |= formal is not None and formal.result["outcome"] in {
                "MET",
                "NOT_MET",
            }
        if payload.result.value in {"SUPPORTED", "NOT_SUPPORTED"} and not sufficient_evidence:
            raise AppError(
                "HYPOTHESIS_DECISION_INSUFFICIENT_EVIDENCE",
                "A conclusive decision requires sufficient owner-approved formal measurements. "
                "Legacy or insufficient observations can support an INCONCLUSIVE decision.",
                422,
            )
        for analysis_id in payload.source_analysis_ids:
            if await self.session.get(HypothesisAnalysisSource, (version.id, analysis_id)) is None:
                raise AppError(
                    "HYPOTHESIS_DECISION_ANALYSIS_INVALID",
                    "Анализ должен быть замороженным источником именно этой версии.",
                    422,
                )
        event = await self._event(
            head,
            user,
            "DECISION_RECORDED",
            payload.evidence_summary,
            version_id=version.id,
            data={
                "result": payload.result.value,
                "version_criterion": version.snapshot["verification_criterion"],
                "evaluated_criterion": payload.criterion,
            },
        )
        decision = HypothesisDecision(
            version_id=version.id,
            workspace_id=root.workspace_id,
            campaign_id=root.campaign_id,
            event_id=event.id,
            result=payload.result.value,
            criterion=payload.criterion,
            evidence_summary=payload.evidence_summary,
            limitations=payload.limitations,
            experiment_results=results,
            recorded_by=user.id,
        )
        self.session.add(decision)
        await self.session.flush()
        for experiment_id in payload.experiment_ids:
            self.session.add(
                HypothesisDecisionExperiment(
                    decision_id=decision.id, version_id=version.id, experiment_id=experiment_id
                )
            )
        for analysis_id in payload.source_analysis_ids:
            self.session.add(
                HypothesisDecisionAnalysis(
                    decision_id=decision.id, version_id=version.id, analysis_id=analysis_id
                )
            )
        await self.session.commit()
        return await self.detail(user.id, campaign_id, hypothesis_id)

    async def detail(
        self, user_id: UUID, campaign_id: UUID, hypothesis_id: UUID
    ) -> HypothesisDetail:
        workspace_id, _, _role, campaign_status = await self.read._campaign_scope(
            user_id, campaign_id
        )
        root = await self._root(workspace_id, campaign_id, hypothesis_id)
        head = await self.session.get(HypothesisHead, root.id)
        versions = list(
            await self.session.scalars(
                select(HypothesisVersion)
                .where(HypothesisVersion.hypothesis_id == root.id)
                .order_by(HypothesisVersion.version_number)
            )
        )
        events = list(
            await self.session.scalars(
                select(HypothesisEvent)
                .where(HypothesisEvent.hypothesis_id == root.id)
                .order_by(HypothesisEvent.revision)
            )
        )
        reviews: dict[UUID, str] = {}
        for event in events:
            if event.version_id and event.event_type in {"SUBMITTED", "APPROVED", "REJECTED"}:
                reviews[event.version_id] = event.event_type
        version_responses = [
            HypothesisVersionResponse.model_validate(row).model_copy(
                update={"review_status": HypothesisReviewStatus(reviews.get(row.id, "DRAFT"))}
            )
            for row in versions
        ]
        ids = [row.id for row in versions]
        sources = list(
            await self.session.scalars(
                select(HypothesisAnalysisSource)
                .where(HypothesisAnalysisSource.version_id.in_(ids))
                .order_by(HypothesisAnalysisSource.created_at, HypothesisAnalysisSource.analysis_id)
            )
        )
        experiments = (
            await self.session.execute(
                select(HypothesisExperiment, MarketingExperiment)
                .join(
                    MarketingExperiment,
                    MarketingExperiment.id == HypothesisExperiment.experiment_id,
                )
                .where(HypothesisExperiment.version_id.in_(ids))
                .order_by(MarketingExperiment.created_at, MarketingExperiment.id)
            )
        ).tuples()
        decisions = list(
            await self.session.scalars(
                select(HypothesisDecision)
                .where(
                    HypothesisDecision.version_id.in_(ids),
                    HypothesisDecision.workspace_id == workspace_id,
                    HypothesisDecision.campaign_id == campaign_id,
                )
                .order_by(HypothesisDecision.created_at, HypothesisDecision.id)
            )
        )
        decision_ids = [decision.id for decision in decisions]
        experiment_links: dict[UUID, list[UUID]] = {}
        analysis_links: dict[UUID, list[UUID]] = {}
        if decision_ids:
            rows = await self.session.execute(
                select(
                    HypothesisDecisionExperiment.decision_id,
                    HypothesisDecisionExperiment.experiment_id,
                )
                .select_from(HypothesisDecisionExperiment)
                .join(
                    HypothesisDecision,
                    HypothesisDecision.id == HypothesisDecisionExperiment.decision_id,
                )
                .where(
                    HypothesisDecision.id.in_(decision_ids),
                    HypothesisDecision.workspace_id == workspace_id,
                    HypothesisDecision.campaign_id == campaign_id,
                )
                .order_by(
                    HypothesisDecisionExperiment.decision_id,
                    HypothesisDecisionExperiment.experiment_id,
                )
            )
            for decision_id, experiment_id in rows.tuples():
                experiment_links.setdefault(decision_id, []).append(experiment_id)
            rows = await self.session.execute(
                select(
                    HypothesisDecisionAnalysis.decision_id, HypothesisDecisionAnalysis.analysis_id
                )
                .select_from(HypothesisDecisionAnalysis)
                .join(
                    HypothesisDecision,
                    HypothesisDecision.id == HypothesisDecisionAnalysis.decision_id,
                )
                .where(
                    HypothesisDecision.id.in_(decision_ids),
                    HypothesisDecision.workspace_id == workspace_id,
                    HypothesisDecision.campaign_id == campaign_id,
                )
                .order_by(
                    HypothesisDecisionAnalysis.decision_id, HypothesisDecisionAnalysis.analysis_id
                )
            )
            for decision_id, analysis_id in rows.tuples():
                analysis_links.setdefault(decision_id, []).append(analysis_id)
        decision_responses = []
        for decision in decisions:
            decision_responses.append(
                HypothesisDecisionResponse(
                    id=decision.id,
                    version_id=decision.version_id,
                    workspace_id=decision.workspace_id,
                    campaign_id=decision.campaign_id,
                    result=HypothesisDecisionResult(decision.result),
                    criterion=decision.criterion,
                    evidence_summary=decision.evidence_summary,
                    limitations=decision.limitations,
                    experiment_results=decision.experiment_results,
                    experiment_ids=experiment_links.get(decision.id, []),
                    source_analysis_ids=analysis_links.get(decision.id, []),
                    created_by=decision.recorded_by,
                    created_at=decision.created_at,
                )
            )
        return HypothesisDetail(
            id=root.id,
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            created_at=root.created_at,
            latest_draft_version=version_responses[-1] if version_responses else None,
            status=HypothesisStatus(head.status) if head else HypothesisStatus.DRAFT,
            revision=head.revision if head else 0,
            approved_version_id=head.approved_version_id if head else None,
            can_edit=campaign_status is not CampaignStatus.ARCHIVED
            and (head is None or head.status != "ARCHIVED"),
            can_approve=campaign_status is not CampaignStatus.ARCHIVED
            and (head is None or head.status != "ARCHIVED"),
            versions=version_responses,
            events=[HypothesisEventResponse.model_validate(event) for event in events],
            decisions=decision_responses,
            source_analyses=[
                HypothesisSourceAnalysisResponse(
                    id=source.analysis_id,
                    version_id=source.version_id,
                    status=source.snapshot["status"],
                    summary=source.snapshot["summary"],
                    snapshot_hash=source.snapshot_hash,
                    snapshot=source.snapshot,
                    created_at=source.created_at,
                )
                for source in sources
            ],
            experiments=[
                HypothesisExperimentResponse(
                    id=experiment.id,
                    status=experiment.status.value,
                    hypothesis_version_id=link.version_id,
                    approval_event_id=link.approval_event_id,
                    result_summary=experiment.result_summary,
                    limitations=experiment.limitations,
                    result_data=experiment.result_data,
                )
                for link, experiment in experiments
            ],
        )
