"""Populated PostgreSQL 0042 -> 0043 preserves reports, approval and provenance."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.database import Base
from app.models.agent import Agent, AgentRole, AgentSlug, AgentStatus
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.task import Task, TaskStatus, TaskType
from app.models.user import UserRole
from app.services.analysis_freshness import sha256
from app.tests.test_campaign_hypotheses import _campaign, _user
from app.tests.test_hypothesis_lifecycle import isolated_schema, migration_directory

pytestmark = pytest.mark.integration

NEW_COLUMNS = {
    "analysis_context_digest",
    "analysis_context_version",
    "input_snapshot_digest",
    "parent_analysis_id",
    "requested_by_user_id",
    "model_requests_authorized_by_user_id",
    "model_requests_authorized_at",
    "model_request_limit",
    "model_requests_used",
}


async def analysis_rows(session):
    return list(
        (
            await session.scalars(
                text("SELECT to_jsonb(a) FROM marketing_feedback_analyses a ORDER BY id")
            )
        ).all()
    )


async def insert_record(session, record):
    # Explicit records work on both historical and current columns without
    # importing the current analysis ORM into an older physical schema.
    await session.execute(
        text(
            "INSERT INTO marketing_feedback_analyses "
            "SELECT * FROM jsonb_populate_record("
            "NULL::marketing_feedback_analyses, CAST(:record AS jsonb))"
        ),
        {"record": json.dumps(record)},
    )


async def test_populated_0043_preserves_accepted_legacy_and_guards_new_history(db_session):
    async with isolated_schema(db_session, head="20261202_0042") as (factory, _engine):
        async with factory() as session:
            owner = await _user(session, UserRole.ADMIN)
            campaign = await _campaign(session, owner)
            agent = Agent(
                name="Migration fixture analyst",
                slug=AgentSlug.MARKETING_ANALYST,
                role=AgentRole.MARKETING_ANALYST,
                system_prompt="Synthetic migration fixture; never sent to a model.",
                status=AgentStatus.ACTIVE,
                autonomy_level=1,
                settings={},
            )
            session.add(agent)
            await session.flush()
            task = Task(
                campaign_id=campaign.id,
                assigned_agent_id=agent.id,
                task_type=TaskType.ANALYZE_PERFORMANCE,
                title="Completed legacy migration fixture",
                status=TaskStatus.COMPLETED,
            )
            session.add(task)
            await session.flush()
            snapshot = {
                "campaign_id": str(campaign.id),
                "strategy_version": 7,
                "campaign": {"goal": "Original frozen goal"},
                "feedback_ids": [str(uuid4())],
                "legacy_provenance": {"opaque_input": "preserve exact historical values"},
            }
            provenance = AgentRun(
                agent_id=agent.id,
                campaign_id=campaign.id,
                task_id=task.id,
                status=AgentRunStatus.COMPLETED,
                input_data={"frozen_snapshot": snapshot},
                output_data={"fixture": True},
                model="synthetic-migration-fixture",
                prompt_snapshot="Synthetic retained prompt",
                prompt_hash="a" * 64,
                request_count=0,
                completed_at=datetime.now(UTC),
            )
            session.add(provenance)
            await session.flush()
            stamp = datetime.now(UTC).isoformat()
            legacy_id = str(uuid4())
            await insert_record(
                session,
                {
                    "id": legacy_id,
                    "campaign_id": str(campaign.id),
                    "status": "ACCEPTED",
                    "strategy_version": 7,
                    "summary": "Accepted historical conclusion",
                    "input_snapshot": snapshot,
                    "findings": [{"text": "Retained finding", "source_id": "legacy-source"}],
                    "recommendations": [{"text": "Retained recommendation"}],
                    "experiment_ideas": [],
                    "limitations": ["Historical limitation"],
                    "evidence_fingerprint": "f" * 64,
                    "task_id": str(task.id),
                    "trigger_source": "MANUAL",
                    "interpretations": [{"text": "Retained interpretation"}],
                    "agent_run_id": str(provenance.id),
                    "generated_at": stamp,
                    "reviewed_by_user_id": str(owner.id),
                    "reviewed_at": stamp,
                    "created_at": stamp,
                    "updated_at": stamp,
                },
            )
            await session.commit()
            old = (await analysis_rows(session))[0]
            old_provenance = await session.scalar(
                text("SELECT to_jsonb(r) FROM agent_runs r WHERE id=:id"),
                {"id": provenance.id},
            )
            old_task = await session.scalar(
                text("SELECT to_jsonb(t) FROM tasks t WHERE id=:id"), {"id": task.id}
            )
            module = migration_directory().get_revision("20261203_0043").module

            def upgrade(connection):
                with Operations.context(
                    MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
                ):
                    module.upgrade()

            def downgrade(connection):
                with Operations.context(
                    MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
                ):
                    module.downgrade()

            await (await session.connection()).run_sync(upgrade)
            current = (await analysis_rows(session))[0]
            assert {key: value for key, value in current.items() if key not in NEW_COLUMNS} == old
            assert current["model_requests_used"] == 0
            assert all(current[key] is None for key in NEW_COLUMNS - {"model_requests_used"})
            # A legacy-only downgrade is lossless and does not invent context.
            await (await session.connection()).run_sync(downgrade)
            assert await analysis_rows(session) == [old]
            await (await session.connection()).run_sync(upgrade)
            await session.commit()
            current = (await analysis_rows(session))[0]
            for context_digest in ("b" * 64, "c" * 64):
                child = {
                    **current,
                    "id": str(uuid4()),
                    "status": "DRAFT",
                    "parent_analysis_id": legacy_id,
                    "analysis_context_digest": context_digest,
                    "analysis_context_version": 1,
                    "input_snapshot_digest": sha256(snapshot),
                    "requested_by_user_id": str(owner.id),
                    "reviewed_by_user_id": None,
                    "reviewed_at": None,
                }
                await insert_record(session, child)
            await session.commit()
            assert len(await analysis_rows(session)) == 3
            # Same facts under distinct contexts coexist; the exact tuple deduplicates.
            with pytest.raises(IntegrityError):
                async with session.begin_nested():
                    await insert_record(session, {**child, "id": str(uuid4())})
            with pytest.raises(IntegrityError):
                async with session.begin_nested():
                    await insert_record(session, {**current, "id": str(uuid4())})
            before_refused_downgrade = await analysis_rows(session)
            with pytest.raises(DBAPIError, match="Cannot downgrade: versioned interpretation"):
                async with session.begin_nested():
                    await (await session.connection()).run_sync(downgrade)
            assert await analysis_rows(session) == before_refused_downgrade
            assert (
                await session.scalar(
                    text("SELECT to_jsonb(r) FROM agent_runs r WHERE id=:id"),
                    {"id": provenance.id},
                )
                == old_provenance
            )
            assert (
                await session.scalar(
                    text("SELECT to_jsonb(t) FROM tasks t WHERE id=:id"), {"id": task.id}
                )
                == old_task
            )
            preserved = next(row for row in await analysis_rows(session) if row["id"] == legacy_id)
            assert {key: value for key, value in preserved.items() if key not in NEW_COLUMNS} == old
