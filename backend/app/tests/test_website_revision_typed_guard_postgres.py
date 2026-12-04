"""Real PostgreSQL typed/legacy guard boundaries; transport is a controlled local replay."""

import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.config import settings
from app.core.database import Base
from app.models.studio_wordpress import StudioWordPressDelivery, StudioWordPressRevision
from app.schemas.website_maintenance import WebsiteProposalIdentity
from app.services.website_maintenance_service import WebsiteMaintenanceService
from app.tests.test_hypothesis_lifecycle import isolated_schema, migration_directory
from app.tests.test_website_maintenance_postgres import approve, execute
from app.tests.website_maintenance_fixtures import propose, seed_maintenance
from app.tests.website_maintenance_guard_fixtures import (
    LocalRichRevisionTransportDouble,
    prepare_local_image_candidate,
)
from app.workers.studio_wordpress_revision_worker import run_next_wordpress_revision

pytestmark = pytest.mark.integration


@pytest.fixture
async def guard_scope(db_session, monkeypatch):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "deterministic-no-provider")
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as session:
            yield await seed_maintenance(session, factory)


@pytest.fixture
async def rich_scope(guard_scope, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "creative_media_root", tmp_path)
    await prepare_local_image_candidate(guard_scope)
    return guard_scope


async def row(scope, revision_id):
    return await scope.session.scalar(
        text("SELECT to_jsonb(r) FROM studio_wordpress_revisions r WHERE id=:id"),
        {"id": revision_id},
    )


async def change(scope, revision_id, assignments, **parameters):
    # Assignments are fixed test source, never external input. Values stay bound.
    await scope.session.execute(
        text(f"UPDATE studio_wordpress_revisions SET {assignments} WHERE id=:id"),
        {"id": revision_id, **parameters},
    )


async def rejected_change(scope, revision_id, assignments, **parameters):
    original = await row(scope, revision_id)
    with pytest.raises(DBAPIError) as failure:
        async with scope.session.begin_nested():
            await change(scope, revision_id, assignments, **parameters)
    # A fixture syntax/type/constraint error must not masquerade as proof that
    # the protocol trigger refused the requested change.
    assert any(
        message in str(failure.value)
        for message in (
            "Invalid change to WordPress revision evidence",
            "WordPress revision intent is immutable",
            "Website revision",
        )
    ), str(failure.value)
    assert await row(scope, revision_id) == original


async def queue(scope, monkeypatch, *, expired=False):
    if expired:
        # Backdate only this controlled fixture's decisions, never rewrite
        # immutable persisted proposal expiry or disable its DB guard.
        class PastClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) - timedelta(days=2)

        with monkeypatch.context() as clock:
            clock.setattr("app.services.website_maintenance_service.datetime", PastClock)
            proposal = await propose(scope, monkeypatch)
            approved = await approve(scope, proposal)
            queued = await execute(scope, approved)
    else:
        proposal = await propose(scope, monkeypatch)
        approved = await approve(scope, proposal)
        queued = await execute(scope, approved)
    await scope.session.commit()  # Response materialization can begin a read transaction.
    return proposal, queued["execution_revision_id"]


async def enter_state(scope, revision_id, state, *, lost_lease=False):
    if state == "queued":
        return
    await change(
        scope,
        revision_id,
        "status='running', started_at=clock_timestamp(), lease_id=:lease",
        lease=uuid4(),
    )
    if state != "running":
        await change(
            scope,
            revision_id,
            "status=:state, finished_at=clock_timestamp(), lease_id=NULL, failure_code=:code",
            state=state,
            code="WORDPRESS_WORKER_LOST" if lost_lease else None,
        )


async def append(scope, revision_id, event):
    old = await row(scope, revision_id)
    events = (old["website_result_evidence"] or []) + [event]
    await change(
        scope,
        revision_id,
        "website_result_evidence=CAST(:events AS jsonb)",
        events=json.dumps(events),
    )
    new = await row(scope, revision_id)
    assert new["website_result_evidence"] == events
    assert {k: v for k, v in old.items() if k != "website_result_evidence"} == {
        k: v for k, v in new.items() if k != "website_result_evidence"
    }


