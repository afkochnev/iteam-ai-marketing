"""Deterministic rendering fixtures for an ephemeral CI database, never a model run.

No browser routes are mocked. The real API and normal password authentication
read these clearly labelled fixtures. Real-model acceptance evidence is separate.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


def guard() -> None:
    database = make_url(os.environ.get("DATABASE_URL", ""))
    redis = urlsplit(os.environ.get("REDIS_URL", ""))
    if not (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("ITEAM_BROWSER_CI_DISPOSABLE") == "1"
        and os.environ.get("APP_ENV") == "development"
        and database.drivername == "postgresql+asyncpg"
        and database.host in {"127.0.0.1", "localhost"}
        and database.port == 15434
        and database.database == "iteam_browser_ci"
        and database.username == "browser_ci"
        and redis.scheme == "redis"
        and redis.hostname in {"127.0.0.1", "localhost"}
        and redis.port == 16384
        and redis.path == "/1"
        and os.environ.get("AI_AUTOMATION_ENABLED", "false") == "false"
    ):
        raise RuntimeError("BROWSER_CI_DISPOSABLE_SCOPE_REQUIRED")
    forbidden = (
        "OPENAI_API_KEY",
        "OPENAI_VECTOR_STORE_ID",
        "TELEGRAM_BOT_TOKEN",
        "VK_ACCESS_TOKEN",
        "VK_CREDENTIALS_FILE",
        "VK_METRICS_ACCESS_TOKEN",
        "TELEGRAM_METRICS_SESSION",
        "STUDIO_WORDPRESS_URL",
        "STUDIO_WORDPRESS_PRODUCTION_CREDENTIALS_FILE",
    )
    enabled = (
        "TELEGRAM_PUBLISHING_ENABLED",
        "VK_PUBLISHING_ENABLED",
        "TELEGRAM_METRICS_ENABLED",
        "VK_METRICS_ENABLED",
        "METRICS_SYNC_ENABLED",
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED",
        "STUDIO_WEBSITE_SANDBOX_ENABLED",
    )
    if any(os.environ.get(key) for key in forbidden) or any(
        os.environ.get(key, "false") != "false" for key in enabled
    ):
        raise RuntimeError("BROWSER_CI_EXTERNAL_CAPABILITIES_FORBIDDEN")


async def seed(manifest: Path) -> None:
    from sqlalchemy import func, select

    from app.core.database import async_session_factory, engine
    from app.core.security import hash_password
    from app.models.agent import Agent
    from app.models.approval import Approval
    from app.models.campaign import Campaign
    from app.models.campaign_kpi import CampaignKPI
    from app.models.content import ContentItem, ContentVersion
    from app.models.marketing_experiment import (
        MarketingExperiment,
        MarketingExperimentPublication,
    )
    from app.models.marketing_feedback import MarketingFeedbackAnalysis
    from app.models.optimization import (
        CampaignOptimizationAction,
        CampaignOptimizationProposal,
    )
    from app.models.publication import Publication
    from app.models.publication_metrics import PublicationMetricsSnapshot
    from app.models.publication_plan import PublicationPlan, PublicationPlanItem
    from app.models.task import Task
    from app.models.user import User
    from app.models.workspace import (
        DEFAULT_WORKSPACE_ID,
        Workspace,
        WorkspaceMembership,
    )
    from app.seed import seed_agents
    from app.services.feedback_service import FeedbackService
    from app.services.publication_planner_digest import build_article_planning_digest

    password = os.environ.get("ITEAM_E2E_PASSWORD", "")
    email = os.environ.get("ITEAM_E2E_EMAIL", "")
    if len(password) < 32 or email != "browser-ci@example.com" or manifest.exists():
        raise RuntimeError("FRESH_BROWSER_CI_ACCOUNT_AND_MANIFEST_REQUIRED")
    async with async_session_factory() as session:
        if await session.scalar(select(func.count()).select_from(User)) or await session.scalar(
            select(func.count()).select_from(Campaign)
        ):
            raise RuntimeError("BROWSER_CI_REQUIRES_EMPTY_DISPOSABLE_DATABASE")
    await seed_agents()
    now = datetime.now(UTC).replace(microsecond=0)
    async with async_session_factory() as session:
        owner = User(
            email=email,
            password_hash=hash_password(password),
            full_name="Browser CI synthetic reviewer",
            role="ADMIN",
            is_active=True,
        )
        session.add(owner)
        await session.flush()
        workspace = await session.get(Workspace, DEFAULT_WORKSPACE_ID)
        if workspace is None or not workspace.is_default:
            raise RuntimeError("MIGRATED_DEFAULT_WORKSPACE_REQUIRED")
        session.add(
            WorkspaceMembership(
                workspace_id=workspace.id, user_id=owner.id, role="WORKSPACE_ADMIN", is_active=True
            )
        )
        analyst = await session.scalar(select(Agent).where(Agent.slug == "marketing_analyst"))
        assert analyst is not None
        campaign = Campaign(
            name="CI deterministic browser rendering fixture",
            goal="600 измеренных просмотров",
            description="Synthetic CI fixture; no real model or external publication.",
            status="ACTIVE",
            strategy_version=1,
            strategy={"fixture": True},
            created_by=owner.id,
        )
        session.add(campaign)
        await session.flush()
        task = Task(
            campaign_id=campaign.id,
            task_type="MANUAL",
            status="COMPLETED",
            priority="NORMAL",
            title="CI fixture source; never execute",
            assigned_agent_id=analyst.id,
            input_data={"fixture": True},
            output_data={},
        )
        session.add(task)
        await session.flush()
        publications, versions, snapshots = [], [], []
        for index, (channel, views) in enumerate(
            (("VK", 120), ("TELEGRAM", 80), ("VK", 180), ("TELEGRAM", 120))
        ):
            item = ContentItem(
                campaign_id=campaign.id,
                source_task_id=task.id,
                content_type="SOCIAL_POST",
                title=f"CI post {index + 1}",
                status="APPROVED",
                author_agent_id=analyst.id,
                channel=channel,
                metadata_={"deterministic_ci_fixture": True},
            )
            session.add(item)
            await session.flush()
            version = ContentVersion(
                content_item_id=item.id,
                version_number=1,
                content=(
                    "Измеренный ноль отличается от отсутствующих данных. "
                    "Проверяйте версии и ограничения."
                ),
                structured_content={"fixture": True},
                created_by_user_id=owner.id,
            )
            session.add(version)
            await session.flush()
            item.current_version_id = version.id
            published = now - timedelta(days=7 if index < 2 else 3)
            publication = Publication(
                campaign_id=campaign.id,
                content_item_id=item.id,
                content_version_id=version.id,
                channel=channel,
                status="PUBLISHED",
                published_at=published,
                external_id=f"offline-ci-only-{index}",
            )
            session.add(publication)
            await session.flush()
            snapshot = PublicationMetricsSnapshot(
                publication_id=publication.id,
                channel=channel,
                observed_at=published + timedelta(hours=1),
                source="MANUAL",
                provider=None,
                views=views,
                impressions=None,
                reactions=0,
                likes=0 if channel == "VK" else None,
                comments=0,
                shares=0,
                clicks=0 if channel == "VK" else None,
                subscribers=None,
                metadata_={"deterministic_ci_fixture": True},
            )
            session.add(snapshot)
            await session.flush()
            publications.append(publication)
            versions.append(version)
            snapshots.append(snapshot)
        for metric, channel, target in (
            ("VIEWS", None, 600),
            ("CLICKS", "VK", 2),
            ("CTR", None, 0.1),
        ):
            session.add(
                CampaignKPI(
                    campaign_id=campaign.id,
                    metric=metric,
                    channel=channel,
                    target_value=target,
                    comparison="GTE",
                    period_start=now - timedelta(days=9),
                    period_end=now,
                    description="Deterministic browser CI target",
                    is_active=True,
                )
            )
        evidence = [{"type": "metrics_snapshot", "id": str(row.id)} for row in snapshots[:2]]
        spec = {
            "hypothesis": "CI: проверить наблюдения без причинного вывода",
            "proposed_change": "Заранее зафиксировать варианты и условия следующего пилота.",
            "success_metric": "VIEWS",
            "minimum_observation_requirement": "CI rendering fixture",
        }
        recommendation = {
            "recommendation": (
                "Согласуйте проверяемые варианты; не выбирайте победителя по этим данным."
            ),
            "category": "EXPERIMENT",
            "priority": "HIGH",
            "evidence_refs": evidence,
            "expected_effect": "Качество проверки, без обещания числового эффекта.",
            "proposed_action": {
                "type": "EXPERIMENT",
                "target_entity_type": "CAMPAIGN",
                "target_entity_id": str(campaign.id),
                "target_version_id": None,
                "reason": "Описательные средние не доказывают влияние варианта.",
                "expected_effect": "Уточнить дизайн проверки.",
                "priority": "HIGH",
                "evidence_refs": evidence,
                "experiment_spec": spec,
            },
        }
        frozen = {
            "fixture_type": "DETERMINISTIC_CI_NOT_REAL_MODEL",
            "model_requests": 0,
            "campaign_id": str(campaign.id),
            "strategy_version": 1,
            "publication_ids": [str(row.id) for row in publications],
            "content_version_ids": [str(row.id) for row in versions],
            "metrics_snapshot_ids": [str(row.id) for row in snapshots],
            "publication_metrics_snapshot_ids": [str(row.id) for row in snapshots],
            "marketing_feedback_ids": [],
            "feedback_ids": [],
            "data_quality": {
                "published_publication_count": 4,
                "publications_with_metrics": 4,
                "human_feedback_count": 0,
            },
            "optimization_target_allowlist": {
                "campaign": {"id": str(campaign.id), "strategy_version": 1},
                "content": [],
                "publication_plans": [],
            },
        }
        analyses = []
        for index, status in enumerate(("ACCEPTED", "REJECTED", "ACCEPTED")):
            analysis = MarketingFeedbackAnalysis(
                campaign_id=campaign.id,
                status=status,
                strategy_version=1,
                summary=f"CI deterministic report {index + 1}: 500 просмотров; CTR неизвестен.",
                input_snapshot=frozen,
                findings=[
                    {
                        "observation": "Измерены 500 просмотров при цели 600.",
                        "type": "KPI",
                        "confidence": "HIGH",
                        "evidence_refs": evidence,
                    }
                ],
                recommendations=[recommendation],
                experiment_ideas=[spec],
                limitations=["CI deterministic fixture, не результат реального AI."],
                evidence_fingerprint=hashlib.sha256(f"browser-ci-{index}".encode()).hexdigest(),
                trigger_source="MANUAL",
                interpretations=[],
                generated_at=now,
                reviewed_by_user_id=owner.id,
                reviewed_at=now,
            )
            session.add(analysis)
            await session.flush()
            analyses.append(analysis)
        proposal = CampaignOptimizationProposal(
            campaign_id=campaign.id,
            feedback_analysis_id=analyses[0].id,
            strategy_version=1,
            status="APPLIED",
            summary="CI deterministic recommendation",
            reviewed_by_user_id=owner.id,
            reviewed_at=now,
        )
        session.add(proposal)
        await session.flush()
        action = CampaignOptimizationAction(
            proposal_id=proposal.id,
            position=1,
            type="EXPERIMENT",
            target_entity_type="CAMPAIGN",
            target_entity_id=campaign.id,
            target_version_id=None,
            reason=recommendation["proposed_action"]["reason"],
            expected_effect="Уточнить дизайн проверки.",
            priority="HIGH",
            evidence_refs=evidence,
            status="APPLIED",
            source_recommendation_index=0,
            experiment_spec=spec,
            applied_by_user_id=owner.id,
            applied_at=now,
        )
        session.add(action)
        await session.flush()
        experiment = MarketingExperiment(
            campaign_id=campaign.id,
            source_optimization_action_id=action.id,
            **spec,
            baseline_start=now - timedelta(days=8),
            baseline_end=now - timedelta(days=5),
            experiment_start=now - timedelta(days=4),
            experiment_end=now - timedelta(days=1),
            status="COMPLETED",
            result_summary="CI: baseline 100, experiment 150; только описательное сравнение.",
            limitations=["Тексты одинаковы; гипотеза изменения не проверена."],
            result_data={
                "fixture": True,
                "baseline_snapshot_ids": [str(row.id) for row in snapshots[:2]],
                "used_snapshot_ids": [str(row.id) for row in snapshots],
            },
            created_by_user_id=owner.id,
            approved_by_user_id=owner.id,
            approved_at=now,
        )
        session.add(experiment)
        await session.flush()
        for index, publication in enumerate(publications):
            session.add(
                MarketingExperimentPublication(
                    experiment_id=experiment.id,
                    publication_id=publication.id,
                    content_version_id=publication.content_version_id,
                    role="BASELINE" if index < 2 else "EXPERIMENT",
                )
            )
        article = ContentItem(
            campaign_id=campaign.id,
            source_task_id=task.id,
            content_type="ARTICLE",
            title="CI: как проверять маркетинговую гипотезу",
            status="APPROVED",
            author_agent_id=analyst.id,
            metadata_={"deterministic_ci_fixture": True},
        )
        session.add(article)
        await session.flush()
        article_text = "\n\n".join(
            [
                "Перед сравнением руководитель фиксирует проверяемое изменение, точные версии "
                "и окно наблюдения. Без подтверждения изменения нельзя связывать разницу "
                "результатов с заголовком.",
                "Измеренный ноль отличается от отсутствующего показателя. При неизвестных "
                "показах CTR нельзя вычислить из просмотров. Сохраняйте ограничения "
                "исходных данных.",
                "После наблюдения команда сравнивает факт с целью и проверяет покрытие "
                "данных. Новый медиаплан остаётся предложением до отдельного решения человека.",
            ]
        )
        article_version = ContentVersion(
            content_item_id=article.id,
            version_number=1,
            content=article_text,
            structured_content={"title": article.title, "body": article_text},
            created_by_user_id=owner.id,
        )
        session.add(article_version)
        await session.flush()
        article.current_version_id = article_version.id
        session.add(
            Approval(
                object_type="CONTENT_ITEM",
                object_id=article.id,
                subject_version=1,
                status="APPROVED",
                requested_by_agent_id=analyst.id,
                reviewed_by_user_id=owner.id,
                comment="Deterministic CI source only",
                subject_snapshot={"content_version_id": str(article_version.id)},
                metadata_={"fixture": True},
                resolved_at=now,
            )
        )
        plan = PublicationPlan(
            campaign_id=campaign.id,
            status="WAITING_APPROVAL",
            planning_horizon_start=now + timedelta(days=1),
            planning_horizon_end=now + timedelta(days=8),
            timezone_policy="Europe/Budapest",
            created_by_user_id=owner.id,
            feedback_analysis_id=analyses[2].id,
        )
        session.add(plan)
        await session.flush()
        claim = build_article_planning_digest(article_version, article.title)["allowed_claims"][0]
        session.add(
            PublicationPlanItem(
                publication_plan_id=plan.id,
                position=1,
                scheduled_at=now + timedelta(days=2),
                channel="VK",
                source_content_item_id=article.id,
                source_content_version_id=article_version.id,
                topic="Проверьте дизайн сравнения",
                angle="Сначала фиксируются варианты",
                purpose="Сопоставимое решение по данным",
                format="Практическое правило",
                message_brief=claim["claim"],
                source_claim_ids=[claim["claim_id"]],
                source_support_summary=claim["claim"],
                status="PLANNED",
            )
        )
        await session.commit()
        # A separate exact frozen source is stale solely because its business
        # goal changed. No provider, AgentRun, worker or review command executes.
        freshness_campaign = Campaign(
            name="CI isolated analysis freshness regression",
            goal="CI original frozen business goal",
            description="Deterministic freshness fixture; never a model result.",
            status="ACTIVE",
            strategy_version=1,
            strategy={"fixture": "analysis-freshness-112"},
            created_by=owner.id,
        )
        session.add(freshness_campaign)
        await session.commit()
        freshness_source = await FeedbackService(session).prepare_analysis(
            freshness_campaign.id, requested_by_user_id=owner.id
        )
        assert freshness_source is not None
        freshness_task = await session.get(Task, freshness_source.task_id)
        assert freshness_task is not None
        freshness_task.status = "COMPLETED"
        freshness_task.started_at = freshness_task.completed_at = now - timedelta(hours=25)
        freshness_source.summary = "CI frozen source: original business goal; zero model calls."
        freshness_source.generated_at = now - timedelta(hours=25)
        freshness_source.created_at = now - timedelta(hours=25)
        freshness_campaign.goal = "CI revised business goal awaiting a new interpretation"
        await session.commit()
        values = {
            "fixture_type": "DETERMINISTIC_CI_NOT_REAL_MODEL",
            "campaign_id": str(campaign.id),
            "model_requests": 0,
            "external_publications": 0,
            "fixture_publications": 4,
            "analysis_ids": [str(row.id) for row in analyses],
            "experiment_id": str(experiment.id),
            "plan_id": str(plan.id),
            "normal_password_authentication": True,
            "freshness_campaign_id": str(freshness_campaign.id),
            "freshness_source_analysis_id": str(freshness_source.id),
            "freshness_source_status": freshness_source.status.value,
            "freshness_source_input_digest": freshness_source.input_snapshot_digest,
        }
    await engine.dispose()
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    print("DETERMINISTIC_BROWSER_CI_FIXTURE_READY")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    arguments = parser.parse_args()
    guard()
    asyncio.run(seed(arguments.manifest))
