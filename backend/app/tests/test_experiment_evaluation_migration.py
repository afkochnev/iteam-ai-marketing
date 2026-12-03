"""Populated 0044 history survives 0045; no downgrade discards new plans."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.database import Base
from app.models.marketing_experiment import ExperimentMetric, ExperimentStatus, MarketingExperiment
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.optimization import (
    CampaignOptimizationAction,
    CampaignOptimizationProposal,
    OptimizationActionStatus,
    OptimizationActionType,
    OptimizationProposalStatus,
    OptimizationTargetEntityType,
)
from app.models.user import UserRole
from app.tests.test_campaign_hypotheses import _campaign, _user
from app.tests.test_experiment_evaluation import NOW, complete, setup_formal
from app.tests.test_hypothesis_lifecycle import isolated_schema, migration_directory


async def row_json(session, table, row_id):
    assert table in {
        "marketing_feedback_analyses",
        "marketing_experiments",
        "campaign_optimization_proposals",
        "campaign_optimization_actions",
    }
    return await session.scalar(
        text(f"SELECT to_jsonb(r) FROM {table} r WHERE id=:id"), {"id": row_id}
    )


async def test_populated_0045_preserves_accepted_legacy_and_refuses_history_loss(db_session):
    async with isolated_schema(db_session, head="20261203_0044") as (factory, _engine):
        async with factory() as session:
            owner = await _user(session, UserRole.ADMIN)
            campaign = await _campaign(session, owner)
            stamp = datetime(2026, 12, 1, tzinfo=UTC)
            analysis = MarketingFeedbackAnalysis(
                campaign_id=campaign.id,
                status=FeedbackAnalysisStatus.ACCEPTED,
                strategy_version=1,
                summary="Accepted legacy report",
                input_snapshot={
                    "original_inputs": {"nullable": None, "zero": 0},
                    "provenance": ["original-source"],
                },
                findings=[{"observation": "historical prose"}],
                recommendations=[],
                experiment_ideas=[],
                limitations=["historical limitation"],
                claim_verification={"version": 1, "free_prose_status": "UNVERIFIED"},
                generated_at=stamp,
                reviewed_at=stamp,
                reviewed_by_user_id=owner.id,
            )
            session.add(analysis)
            await session.flush()
            proposal = CampaignOptimizationProposal(
                campaign_id=campaign.id,
                feedback_analysis_id=analysis.id,
                strategy_version=1,
                status=OptimizationProposalStatus.APPLIED,
                summary="Historical approved proposal",
                reviewed_by_user_id=owner.id,
                reviewed_at=stamp,
            )
            session.add(proposal)
            await session.flush()
            action = CampaignOptimizationAction(
                proposal_id=proposal.id,
                position=0,
                type=OptimizationActionType.EXPERIMENT,
                target_entity_type=OptimizationTargetEntityType.CAMPAIGN,
                target_entity_id=campaign.id,
                reason="Historical reason",
                expected_effect="Intent only",
                priority="MEDIUM",
                source_recommendation_index=0,
                status=OptimizationActionStatus.APPLIED,
                applied_by_user_id=owner.id,
                applied_at=stamp,
                evidence_refs=[{"source_id": "historical-source"}],
            )
            session.add(action)
            await session.flush()
            experiment = MarketingExperiment(
                campaign_id=campaign.id,
                source_optimization_action_id=action.id,
                hypothesis="Historical hypothesis",
                proposed_change="Historical intent",
                success_metric=ExperimentMetric.CLICKS,
                minimum_observation_requirement="A legacy textual requirement",
                baseline_start=stamp - timedelta(days=4),
                baseline_end=stamp - timedelta(days=3),
                experiment_start=stamp - timedelta(days=2),
                experiment_end=stamp - timedelta(days=1),
                status=ExperimentStatus.COMPLETED,
                result_summary="Historical descriptive result",
                limitations=["Original limitation"],
                result_data={
                    "groups": {"BASELINE": {"mean": 0}, "EXPERIMENT": {"mean": None}},
                    "used_snapshot_ids": [],
                    "historical_provenance": "preserve byte values",
                },
                created_by_user_id=owner.id,
                approved_by_user_id=owner.id,
                approved_at=stamp,
            )
            session.add(experiment)
            await session.commit()
            subjects = {
                "marketing_feedback_analyses": analysis.id,
                "campaign_optimization_proposals": proposal.id,
                "campaign_optimization_actions": action.id,
                "marketing_experiments": experiment.id,
            }
            before = {
                table: await row_json(session, table, row_id) for table, row_id in subjects.items()
            }
            module = migration_directory().get_revision("20261203_0045").module

            def migration(connection, direction):
                with Operations.context(
                    MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
                ):
                    getattr(module, direction)()

            await (await session.connection()).run_sync(migration, "upgrade")
            assert {
                table: await row_json(session, table, row_id) for table, row_id in subjects.items()
            } == before
            for table in module.TABLES:
                assert await session.scalar(text(f"SELECT count(*) FROM {table}")) == 0
            await (await session.connection()).run_sync(migration, "downgrade")
            assert {
                table: await row_json(session, table, row_id) for table, row_id in subjects.items()
            } == before
            await (await session.connection()).run_sync(migration, "upgrade")
            await session.commit()
            user, _, pubs, row, _, service, consent = await setup_formal(session)
            await service.approve(row.id, user, consent, now=NOW)
            await complete(session, pubs, row, service)
            evidence = await session.scalar(
                text(
                    "SELECT to_jsonb(r) FROM experiment_evaluation_results r "
                    "WHERE experiment_id=:id"
                ),
                {"id": row.id},
            )
            with pytest.raises(
                DBAPIError, match="Cannot downgrade: experiment evaluation history exists"
            ):
                async with session.begin_nested():
                    await (await session.connection()).run_sync(migration, "downgrade")
            assert (
                await session.scalar(
                    text(
                        "SELECT to_jsonb(r) FROM experiment_evaluation_results r "
                        "WHERE experiment_id=:id"
                    ),
                    {"id": row.id},
                )
                == evidence
            )
            assert {
                table: await row_json(session, table, row_id) for table, row_id in subjects.items()
            } == before