@pytest.mark.parametrize("state", ["queued", "running", "unknown", "failed", "succeeded"])
async def test_typed_audit_append_changes_no_execution_field(guard_scope, monkeypatch, state):
    scope = guard_scope
    _proposal, revision_id = await queue(scope, monkeypatch)
    await enter_state(scope, revision_id, state)
    await append(scope, revision_id, {"kind": "CONTROLLED_LATE_AUDIT", "sequence": 1})
    await append(scope, revision_id, {"kind": "CONTROLLED_LATE_AUDIT", "sequence": 2})


@pytest.mark.parametrize("condition", ["cancelled", "expired", "lost_lease"])
async def test_late_audit_does_not_require_current_write_authority(
    guard_scope, monkeypatch, condition
):
    scope = guard_scope
    proposal, revision_id = await queue(scope, monkeypatch, expired=condition == "expired")
    await enter_state(scope, revision_id, "unknown", lost_lease=condition == "lost_lease")
    if condition == "cancelled":
        await scope.session.commit()
        await scope.maintenance.cancel(
            scope.user.id,
            proposal["id"],
            WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
        )
    if condition == "expired":
        assert await scope.session.scalar(
            text(
                "SELECT expires_at < clock_timestamp() FROM website_revision_proposals WHERE id=:id"
            ),
            {"id": proposal["id"]},
        )
    if condition == "lost_lease":
        assert (await row(scope, revision_id))["lease_id"] is None
    await append(scope, revision_id, {"kind": "CONTROLLED_LATE_AUDIT", "condition": condition})


@pytest.mark.parametrize(
    "assignment,parameters",
    [
        ("website_result_evidence='[]'::jsonb", {}),
        (
            "website_result_evidence=CAST(:rewritten AS jsonb)",
            {"rewritten": '[{"rewrite":true}]'},
        ),
        ("website_result_evidence='{}'::jsonb", {}),
        ("website_result_evidence='null'::jsonb", {}),
        ("website_result_evidence=NULL", {}),
        (
            "website_result_evidence=website_result_evidence || '[{}]'::jsonb, lease_id=:lease",
            {"lease": uuid4()},
        ),
        (
            "website_result_evidence=website_result_evidence || '[{}]'::jsonb, phase='image'",
            {},
        ),
        (
            "website_result_evidence=website_result_evidence || '[{}]'::jsonb, remote_media='[{}]'",
            {},
        ),
        (
            "website_result_evidence=website_result_evidence || '[{}]'::jsonb, mode='restore'",
            {},
        ),
    ],
)
async def test_audit_bypass_rejects_rewrites_or_running_execution_drift(
    guard_scope, monkeypatch, assignment, parameters
):
    scope = guard_scope
    _proposal, revision_id = await queue(scope, monkeypatch)
    await enter_state(scope, revision_id, "running")
    await append(scope, revision_id, {"kind": "ORIGINAL_PREFIX"})
    await rejected_change(scope, revision_id, assignment, **parameters)


async def test_audit_cannot_promote_queued_or_rewrite_terminal_status(guard_scope, monkeypatch):
    scope = guard_scope
    _proposal, revision_id = await queue(scope, monkeypatch)
    await rejected_change(
        scope,
        revision_id,
        "website_result_evidence='[{}]', status='succeeded', "
        "started_at=clock_timestamp(), finished_at=clock_timestamp()",
    )
    await enter_state(scope, revision_id, "failed")
    await rejected_change(scope, revision_id, "website_result_evidence='[{}]', status='succeeded'")


async def test_audit_cannot_alias_sql_null_media_to_json_null(rich_scope, monkeypatch):
    scope = rich_scope
    _proposal, revision_id = await queue(scope, monkeypatch)
    assert await scope.session.scalar(
        text("SELECT remote_media IS NULL FROM studio_wordpress_revisions WHERE id=:id"),
        {"id": revision_id},
    )
    await rejected_change(
        scope,
        revision_id,
        "website_result_evidence='[{}]'::jsonb, remote_media='null'::jsonb",
    )
    assert await scope.session.scalar(
        text("SELECT remote_media IS NULL FROM studio_wordpress_revisions WHERE id=:id"),
        {"id": revision_id},
    )


