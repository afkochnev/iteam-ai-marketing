"""Bounded, campaign-scoped context copied before an analyst can execute."""

import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.campaign_kpi import CampaignKPI
from app.models.content import ContentDerivation, ContentItem, ContentVersion, ContentVersionSource
from app.models.experiment_evaluation import (
    ExperimentEvaluationApproval,
    ExperimentEvaluationPlan,
    ExperimentEvaluationResult,
)
from app.models.knowledge import (
    KnowledgeItem,
    KnowledgeItemStatus,
    KnowledgeSource,
    KnowledgeSourceStatus,
)
from app.models.knowledge_pack import KnowledgePack, KnowledgePackItem, KnowledgePackStatus
from app.models.marketing_experiment import (
    ExperimentStatus,
    MarketingExperiment,
    MarketingExperimentPublication,
)
from app.services.campaign_performance_service import (
    RAW_FIELDS,
    CampaignPerformanceService,
    evaluate_kpi,
)


def freeze_json(value: Any) -> Any:
    # Decimal values stay exact strings; UUIDs/datetimes become stable JSON values.
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


class PerformanceAnalysisContextService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def kpis(self, campaign_id: UUID, kpis: list[CampaignKPI]) -> list[dict[str, Any]]:
        performance = CampaignPerformanceService(self.session)
        evaluations = []
        for kpi in kpis:
            if not kpi.is_active:
                continue
            rows = await performance.rows(
                campaign_id, kpi.period_start, kpi.period_end, kpi.channel
            )
            evaluations.append(
                freeze_json(
                    {
                        **evaluate_kpi(kpi, rows),
                        "observations": [
                            {
                                "publication_id": row["publication_id"],
                                "content_version_id": row["content_version_id"],
                                "published_at": row["published_at"],
                                "metrics_snapshot_id": row["latest_metrics_snapshot_id"],
                                "observed_at": row["observed_at"],
                                "source": row["source"],
                                **{field: row[field] for field in RAW_FIELDS},
                            }
                            for row in rows
                        ],
                    }
                )
            )
        return evaluations

    async def content(self, versions: list[ContentVersion]) -> list[dict[str, Any]]:
        if not versions:
            return []
        titles = {
            item_id: title
            for item_id, title in (
                await self.session.execute(
                    select(ContentItem.id, ContentItem.title).where(
                        ContentItem.id.in_([version.content_item_id for version in versions])
                    )
                )
            ).all()
        }
        # Published versions only: current drafts must not rewrite publication history.
        return [
            {
                "content_version_id": str(version.id),
                "content_item_id": str(version.content_item_id),
                "title": titles[version.content_item_id],
                "version_number": version.version_number,
                "content": version.content[:12000],
                "content_truncated": len(version.content) > 12000,
                "content_sha256": hashlib.sha256(version.content.encode("utf-8")).hexdigest(),
            }
            for version in versions
        ]

    async def knowledge(self, campaign_id: UUID, version_ids: list[UUID]) -> dict[str, Any]:
        # Reuse reviewed research already linked to the published material. No new
        # provider retrieval, global document search or model tools run at dispatch.
        published_by_source: dict[UUID, set[UUID]] = {vid: {vid} for vid in version_ids}
        # SMM posts retain their article provenance through ContentDerivation,
        # whereas article versions retain the knowledge-pack excerpt links.
        derivations = await self.session.execute(
            select(
                ContentDerivation.derived_content_version_id,
                ContentDerivation.source_content_version_id,
            )
            .join(
                ContentVersion,
                ContentVersion.id == ContentDerivation.source_content_version_id,
            )
            .join(ContentItem, ContentItem.id == ContentVersion.content_item_id)
            .where(
                ContentDerivation.derived_content_version_id.in_(version_ids),
                ContentItem.campaign_id == campaign_id,
            )
        )
        for derived, source in derivations:
            published_by_source.setdefault(source, set()).add(derived)
        records = list(
            await self.session.execute(
                select(
                    KnowledgePackItem,
                    ContentVersionSource.content_version_id,
                    KnowledgeItem,
                    KnowledgeSource,
                    KnowledgePack.status,
                )
                .join(
                    ContentVersionSource,
                    ContentVersionSource.knowledge_pack_item_id == KnowledgePackItem.id,
                )
                .join(KnowledgePack, KnowledgePack.id == KnowledgePackItem.knowledge_pack_id)
                .join(KnowledgeItem, KnowledgeItem.id == KnowledgePackItem.knowledge_item_id)
                .join(KnowledgeSource, KnowledgeSource.id == KnowledgeItem.source_id)
                .where(
                    KnowledgePack.campaign_id == campaign_id,
                    ContentVersionSource.content_version_id.in_(published_by_source),
                )
                .execution_options(populate_existing=True)
                .order_by(
                    ContentVersionSource.content_version_id,
                    KnowledgePackItem.position,
                    KnowledgePackItem.id,
                )
            )
        )
        # Record every linked source revision, including unavailable/revoked
        # inputs. New unrelated library documents are outside this report's scope.
        input_versions = [
            {
                "knowledge_pack_id": str(item.knowledge_pack_id),
                "knowledge_pack_item_id": str(item.id),
                "knowledge_item_id": str(knowledge.id),
                "source_id": str(source.id),
                "source_content_version_id": str(version_id),
                "pack_status": pack_status.value,
                "item_status": knowledge.status.value,
                "source_status": source.status.value,
                "file_id": item.file_id,
                "current_file_id": knowledge.openai_file_id,
                "source_content_sha256": (
                    hashlib.sha256(knowledge.source_content).hexdigest()
                    if knowledge.source_content is not None
                    else None
                ),
                "excerpt_sha256": hashlib.sha256(item.excerpt.encode("utf-8")).hexdigest(),
            }
            for item, version_id, knowledge, source, pack_status in records
        ]
        available = [
            (item, version_id)
            for item, version_id, knowledge, source, pack_status in records
            if pack_status == KnowledgePackStatus.READY
            and knowledge.status == KnowledgeItemStatus.READY
            and source.status == KnowledgeSourceStatus.ACTIVE
        ]
        items = [
            {
                "knowledge_pack_id": str(item.knowledge_pack_id),
                "knowledge_pack_item_id": str(item.id),
                "knowledge_item_id": str(item.knowledge_item_id),
                "content_version_id": str(published_version_id),
                "source_content_version_id": str(version_id),
                "source_title": item.source_title,
                "excerpt": item.excerpt[:4000],
                "excerpt_truncated": len(item.excerpt) > 4000,
            }
            for item, version_id in available[:40]
            for published_version_id in sorted(published_by_source[version_id])
        ]
        return {
            "scope": (
                "READY campaign knowledge linked directly or via an exact source article version"
            ),
            "available": bool(items),
            "truncated": len(available) > 40 or len(items) > 40,
            "items": items[:40],
            "input_versions": input_versions,
        }

    async def experiment_evaluations(self, campaign_id: UUID) -> list[dict[str, Any]]:
        plans = list(
            await self.session.scalars(
                select(ExperimentEvaluationPlan)
                .join(
                    MarketingExperiment,
                    MarketingExperiment.id == ExperimentEvaluationPlan.experiment_id,
                )
                .where(MarketingExperiment.campaign_id == campaign_id)
                .order_by(ExperimentEvaluationPlan.experiment_id, ExperimentEvaluationPlan.revision)
            )
        )
        experiments: dict[UUID, dict[str, Any]] = {}
        for plan in plans:
            if plan.experiment_id not in experiments:
                approval = await self.session.get(ExperimentEvaluationApproval, plan.experiment_id)
                result = await self.session.get(ExperimentEvaluationResult, plan.experiment_id)
                experiments[plan.experiment_id] = {
                    "experiment_id": plan.experiment_id,
                    "plans": [],
                    "approval": {
                        "plan_id": approval.plan_id,
                        "plan_hash": approval.plan_hash,
                        "approved_by": approval.approved_by,
                        "approved_at": approval.approved_at,
                        "measurement_deadline": approval.measurement_deadline,
                        "baseline_evidence": approval.baseline_evidence,
                    }
                    if approval
                    else None,
                    "evaluation_result": result.result if result else None,
                }
            experiments[plan.experiment_id]["plans"].append(
                {
                    "id": plan.id,
                    "revision": plan.revision,
                    "plan_hash": plan.plan_hash,
                    "plan_snapshot": plan.plan_snapshot,
                    "created_by": plan.created_by,
                    "created_at": plan.created_at,
                    "comment": plan.comment,
                }
            )
        return [freeze_json(value) for value in experiments.values()]

    async def completed_experiments(self, campaign_id: UUID) -> list[dict[str, Any]]:
        rows = list(
            await self.session.scalars(
                select(MarketingExperiment)
                .where(
                    MarketingExperiment.campaign_id == campaign_id,
                    MarketingExperiment.status == ExperimentStatus.COMPLETED,
                )
                .order_by(MarketingExperiment.experiment_end, MarketingExperiment.id)
                .execution_options(populate_existing=True)
            )
        )
        result = []
        for row in rows:
            links = list(
                await self.session.scalars(
                    select(MarketingExperimentPublication)
                    .where(MarketingExperimentPublication.experiment_id == row.id)
                    .order_by(
                        MarketingExperimentPublication.role,
                        MarketingExperimentPublication.publication_id,
                    )
                )
            )
            result.append(
                freeze_json(
                    {
                        "experiment_id": row.id,
                        "source_optimization_action_id": row.source_optimization_action_id,
                        "hypothesis": row.hypothesis,
                        "proposed_change": row.proposed_change,
                        "success_metric": row.success_metric,
                        "baseline_start": row.baseline_start,
                        "baseline_end": row.baseline_end,
                        "experiment_start": row.experiment_start,
                        "experiment_end": row.experiment_end,
                        "result_summary": row.result_summary,
                        "result_data": row.result_data,
                        "limitations": row.limitations,
                        "design_validation": {
                            "proposed_change_execution_verified": False,
                            "variant_assignment_verified": False,
                            "condition_comparability_verified": False,
                            "semantics": (
                                "COMPLETED means the observation period was evaluated. "
                                "Hypothesis and proposed_change describe intent, not proof "
                                "that the linked publications implemented the change."
                            ),
                        },
                        "publications": [
                            {
                                "publication_id": link.publication_id,
                                "content_version_id": link.content_version_id,
                                "role": link.role,
                            }
                            for link in links
                        ],
                    }
                )
            )
        return result
