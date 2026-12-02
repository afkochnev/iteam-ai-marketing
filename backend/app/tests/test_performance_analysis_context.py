import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

from sqlalchemy import select

from app.models.campaign import Campaign
from app.models.campaign_kpi import CampaignKPI, KPIComparison, KPIMetric
from app.models.content import ContentChannel, ContentDerivation, ContentVersion
from app.models.knowledge import KnowledgeItem, KnowledgeItemStatus
from app.models.knowledge_pack import KnowledgePack
from app.models.publication import Publication, PublicationStatus
from app.models.publication_metrics import MetricsSource, PublicationMetricsSnapshot
from app.services.campaign_performance_service import CampaignPerformanceService
from app.services.feedback_service import FeedbackService
from app.services.performance_analysis_context_service import PerformanceAnalysisContextService
from app.tests.test_optimization_apply import setup_action
from app.tests.test_performance_analysis import (
    dispatch,
    mock_model,
)
from app.tests.test_performance_analysis import (
    fixture as performance_fixture,
)
from app.tests.test_performance_analysis import (
    result as analyst_result,
)
from app.workers import feedback_worker


async def test_frozen_analysis_uses_exact_kpi_period_versions_and_linked_knowledge(db_session):
    user, campaign, article, version, *_ = await setup_action(db_session)
    start = datetime(2026, 10, 1, tzinfo=UTC)
    end = start + timedelta(days=3)
    publication = Publication(
        campaign_id=campaign.id,
        content_item_id=article.id,
        content_version_id=version.id,
        channel=ContentChannel.TELEGRAM,
        status=PublicationStatus.PUBLISHED,
        published_at=start + timedelta(days=1),
    )
    db_session.add(publication)
    await db_session.flush()
    historical = PublicationMetricsSnapshot(
        publication_id=publication.id,
        channel=publication.channel,
        observed_at=end,
        views=0,
        impressions=None,
        clicks=None,
        source=MetricsSource.MANUAL,
        metadata_={},
    )
    current = PublicationMetricsSnapshot(
        publication_id=publication.id,
        channel=publication.channel,
        observed_at=end + timedelta(days=1),
        views=999,
        impressions=100,
        clicks=20,
        source=MetricsSource.MANUAL,
        metadata_={},
    )
    db_session.add_all([historical, current])
    for metric, target in [(KPIMetric.VIEWS, "1"), (KPIMetric.CTR, ".1")]:
        db_session.add(
            CampaignKPI(
                campaign_id=campaign.id,
                metric=metric,
                target_value=Decimal(target),
                comparison=KPIComparison.GTE,
                period_start=start,
                period_end=end,
                is_active=True,
            )
        )
    # A later draft must not replace the exact publication version sent to AI.
    newer = ContentVersion(
        content_item_id=article.id,
        version_number=2,
        content="UNPUBLISHED DRAFT MUST NOT LEAK",
        structured_content={},
        created_by_user_id=user.id,
    )
    db_session.add(newer)
    await db_session.flush()
    article.current_version_id = newer.id
    await db_session.commit()
    frozen = await FeedbackService(db_session)._input_snapshot(campaign.id)
    api = await CampaignPerformanceService(db_session).read(campaign.id, start, end)
    by_metric = {item["metric"]: item for item in frozen["kpi_evaluations"]}
    assert by_metric["VIEWS"]["observed_value"] == "0"
    assert by_metric["VIEWS"]["target_met"] is False
    assert by_metric["CTR"]["observed_value"] is None
    assert by_metric["CTR"]["target_met"] is None
    assert by_metric["CTR"]["coverage_ratio"] == 0
    assert {str(historical.id), str(current.id)} == set(frozen["metrics_snapshot_ids"])
    assert by_metric["VIEWS"]["observations"][0]["metrics_snapshot_id"] == str(historical.id)
    assert frozen["published_content"][0]["content"] == version.content
    assert frozen["published_content"][0]["content_version_id"] == str(version.id)
    assert frozen["knowledge_context"]["available"] is True
    knowledge = frozen["knowledge_context"]["items"][0]
    assert knowledge["excerpt"] == "Evidence"
    assert knowledge["content_version_id"] == str(version.id)
    for evaluation in api["kpis"]:
        expected = by_metric[evaluation["metric"]]
        assert expected["observed_value"] == (
            str(evaluation["observed_value"]) if evaluation["observed_value"] is not None else None
        )
        assert expected["target_met"] == evaluation["target_met"]

    # Campaign scope and READY status are both enforced before freezing excerpts.
    item = await db_session.scalar(select(KnowledgeItem))
    item.status = KnowledgeItemStatus.ARCHIVED
    await db_session.commit()
    assert (await FeedbackService(db_session)._input_snapshot(campaign.id))["knowledge_context"][
        "available"
    ] is False
    item.status = KnowledgeItemStatus.READY
    # A READY pack without a link to the published version is unavailable as well.
    from app.models.content import ContentVersionSource

    for source in await db_session.scalars(
        select(ContentVersionSource).where(ContentVersionSource.content_version_id == version.id)
    ):
        source.content_version_id = newer.id
    await db_session.commit()
    assert (await FeedbackService(db_session)._input_snapshot(campaign.id))["knowledge_context"][
        "available"
    ] is False