async def test_typed_unknown_reconciliation_fallback_still_updates_metadata(
    guard_scope, monkeypatch
):
    scope = guard_scope
    proposal, revision_id = await queue(scope, monkeypatch)
    await enter_state(scope, revision_id, "unknown")
    await scope.session.commit()
    await scope.maintenance.reconcile(
        scope.user.id,
        proposal["id"],
        WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
    )
    await change(
        scope,
        revision_id,
        "reconcile_started_at=clock_timestamp(), lease_id=:lease",
        lease=uuid4(),
    )
    await change(
        scope,
        revision_id,
        "reconcile_finished_at=clock_timestamp(), lease_id=NULL, "
        "reconciliation_failure_code='CONTROLLED_NOT_OBSERVED'",
    )
    result = await row(scope, revision_id)
    assert result["status"] == "unknown" and result["reconcile_requested_by"] == str(scope.user.id)
    assert result["reconcile_started_at"] and result["reconcile_finished_at"]


@pytest.mark.parametrize("expired", [False, True])
async def test_queued_cancel_is_confirmed_and_legal_even_after_expiry(
    guard_scope, monkeypatch, expired
):
    scope = guard_scope
    proposal, revision_id = await queue(scope, monkeypatch, expired=expired)
    before = await row(scope, revision_id)
    await scope.session.commit()
    identity = WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"])
    cancelled = await scope.maintenance.cancel(scope.user.id, proposal["id"], identity)
    again = await scope.maintenance.cancel(scope.user.id, proposal["id"], identity)
    after = await row(scope, revision_id)
    assert cancelled["cancelled_at"] == again["cancelled_at"]
    assert after["status"] == "failed" and after["failure_code"] == "WCM_PROPOSAL_CANCELLED"
    assert after["started_at"] == after["finished_at"] and after["lease_id"] is None
    mutable = {"status", "started_at", "finished_at", "failure_code"}
    assert {k: v for k, v in before.items() if k not in mutable} == {
        k: v for k, v in after.items() if k not in mutable
    }


async def persist_revocation(scope, proposal_id):
    await scope.session.execute(
        text(
            "UPDATE website_revision_proposals SET cancelled_at=clock_timestamp(), "
            "cancelled_by=:actor WHERE id=:id"
        ),
        {"actor": scope.user.id, "id": proposal_id},
    )


CANCEL_ASSIGNMENTS = (
    "status='failed', failure_code='WCM_PROPOSAL_CANCELLED', "
    "started_at=statement_timestamp(), finished_at=statement_timestamp()"
)


@pytest.mark.parametrize(
    "extra",
    [
        ", failure_code='OTHER'",
        ", lease_id=:lease",
        ", finished_at=statement_timestamp()+interval '1 second'",
        ", started_at=statement_timestamp()-interval '1 day', "
        "finished_at=statement_timestamp()-interval '1 day'",
        ", website_result_evidence='[{}]'::jsonb",
        ", remote_media='null'::jsonb",
        ", phase='image'",
        ", mode='restore'",
    ],
)
async def test_queued_cancel_allowance_rejects_unrelated_or_inexact_changes(
    guard_scope, monkeypatch, extra
):
    scope = guard_scope
    proposal, revision_id = await queue(scope, monkeypatch)
    await persist_revocation(scope, proposal["id"])
    # Avoid duplicate SQL assignment targets while retaining one fixed template.
    fields = dict(part.split("=", 1) for part in CANCEL_ASSIGNMENTS.split(", "))
    for part in extra.lstrip(", ").split(", "):
        key, value = part.split("=", 1)
        fields[key] = value
    assignments = ", ".join(f"{key}={value}" for key, value in fields.items())
    await rejected_change(scope, revision_id, assignments, lease=uuid4())


async def test_queued_cancel_requires_persisted_revocation(guard_scope, monkeypatch):
    scope = guard_scope
    _proposal, revision_id = await queue(scope, monkeypatch)
    await rejected_change(scope, revision_id, CANCEL_ASSIGNMENTS)


