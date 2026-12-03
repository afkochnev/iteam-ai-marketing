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
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


def require_plain_database_urls() -> None:
    # Driver/client URL query options can override the host or logical database
    # after its parsed path has passed the scope checks below.
    if any(
        marker in os.environ.get(key, "")
        for key in ("DATABASE_URL", "REDIS_URL")
        for marker in ("?", "#")
    ):
        raise RuntimeError("BROWSER_FIXTURE_URL_OPTIONS_FORBIDDEN")


def guard() -> None:
    require_plain_database_urls()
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
        and not os.environ.get("WORKER_ROLE")
        and not os.environ.get("SCHEDULER_ROLE")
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


def claims_fixture_guard() -> None:
    """Allow the strict CI target or a separately verified owned #113 browser DB."""
    require_plain_database_urls()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        guard()
        return
    token = os.environ.get("ITEAM_E2E_OWNED_LAB_TOKEN", "")
    database = make_url(os.environ.get("DATABASE_URL", ""))
    redis = urlsplit(os.environ.get("REDIS_URL", ""))
    if not (
        re.fullmatch(r"analysis_113_[0-9a-f]{12}", token)
        and os.environ.get("ITEAM_E2E_OWNED_LAB_DISPOSABLE") == "1"
        and os.environ.get("APP_ENV") == "test"
        and database.drivername == "postgresql+asyncpg"
        and database.host == f"iteam_{token}_postgres"
        and database.port == 5432
        and database.database == f"iteam_{token}_browser_test"
        and database.username == "analysis_test"
        and redis.scheme == "redis"
        and redis.hostname == f"iteam_{token}_redis"
        and redis.port == 6379
        and redis.path == "/1"
        and os.environ.get("AI_AUTOMATION_ENABLED", "false") == "false"
        and not os.environ.get("WORKER_ROLE")
        and not os.environ.get("SCHEDULER_ROLE")
    ):
        raise RuntimeError("EXACT_OWNED_CLAIMS_BROWSER_DATABASE_REQUIRED")
    forbidden = (
        "OPENAI_API_KEY",
        "OPENAI_VECTOR_STORE_ID",
        "VK_ACCESS_TOKEN",
        "VK_CREDENTIALS_FILE",
        "TELEGRAM_BOT_TOKEN",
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
        raise RuntimeError("CLAIMS_FIXTURE_EXTERNAL_CAPABILITIES_FORBIDDEN")


def evaluation_fixture_guard() -> None:
    """Separate #114 scope; the reviewed #113 namespace remains unchanged."""
    require_plain_database_urls()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        guard()
        return
    token = os.environ.get("ITEAM_E2E_OWNED_LAB_TOKEN", "")
    database = make_url(os.environ.get("DATABASE_URL", ""))
    redis = urlsplit(os.environ.get("REDIS_URL", ""))
    if not (
        re.fullmatch(r"analysis_114_[0-9a-f]{12}", token)
        and os.environ.get("ITEAM_E2E_OWNED_LAB_DISPOSABLE") == "1"
        and os.environ.get("APP_ENV") == "test"
        and database.drivername == "postgresql+asyncpg"
        and database.host == f"iteam_{token}_postgres"
        and database.port == 5432
        and database.database == f"iteam_{token}_browser_test"
        and database.username == "analysis_test"
        and redis.scheme == "redis"
        and redis.hostname == f"iteam_{token}_redis"
        and redis.port == 6379
        and redis.path == "/1"
        and os.environ.get("AI_AUTOMATION_ENABLED", "false") == "false"
        and not os.environ.get("WORKER_ROLE")
        and not os.environ.get("SCHEDULER_ROLE")
    ):
        raise RuntimeError("EXACT_OWNED_EVALUATION_BROWSER_DATABASE_REQUIRED")
    forbidden = (
        "OPENAI_API_KEY",
        "OPENAI_VECTOR_STORE_ID",
        "VK_ACCESS_TOKEN",
        "VK_CREDENTIALS_FILE",
        "TELEGRAM_BOT_TOKEN",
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
        raise RuntimeError("EVALUATION_FIXTURE_EXTERNAL_CAPABILITIES_FORBIDDEN")


async def seed_evaluation_fixture(session, owner, analyst, now: datetime) -> dict:
    """Replay historical fixture clocks through actual plan/approval/evaluation services."""
    from sqlalchemy import select

    from app.models.campaign import Campaign
    from app.models.content import ContentItem, ContentVersion
    from app.models.marketing_experiment import (
        MarketingExperiment,
        MarketingExperimentPublication,
    )
    from app.models.marketing_feedback import MarketingFeedbackAnalysis
    from app.models.optimization import CampaignOptimizationAction, CampaignOptimizationProposal
    from app.models.publication import Publication
    from app.models.publication_metrics import PublicationMetricsSnapshot
    from app.models.task import Task
    from app.models.user import User
    from app.schemas.experiment import ExperimentApproveRequest, ExperimentEvaluationPlanCreate
    from app.services.experiment_service import ExperimentService

    evaluation_fixture_guard()
    name = "CI isolated formal experiment evaluation — no provider execution"
    if await session.scalar(select(Campaign.id).where(Campaign.name == name)):
        raise RuntimeError("EVALUATION_FIXTURE_ALREADY_EXISTS_PRESERVE_ITS_HISTORY")
    campaign = Campaign(
        name=name,
        goal="Проверить формальные критерии без вывода о причинном эффекте.",
        description="Deterministic historical replay; no real publication, AI or owner decision.",
        status="ACTIVE",
        strategy_version=1,
        strategy={"fixture": "experiment-evaluation-114"},
        created_by=owner.id,
        created_at=now - timedelta(days=10),
    )
    session.add(campaign)
    await session.flush()
    source_task = Task(
        campaign_id=campaign.id,
        task_type="MANUAL",
        status="COMPLETED",
        priority="NORMAL",
        title="Synthetic evaluation sources; never execute",
        assigned_agent_id=analyst.id,
        input_data={"fixture": True},
        output_data={"fixture": True},
        created_at=now - timedelta(days=10),
    )
    session.add(source_task)
    await session.flush()
    approval_clock = now - timedelta(days=4, hours=12)
    final_clock = now - timedelta(hours=12)
    cases = {}
    for label, experimental_views in (
        ("MET", (150, 150)),
        ("NOT_MET", (110, 110)),
        ("INSUFFICIENT_DATA", (150, None)),
        ("LEGACY", (150, 150)),
    ):
        source = MarketingFeedbackAnalysis(
            campaign_id=campaign.id,
            status="ACCEPTED",
            strategy_version=1,
            summary=f"Synthetic stored source for {label}; not a model response.",
            input_snapshot={"fixture_type": "DETERMINISTIC_NOT_REAL_MODEL", "case": label},
            findings=[],
            recommendations=[],
            experiment_ideas=[],
            interpretations=[],
            limitations=["Synthetic stored provenance only."],
            evidence_fingerprint=hashlib.sha256(f"evaluation-ci-{label}".encode()).hexdigest(),
            generated_at=now - timedelta(days=9),
            reviewed_at=now - timedelta(days=9),
            reviewed_by_user_id=owner.id,
            created_at=now - timedelta(days=9),
        )
        session.add(source)
        await session.flush()
        proposal = CampaignOptimizationProposal(
            campaign_id=campaign.id,
            feedback_analysis_id=source.id,
            strategy_version=1,
            status="APPLIED",
            summary="Synthetic stored experiment source; no application command.",
            reviewed_by_user_id=owner.id,
            reviewed_at=now - timedelta(days=9),
        )
        session.add(proposal)
        await session.flush()
        spec = {
            "hypothesis": f"Synthetic {label}: evaluate a fixed descriptive criterion",
            "proposed_change": "Synthetic fixture cohort; causal effect is not established.",
            "success_metric": "VIEWS",
            "minimum_observation_requirement": "Owner-defined minimum2.",
        }
        action = CampaignOptimizationAction(
            proposal_id=proposal.id,
            position=1,
            type="EXPERIMENT",
            target_entity_type="CAMPAIGN",
            target_entity_id=campaign.id,
            reason="Synthetic already-stored action.",
            expected_effect="No causal promise.",
            priority="HIGH",
            evidence_refs=[],
            status="APPLIED",
            experiment_spec=spec,
            source_recommendation_index=0,
            applied_by_user_id=owner.id,
            applied_at=now - timedelta(days=9),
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
            status="COMPLETED" if label == "LEGACY" else "DRAFT",
            result_summary="Legacy synthetic result: preserve without formal reassessment."
            if label == "LEGACY"
            else None,
            result_data={"deterministic_fixture": True, "legacy_marker": "unchanged"}
            if label == "LEGACY"
            else {},
            limitations=["Synthetic fixture; no causal evidence."],
            created_by_user_id=owner.id,
            created_at=now - timedelta(days=9),
            approved_by_user_id=owner.id if label == "LEGACY" else None,
            approved_at=approval_clock if label == "LEGACY" else None,
        )
        session.add(experiment)
        await session.flush()
        memberships = []
        for index, (role, days, value) in enumerate(
            (
                ("BASELINE", 7, 100),
                ("BASELINE", 6, 100),
                ("EXPERIMENT", 3, experimental_views[0]),
                ("EXPERIMENT", 2, experimental_views[1]),
            )
        ):
            item = ContentItem(
                campaign_id=campaign.id,
                source_task_id=source_task.id,
                content_type="SOCIAL_POST",
                title=f"Synthetic {label} {role} {index}",
                status="APPROVED",
                author_agent_id=analyst.id,
                channel="VK",
                metadata_={"deterministic_ci_fixture": True},
            )
            session.add(item)
            await session.flush()
            version = ContentVersion(
                content_item_id=item.id,
                version_number=1,
                content="Синтетический источник, без внешней публикации.",
                structured_content={"fixture": True},
                created_by_user_id=owner.id,
            )
            session.add(version)
            await session.flush()
            item.current_version_id = version.id
            published = now - timedelta(days=days)
            publication = Publication(
                campaign_id=campaign.id,
                content_item_id=item.id,
                content_version_id=version.id,
                channel="VK",
                status="PUBLISHED" if role == "BASELINE" or label == "LEGACY" else "SCHEDULED",
                published_at=published if role == "BASELINE" or label == "LEGACY" else None,
                scheduled_at=published if role == "EXPERIMENT" else None,
                external_id=f"offline-evaluation-{label}-{index}"
                if role == "BASELINE" or label == "LEGACY"
                else None,
                created_at=now - timedelta(days=9),
            )
            session.add(publication)
            await session.flush()
            session.add(
                MarketingExperimentPublication(
                    experiment_id=experiment.id,
                    publication_id=publication.id,
                    content_version_id=version.id,
                    role=role,
                )
            )
            memberships.append(
                {"id": publication.id, "role": role, "published": published, "value": value}
            )
            if role == "BASELINE" or label == "LEGACY":
                observed = published + timedelta(hours=1)
                session.add(
                    PublicationMetricsSnapshot(
                        publication_id=publication.id,
                        channel="VK",
                        source="MANUAL",
                        provider=None,
                        observed_at=observed,
                        created_at=observed + timedelta(seconds=1),
                        views=value,
                        metadata_={"deterministic_ci_fixture": True},
                    )
                )
        cases[label] = {
            "experiment_id": experiment.id,
            "source_analysis_id": source.id,
            "members": memberships,
        }
    await session.commit()
    session.expunge_all()
    actor = await session.get(User, owner.id)
    assert actor is not None
    service = ExperimentService(session)
    original_legacy = (
        await service.response(await service.get(cases["LEGACY"]["experiment_id"]))
    ).model_dump(mode="json")
    for label in ("MET", "NOT_MET", "INSUFFICIENT_DATA"):
        identifier = cases[label]["experiment_id"]
        for revision, threshold, hours in ((0, "99", 20), (1, "25", 18)):
            await service.create_evaluation_plan(
                identifier,
                actor,
                ExperimentEvaluationPlanCreate(
                    expected_revision=revision,
                    criteria={
                        "version": 1,
                        "method": "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1",
                        "target_age_seconds": 3600,
                        "tolerance_seconds": 60,
                        "min_baseline_publications": 2,
                        "min_experiment_publications": 2,
                        "success": {
                            "basis": "PERCENT_DELTA",
                            "operator": "GTE",
                            "threshold": threshold,
                        },
                    },
                    comment="Synthetic explicit criterion revision; no owner workflow action.",
                ),
                now=now - timedelta(days=4, hours=hours),
            )
        planned = await service.response(await service.get(identifier))
        plan = max(planned.evaluation_plans, key=lambda row: row.revision)
        approved = await service.approve(
            identifier,
            actor,
            ExperimentApproveRequest(
                expected_plan_id=plan.id,
                expected_plan_hash=plan.plan_hash,
                attests_hypothesis_criterion=True,
            ),
            now=approval_clock,
        )
        assert approved.evaluation_approval is not None
        cases[label]["approved_baseline"] = approved.evaluation_approval.baseline_evidence
        for member in cases[label]["members"]:
            if member["role"] != "EXPERIMENT":
                continue
            publication = await session.get(Publication, member["id"])
            assert publication is not None
            publication.status = "PUBLISHED"
            publication.published_at = member["published"]
            publication.external_id = f"offline-evaluation-completed-{publication.id}"
            observed = member["published"] + timedelta(hours=1)
            session.add(
                PublicationMetricsSnapshot(
                    publication_id=publication.id,
                    channel="VK",
                    source="MANUAL",
                    provider=None,
                    observed_at=observed,
                    created_at=observed + timedelta(seconds=1),
                    views=member["value"],
                    metadata_={"deterministic_ci_fixture": True},
                )
            )
        await session.commit()
    await service.advance(now=final_clock)
    values = {}
    for label in ("MET", "NOT_MET", "INSUFFICIENT_DATA"):
        response = await service.response(await service.get(cases[label]["experiment_id"]))
        assert response.status.value == "COMPLETED" and response.evaluation_outcome == label
        assert response.evaluation_status == "EVALUATED"
        assert response.evaluation_approval.baseline_evidence == cases[label]["approved_baseline"]
        assert response.evaluation_result["causal_effect_status"] == "NOT_ESTABLISHED"
        values[label] = str(response.id)
    legacy = (
        await service.response(await service.get(cases["LEGACY"]["experiment_id"]))
    ).model_dump(mode="json")
    assert legacy == original_legacy and legacy["evaluation_status"] == "LEGACY_UNASSESSED"
    return {
        "evaluation_campaign_id": str(campaign.id),
        "evaluation_experiment_ids": values,
        "evaluation_legacy_id": str(cases["LEGACY"]["experiment_id"]),
        "evaluation_fixture_type": "DETERMINISTIC_SERVICE_CLOCK_REPLAY_NOT_REAL_MARKETING",
        "evaluation_legacy_sha256": hashlib.sha256(
            json.dumps(legacy, sort_keys=True).encode()
        ).hexdigest(),
        "evaluation_model_requests": 0,
        "evaluation_external_publications": 0,
    }


async def seed_claims_fixture(session, owner, analyst, now: datetime) -> dict:
    """Reusable deterministic server-verification fixture; never a provider response."""
    from sqlalchemy import select

    from app.models.agent_run import AgentRun
    from app.models.campaign import Campaign
    from app.models.campaign_kpi import CampaignKPI
    from app.models.content import ContentItem, ContentVersion
    from app.models.publication import Publication
    from app.models.publication_metrics import PublicationMetricsSnapshot
    from app.models.task import Task
    from app.schemas.feedback import FeedbackAnalystResult
    from app.services.analysis_response_evidence import (
        parse_model_response,
        record_raw_response,
        record_response_validation,
    )
    from app.services.feedback_service import FeedbackService

    claims_fixture_guard()
    name = "CI isolated structured claims fixture — no model execution"
    if await session.scalar(select(Campaign.id).where(Campaign.name == name)):
        raise RuntimeError("CLAIMS_FIXTURE_ALREADY_EXISTS_PRESERVE_ITS_HISTORY")
    campaign = Campaign(
        name=name,
        goal="Проверить структуру доказательств, без обещания маркетингового эффекта.",
        description="Deterministic fixture; no model, external publication or review command.",
        status="ACTIVE",
        strategy_version=1,
        strategy={"fixture": "analysis-claims-113"},
        created_by=owner.id,
    )
    session.add(campaign)
    await session.flush()
    source_task = Task(
        campaign_id=campaign.id,
        task_type="MANUAL",
        status="COMPLETED",
        priority="NORMAL",
        title="Synthetic claims evidence source; never execute",
        assigned_agent_id=analyst.id,
        input_data={"fixture": True},
        output_data={"fixture": True},
    )
    session.add(source_task)
    await session.flush()
    snapshots = []
    for index, (days, views, clicks) in enumerate(
        ((7, 120, 0), (6, 80, None), (3, 180, 1), (2, 120, 1))
    ):
        item = ContentItem(
            campaign_id=campaign.id,
            source_task_id=source_task.id,
            content_type="SOCIAL_POST",
            title=f"Synthetic claims source {index + 1}",
            status="APPROVED",
            author_agent_id=analyst.id,
            channel="VK",
            metadata_={"deterministic_ci_fixture": True},
        )
        session.add(item)
        await session.flush()
        version = ContentVersion(
            content_item_id=item.id,
            version_number=1,
            content="Синтетический источник проверки; внешняя публикация не выполнялась.",
            structured_content={"fixture": True},
            created_by_user_id=owner.id,
        )
        session.add(version)
        await session.flush()
        item.current_version_id = version.id
        published = now - timedelta(days=days)
        publication = Publication(
            campaign_id=campaign.id,
            content_item_id=item.id,
            content_version_id=version.id,
            channel="VK",
            status="PUBLISHED",
            published_at=published,
            external_id=f"offline-claims-fixture-only-{index}",
        )
        session.add(publication)
        await session.flush()
        snapshot = PublicationMetricsSnapshot(
            publication_id=publication.id,
            channel="VK",
            observed_at=published + timedelta(hours=1),
            source="MANUAL",
            provider=None,
            views=views,
            impressions=None,
            reactions=0,
            likes=0,
            comments=0,
            shares=0,
            clicks=clicks,
            subscribers=None,
            metadata_={"deterministic_ci_fixture": True},
        )
        session.add(snapshot)
        await session.flush()
        snapshots.append(snapshot)
    kpis = []
    for start_days, end_days in ((8, 5), (4, 1)):
        kpi = CampaignKPI(
            campaign_id=campaign.id,
            metric="VIEWS",
            channel="VK",
            target_value=600,
            comparison="GTE",
            period_start=now - timedelta(days=start_days),
            period_end=now - timedelta(days=end_days),
            is_active=True,
            description="Comparable synthetic observation windows; no causal claim.",
        )
        session.add(kpi)
        await session.flush()
        kpis.append(kpi)
    await session.commit()
    # Reload ORM enums and raw source rows as the actual API would; none of the
    # fixture's construction-time string values may stand in for persisted data.
    session.expunge_all()
    service = FeedbackService(session)
    analysis = await service.prepare_analysis(campaign.id, requested_by_user_id=owner.id)
    assert analysis is not None
    frozen_bytes = json.dumps(analysis.input_snapshot, sort_keys=True, ensure_ascii=False)
    catalog = {row["id"]: row for row in analysis.input_snapshot["claim_catalog"]["calculations"]}
    views_id = f"observation:{snapshots[0].id}:views"
    zero_id = f"observation:{snapshots[0].id}:clicks"
    null_id = f"observation:{snapshots[1].id}:clicks"
    percentage_id = f"kpi-comparison:{kpis[0].id}:{kpis[1].id}:percent_change"
    assert catalog[percentage_id]["computed_value"] == "50"
    assert catalog[percentage_id]["status"] == "READY"

    def claim(claim_id, label, calculation_id, value, kind="DESCRIPTIVE"):
        calculation = catalog.get(calculation_id, catalog[views_id])
        return {
            "claim_id": claim_id,
            "label": label,
            "calculation_id": calculation_id,
            "asserted_value": value,
            "source_ids": calculation["source_ids"],
            "assertion_type": kind,
        }

    result = FeedbackAnalystResult.model_validate(
        {
            "summary": (
                "Детерминированная CI-фикстура проверки утверждений; не ответ реальной модели."
            ),
            "findings": [],
            "interpretations": [],
            "recommendations": [],
            "experiment_ideas": [],
            "limitations": ["Фикстура без provider call; свободный текст требует человека."],
            "numeric_claims": [
                claim("verified_views", "Синтетическая подпись о просмотрах", views_id, "120"),
                claim("zero_clicks", "Измеренный ноль кликов", zero_id, "0"),
                claim("null_clicks", "Неизмеренные клики нельзя заменить нулём", null_id, "0"),
                claim("pct_correct", "Описательное изменение 200→300", percentage_id, "50"),
                claim("pct_wrong", "Неверно заявленные 75 процентов", percentage_id, "75"),
                claim(
                    "false_causality",
                    "Изменение доказало причинный эффект",
                    percentage_id,
                    "50",
                    "CAUSAL",
                ),
                claim(
                    "invented_metric",
                    "Вымышленная метрика клиентов",
                    f"campaign:{campaign.id}:invented_clients",
                    "999",
                ),
                claim(
                    "correlation_claim",
                    "Заявлена неподтверждённая корреляция",
                    percentage_id,
                    "50",
                    "CORRELATION",
                ),
            ],
        }
    )
    raw = " \n" + json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n "
    run = AgentRun(
        agent_id=analyst.id,
        task_id=analysis.task_id,
        campaign_id=campaign.id,
        status="COMPLETED",
        input_data={"fixture": True, "input_snapshot": analysis.input_snapshot},
        output_data={"deterministic_ci_fixture": True, "provider_called": False},
        model="deterministic-browser-ci-no-model",
        prompt_snapshot="Synthetic fixture only.",
        prompt_hash=hashlib.sha256(b"Synthetic fixture only.").hexdigest(),
        request_count=0,
        completed_at=now,
    )
    session.add(run)
    await session.flush()
    analysis.agent_run_id = run.id
    await session.commit()
    receipt_id = await record_raw_response(
        session,
        run.id,
        analysis.id,
        0,
        raw,
        provider_responses=[
            {
                "output": {"fixture_type": "DETERMINISTIC_SERVER_VERIFICATION_NOT_REAL_MODEL"},
                "response_id": None,
                "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            }
        ],
    )
    parsed = FeedbackAnalystResult.model_validate(parse_model_response(raw))
    analysis = await service.complete_with_result(
        analysis.id, run.id, parsed, raw_response_id=receipt_id
    )
    verification = analysis.claim_verification
    assert verification is not None
    assert (
        verification["verified_count"],
        verification["rejected_count"],
        verification["insufficient_data_count"],
    ) == (3, 4, 1)
    task = await session.get(Task, analysis.task_id)
    assert task is not None
    task.status = "COMPLETED"
    task.completed_at = now
    task.output_data = {"deterministic_ci_fixture": True, "provider_calls": 0}
    await session.commit()
    reasons = {
        reason["code"]: reason for row in verification["claims"] for reason in row["reasons"]
    }
    await record_response_validation(
        session,
        run.id,
        receipt_id,
        stage="STRUCTURED_CLAIMS",
        status="REJECTED",
        reasons=list(reasons.values()),
        verification=verification,
    )
    await session.refresh(run)
    await session.refresh(analysis)
    assert run.output_data["model_response_attempts"][0]["raw_response"] == raw
    assert json.dumps(analysis.input_snapshot, sort_keys=True, ensure_ascii=False) == frozen_bytes
    assert analysis.status.value == "DRAFT" and analysis.reviewed_at is None
    return {
        "claims_campaign_id": str(campaign.id),
        "claims_analysis_id": str(analysis.id),
        "claims_task_id": str(task.id),
        "claims_agent_run_id": str(run.id),
        "claims_raw_receipt_id": receipt_id,
        "claims_raw_response_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "claims_input_snapshot_digest": analysis.input_snapshot_digest,
        "claims_fixture_type": "DETERMINISTIC_SERVER_VERIFICATION_NOT_REAL_MODEL",
        "claims_expected_counts": {"verified": 3, "rejected": 4, "insufficient_data": 1},
        "claims_model_requests": 0,
    }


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
        claims_values = await seed_claims_fixture(session, owner, analyst, now)
        evaluation_values = await seed_evaluation_fixture(session, owner, analyst, now)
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
            **claims_values,
            **evaluation_values,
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