async def test_social_post_receives_knowledge_from_its_exact_article_derivation(db_session):
    user, campaign, article, version, *_ = await setup_action(db_session)
    derived = ContentVersion(
        content_item_id=article.id,
        version_number=2,
        content="Derived social post",
        structured_content={},
        created_by_user_id=user.id,
    )
    db_session.add(derived)
    await db_session.flush()
    db_session.add(
        ContentDerivation(
            derived_content_version_id=derived.id,
            source_content_version_id=version.id,
            source_section_key="problem",
        )
    )
    await db_session.commit()
    context = await PerformanceAnalysisContextService(db_session).knowledge(
        campaign.id, [derived.id]
    )
    assert context["available"] is True
    assert len(context["items"]) == 1
    assert context["items"][0]["content_version_id"] == str(derived.id)
    assert context["items"][0]["source_content_version_id"] == str(version.id)
    assert context["items"][0]["excerpt"] == "Evidence"
    pack = await db_session.scalar(select(KnowledgePack))
    other = Campaign(name="Other campaign", goal="Separate evidence scope", created_by=user.id)
    db_session.add(other)
    await db_session.flush()
    pack.campaign_id = other.id
    await db_session.commit()
    context = await PerformanceAnalysisContextService(db_session).knowledge(
        campaign.id, [derived.id]
    )
    assert context["available"] is False and context["items"] == []


async def test_existing_custom_analyst_prompt_still_receives_application_grounding_contract(
    db_session, monkeypatch
):
    _, campaign, _, _, analyst = await performance_fixture(db_session)
    custom_prompt = "User-maintained legacy instructions: summarize marketing results."
    analyst.system_prompt = custom_prompt
    await db_session.commit()
    analysis = await FeedbackService(db_session).prepare_analysis(campaign.id)
    run = await dispatch(db_session, analysis, monkeypatch)
    received = []

    async def execute(sdk_agent, prompt, **kwargs):
        assert sdk_agent.instructions == custom_prompt
        marker = "Application constraints (server validation remains authoritative):\n"
        encoded = prompt.partition(marker)[2]
        constraints, _ = json.JSONDecoder().raw_decode(encoded)
        contract = constraints["mandatory_grounding_contract"]
        assert contract["numeric_claims_require_frozen_observations"] is True
        assert contract["kpi_evaluations_authoritative_for_own_period_and_channel"] is True
        assert contract["null_equals_measured_zero"] is False
        assert contract["completed_status_proves_proposed_change_execution"] is False
        assert contract["variant_inference_from_hypothesis_allowed"] is False
        received.append(contract)
        return Mock(final_output=analyst_result(analysis))

    mock_model(monkeypatch, execute)
    await feedback_worker._generate(run.id)
    await db_session.refresh(analyst)
    await db_session.refresh(run)
    assert len(received) == 1
    assert analyst.system_prompt == custom_prompt
    assert run.prompt_snapshot == custom_prompt
    assert run.status.value == "COMPLETED"