@pytest.mark.parametrize("mismatch", ["execution", "delivery", "candidate", "mode", "parent"])
async def test_queued_cancel_checks_exact_proposal_execution_binding(
    guard_scope, monkeypatch, mismatch
):
    scope = guard_scope
    proposal = await propose(scope, monkeypatch)
    await approve(scope, proposal)
    revision_id = uuid4()
    delivery_id = scope.delivery.id
    parent_id = None
    if mismatch == "delivery":
        alternate = StudioWordPressDelivery(
            workspace_id=scope.delivery.workspace_id,
            campaign_id=scope.delivery.campaign_id,
            article_version_id=scope.delivery.article_version_id,
            target_url="https://other.invalid",
            target_author_id=7,
        )
        scope.session.add(alternate)
        await scope.session.flush()
        delivery_id = alternate.id
    if mismatch == "parent":
        parent_id = uuid4()
        scope.session.add(
            StudioWordPressRevision(
                id=parent_id,
                delivery_id=delivery_id,
                expected_revision_id=None,
                article_version_id=scope.original_preparation.studio_version_id,
                mode="update",
                phase="replace",
                status="queued",
                requested_by=scope.user.id,
            )
        )
        await scope.session.flush()
        await enter_state(scope, parent_id, "failed")
    # Deliberately malformed queued DB fixture: setup itself must succeed, then
    # the UPDATE is the asserted rejection. Never insert a terminal revision.
    scope.session.add(
        StudioWordPressRevision(
            id=revision_id,
            delivery_id=delivery_id,
            expected_revision_id=parent_id,
            article_version_id=(
                scope.original_preparation.studio_version_id
                if mismatch == "candidate"
                else scope.candidate_preparation.studio_version_id
            ),
            mode="restore" if mismatch == "mode" else "update",
            phase="replace",
            status="queued",
            requested_by=scope.user.id,
            website_proposal_id=proposal["id"],
            remote_media=[],
        )
    )
    await scope.session.flush()
    if mismatch != "execution":
        await scope.session.execute(
            text("UPDATE website_revision_proposals SET execution_revision_id=:rev WHERE id=:id"),
            {"rev": revision_id, "id": proposal["id"]},
        )
    await rejected_change(scope, revision_id, "website_result_evidence='[{}]'::jsonb")
    await persist_revocation(scope, proposal["id"])
    assert (await row(scope, revision_id))["status"] == "queued"
    await rejected_change(scope, revision_id, CANCEL_ASSIGNMENTS)


@pytest.mark.parametrize("late_cancel", [False, True])
async def test_rich_image_worker_preserves_atomic_phase_and_late_receipts(
    rich_scope, monkeypatch, late_cancel
):
    scope = rich_scope
    proposal, revision_id = await queue(scope, monkeypatch)

    async def cancel_after_upload():
        async with scope.factory() as independent:
            await WebsiteMaintenanceService(independent).cancel(
                scope.user.id,
                proposal["id"],
                WebsiteProposalIdentity(expected_proposal_hash=proposal["proposal_hash"]),
            )

    adapter = LocalRichRevisionTransportDouble(
        scope, after_image_write=cancel_after_upload if late_cancel else None
    )
    first = await row(scope, revision_id)
    assert first["phase"] == "image" and first["remote_media"] is None
    await scope.session.commit()
    assert await asyncio.wait_for(run_next_wordpress_revision(scope.factory, adapter), timeout=10)
    first = await row(scope, revision_id)
    assert adapter.calls.count("LOCAL_IMAGE_UPLOAD") == 1
    assert adapter.calls.count("LOCAL_RICH_REPLACE") == 0
    receipts = first["remote_media"]
    assert len(receipts) == 1 and receipts[0]["asset_version_id"] == str(
        scope.local_image_version.id
    )
    assert receipts[0]["snapshot_hash"] == scope.local_image_version.snapshot_hash
    assert receipts[0]["media_id"] == 101 and receipts[0]["media_slug"].startswith("iteam-")
    assert receipts[0]["source_url"] == scope.site.origin + "/uploads/101.webp"
    events = first["website_result_evidence"]
    assert [event["kind"] for event in events] == ["MEDIA_OBSERVED", "PHASE_RESULT"]
    if late_cancel:
        assert first["status"] == "unknown" and first["phase"] == "image"
        assert first["failure_code"] == "WCM_CANCELLED_OR_EXPIRED_RESULT_REQUIRES_REVIEW"
        assert first["lease_id"] is None
    else:
        assert first["status"] == "queued" and first["phase"] == "replace"
        assert first["started_at"] is None and first["finished_at"] is None
        await scope.session.commit()
        assert await asyncio.wait_for(
            run_next_wordpress_revision(scope.factory, adapter), timeout=10
        )
        final = await row(scope, revision_id)
        assert final["status"] == "succeeded" and final["phase"] == "replace"
        assert final["remote_media"] == receipts and final["lease_id"] is None
        assert final["website_result_evidence"][:2] == events
        assert final["website_result_evidence"][-1]["kind"] == "PHASE_RESULT"
        assert (
            adapter.calls.count("LOCAL_IMAGE_UPLOAD")
            == adapter.calls.count("LOCAL_RICH_REPLACE")
            == 1
        )


