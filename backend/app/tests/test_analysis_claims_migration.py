"""Populated PostgreSQL 0044 preserves history and enforces append-only receipts."""

import json
from copy import deepcopy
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
from app.tests.test_analysis_context_migration import analysis_rows, insert_record
from app.tests.test_campaign_hypotheses import _campaign, _user
from app.tests.test_hypothesis_lifecycle import isolated_schema, migration_directory

pytestmark = pytest.mark.integration


async def run_row(session, run_id):
    return await session.scalar(
        text("SELECT to_jsonb(r) FROM agent_runs r WHERE id=:id"), {"id": run_id}
    )


async def set_output(session, run_id, value):
    await session.execute(
        text("UPDATE agent_runs SET output_data=CAST(:value AS jsonb) WHERE id=:id"),
        {"id": run_id, "value": json.dumps(value)},
    )


async def test_populated_0044_preserves_legacy_and_protects_raw_receipt_prefix(db_session):
    async with isolated_schema(db_session, head="20261203_0043") as (factory, _engine):
        async with factory() as session:
            owner = await _user(session, UserRole.ADMIN)
            campaign = await _campaign(session, owner)
            agent = Agent(
                name="Claim migration fixture analyst",
                slug=AgentSlug.MARKETING_ANALYST,
                role=AgentRole.MARKETING_ANALYST,
                system_prompt="Synthetic migration fixture; never sent to a provider.",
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
                title="Completed legacy claim-migration fixture",
                status=TaskStatus.COMPLETED,
            )
            session.add(task)
            await session.flush()
            snapshot = {"campaign_id": str(campaign.id), "legacy_input": "preserve exactly"}
            legacy_output = {
                "arbitrary_legacy_raw": {"unparsed_text": "old opaque response", "value": 0},
                "legacy_provenance": ["original-source"],
                # Empty pre-existing collections are historical data, not a
                # populated receipt. Exercise the zero-length prefix boundary.
                "model_response_attempts": [],
            }
            run = AgentRun(
                agent_id=agent.id,
                campaign_id=campaign.id,
                task_id=task.id,
                status=AgentRunStatus.COMPLETED,
                input_data={"frozen_snapshot": snapshot},
                output_data=legacy_output,
                model="synthetic-claim-migration-fixture",
                prompt_snapshot="Retained historical prompt",
                prompt_hash="a" * 64,
                request_count=0,
                completed_at=datetime.now(UTC),
            )
            session.add(run)
            await session.flush()
            legacy_id = str(uuid4())
            stamp = datetime.now(UTC).isoformat()
            await insert_record(
                session,
                {
                    "id": legacy_id,
                    "campaign_id": str(campaign.id),
                    "status": "ACCEPTED",
                    "strategy_version": 3,
                    "summary": "Accepted legacy prose remains unchanged",
                    "input_snapshot": snapshot,
                    "findings": [{"observation": "historical finding"}],
                    "recommendations": [{"recommendation": "historical recommendation"}],
                    "experiment_ideas": [],
                    "limitations": ["historical limitation"],
                    "interpretations": [{"interpretation": "historical interpretation"}],
                    "evidence_fingerprint": "f" * 64,
                    "task_id": str(task.id),
                    "agent_run_id": str(run.id),
                    "trigger_source": "MANUAL",
                    "model_requests_used": 0,
                    "generated_at": stamp,
                    "reviewed_by_user_id": str(owner.id),
                    "reviewed_at": stamp,
                    "created_at": stamp,
                    "updated_at": stamp,
                },
            )
            await session.commit()
            old_analysis = (await analysis_rows(session))[0]
            old_run = await run_row(session, run.id)
            old_task = await session.scalar(
                text("SELECT to_jsonb(t) FROM tasks t WHERE id=:id"), {"id": task.id}
            )
            module = migration_directory().get_revision("20261203_0044").module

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
            migrated = (await analysis_rows(session))[0]
            assert migrated["claim_verification"] is None
            assert {k: v for k, v in migrated.items() if k != "claim_verification"} == old_analysis
            assert await run_row(session, run.id) == old_run
            await (await session.connection()).run_sync(downgrade)
            assert await analysis_rows(session) == [old_analysis]
            assert await run_row(session, run.id) == old_run
            await (await session.connection()).run_sync(upgrade)
            await session.commit()

            receipt = {
                "event_type": "MODEL_RESPONSE",
                "receipt_id": "synthetic-receipt",
                "raw_response": "{invalid JSON preserved before parser",
                "response_available": True,
            }
            validation = {
                "event_type": "RESPONSE_VALIDATION",
                "receipt_id": "synthetic-receipt",
                "status": "REJECTED",
                "reasons": [{"code": "SCHEMA_INVALID"}],
            }
            first = {**legacy_output, "model_response_attempts": [receipt]}
            await set_output(session, run.id, first)
            await session.commit()
            second = {**legacy_output, "model_response_attempts": [receipt, validation]}
            await set_output(session, run.id, second)
            await session.commit()
            preserved_run = await run_row(session, run.id)
            assert preserved_run["output_data"] == second
            assert {k: v for k, v in preserved_run.items() if k != "output_data"} == {
                k: v for k, v in old_run.items() if k != "output_data"
            }

            rewritten = deepcopy(second)
            rewritten["model_response_attempts"][0]["raw_response"] = "silently replaced"
            invalid_outputs = [
                {k: v for k, v in second.items() if k != "model_response_attempts"},
                {**second, "model_response_attempts": []},
                {**second, "model_response_attempts": [receipt]},
                {**second, "model_response_attempts": None},
                {**second, "model_response_attempts": {"fake": "not an array"}},
                rewritten,
            ]
            for invalid in invalid_outputs:
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        await set_output(session, run.id, invalid)
                assert await run_row(session, run.id) == preserved_run

            # Raw receipts alone prevent dropping the append-only guard.
            before_refusal = await analysis_rows(session)
            with pytest.raises(DBAPIError, match="Cannot downgrade: claim verification"):
                async with session.begin_nested():
                    await (await session.connection()).run_sync(downgrade)
            assert await analysis_rows(session) == before_refusal
            assert await run_row(session, run.id) == preserved_run

            verification = {
                "version": 1,
                "scope": "STRUCTURED_CALCULATIONS_ONLY",
                "free_prose_status": "UNVERIFIED",
                "claims": [{"claim_id": "fixture", "status": "REJECTED"}],
            }
            set_verification = text(
                "UPDATE marketing_feedback_analyses SET claim_verification=CAST(:value AS jsonb) "
                "WHERE id=CAST(:id AS uuid)"
            )
            await session.execute(
                set_verification, {"id": legacy_id, "value": json.dumps(verification)}
            )
            await session.commit()
            final_analysis = (await analysis_rows(session))[0]
            assert final_analysis["claim_verification"] == verification
            assert {
                k: v for k, v in final_analysis.items() if k != "claim_verification"
            } == old_analysis
            # Idempotently writing the same document is allowed, but a second
            # interpretation or null replacement cannot erase the first result.
            await session.execute(
                set_verification, {"id": legacy_id, "value": json.dumps(verification)}
            )
            for invalid in (None, {**verification, "claims": []}):
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        await session.execute(
                            set_verification, {"id": legacy_id, "value": json.dumps(invalid)}
                        )
            with pytest.raises(IntegrityError):
                async with session.begin_nested():
                    await session.execute(
                        text(
                            "UPDATE marketing_feedback_analyses SET claim_verification=NULL "
                            "WHERE id=CAST(:id AS uuid)"
                        ),
                        {"id": legacy_id},
                    )
            with pytest.raises(DBAPIError, match="Cannot downgrade: claim verification"):
                async with session.begin_nested():
                    await (await session.connection()).run_sync(downgrade)
            assert await analysis_rows(session) == [final_analysis]
            assert await run_row(session, run.id) == preserved_run
            assert (
                await session.scalar(
                    text("SELECT to_jsonb(t) FROM tasks t WHERE id=:id"), {"id": task.id}
                )
                == old_task
            )
