"""Real PostgreSQL B2 decisions/history and Worker gates; local transport doubles only."""

import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.config import settings
from app.core.database import Base
from app.core.errors import AppError
from app.models.approval import Approval, ApprovalStatus
from app.models.content_asset import ContentAssetVersion
from app.models.studio_wordpress import StudioWordPressRevision
from app.models.website_content import WebsitePreparation
from app.models.website_maintenance import WebsiteObservation, WebsiteRevisionProposal
from app.schemas.website_maintenance import (
    WebsiteProposalIdentity,
    WebsiteRevisionProposalApprove,
    WebsiteRevisionProposalExecute,
)
from app.services.website_inventory_service import WebsiteInventoryService
from app.services.website_maintenance_service import WebsiteMaintenanceService
from app.tests.test_hypothesis_lifecycle import isolated_schema, migration_directory
from app.tests.website_maintenance_fixtures import (
    LocalRevisionTransportDouble,
    propose,
    seed_maintenance,
)
from app.workers.studio_wordpress_revision_worker import run_next_wordpress_revision

pytestmark = pytest.mark.integration


async def bounded_worker(factory, adapter):
    return await asyncio.wait_for(run_next_wordpress_revision(factory, adapter), timeout=10)


@pytest.fixture
async def maintenance_scope(db_session, monkeypatch):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "deterministic-no-provider")
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as session:
            yield await seed_maintenance(session, factory)


async def approve(scope, proposal, *, historical=False):
    return await scope.maintenance.approve(
        scope.user.id,
        proposal["id"],
        WebsiteRevisionProposalApprove(
            expected_proposal_hash=proposal["proposal_hash"],
            acknowledges_diff=True,
            acknowledges_historical_source=historical,
        ),
    )


async def execute(scope, proposal, *, command_id=None):
    return await scope.maintenance.execute(
        scope.user.id,
        proposal["id"],
        WebsiteRevisionProposalExecute(
            command_id=command_id or uuid4(),
            expected_proposal_hash=proposal["proposal_hash"],
            expected_current_version_id=proposal["expected_current_version_id"],
            expected_current_revision_id=proposal["expected_current_revision_id"],
            expected_current_hash=proposal["expected_current_hash"],
        ),
    )


async def read_proposal(scope, proposal):
    await scope.session.commit()
    return await scope.maintenance.proposal_response(
        await scope.maintenance.proposal(proposal["id"], scope.user.id)
    )


@pytest.mark.parametrize("replay", ["approve", "execute", "cancel"])
async def test_successful_command_replay_releases_proposal_lock_before_worker(
    maintenance_scope, monkeypatch, replay
):
    scope = maintenance_scope
    proposal = await propose(scope, monkeypatch)
    approved = await approve(scope, proposal)
    if replay == "approve":
        again = await approve(scope, proposal)
        assert again["approved_at"] == approved["approved_at"]
    else:
        queued = await execute(scope, approved)
        if replay == "execute":
            again = await execute(scope, approved, command_id=queued["execution_revision_id"])
            assert again["execution_revision_id"] == queued["execution_revision_id"]
        else:
            identity = WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"])
            cancelled = await scope.maintenance.cancel(scope.user.id, proposal["id"], identity)
            again = await scope.maintenance.cancel(scope.user.id, proposal["id"], identity)
            assert again["cancelled_at"] == cancelled["cancelled_at"]
    assert not scope.session.in_transaction()
    # A separate real transaction must acquire the same row immediately. NOWAIT
    # and wait_for make a retained-lock regression fail instead of hanging.
    async with scope.factory() as independent:
        locked = await asyncio.wait_for(
            independent.scalar(
                select(WebsiteRevisionProposal)
                .where(WebsiteRevisionProposal.id == proposal["id"])
                .with_for_update(nowait=True)
            ),
            timeout=3,
        )
        assert locked.id == proposal["id"]
        await independent.rollback()
    if replay == "execute":
        assert await bounded_worker(scope.factory, LocalRevisionTransportDouble(scope))