async def test_legacy_rows_survive_empty_new_history_downgrade_and_restore_exact_guard(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "deterministic-no-provider")
    async with isolated_schema(db_session, head="20261203_0046") as (factory, _engine):
        async with factory() as session:
            definition_sql = text(
                "SELECT pg_get_functiondef('protect_wordpress_revision_evidence()'::regprocedure)"
            )
            original_definition = await session.scalar(definition_sql)
            module = migration_directory().get_revision("20261204_0047").module

            def migrate(connection, direction):
                with Operations.context(
                    MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
                ):
                    getattr(module, direction)()

            await (await session.connection()).run_sync(migrate, "upgrade")
            await session.commit()
            # Current services are used only after their actual current migration.
            scope = await seed_maintenance(session, factory)
            revision_id = uuid4()
            session.add(
                StudioWordPressRevision(
                    id=revision_id,
                    delivery_id=scope.delivery.id,
                    expected_revision_id=None,
                    article_version_id=scope.candidate_preparation.studio_version_id,
                    mode="update",
                    phase="image",
                    status="queued",
                    requested_by=scope.user.id,
                )
            )
            await session.flush()
            await rejected_change(scope, revision_id, CANCEL_ASSIGNMENTS)
            await enter_state(scope, revision_id, "running")
            await rejected_change(scope, revision_id, "failure_code='UNAUTHORIZED_SAME_STATE'")
            # The original leased image→replace reset and normal state machine
            # remain legal for untyped rows under the extended guard.
            await change(
                scope,
                revision_id,
                "phase='replace', status='queued', media_id=101, media_slug='legacy-image', "
                "started_at=NULL, finished_at=NULL, lease_id=NULL, failure_code=NULL",
            )
            await enter_state(scope, revision_id, "unknown")
            await change(
                scope,
                revision_id,
                "reconcile_requested_by=:actor, reconcile_requested_at=clock_timestamp(), "
                "reconcile_started_at=clock_timestamp(), lease_id=:lease",
                actor=scope.user.id,
                lease=uuid4(),
            )
            await change(
                scope,
                revision_id,
                "status='succeeded', reconcile_finished_at=clock_timestamp(), lease_id=NULL",
            )
            original = await row(scope, revision_id)
            assert original["website_proposal_id"] is None
            assert original["remote_media"] is None and original["website_result_evidence"] is None
            assert (
                await session.scalar(text("SELECT count(*) FROM website_revision_proposals")) == 0
            )
            assert await session.scalar(text("SELECT count(*) FROM website_observations")) == 0
            await session.commit()
            await (await session.connection()).run_sync(migrate, "downgrade")
            await session.commit()
            assert await session.scalar(definition_sql) == original_definition
            retained = await session.scalar(
                text("SELECT to_jsonb(r) FROM studio_wordpress_revisions r WHERE id=:id"),
                {"id": revision_id},
            )
            new_fields = {"website_proposal_id", "remote_media", "website_result_evidence"}
            assert retained == {
                key: value for key, value in original.items() if key not in new_fields
            }
