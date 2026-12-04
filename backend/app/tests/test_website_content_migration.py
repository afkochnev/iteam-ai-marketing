"""0046 preserves approved 0045 history and refuses destructive rollback."""

import hashlib
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.config import settings
from app.core.database import Base
from app.models.agent import Agent, AgentStatus
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import Approval, ApprovalObjectType, ApprovalStatus
from app.models.content import ContentItem, ContentStatus, ContentType, ContentVersion
from app.models.task import Task, TaskStatus, TaskType
from app.models.user import UserRole
from app.tests.test_campaign_hypotheses import _campaign, _user
from app.tests.test_hypothesis_lifecycle import isolated_schema, migration_directory
from app.tests.website_content_fixtures import seed_scope


async def test_populated_0045_preserves_source_approval_and_raw_history(db_session, monkeypatch):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "test-wcm")
    async with isolated_schema(db_session, head="20261203_0045") as (factory, _engine):
        async with factory() as session:
            owner = await _user(session, UserRole.ADMIN)
            campaign = await _campaign(session, owner)
            writer = Agent(
                name="Legacy writer",
                slug="legacy_writer",
                role="content_writer",
                system_prompt="Legacy prompt preserved",
                model=None,
                status=AgentStatus.ACTIVE,
                autonomy_level=2,
                settings={},
            )
            session.add(writer)
            await session.flush()
            task = Task(
                campaign_id=campaign.id,
                assigned_agent_id=writer.id,
                task_type=TaskType.WRITE_ARTICLE,
                title="Original approved article",
                status=TaskStatus.COMPLETED,
                input_data={"original": [None, 0]},
                output_data={},
            )
            session.add(task)
            await session.flush()
            run = AgentRun(
                agent_id=writer.id,
                task_id=task.id,
                campaign_id=campaign.id,
                status=AgentRunStatus.COMPLETED,
                model="legacy-model",
                prompt_snapshot="Original prompt",
                prompt_hash="a" * 64,
                input_data={"provenance": "original-source"},
                output_data={
                    "model_response_attempts": [
                        {
                            "event_type": "MODEL_RESPONSE",
                            "raw_response": "original raw response",
                            "request_number": 1,
                        }
                    ]
                },
            )
            session.add(run)
            item = ContentItem(
                campaign_id=campaign.id,
                source_task_id=task.id,
                content_type=ContentType.ARTICLE,
                title="Original title",
                status=ContentStatus.APPROVED,
                author_agent_id=writer.id,
                metadata_={"zero": 0, "null": None},
            )
            session.add(item)
            await session.flush()
            version = ContentVersion(
                content_item_id=item.id,
                version_number=1,
                content="Original body",
                structured_content={"title": "Original title"},
                created_by_agent_id=writer.id,
                source_agent_run_id=run.id,
            )
            session.add(version)
            await session.flush()
            item.current_version_id = version.id
            approval = Approval(
                object_type=ApprovalObjectType.CONTENT_ITEM,
                object_id=item.id,
                subject_version=1,
                status=ApprovalStatus.APPROVED,
                reviewed_by_user_id=owner.id,
                resolved_at=datetime.now(UTC),
                subject_snapshot={
                    "content_version_id": str(version.id),
                    "title": item.title,
                    "content_hash": hashlib.sha256(version.content.encode()).hexdigest(),
                },
                metadata_={"original": "unchanged"},
            )
            session.add(approval)
            await session.commit()
            subjects = {
                "tasks": task.id,
                "agent_runs": run.id,
                "content_items": item.id,
                "content_versions": version.id,
                "approvals": approval.id,
                "agents": writer.id,
            }

            async def snapshot():
                return {
                    table: await session.scalar(
                        text(f"SELECT to_jsonb(r) FROM {table} r WHERE id=:id"), {"id": row_id}
                    )
                    for table, row_id in subjects.items()
                }

            original = await snapshot()
            module = migration_directory().get_revision("20261203_0046").module

            def migrate(connection, direction, target_module=None):
                with Operations.context(
                    MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
                ):
                    getattr(target_module or module, direction)()

            await (await session.connection()).run_sync(migrate, "upgrade")
            await session.commit()
            assert await snapshot() == original
            for table in module.TABLES:
                assert await session.scalar(text(f"SELECT count(*) FROM {table}")) == 0
            await (await session.connection()).run_sync(migrate, "downgrade")
            await session.commit()
            assert await snapshot() == original
            await (await session.connection()).run_sync(migrate, "upgrade")
            await session.commit()
            # Current services require current schema. Bracket their fixture use
            # with a real empty 0047 upgrade/downgrade; preserve the 0046 guard boundary.
            maintenance = migration_directory().get_revision("20261204_0047").module
            await (await session.connection()).run_sync(migrate, "upgrade", maintenance)
            await session.commit()
            scope = await seed_scope(session)
            new_row = await session.scalar(
                text("SELECT to_jsonb(r) FROM website_preparations r WHERE id=:id"),
                {"id": scope.preparation.id},
            )
            assert await session.scalar(text("SELECT count(*) FROM website_observations")) == 0
            assert (
                await session.scalar(text("SELECT count(*) FROM website_revision_proposals")) == 0
            )
            await (await session.connection()).run_sync(migrate, "downgrade", maintenance)
            await session.commit()
            with pytest.raises(
                DBAPIError, match="Cannot downgrade: Website Content Manager history exists"
            ):
                async with session.begin_nested():
                    await (await session.connection()).run_sync(migrate, "downgrade")
            assert await snapshot() == original
            assert (
                await session.scalar(
                    text("SELECT to_jsonb(r) FROM website_preparations r WHERE id=:id"),
                    {"id": scope.preparation.id},
                )
                == new_row
            )
            # The refusal and column removal are protected by a real exclusive table lock.
            assert (
                await session.scalar(
                    text(
                        "SELECT mode FROM pg_locks WHERE relation="
                        "'studio_wordpress_operations'::regclass AND pid=pg_backend_pid() "
                        "AND mode='AccessExclusiveLock'"
                    )
                )
                is None
            )  # Failed savepoint released its lock.


def test_downgrade_locks_operation_receipts_before_inspecting_or_dropping_them():
    import inspect

    module = migration_directory().get_revision("20261203_0046").module
    source = inspect.getsource(module.downgrade)
    assert source.index("studio_wordpress_operations IN ACCESS EXCLUSIVE MODE") < source.index(
        "IF EXISTS"
    )
    assert "WHERE remote_media IS NOT NULL" in source


async def test_real_downgrade_excludes_concurrent_worker_receipt_write(db_session):
    async with isolated_schema(db_session, head="20261203_0046") as (factory, _engine):
        async with factory() as first, factory() as second:
            module = migration_directory().get_revision("20261203_0046").module

            def rollback_schema(connection):
                with Operations.context(
                    MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
                ):
                    module.downgrade()

            await (await first.connection()).run_sync(rollback_schema)
            assert (
                await first.scalar(
                    text(
                        "SELECT mode FROM pg_locks WHERE relation="
                        "'studio_wordpress_operations'::regclass AND pid=pg_backend_pid() "
                        "AND mode='AccessExclusiveLock'"
                    )
                )
                == "AccessExclusiveLock"
            )
            await second.execute(text("SET LOCAL lock_timeout='150ms'"))
            with pytest.raises(DBAPIError, match="lock timeout"):
                await second.execute(
                    text("LOCK TABLE studio_wordpress_operations IN ROW EXCLUSIVE MODE")
                )
            await second.rollback()
            await first.rollback()