@pytest.mark.parametrize("historical_status", ["APPROVED", "CANCELLED", "SUPERSEDED"])
async def test_real_cross_asset_update_then_historical_restore_requires_new_decision(
    maintenance_scope, monkeypatch, historical_status
):
    scope = maintenance_scope
    original = await scope.session.get(
        ContentAssetVersion, scope.original_preparation.studio_version_id
    )
    candidate = await scope.session.get(
        ContentAssetVersion, scope.candidate_preparation.studio_version_id
    )
    assert original.asset_id != candidate.asset_id  # Stage A creates independent Studio assets.
    proposal = await propose(scope, monkeypatch)
    assert proposal["status"] == "PROPOSED" and proposal["diff"]
    with pytest.raises(AppError, match="WCM_NEW_PROPOSAL_APPROVAL_REQUIRED"):
        await execute(scope, proposal)
    await scope.session.commit()
    approved = await approve(scope, proposal)
    assert approved["approved_at"] and approved["execution_revision_id"] is None
    queued = await execute(scope, approved)
    assert queued["status"] == "QUEUED"
    assert (await execute(scope, approved, command_id=queued["execution_revision_id"]))[
        "execution_revision_id"
    ] == queued["execution_revision_id"]
    adapter = LocalRevisionTransportDouble(scope)
    assert await bounded_worker(scope.factory, adapter)
    assert adapter.calls.count("LOCAL_REPLACE") == 1
    result = await read_proposal(scope, proposal)
    assert (
        result["status"] == "SUCCEEDED" and result["execution_evidence"][-1]["receipt"]["id"] == 71
    )
    inventory = await WebsiteInventoryService(scope.session).read(scope.user.id, scope.campaign.id)
    managed = next(row for row in inventory["entries"] if row["receipt_ref"] is not None)
    assert managed["receipt_ref"]["current_version_id"] == str(candidate.id)
    assert managed["mapping_state"] == "MANAGED_EXACT_BRIDGE"
    listing = await scope.maintenance.listing(scope.user.id, scope.campaign.id, scope.delivery.id)
    assert str(scope.original_preparation.id) in [
        str(item) for item in listing["restore_candidate_preparation_ids"]
    ]
    if historical_status != "APPROVED":
        # Explicit local fixture status transition; all database guards remain enabled.
        await scope.session.execute(
            update(WebsitePreparation)
            .where(WebsitePreparation.id == scope.original_preparation.id)
            .values(status=historical_status)
        )
        await scope.session.commit()
    restore = await propose(
        scope, monkeypatch, mode="restore", candidate=scope.original_preparation
    )
    with pytest.raises(AppError, match="WCM_RESTORE_ACKNOWLEDGEMENT_REQUIRED"):
        await approve(scope, restore)
    await scope.session.commit()
    restore = await approve(scope, restore, historical=True)
    await execute(scope, restore)
    assert await bounded_worker(scope.factory, adapter)
    result = await read_proposal(scope, restore)
    assert result["status"] == "SUCCEEDED"
    current = await scope.maintenance.current(scope.user.id, scope.campaign.id, scope.delivery.id)
    assert current.version.id == original.id and current.revision.mode == "restore"
    assert "SOURCE_VERSION_CHANGED" in current.material["reasons"]
    assert adapter.calls.count("LOCAL_REPLACE") == 2
    inventory = await WebsiteInventoryService(scope.session).read(scope.user.id, scope.campaign.id)
    managed = next(row for row in inventory["entries"] if row["receipt_ref"] is not None)
    assert managed["mapping_state"] == "MANAGED_EXACT_BRIDGE"
    assert managed["receipt_ref"]["current_version_id"] == str(original.id)
    assert managed["source_ref"] == current.material["source_ref"]
    if historical_status != "APPROVED":
        assert "PREPARATION_NOT_CURRENT" in managed["reasons"]
    # A subsequent explicit capture/proposal remains available for this receipt.
    following = await propose(scope, monkeypatch)
    assert following["status"] == "PROPOSED" and following["expected_current_version_id"] == str(
        original.id
    )


