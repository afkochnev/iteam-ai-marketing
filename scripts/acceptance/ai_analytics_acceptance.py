"""Disposable-lab acceptance. No production copy, publishing or destructive cleanup.

Run with the backend package on PYTHONPATH. Seed/dispatch/experiment deliberately
write only to the exact disposable database admitted by guard(). Real AI work is
consumed by a separately started Celery worker; this script never mocks the model.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.engine import make_url


def guard() -> None:
    url = make_url(os.environ.get("DATABASE_URL", ""))
    if (
        os.environ.get("AI_ANALYTICS_DISPOSABLE") != "1"
        or os.environ.get("APP_ENV") != "development"
        or url.database != "ai_acceptance_20261201"
        or url.host not in {"postgres", "lab-postgres"}
        or os.environ.get("RUNTIME_ADMISSION_MODE", "active") != "active"
    ):
        raise RuntimeError("Disposable AI acceptance database admission rejected")
    forbidden = (
        "TELEGRAM_BOT_TOKEN",
        "VK_ACCESS_TOKEN",
        "VK_CREDENTIALS_FILE",
        "VK_METRICS_ACCESS_TOKEN",
        "TELEGRAM_METRICS_SESSION",
        "STUDIO_WORDPRESS_URL",
    )
    if any(os.environ.get(key) for key in forbidden):
        raise RuntimeError("Publication/provider credentials are forbidden in this fixture")


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


async def seed(state_path: Path, report_path: Path) -> None:
    from sqlalchemy import func, select

    from app.core.config import settings
    from app.core.database import async_session_factory
    from app.core.security import hash_password
    from app.models.agent import Agent, AgentStatus
    from app.models.agent_run import AgentRun, AgentRunStatus, ToolCall, ToolCallStatus
    from app.models.campaign import Campaign, CampaignStatus
    from app.models.campaign_kpi import CampaignKPI
    from app.models.content import ContentItem, ContentVersion, ContentVersionSource
    from app.models.knowledge import KnowledgeItem, KnowledgeSource
    from app.models.knowledge_pack import KnowledgePack, KnowledgePackItem
    from app.models.publication import Publication
    from app.models.publication_metrics import PublicationMetricsSnapshot
    from app.models.task import Task
    from app.models.user import User
    from app.schemas.feedback import FeedbackCreate
    from app.services.feedback_service import FeedbackService

    if state_path.exists():
        raise RuntimeError("State already exists; fixture is never recreated implicitly")
    now = datetime.now(UTC).replace(microsecond=0)
    windows = {
        "baseline_start": now - timedelta(days=8),
        "baseline_end": now - timedelta(days=5),
        "experiment_start": now - timedelta(days=4),
        "experiment_end": now - timedelta(days=1),
    }
    async with async_session_factory() as session:
        if await session.scalar(select(func.count()).select_from(Campaign)):
            raise RuntimeError("Seed requires an empty disposable database")
        user = User(
            email="ai-acceptance@example.invalid",
            password_hash=hash_password(str(uuid4())),
            full_name="AI acceptance fixture owner",
            role="ADMIN",
            is_active=True,
        )
        analyst = Agent(
            name="Marketing Analyst",
            slug="marketing_analyst",
            role="marketing_analyst",
            system_prompt=Path("app/prompts/marketing_analyst.md").read_text(encoding="utf-8"),
            model=settings.openai_default_model,
            status=AgentStatus.ACTIVE,
            autonomy_level=1,
            settings={},
        )
        session.add_all([user, analyst])
        await session.flush()
        campaign = Campaign(
            name="Изолированная функциональная приёмка AI-аналитики 2026-12-01",
            goal="Достичь 600 измеренных просмотров. Проверить гипотезу ясного заголовка; "
            "не оценивать продажи или ROI без измерений.",
            status=CampaignStatus.ACTIVE,
            strategy_version=1,
            strategy={"audience": "Руководители маркетинга", "approach": "Полезные короткие посты"},
            created_by=user.id,
        )
        session.add(campaign)
        await session.flush()
        source_task = Task(
            campaign_id=campaign.id,
            task_type="MANUAL",
            title="Synthetic accepted material; never publish",
            status="COMPLETED",
            assigned_agent_id=analyst.id,
            input_data={},
            output_data={},
        )
        session.add(source_task)
        await session.flush()
        source = KnowledgeSource(
            name="Изолированный редакционный стандарт",
            source_type="FILE_UPLOAD",
            status="ACTIVE",
            metadata_={"fixture": True},
        )
        session.add(source)
        await session.flush()
        document = KnowledgeItem(
            source_id=source.id,
            title="Правило одного сообщения",
            content_type="md",
            status="READY",
            created_by=user.id,
            source_content=(
                "В одном коротком посте используйте один ясный тезис и один призыв."
            ).encode(),
            metadata_={"fixture": True},
        )
        research = AgentRun(
            agent_id=analyst.id,
            task_id=source_task.id,
            campaign_id=campaign.id,
            status=AgentRunStatus.COMPLETED,
            model="fixture-no-model-request",
            prompt_snapshot="Fixture provenance only",
            prompt_hash="0" * 64,
            input_data={},
            output_data={},
        )
        session.add_all([document, research])
        await session.flush()
        pack = KnowledgePack(
            campaign_id=campaign.id,
            task_id=source_task.id,
            agent_run_id=research.id,
            created_by_agent_id=analyst.id,
            strategy_version=1,
            status="READY",
            research_query="Ясное сообщение",
            summary="Один тезис и один призыв",
            gaps=[],
            metadata_={"fixture": True},
        )
        call = ToolCall(
            agent_run_id=research.id,
            tool_name="fixture_saved_research",
            status=ToolCallStatus.COMPLETED,
            arguments={},
            result={},
            started_at=now,
            completed_at=now,
        )
        session.add_all([pack, call])
        await session.flush()
        excerpt = KnowledgePackItem(
            knowledge_pack_id=pack.id,
            knowledge_item_id=document.id,
            tool_call_id=call.id,
            result_key="f" * 64,
            source_id=source.id,
            source_title="Изолированный редакционный стандарт",
            filename="fixture.md",
            file_id="fixture-not-provider-file",
            excerpt="В одном коротком посте используйте один ясный тезис и один призыв.",
            position=1,
            metadata_={"fixture": True},
        )
        session.add(excerpt)
        await session.flush()
        publications = []
        snapshots = []
        for index, (channel, views) in enumerate(
            [("VK", 120), ("TELEGRAM", 80), ("VK", 180), ("TELEGRAM", 120)]
        ):
            item = ContentItem(
                campaign_id=campaign.id,
                source_task_id=source_task.id,
                content_type="SOCIAL_POST",
                title=f"Изолированный пост {index + 1}",
                status="APPROVED",
                author_agent_id=analyst.id,
                channel=channel,
                metadata_={"fixture": True},
            )
            session.add(item)
            await session.flush()
            text = (
                "Управляйте маркетингом с помощью измеряемых целей. "
                "Проверьте один понятный тезис. Сравните результаты без обещаний продаж."
            )
            version = ContentVersion(
                content_item_id=item.id,
                version_number=1,
                content=text,
                structured_content={"text": text},
                created_by_user_id=user.id,
            )
            session.add(version)
            await session.flush()
            item.current_version_id = version.id
            session.add(
                ContentVersionSource(
                    content_version_id=version.id,
                    knowledge_pack_item_id=excerpt.id,
                    section_key="message",
                    position=1,
                )
            )
            publication = Publication(
                campaign_id=campaign.id,
                content_item_id=item.id,
                content_version_id=version.id,
                channel=channel,
                status="PUBLISHED",
                published_at=now - timedelta(days=7 if index < 2 else 3),
                external_id=f"offline-ai-acceptance-{index}",
            )
            session.add(publication)
            await session.flush()
            snapshot = PublicationMetricsSnapshot(
                publication_id=publication.id,
                channel=channel,
                observed_at=now - timedelta(days=6 if index < 2 else 2),
                source="MANUAL",
                provider=None,
                views=views,
                impressions=None,
                reactions=4 + index,
                likes=None,
                comments=0,
                shares=0,
                clicks=0 if channel == "VK" else None,
                subscribers=None,
                metadata_={"fixture": True},
            )
            session.add(snapshot)
            await session.flush()
            publications.append(publication)
            snapshots.append(snapshot)
        for metric, target in [("VIEWS", "600"), ("CTR", "0.05"), ("CLICKS", "10")]:
            session.add(
                CampaignKPI(
                    campaign_id=campaign.id,
                    metric=metric,
                    comparison="GTE",
                    target_value=target,
                    period_start=windows["baseline_start"],
                    period_end=windows["experiment_end"],
                    is_active=True,
                )
            )
        await session.commit()
        session.expunge_all()
        await FeedbackService(session).create_feedback(
            campaign.id,
            user,
            FeedbackCreate(
                publication_id=publications[0].id,
                category="MESSAGE_RELEVANCE",
                rating=3,
                comment="Заголовок кажется общим. Предложите проверяемую гипотезу "
                "с более ясным первым тезисом и один небольшой эксперимент "
                "по просмотрам. Отсутствующих продаж и кликов не выводите.",
            ).model_dump(),
        )
        analysis = await FeedbackService(session).prepare_analysis(
            campaign.id, requested_by_user_id=user.id
        )
        state = {
            "fixture": "ai_analytics_acceptance_20261201",
            "campaign_id": str(campaign.id),
            "user_id": str(user.id),
            "analysis_id": str(analysis.id),
            "task_id": str(analysis.task_id),
            "publication_ids": [str(row.id) for row in publications],
            "metrics_snapshot_ids": [str(row.id) for row in snapshots],
            "windows": windows,
        }
        save(state_path, state)
        save(report_path, {"seed": "PASS", "state": state})
        print(
            json.dumps(
                {"seed": "PASS", "campaign_id": str(campaign.id), "analysis_id": str(analysis.id)}
            )
        )


async def api_client(user):
    from httpx import ASGITransport, AsyncClient

    from app.core.config import settings
    from app.main import app
    from app.services.auth_service import AuthService

    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")
    client.cookies.set(settings.auth_cookie_name, AuthService.create_access_token(user))
    return client


async def verify_analysis(
    state: dict, report: dict, *, report_key: str = "real_model_analysis"
) -> None:
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.models.agent_run import AgentRun
    from app.models.marketing_feedback import MarketingFeedbackAnalysis
    from app.models.optimization import CampaignOptimizationProposal
    from app.models.task import Task
    from app.models.user import User
    from app.schemas.feedback import FeedbackAnalystResult
    from app.services.feedback_service import FeedbackService

    async with async_session_factory() as session:
        analysis = await session.get(MarketingFeedbackAnalysis, UUID(state["analysis_id"]))
        run = await session.get(AgentRun, analysis.agent_run_id) if analysis.agent_run_id else None
        task = await session.get(Task, analysis.task_id)
        if analysis.generated_at is None or run is None or run.status.value != "COMPLETED":
            raise RuntimeError(
                f"Analysis pending/failed: task={task.status.value}; "
                f"run={run.status.value if run else 'none'}; "
                f"safe_code={run.error_code if run else 'none'}"
            )
        fields = {key: getattr(analysis, key) for key in FeedbackAnalystResult.model_fields}
        result = FeedbackAnalystResult.model_validate(fields)
        FeedbackService.validate_evidence(analysis.input_snapshot, result)
        assert task.status.value == "COMPLETED"
        assert analysis.status.value == "DRAFT"  # AI cannot approve its own report.
        assert run.input_data["executable_tools"] == []
        assert run.request_count in {1, 2}
        kpis = {row["metric"]: row for row in analysis.input_snapshot["kpi_evaluations"]}
        assert kpis["VIEWS"]["observed_value"] == "500"
        assert kpis["VIEWS"]["target_met"] is False
        assert kpis["CTR"]["observed_value"] is None and kpis["CTR"]["target_met"] is None
        assert kpis["CLICKS"]["observed_value"] == "0" and kpis["CLICKS"]["coverage_ratio"] == 0.5
        assert analysis.input_snapshot["knowledge_context"]["available"] is True
        assert len(analysis.input_snapshot["published_content"]) == 4
        assert not await session.scalar(
            select(CampaignOptimizationProposal.id).where(
                CampaignOptimizationProposal.feedback_analysis_id == analysis.id
            )
        )
        owner = await session.get(User, UUID(state["user_id"]))
        async with await api_client(owner) as client:
            response = await client.get(f"/api/v1/feedback-analysis/{analysis.id}")
            assert response.status_code == 200 and response.json()["summary"] == analysis.summary
            listing = await client.get(
                f"/api/v1/campaigns/{analysis.campaign_id}/performance-analysis"
            )
            assert listing.status_code == 200
            assert any(row["id"] == str(analysis.id) for row in listing.json())
        prose = json.dumps(fields, ensure_ascii=False)
        # Automated assertions cover structured evidence and absent inputs. Semantic
        # review remains explicit: the original model prose is included for review.
        report[report_key] = {
            "status": "PASS",
            "model": run.model,
            "agent_run_id": str(run.id),
            "task_status": task.status.value,
            "model_requests": run.request_count,
            "validated_evidence_refs": True,
            "api_report_readable": True,
            "human_review_required": True,
            "frozen_kpi_values": kpis,
            "result": fields,
            "semantic_review_required": [
                "No invented CTR/revenue/ROI/subscribers; missing inputs remain unavailable",
                "Measured clicks are zero for VK only; Telegram clicks unknown",
                "Recommendations relate to campaign goal, exact posts, cited excerpts",
                "Descriptive comparison only; numeric expected lift is not promised",
            ],
            "contains_missing_data_language": bool(
                re.search(r"отсутств|недостат|неизвест|нет данных|недоступ|NULL", prose, re.I)
            ),
        }


async def experiment(state: dict, report: dict) -> None:
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
    from app.models.optimization import CampaignOptimizationAction, CampaignOptimizationProposal
    from app.models.user import User
    from app.schemas.feedback import FeedbackAnalystResult
    from app.services.feedback_service import FeedbackService

    async with async_session_factory() as session:
        owner = await session.get(User, UUID(state["user_id"]))
        analysis = await session.get(MarketingFeedbackAnalysis, UUID(state["analysis_id"]))
        assert analysis.generated_at is not None
        await FeedbackService(session).review(analysis.id, owner, FeedbackAnalysisStatus.ACCEPTED)
        proposal = await session.scalar(
            select(CampaignOptimizationProposal).where(
                CampaignOptimizationProposal.feedback_analysis_id == analysis.id
            )
        )
        actions = (
            list(
                await session.scalars(
                    select(CampaignOptimizationAction).where(
                        CampaignOptimizationAction.proposal_id == proposal.id
                    )
                )
            )
            if proposal
            else []
        )
        action = next((row for row in actions if row.type.value == "EXPERIMENT"), None)
        origin = "REAL_MODEL_RECOMMENDATION"
        if action is None:
            # Separate, plainly identified fixture; never change the real model report.
            origin = "SEPARATE_DETERMINISTIC_LIFECYCLE_FIXTURE"
            fixture = MarketingFeedbackAnalysis(
                campaign_id=analysis.campaign_id,
                strategy_version=analysis.strategy_version,
                status="DRAFT",
                input_snapshot=analysis.input_snapshot,
                summary="Deterministic lifecycle fixture; not model-generated",
                findings=[],
                interpretations=[],
                experiment_ideas=[],
                limitations=["Fixture only"],
                recommendations=[],
            )
            spec = {
                "type": "EXPERIMENT",
                "target_entity_type": "CAMPAIGN",
                "target_entity_id": state["campaign_id"],
                "target_version_id": None,
                "reason": "Измерены просмотры, цель 600 пока не достигнута",
                "expected_effect": "Проверяемая гипотеза без обещания роста",
                "priority": "MEDIUM",
                "evidence_refs": [
                    {"type": "metrics_snapshot", "id": state["metrics_snapshot_ids"][0]}
                ],
                "experiment_spec": {
                    "hypothesis": "Ясный первый тезис связан с изменением просмотров",
                    "proposed_change": "Сравнить две серии существующих публикаций",
                    "success_metric": "VIEWS",
                    "minimum_observation_requirement": (
                        "Описательный пилот, не доказательство причинности"
                    ),
                },
            }
            result = FeedbackAnalystResult.model_validate(
                {
                    "summary": fixture.summary,
                    "findings": [],
                    "interpretations": [],
                    "experiment_ideas": [],
                    "limitations": fixture.limitations,
                    "recommendations": [
                        {
                            "proposed_action": spec,
                            "category": "EXPERIMENT",
                            "recommendation": spec["reason"],
                            "evidence_refs": spec["evidence_refs"],
                            "expected_effect": spec["expected_effect"],
                            "priority": spec["priority"],
                        }
                    ],
                }
            )
            fixture.recommendations = [
                row.model_dump(mode="json") for row in result.recommendations
            ]
            session.add(fixture)
            await session.commit()
            await FeedbackService(session).review(
                fixture.id, owner, FeedbackAnalysisStatus.ACCEPTED
            )
            fixture_proposal = await session.scalar(
                select(CampaignOptimizationProposal).where(
                    CampaignOptimizationProposal.feedback_analysis_id == fixture.id
                )
            )
            action = await session.scalar(
                select(CampaignOptimizationAction).where(
                    CampaignOptimizationAction.proposal_id == fixture_proposal.id
                )
            )
        async with await api_client(owner) as client:
            response = await client.post(f"/api/v1/optimization-actions/{action.id}/approve")
            assert response.status_code == 200
            config = {
                **state["windows"],
                "baseline_publication_ids": state["publication_ids"][:2],
                "experiment_publication_ids": state["publication_ids"][2:],
            }
            response = await client.post(
                f"/api/v1/optimization-actions/{action.id}/apply", json={"experiment": config}
            )
            assert response.status_code == 200, response.text
            eid = response.json()["experiment_id"]
            draft = await client.get(f"/api/v1/experiments/{eid}")
            assert draft.json()["status"] == "DRAFT"
            approval = await client.post(f"/api/v1/experiments/{eid}/approve")
            assert approval.status_code == 200 and approval.json()["status"] == "APPROVED"
        state["experiment_id"] = eid
        state["experiment_action_id"] = str(action.id)
        report["experiment_preparation"] = {
            "status": "PASS",
            "origin": origin,
            "experiment_id": eid,
            "status_after_human_approval": "APPROVED",
            "baseline_snapshot_ids": approval.json()["result_data"].get("baseline_snapshot_ids"),
            "worker_execution_pending": True,
        }


async def verify_experiment(state: dict, report: dict) -> None:
    from app.core.database import async_session_factory
    from app.models.marketing_experiment import MarketingExperiment
    from app.models.publication import Publication
    from app.models.user import User

    async with async_session_factory() as session:
        row = await session.get(MarketingExperiment, UUID(state["experiment_id"]))
        assert row.status.value == "COMPLETED", f"Experiment lifecycle pending: {row.status.value}"
        data = row.result_data
        assert data["baseline_frozen_at"] and len(data["baseline_snapshot_ids"]) == 2
        assert data["groups"]["BASELINE"]["sample_count"] == 2
        assert data["groups"]["EXPERIMENT"]["sample_count"] == 2
        if row.success_metric.value == "VIEWS":
            assert data["groups"]["BASELINE"]["mean"] == 100
            assert data["groups"]["EXPERIMENT"]["mean"] == 150
            assert data["absolute_delta"] == 50 and data["percent_delta"] == 50
        owner = await session.get(User, UUID(state["user_id"]))
        async with await api_client(owner) as client:
            response = await client.get(f"/api/v1/experiments/{row.id}")
            assert (
                response.status_code == 200
                and response.json()["result_summary"] == row.result_summary
            )
            provenance = await client.get(
                f"/api/v1/optimization-actions/{state['experiment_action_id']}/provenance"
            )
            assert provenance.status_code == 200
        for pid in state["publication_ids"]:
            publication = await session.get(Publication, UUID(pid))
            assert publication.status.value == "PUBLISHED" and publication.external_id.startswith(
                "offline-ai-acceptance-"
            )
        report["experiment_worker"] = {
            "status": "PASS",
            "experiment_id": str(row.id),
            "success_metric": row.success_metric.value,
            "result_summary": row.result_summary,
            "result_data": data,
            "limitations": row.limitations,
            "api_readable": True,
            "provenance_readable": True,
            "no_external_publication": True,
        }


async def close_loop(state: dict, report: dict) -> None:
    from app.core.database import async_session_factory
    from app.models.agent import Agent
    from app.models.agent_run import AgentRun
    from app.models.marketing_experiment import MarketingExperiment
    from app.models.marketing_feedback import MarketingFeedbackAnalysis
    from app.services.feedback_service import FeedbackService

    async with async_session_factory() as session:
        experiment = await session.get(MarketingExperiment, UUID(state["experiment_id"]))
        assert experiment.status.value == "COMPLETED"
        previous = await session.get(MarketingFeedbackAnalysis, UUID(state["analysis_id"]))
        old_run = await session.get(AgentRun, previous.agent_run_id)
        analyst = await session.get(Agent, old_run.agent_id)
        analyst.system_prompt = Path("app/prompts/marketing_analyst.md").read_text(encoding="utf-8")
        await session.commit()
        analysis = await FeedbackService(session).prepare_analysis(
            previous.campaign_id, requested_by_user_id=UUID(state["user_id"])
        )
        assert analysis.id != previous.id
        assert str(experiment.id) in analysis.input_snapshot["completed_experiment_ids"]
        outcome = analysis.input_snapshot["completed_experiments"][0]
        assert outcome["result_data"] == experiment.result_data
        state["closing_analysis_id"] = str(analysis.id)
        state["closing_task_id"] = str(analysis.task_id)
        report["closed_loop_preparation"] = {
            "status": "PASS",
            "new_outcome_evidence_identity": (
                analysis.evidence_fingerprint != previous.evidence_fingerprint
            ),
            "experiment_result_frozen_exactly": True,
            "same_campaign": True,
            "closing_analysis_id": str(analysis.id),
        }


async def verify_loop(
    state: dict,
    report: dict,
    *,
    state_key: str = "closing_analysis_id",
    report_key: str = "post_experiment_model_analysis",
) -> None:
    from app.core.database import async_session_factory
    from app.models.marketing_experiment import MarketingExperiment
    from app.models.marketing_feedback import MarketingFeedbackAnalysis

    closing_state = {**state, "analysis_id": state[state_key]}
    await verify_analysis(closing_state, report, report_key=report_key)
    async with async_session_factory() as session:
        row = await session.get(MarketingFeedbackAnalysis, UUID(state[state_key]))
        experiment = await session.get(MarketingExperiment, UUID(state["experiment_id"]))
        completed = row.input_snapshot["completed_experiments"]
        assert len(completed) == 1 and completed[0]["experiment_id"] == str(experiment.id)
        assert completed[0]["result_data"] == experiment.result_data
        report[report_key]["frozen_experiment_result"] = completed[0]
        report[report_key]["report_for_plan_correction_ready"] = True


async def corrective_feedback(state: dict, report: dict) -> None:
    from app.core.database import async_session_factory
    from app.models.agent import Agent
    from app.models.agent_run import AgentRun
    from app.models.content import ContentVersion
    from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
    from app.models.publication import Publication
    from app.models.user import User
    from app.schemas.feedback import FeedbackCreate
    from app.services.feedback_service import FeedbackService

    if state.get("corrected_analysis_id"):
        raise RuntimeError("Corrective evidence already exists; preserve the recorded attempt")
    async with async_session_factory() as session:
        previous = await session.get(MarketingFeedbackAnalysis, UUID(state["closing_analysis_id"]))
        assert previous.generated_at is not None
        owner = await session.get(User, UUID(state["user_id"]))
        publications = [
            await session.get(Publication, UUID(pid)) for pid in state["publication_ids"]
        ]
        versions = [
            await session.get(ContentVersion, publication.content_version_id)
            for publication in publications
        ]
        assert len({version.content for version in versions}) == 1
        assert len(versions) == 4
        await FeedbackService(session).review(previous.id, owner, FeedbackAnalysisStatus.REJECTED)
        comment = (
            "Акт функциональной приёмки: проверены точные опубликованные версии четырёх "
            "публикаций baseline и experiment. Их тексты идентичны; выполнение proposed_change "
            "и принадлежность к вариантам с разной ясностью заголовка не подтверждены. "
            "Сравнение 100 и 150 просмотров является только описательной разницей групп, "
            "а не проверкой влияния заголовка. Необходимо явно учесть это ограничение."
        )
        feedback = await FeedbackService(session).create_feedback(
            previous.campaign_id,
            owner,
            FeedbackCreate(
                category="OTHER",
                publication_id=publications[0].id,
                comment=comment,
            ).model_dump(),
        )
        run = await session.get(AgentRun, previous.agent_run_id)
        analyst = await session.get(Agent, run.agent_id)
        analyst.system_prompt = Path("app/prompts/marketing_analyst.md").read_text(encoding="utf-8")
        await session.commit()
        analysis = await FeedbackService(session).prepare_analysis(
            previous.campaign_id, requested_by_user_id=owner.id
        )
        assert analysis.id not in {previous.id, UUID(state["analysis_id"])}
        assert str(feedback.id) in analysis.input_snapshot["feedback_ids"]
        design = analysis.input_snapshot["completed_experiments"][0]["design_validation"]
        assert design["proposed_change_execution_verified"] is False
        state["corrected_analysis_id"] = str(analysis.id)
        state["corrected_task_id"] = str(analysis.task_id)
        report["corrective_evidence"] = {
            "status": "PASS",
            "rejected_analysis_id": str(previous.id),
            "previous_result_preserved": True,
            "feedback_id": str(feedback.id),
            "published_texts_equal": True,
            "checked_content_version_ids": [str(version.id) for version in versions],
            "new_analysis_id": str(analysis.id),
            "new_evidence_fingerprint": analysis.evidence_fingerprint,
        }


def result_sha256(result: dict) -> str:
    return hashlib.sha256(
        json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


async def plan_correction(state: dict, report: dict) -> None:
    from sqlalchemy import select

    from app.core.config import settings
    from app.core.database import async_session_factory
    from app.models.agent import Agent, AgentStatus
    from app.models.approval import Approval
    from app.models.content import ContentItem, ContentVersion
    from app.models.marketing_feedback import MarketingFeedbackAnalysis
    from app.models.publication import Publication
    from app.models.task import Task
    from app.models.user import User
    from app.schemas.feedback import FeedbackAnalystResult

    if state.get("plan_correction_plan_id"):
        raise RuntimeError("Plan correction already queued; use verify-plan without repeating AI")
    corrected_id = UUID(state["corrected_analysis_id"])
    reviewed = report["corrected_post_experiment_model_analysis"]
    assert reviewed["status"] == "PASS"
    async with async_session_factory() as session:
        analysis = await session.get(MarketingFeedbackAnalysis, corrected_id)
        owner = await session.get(User, UUID(state["user_id"]))
        assert analysis is not None and owner is not None and analysis.generated_at is not None
        assert str(analysis.campaign_id) == state["campaign_id"]
        fields = {key: getattr(analysis, key) for key in FeedbackAnalystResult.model_fields}
        assert result_sha256(fields) == result_sha256(reviewed["result"])
        review_path = (
            Path(__file__).resolve().parents[2]
            / "docs/acceptance/ai-analytics-semantic-review-2026-12-01.json"
        )
        semantic = json.loads(review_path.read_text(encoding="utf-8"))[
            "corrected_post_experiment_review"
        ]
        assert semantic["status"] == "PASS" and semantic["analysis_id"] == str(corrected_id)
        assert semantic["canonical_result_sha256"] == result_sha256(fields)
        existing_source = await session.scalar(
            select(ContentItem.id).where(
                ContentItem.campaign_id == analysis.campaign_id,
                ContentItem.metadata_["acceptance_phase"].astext == "plan-correction",
            )
        )
        if existing_source is not None:
            raise RuntimeError("Synthetic source already exists; inspect before explicit recovery")
        async with await api_client(owner) as client:
            accepted = await client.post(f"/api/v1/feedback-analysis/{analysis.id}/accept")
            assert accepted.status_code == 200 and accepted.json()["status"] == "ACCEPTED"
        director = await session.scalar(select(Agent).where(Agent.slug == "marketing_director"))
        if director is None:
            director = Agent(
                name="Marketing Director",
                slug="marketing_director",
                role="marketing_director",
                system_prompt=Path("app/prompts/marketing_director.md").read_text(encoding="utf-8"),
                model=settings.openai_default_model,
                status=AgentStatus.ACTIVE,
                autonomy_level=3,
                settings={},
            )
            session.add(director)
            await session.flush()
        assert director.status is AgentStatus.ACTIVE
        source_task = Task(
            campaign_id=analysis.campaign_id,
            task_type="MANUAL",
            title="SYNTHETIC plan-correction source; never publish",
            status="COMPLETED",
            assigned_agent_id=director.id,
            input_data={"fixture": True, "acceptance_phase": "plan-correction"},
            output_data={},
        )
        session.add(source_task)
        await session.flush()
        article = ContentItem(
            campaign_id=analysis.campaign_id,
            source_task_id=source_task.id,
            content_type="ARTICLE",
            title="СИНТЕТИЧЕСКАЯ СТАТЬЯ: проверка редакционного изменения; не публиковать",
            status="APPROVED",
            author_agent_id=director.id,
            metadata_={"fixture": True, "acceptance_phase": "plan-correction"},
        )
        session.add(article)
        await session.flush()
        article_text = "\n\n".join(
            [
                "Перед сравнением заголовков руководитель фиксирует проверяемое изменение, "
                "исходную версию, выбранную метрику и окно наблюдения. Без описания реально "
                "выполненного изменения различие результатов нельзя связывать с заголовком.",
                "Для baseline и experiment сохраняют точные версии публикаций и подтверждение "
                "их принадлежности к вариантам. Если тексты одинаковы и различие заголовков "
                "не подтверждено, сравнение групп остаётся описательным наблюдением.",
                "Канал, время публикации и состав аудитории могут влиять на наблюдаемые "
                "значения. Поэтому редакционный пилот заранее задаёт сопоставимые условия "
                "и раскрывает ограничения, которые не удалось проконтролировать.",
                "Измеренный ноль отличается от отсутствующего показателя. Просмотры могут "
                "быть доступны при неизвестных показах или кликах; в таком случае CTR, "
                "конверсию, продажи и ROI не выводят из одних просмотров.",
                "После наблюдения команда сопоставляет факт с целью, отмечает покрытие "
                "данных и решает, нужно ли уточнить дизайн следующей проверки. Новый "
                "медиаплан остаётся предложением до отдельного решения человека.",
            ]
        )
        version = ContentVersion(
            content_item_id=article.id,
            version_number=1,
            content=article_text,
            structured_content={"title": article.title, "body": article_text, "fixture": True},
            created_by_agent_id=director.id,
        )
        session.add(version)
        await session.flush()
        article.current_version_id = version.id
        session.add(
            Approval(
                object_type="CONTENT_ITEM",
                object_id=article.id,
                subject_version=1,
                status="APPROVED",
                requested_by_agent_id=director.id,
                reviewed_by_user_id=owner.id,
                comment="Explicitly authorized synthetic source in disposable acceptance only.",
                subject_snapshot={"content_version_id": str(version.id), "fixture": True},
                metadata_={"fixture": True},
                resolved_at=datetime.now(UTC),
            )
        )
        publications = list(
            await session.scalars(
                select(Publication).where(Publication.campaign_id == analysis.campaign_id)
            )
        )
        before_publications = {
            str(row.id): [row.status.value, str(row.content_version_id), row.external_id]
            for row in publications
        }
        await session.commit()
        start = (datetime.now(UTC) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        end = start + timedelta(days=7)
        async with await api_client(owner) as client:
            queued = await client.post(
                f"/api/v1/campaigns/{analysis.campaign_id}/publication-plans/generate",
                json={
                    "planning_horizon_start": start.isoformat(),
                    "planning_horizon_end": end.isoformat(),
                    "channels": ["TELEGRAM", "VK"],
                    "total_items": 2,
                    "feedback_analysis_id": str(corrected_id),
                },
            )
            assert queued.status_code == 202, f"Plan generation HTTP {queued.status_code}"
            plan = queued.json()
        state["plan_correction_plan_id"] = plan["id"]
        state["plan_correction_run_id"] = plan["generated_by_agent_run_id"]
        state["plan_correction_article_id"] = str(article.id)
        state["plan_correction_article_version_id"] = str(version.id)
        state["plan_correction_publications_before"] = before_publications
        report["plan_correction_preparation"] = {
            "status": "PASS",
            "accepted_corrected_analysis_id": str(corrected_id),
            "accepted_result_sha256": result_sha256(fields),
            "synthetic_approved_article": {
                "id": str(article.id),
                "version_id": str(version.id),
                "fixture_only": True,
                "title": article.title,
            },
            "plan_id": plan["id"],
            "agent_run_id": plan["generated_by_agent_run_id"],
            "requested_items": 2,
            "planning_horizon_start": start.isoformat(),
            "planning_horizon_end": end.isoformat(),
            "external_publications_requested": 0,
        }


async def verify_plan(state: dict, report: dict) -> None:
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.models.agent_run import AgentRun
    from app.models.marketing_feedback import MarketingFeedbackAnalysis
    from app.models.publication import Publication
    from app.models.task import Task
    from app.models.user import User
    from app.schemas.feedback import FeedbackAnalystResult
    from app.services.feedback_service import FeedbackService
    from app.services.publication_plan_service import PublicationPlanService

    async with async_session_factory() as session:
        run = await session.get(AgentRun, UUID(state["plan_correction_run_id"]))
        assert run is not None
        if run.status.value != "COMPLETED":
            raise RuntimeError(
                f"Plan pending/failed: run={run.status.value}; safe_code={run.error_code}"
            )
        task = await session.get(Task, run.task_id)
        assert task is not None and task.status.value == "COMPLETED"
        plan = await PublicationPlanService(session).get_plan(
            UUID(state["plan_correction_plan_id"])
        )
        assert plan.status.value == "WAITING_APPROVAL" and len(plan.items) == 2
        assert plan.approved_at is None and plan.approved_by_user_id is None
        assert str(plan.feedback_analysis_id) == state["corrected_analysis_id"]
        analysis = await session.get(
            MarketingFeedbackAnalysis, UUID(state["corrected_analysis_id"])
        )
        assert analysis is not None and analysis.status.value == "ACCEPTED"
        fields = {key: getattr(analysis, key) for key in FeedbackAnalystResult.model_fields}
        assert result_sha256(fields) == result_sha256(
            report["corrected_post_experiment_model_analysis"]["result"]
        )
        expected = await FeedbackService(session).accepted_snapshot(
            analysis.id, analysis.campaign_id
        )
        expected = {**expected, "summary": analysis.summary, "status": analysis.status.value}
        snapshot = run.input_data["publication_plan_snapshot"]
        frozen = snapshot["accepted_feedback_analysis"]
        assert frozen == expected
        assert snapshot["article_version_ids"] == [state["plan_correction_article_version_id"]]
        digests = {row["source_content_version_id"]: row for row in snapshot["article_digests"]}
        assert all(
            item.status.value == "PLANNED"
            and str(item.source_content_version_id) == state["plan_correction_article_version_id"]
            and item.source_claim_ids
            and set(item.source_claim_ids)
            <= {
                claim["claim_id"]
                for claim in digests[str(item.source_content_version_id)]["allowed_claims"]
            }
            and plan.planning_horizon_start <= item.scheduled_at <= plan.planning_horizon_end
            for item in plan.items
        )
        publications = list(
            await session.scalars(
                select(Publication).where(Publication.campaign_id == analysis.campaign_id)
            )
        )
        after_publications = {
            str(row.id): [row.status.value, str(row.content_version_id), row.external_id]
            for row in publications
        }
        assert after_publications == state["plan_correction_publications_before"]
        owner = await session.get(User, UUID(state["user_id"]))
        async with await api_client(owner) as client:
            detail = await client.get(f"/api/v1/publication-plans/{plan.id}")
            listing = await client.get(
                f"/api/v1/campaigns/{analysis.campaign_id}/publication-plans"
            )
            assert detail.status_code == 200 and listing.status_code == 200
            dto = detail.json()
            assert dto["status"] == "WAITING_APPROVAL" and len(dto["items"]) == 2
            assert any(row["id"] == str(plan.id) for row in listing.json())
        report["real_model_plan_correction"] = {
            "status": "PASS",
            "model": run.model,
            "agent_run_id": str(run.id),
            "task_id": str(task.id),
            "task_status": task.status.value,
            "plan_id": str(plan.id),
            "plan_status": plan.status.value,
            "accepted_analysis_id": str(analysis.id),
            "accepted_result_sha256": result_sha256(fields),
            "frozen_accepted_report_sha256": result_sha256(frozen),
            "frozen_report_matches_accepted_source": True,
            "repair_attempted": bool(run.output_data.get("repair_attempted")),
            "requires_separate_human_plan_approval": True,
            "api_detail_and_listing_readable": True,
            "external_publications_requested": 0,
            "publication_rows_unchanged": True,
            "source_article_digests": snapshot["article_digests"],
            "items": dto["items"],
        }


async def main(args) -> None:
    guard()  # Must execute before importing app or constructing any business engine.
    state_path, report_path = Path(args.state), Path(args.report)
    if args.phase == "seed":
        await seed(state_path, report_path)
        return
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["fixture"] == "ai_analytics_acceptance_20261201"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if args.phase == "dispatch":
        from app.core.database import async_session_factory
        from app.services.task_dispatcher_service import TaskDispatcherService

        async with async_session_factory() as session:
            ids = await TaskDispatcherService(session).dispatch_ready_tasks(
                campaign_ids=(UUID(state["campaign_id"]),)
            )
            report["dispatch"] = {"status": "PASS", "task_ids": [str(value) for value in ids]}
    elif args.phase == "verify-analysis":
        await verify_analysis(state, report)
    elif args.phase == "experiment":
        await experiment(state, report)
    elif args.phase == "verify-experiment":
        await verify_experiment(state, report)
    elif args.phase == "close-loop":
        await close_loop(state, report)
    elif args.phase == "verify-loop":
        await verify_loop(state, report)
    elif args.phase == "corrective-feedback":
        await corrective_feedback(state, report)
    elif args.phase == "verify-corrected":
        await verify_loop(
            state,
            report,
            state_key="corrected_analysis_id",
            report_key="corrected_post_experiment_model_analysis",
        )
    elif args.phase == "plan-correction":
        await plan_correction(state, report)
    elif args.phase == "verify-plan":
        await verify_plan(state, report)
    elif args.phase == "report":
        post_report_key = (
            "corrected_post_experiment_model_analysis"
            if state.get("corrected_analysis_id")
            else "post_experiment_model_analysis"
        )
        report["overall_automated"] = (
            "PASS"
            if all(
                key in report
                for key in [
                    "real_model_analysis",
                    "experiment_worker",
                    post_report_key,
                    "real_model_plan_correction",
                ]
            )
            else "INCOMPLETE"
        )
        report["production_mutations"] = False
        review_path = (
            Path(__file__).resolve().parents[2]
            / "docs/acceptance/ai-analytics-semantic-review-2026-12-01.json"
        )
        review = json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else {}
        post_review = review.get(
            "corrected_post_experiment_review"
            if state.get("corrected_analysis_id")
            else "post_experiment_review"
        )
        review_complete = (
            review.get("status") == "PASS"
            and review.get("analysis_id") == state["analysis_id"]
            and isinstance(post_review, dict)
            and post_review.get("status") == "PASS"
            and post_review.get("analysis_id")
            == state.get("corrected_analysis_id", state.get("closing_analysis_id"))
        )
        if review_complete:
            for key, expected in [
                ("real_model_analysis", review.get("canonical_result_sha256")),
                (post_report_key, post_review.get("canonical_result_sha256")),
            ]:
                actual = hashlib.sha256(
                    json.dumps(
                        report[key]["result"],
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode()
                ).hexdigest()
                if actual != expected:
                    review_complete = False
        report["semantic_review"] = {
            "status": "PASS" if review_complete else "INCOMPLETE",
            "artifact": "docs/acceptance/ai-analytics-semantic-review-2026-12-01.json",
        }
        report["overall"] = (
            "PASS" if report["overall_automated"] == "PASS" and review_complete else "INCOMPLETE"
        )
    save(state_path, state)
    save(report_path, report)
    print(json.dumps({"phase": args.phase, "status": "PASS", "report": str(report_path)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase",
        required=True,
        choices=[
            "seed",
            "dispatch",
            "verify-analysis",
            "experiment",
            "verify-experiment",
            "close-loop",
            "verify-loop",
            "corrective-feedback",
            "verify-corrected",
            "plan-correction",
            "verify-plan",
            "report",
        ],
    )
    parser.add_argument("--state", required=True)
    parser.add_argument("--report", required=True)
    asyncio.run(main(parser.parse_args()))