async def test_queued_cancel_preserves_history_and_never_calls_worker_transport(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await approve(scope, await propose(scope, monkeypatch))
    queued = await execute(scope, proposal)
    result = await scope.maintenance.cancel(
        scope.user.id,
        proposal["id"],
        WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
    )
    assert result["status"] == "CANCELLED" and result["execution_status"] == "FAILED"
    adapter = LocalRevisionTransportDouble(scope)
    assert not await bounded_worker(scope.factory, adapter)
    assert adapter.calls == []
    revision = await scope.session.get(StudioWordPressRevision, queued["execution_revision_id"])
    assert revision.failure_code == "WCM_PROPOSAL_CANCELLED"


async def test_new_source_revocation_between_load_and_post_blocks_worker_write(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await approve(scope, await propose(scope, monkeypatch))
    await execute(scope, proposal)

    async def revoke():
        async with scope.factory.begin() as session:
            await session.execute(
                update(Approval)
                .where(Approval.id == scope.candidate_approval.id)
                .values(status=ApprovalStatus.REJECTED)
            )

    adapter = LocalRevisionTransportDouble(scope, before_write_attempt=revoke)
    assert await bounded_worker(scope.factory, adapter)
    result = await read_proposal(scope, proposal)
    assert result["status"] == "FAILED" and result["failure_code"]
    assert "LOCAL_REPLACE" not in adapter.calls and not adapter.write_attempted


async def test_late_cancel_keeps_remote_receipt_unknown_and_reconcile_has_no_write(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await approve(scope, await propose(scope, monkeypatch))
    await execute(scope, proposal)

    async def cancel_after_remote_write():
        async with scope.factory() as session:
            await WebsiteMaintenanceService(session).cancel(
                scope.user.id,
                proposal["id"],
                WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
            )

    adapter = LocalRevisionTransportDouble(scope, after_write=cancel_after_remote_write)
    assert await bounded_worker(scope.factory, adapter)
    result = await read_proposal(scope, proposal)
    assert result["execution_status"] == "UNKNOWN" and result["cancelled_at"]
    assert result["execution_evidence"][-1]["receipt"]["id"] == 71
    assert result["failure_code"] == "WCM_CANCELLED_OR_EXPIRED_RESULT_REQUIRES_REVIEW"
    await scope.maintenance.reconcile(
        scope.user.id,
        proposal["id"],
        WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
    )
    assert await bounded_worker(scope.factory, adapter)
    assert adapter.calls.count("LOCAL_REPLACE") == 1
    assert adapter.calls.count("LOCAL_GET_RECONCILE") == 1
    assert (await read_proposal(scope, proposal))["execution_status"] == "UNKNOWN"


async def test_database_guards_observation_proposal_and_revision_evidence_history(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await approve(scope, await propose(scope, monkeypatch))
    queued = await execute(scope, proposal)
    adapter = LocalRevisionTransportDouble(scope)
    assert await bounded_worker(scope.factory, adapter)
    await scope.session.commit()
    statements = [
        (
            "UPDATE website_observations SET observation_hash=:value WHERE id=:id",
            proposal["observation_id"],
            "b" * 64,
        ),
        ("DELETE FROM website_observations WHERE id=:id", proposal["observation_id"], None),
        (
            "UPDATE website_revision_proposals SET proposal_hash=:value WHERE id=:id",
            proposal["id"],
            "b" * 64,
        ),
        (
            "UPDATE website_revision_proposals SET approval_snapshot='{}'::jsonb WHERE id=:id",
            proposal["id"],
            None,
        ),
        ("DELETE FROM website_revision_proposals WHERE id=:id", proposal["id"], None),
        (
            "UPDATE studio_wordpress_revisions "
            "SET website_result_evidence='[]'::jsonb WHERE id=:id",
            queued["execution_revision_id"],
            None,
        ),
        (
            "UPDATE studio_wordpress_revisions SET mode='restore' WHERE id=:id",
            queued["execution_revision_id"],
            None,
        ),
        (
            "DELETE FROM studio_wordpress_revisions WHERE id=:id",
            queued["execution_revision_id"],
            None,
        ),
    ]
    for sql, identity, value in statements:
        with pytest.raises(DBAPIError):
            async with scope.session.begin_nested():
                await scope.session.execute(text(sql), {"id": UUID(str(identity)), "value": value})
    assert await scope.session.get(WebsiteObservation, proposal["observation_id"])
    assert await scope.session.get(WebsiteRevisionProposal, proposal["id"])


async def test_get_history_uses_real_readonly_transaction_and_has_no_network_or_state_change(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await propose(scope, monkeypatch)
    async with scope.factory(autoflush=False) as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        assert await session.scalar(text("SHOW transaction_read_only")) == "on"
        service = WebsiteMaintenanceService(session)
        result = await service.listing(scope.user.id, scope.campaign.id, scope.delivery.id)
        assert result["version"] == 1 and len(result["proposals"]) == 1
        assert (
            await service.proposal_response(await service.proposal(proposal["id"], scope.user.id))
        )["status"] == "PROPOSED"
        assert not session.new and not session.dirty
        assert await session.scalar(select(StudioWordPressRevision.id)) is None


async def test_competing_duplicate_execution_creates_exactly_one_revision(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await approve(scope, await propose(scope, monkeypatch))
    await scope.session.commit()
    command_id = uuid4()
    ready = asyncio.Event()
    entered = 0

    async def execute_in_own_transaction():
        nonlocal entered
        async with scope.factory() as session:
            entered += 1
            if entered == 2:
                ready.set()
            await ready.wait()
            async with asyncio.timeout(10):
                local = type(
                    "Scope",
                    (),
                    {"user": scope.user, "maintenance": WebsiteMaintenanceService(session)},
                )()
                return await execute(local, proposal, command_id=command_id)

    results = await asyncio.gather(execute_in_own_transaction(), execute_in_own_transaction())
    assert {str(row["execution_revision_id"]) for row in results} == {str(command_id)}
    async with scope.factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(StudioWordPressRevision)
                .where(StudioWordPressRevision.website_proposal_id == proposal["id"])
            )
            == 1
        )


async def test_competing_distinct_proposals_serialize_on_same_delivery(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposals = [await approve(scope, await propose(scope, monkeypatch)) for _ in range(2)]
    await scope.session.commit()
    start = asyncio.Event()
    entered = 0

    async def execute_in_own_transaction(proposal):
        nonlocal entered
        async with scope.factory() as session:
            entered += 1
            if entered == 2:
                start.set()
            await start.wait()
            try:
                async with asyncio.timeout(10):
                    local = type(
                        "Scope",
                        (),
                        {"user": scope.user, "maintenance": WebsiteMaintenanceService(session)},
                    )()
                    return await execute(local, proposal)
            except AppError as error:
                await session.rollback()
                return error

    results = await asyncio.gather(*(execute_in_own_transaction(row) for row in proposals))
    assert sum(isinstance(row, dict) for row in results) == 1
    failure = next(row for row in results if isinstance(row, AppError))
    assert "WCM_REVISION_ACTIVE_OR_COMMAND_CONFLICT" in str(failure)
    async with scope.factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(StudioWordPressRevision)
                .where(StudioWordPressRevision.delivery_id == scope.delivery.id)
            )
            == 1
        )


async def test_concurrent_approval_and_revocation_leave_no_live_authority(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await propose(scope, monkeypatch)
    await scope.session.commit()
    start = asyncio.Event()
    entered = 0

    async def action(kind):
        nonlocal entered
        async with scope.factory() as session:
            local = type(
                "Scope", (), {"user": scope.user, "maintenance": WebsiteMaintenanceService(session)}
            )()
            entered += 1
            if entered == 2:
                start.set()
            await start.wait()
            try:
                async with asyncio.timeout(10):
                    if kind == "approve":
                        return await approve(local, proposal)
                    return await local.maintenance.cancel(
                        scope.user.id,
                        proposal["id"],
                        WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
                    )
            except AppError as error:
                await session.rollback()
                return error

    await asyncio.gather(action("approve"), action("cancel"))
    async with scope.factory() as session:
        row = await session.get(WebsiteRevisionProposal, proposal["id"])
        assert row.cancelled_at is not None and row.execution_revision_id is None
        service = WebsiteMaintenanceService(session)
        local = type("Scope", (), {"user": scope.user, "maintenance": service})()
        with pytest.raises(AppError, match="WCM_PROPOSAL_CANCELLED_OR_EXPIRED"):
            await execute(local, proposal)


def migrate_0047(connection, direction):
    module = migration_directory().get_revision("20261204_0047").module
    with Operations.context(
        MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
    ):
        getattr(module, direction)()


async def test_empty_0047_downgrade_then_upgrade_is_real_and_lossless(db_session):
    async with isolated_schema(db_session, head="20261203_0046") as (factory, _engine):
        async with factory() as session:
            before = await session.scalar(text("SELECT count(*) FROM studio_wordpress_revisions"))
            await (await session.connection()).run_sync(migrate_0047, "upgrade")
            await session.commit()
            assert await session.scalar(text("SELECT count(*) FROM website_observations")) == 0
            await (await session.connection()).run_sync(migrate_0047, "downgrade")
            await session.commit()
            assert await session.scalar(text("SELECT to_regclass('website_observations')")) is None
            await (await session.connection()).run_sync(migrate_0047, "upgrade")
            await session.commit()
            assert (
                await session.scalar(text("SELECT count(*) FROM website_revision_proposals")) == 0
            )
            assert (
                await session.scalar(text("SELECT count(*) FROM studio_wordpress_revisions"))
                == before
            )


async def test_populated_0047_downgrade_refuses_and_preserves_every_row(
    maintenance_scope, monkeypatch
):
    scope = maintenance_scope
    proposal = await approve(scope, await propose(scope, monkeypatch))
    await execute(scope, proposal)
    adapter = LocalRevisionTransportDouble(scope)
    assert await bounded_worker(scope.factory, adapter)
    await scope.session.commit()

    async def fingerprint():
        return {
            table: await scope.session.scalar(
                text(
                    "SELECT md5(COALESCE(string_agg(to_jsonb(r)::text, '' ORDER BY id::text),'')) "
                    f"FROM {table} r"
                )
            )
            for table in (
                "website_observations",
                "website_revision_proposals",
                "studio_wordpress_revisions",
            )
        }

    original = await fingerprint()
    with pytest.raises(DBAPIError, match="Refusing to remove recorded website maintenance history"):
        async with scope.session.begin_nested():
            await (await scope.session.connection()).run_sync(migrate_0047, "downgrade")
    assert await fingerprint() == original
    assert (
        await scope.session.scalar(text("SELECT to_regclass('website_observations')")) is not None
    )
