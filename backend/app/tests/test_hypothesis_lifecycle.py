"""PostgreSQL command/API regressions; committed immutable rows stay in a savepoint."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.api.dependencies import get_read_snapshot_session
from app.core.config import settings
from app.core.database import create_async_engine, get_db_session
from app.core.errors import AppError
from app.main import app
from app.models.campaign import Campaign, CampaignStatus
from app.models.hypothesis import HypothesisVersion, MarketingHypothesis
from app.models.hypothesis_lifecycle import (
    HypothesisAnalysisSource,
    HypothesisDecision,
    HypothesisDecisionResult,
    HypothesisEvent,
    HypothesisExperiment,
    HypothesisHead,
)
from app.models.marketing_experiment import ExperimentStatus, MarketingExperiment
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.user import User, UserRole
from app.models.workspace import DEFAULT_WORKSPACE_ID, Workspace, WorkspaceMembership, WorkspaceRole
from app.schemas.experiment import ExperimentCreate
from app.schemas.hypothesis import (
    HypothesisCommand,
    HypothesisCreate,
    HypothesisDecisionCreate,
    HypothesisExperimentLink,
    HypothesisSnapshot,
    HypothesisStatusCommand,
    HypothesisVersionCreate,
)
from app.services.experiment_service import ExperimentService
from app.services.hypothesis_lifecycle_service import HypothesisLifecycleService
from app.tests.test_campaign_hypotheses import _authenticate, _campaign, _user
from app.tests.test_hypothesis_versions import hypothesis_snapshot

pytestmark = pytest.mark.integration


@pytest.fixture
async def lifecycle_session(db_session: AsyncSession) -> AsyncIterator[AsyncSession]:
    connection = await db_session.connection()
    async with AsyncSession(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    ) as session:
        yield session
    # Service commits release savepoints, never the outer transaction. This is
    # important: DELETE-based shared cleanup must not bypass immutable history.
    await db_session.rollback()


@pytest.fixture
async def lifecycle_client(
    client: AsyncClient, lifecycle_session: AsyncSession
) -> AsyncIterator[AsyncClient]:
    async def override() -> AsyncIterator[AsyncSession]:
        yield lifecycle_session

    app.dependency_overrides[get_db_session] = override
    app.dependency_overrides[get_read_snapshot_session] = override
    yield client
    app.dependency_overrides.pop(get_read_snapshot_session, None)


async def setup(session):
    workspace = await session.get(Workspace, DEFAULT_WORKSPACE_ID)
    if workspace is None:
        workspace = Workspace(
            id=DEFAULT_WORKSPACE_ID, name="Lifecycle", slug="lifecycle", is_default=True
        )
        session.add(workspace)
    admin = await _user(session, UserRole.ADMIN)
    manager = await _user(session, UserRole.MANAGER)
    outsider = await _user(session, UserRole.ADMIN)
    session.add_all(
        [
            WorkspaceMembership(
                workspace_id=workspace.id, user_id=admin.id, role=WorkspaceRole.WORKSPACE_ADMIN
            ),
            WorkspaceMembership(
                workspace_id=workspace.id, user_id=manager.id, role=WorkspaceRole.MARKETING_MANAGER
            ),
        ]
    )
    campaign = await _campaign(session, admin)
    other = await _campaign(session, admin)
    await session.commit()
    return admin, manager, outsider, campaign, other


def command(detail, comment="Human reviewed exact formulation"):
    return HypothesisCommand(expected_revision=detail.revision, comment=comment)


async def create(session, user, campaign, **changes):
    return await HypothesisLifecycleService(session).create(
        campaign.id,
        user,
        HypothesisCreate(
            snapshot=HypothesisSnapshot.model_validate(hypothesis_snapshot()), **changes
        ),
    )


async def approved(session, user, campaign):
    service = HypothesisLifecycleService(session)
    detail = await create(session, user, campaign)
    detail = await service.review(campaign.id, detail.id, 1, user, "SUBMITTED", command(detail))
    detail = await service.review(campaign.id, detail.id, 1, user, "APPROVED", command(detail))
    return detail


async def test_human_lifecycle_keeps_versions_and_approval_immutable(lifecycle_session):
    session = lifecycle_session
    _, manager, _, campaign, _ = await setup(session)
    service = HypothesisLifecycleService(session)
    detail = await approved(session, manager, campaign)
    first = detail.versions[0]
    assert detail.status == "PAUSED" and detail.approved_version_id == first.id
    assert detail.can_edit and detail.can_approve
    detail = await service.set_status(
        campaign.id,
        detail.id,
        manager,
        HypothesisStatusCommand(
            expected_revision=detail.revision,
            status="ACTIVE",
            comment="Start planning verification",
        ),
    )
    assert detail.status == "ACTIVE"
    newer = await service.create_version(
        campaign.id,
        detail.id,
        manager,
        HypothesisVersionCreate(
            expected_revision=detail.revision,
            expected_version_id=first.id,
            snapshot=HypothesisSnapshot.model_validate(hypothesis_snapshot() | {"target": "37%"}),
            preserves_causal_identity=True,
            change_summary="Refine threshold; same causal mechanism",
        ),
    )
    assert newer.approved_version_id == first.id
    assert newer.versions[0].snapshot == first.snapshot
    assert newer.versions[0].snapshot_hash == first.snapshot_hash
    assert newer.versions[1].supersedes_version_id == first.id
    assert newer.versions[1].review_status == "DRAFT"
    newer = await service.review(campaign.id, detail.id, 2, manager, "SUBMITTED", command(newer))
    newer = await service.review(
        campaign.id,
        detail.id,
        2,
        manager,
        "REJECTED",
        command(newer, "Threshold unsupported; prepare another version"),
    )
    assert [v.review_status for v in newer.versions] == ["APPROVED", "REJECTED"]
    assert [e.revision for e in newer.events] == list(range(1, newer.revision + 1))
    approval = next(e for e in newer.events if e.event_type == "APPROVED")
    assert approval.data["scope"] == "SUBJECT_APPROVAL"
    assert approval.data["snapshot_hash"] == first.snapshot_hash
    for model, predicate, values in [
        (HypothesisVersion, HypothesisVersion.id == first.id, {"source": "rewrite"}),
        (MarketingHypothesis, MarketingHypothesis.id == detail.id, {"campaign_id": campaign.id}),
        (HypothesisEvent, HypothesisEvent.id == approval.id, {"comment": "rewrite"}),
    ]:
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                await session.execute(update(model).where(predicate).values(**values))
    for status in ("PAUSED", "ACTIVE", "CLOSED", "ARCHIVED"):
        newer = await service.set_status(
            campaign.id,
            detail.id,
            manager,
            HypothesisStatusCommand(
                expected_revision=newer.revision,
                status=status,
                comment=f"Human transition to {status}",
            ),
        )
    assert newer.status == "ARCHIVED"
    with pytest.raises(AppError) as terminal:
        await service.set_status(
            campaign.id,
            detail.id,
            manager,
            HypothesisStatusCommand(
                expected_revision=newer.revision, status="ACTIVE", comment="Attempt reopen"
            ),
        )
    assert terminal.value.code == "HYPOTHESIS_STATUS_TRANSITION"


async def test_api_membership_cross_campaign_validation_and_stale_heads(
    lifecycle_client, lifecycle_session
):
    session = lifecycle_session
    _, manager, outsider, campaign, other = await setup(session)
    client = lifecycle_client
    path = f"/api/v1/campaigns/{campaign.id}/hypotheses"
    _authenticate(client, outsider)
    assert (await client.post(path, json={"snapshot": hypothesis_snapshot()})).status_code == 403
    _authenticate(client, manager)
    invalid = await client.post(path, json={"snapshot": hypothesis_snapshot() | {"target": " \n"}})
    assert invalid.status_code == 422
    created = await client.post(path, json={"snapshot": hypothesis_snapshot()})
    assert created.status_code == 201, created.text
    detail = created.json()
    version_id = detail["versions"][0]["id"]
    missing_identity = await client.post(
        f"{path}/{detail['id']}/versions",
        json={
            "snapshot": hypothesis_snapshot(),
            "expected_revision": detail["revision"],
            "expected_version_id": version_id,
        },
    )
    assert missing_identity.status_code == 422
    submitted = await client.post(
        f"{path}/{detail['id']}/versions/1/submit",
        json={"expected_revision": detail["revision"], "comment": "Review exact hypothesis"},
    )
    assert submitted.status_code == 200
    stale = await client.post(
        f"{path}/{detail['id']}/versions/1/approve",
        json={"expected_revision": detail["revision"], "comment": "Stale review"},
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "HYPOTHESIS_STALE_HEAD"
    cross = await client.get(f"/api/v1/campaigns/{other.id}/hypotheses/{detail['id']}")
    assert cross.status_code == 404
    assert (await client.get(path)).json()["can_approve"] is True
    membership = await session.scalar(
        select(WorkspaceMembership).where(WorkspaceMembership.user_id == manager.id)
    )
    membership.is_active = False
    await session.commit()
    assert (await client.get(f"{path}/{detail['id']}")).status_code == 403


async def test_sources_freeze_generated_exact_analysis_without_acceptance(lifecycle_session):
    session = lifecycle_session
    _, manager, _, campaign, other = await setup(session)
    from app.services.analysis_freshness import sha256
    from app.services.feedback_service import FeedbackService
    from app.services.performance_evidence import evidence_fingerprint

    frozen_inputs = await FeedbackService(session)._input_snapshot(campaign.id)
    source = MarketingFeedbackAnalysis(
        analysis_context_digest=frozen_inputs["analysis_context"]["digest"],
        analysis_context_version=1,
        input_snapshot_digest=sha256(frozen_inputs),
        evidence_fingerprint=evidence_fingerprint(frozen_inputs),
        campaign_id=campaign.id,
        status=FeedbackAnalysisStatus.DRAFT,
        strategy_version=campaign.strategy_version,
        summary="Draft evidence, not a human approval",
        input_snapshot=frozen_inputs,
        findings=[],
        recommendations=[],
        experiment_ideas=[],
        limitations=["Sparse data"],
        generated_at=datetime.now(UTC),
    )
    session.add(source)
    await session.commit()
    detail = await create(session, manager, campaign, source_analysis_id=source.id)
    assert detail.source_analyses[0].status == "DRAFT"
    frozen = detail.source_analyses[0].snapshot
    source.summary = "A later review does not change frozen provenance"
    source.status = FeedbackAnalysisStatus.ACCEPTED
    await session.commit()
    reread = await HypothesisLifecycleService(session).detail(manager.id, campaign.id, detail.id)
    assert reread.source_analyses[0].snapshot == frozen
    assert len(reread.source_analyses[0].snapshot_hash) == 64
    with pytest.raises(AppError) as cross:
        async with session.begin_nested():
            await create(session, manager, other, source_analysis_id=source.id)
    assert cross.value.code == "HYPOTHESIS_ANALYSIS_INVALID"
    link = HypothesisAnalysisSource(
        version_id=detail.versions[0].id, analysis_id=source.id, linked_by=manager.id
    )
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            await session.execute(
                delete(HypothesisAnalysisSource).where(
                    HypothesisAnalysisSource.version_id == link.version_id
                )
            )


async def test_decisions_are_append_only_require_approved_subject_and_explicit_limitations(
    lifecycle_session,
):
    session = lifecycle_session
    _, manager, _, campaign, _ = await setup(session)
    service = HypothesisLifecycleService(session)
    detail = await approved(session, manager, campaign)
    payload = HypothesisDecisionCreate(
        expected_revision=detail.revision,
        version_id=detail.versions[0].id,
        result="INCONCLUSIVE",
        criterion=detail.versions[0].snapshot["verification_criterion"],
        evidence_summary="No experiment measurements yet",
        limitations=["Insufficient observations"],
    )
    detail = await service.record_decision(campaign.id, detail.id, manager, payload)
    assert detail.decisions[0].result == "INCONCLUSIVE"
    assert detail.decisions[0].experiment_ids == []
    assert detail.status == "PAUSED"
    for statement in [
        update(HypothesisDecision).values(result="SUPPORTED"),
        delete(HypothesisDecision),
    ]:
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                await session.execute(statement)
    with pytest.raises(ValidationError):
        HypothesisDecisionCreate.model_validate(payload.model_dump() | {"limitations": []})
    with pytest.raises(ValidationError):
        HypothesisDecisionCreate.model_validate(payload.model_dump() | {"result": "SUPPORTED"})
    draft = await create(session, manager, campaign)
    with pytest.raises(AppError) as unapproved:
        await service.record_decision(
            campaign.id,
            draft.id,
            manager,
            payload.model_copy(
                update={"expected_revision": draft.revision, "version_id": draft.versions[0].id}
            ),
        )
    assert unapproved.value.code == "HYPOTHESIS_NOT_APPROVED"


async def test_legacy_identity_and_snapshot_are_not_backfilled_or_autoapproved(lifecycle_session):
    session = lifecycle_session
    _, manager, _, campaign, _ = await setup(session)
    root = MarketingHypothesis(workspace_id=DEFAULT_WORKSPACE_ID, campaign_id=campaign.id)
    session.add(root)
    await session.flush()
    version = HypothesisVersion(
        hypothesis_id=root.id,
        workspace_id=root.workspace_id,
        campaign_id=campaign.id,
        version_number=1,
        schema_version=1,
        snapshot=hypothesis_snapshot(),
        created_by=manager.id,
        source="legacy",
    )
    session.add(version)
    await session.commit()
    service = HypothesisLifecycleService(session)
    before = await session.scalar(select(func.count()).select_from(HypothesisHead))
    detail = await service.detail(manager.id, campaign.id, root.id)
    assert detail.revision == 0 and detail.status == "DRAFT" and detail.events == []
    assert detail.approved_version_id is None and detail.versions[0].source == "legacy"
    assert await session.scalar(select(func.count()).select_from(HypothesisHead)) == before
    adopted = await service.review(campaign.id, root.id, 1, manager, "SUBMITTED", command(detail))
    assert adopted.revision == 1 and adopted.versions[0].id == version.id
    assert adopted.versions[0].snapshot_hash == version.snapshot_hash
    campaign.status = CampaignStatus.ARCHIVED
    await session.commit()
    with pytest.raises(AppError) as archived:
        await service.review(campaign.id, root.id, 1, manager, "APPROVED", command(adopted))
    assert archived.value.code == "CAMPAIGN_ARCHIVED"


async def test_exact_criterion_and_archived_subject_cannot_be_reinterpreted(
    lifecycle_session, lifecycle_client
):
    session = lifecycle_session
    _, manager, _, campaign, _ = await setup(session)
    service = HypothesisLifecycleService(session)
    detail = await approved(session, manager, campaign)
    original = detail.versions[0]
    payload = HypothesisDecisionCreate(
        expected_revision=detail.revision,
        version_id=original.id,
        result="INCONCLUSIVE",
        criterion="An easier post-hoc criterion",
        evidence_summary="Insufficient evidence",
        limitations=["No measurements"],
    )
    before = len(detail.events)
    _authenticate(lifecycle_client, manager)
    rejected = await lifecycle_client.post(
        f"/api/v1/campaigns/{campaign.id}/hypotheses/{detail.id}/decisions",
        json=payload.model_dump(mode="json"),
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "HYPOTHESIS_DECISION_CRITERION_MISMATCH"
    with pytest.raises(AppError) as criterion:
        await service.record_decision(campaign.id, detail.id, manager, payload)
    assert criterion.value.code == "HYPOTHESIS_DECISION_CRITERION_MISMATCH"
    reread = await service.detail(manager.id, campaign.id, detail.id)
    assert (
        len(reread.events) == before and reread.versions[0].snapshot_hash == original.snapshot_hash
    )
    detail = await service.set_status(
        campaign.id,
        detail.id,
        manager,
        HypothesisStatusCommand(
            expected_revision=detail.revision, status="CLOSED", comment="Stop verification"
        ),
    )
    detail = await service.record_decision(
        campaign.id,
        detail.id,
        manager,
        payload.model_copy(
            update={
                "expected_revision": detail.revision,
                "criterion": original.snapshot["verification_criterion"],
            }
        ),
    )
    assert len(detail.decisions) == 1 and detail.status == "CLOSED"
    detail = await service.set_status(
        campaign.id,
        detail.id,
        manager,
        HypothesisStatusCommand(
            expected_revision=detail.revision, status="ARCHIVED", comment="Keep only history"
        ),
    )
    assert not detail.can_edit and not detail.can_approve
    with pytest.raises(AppError) as archived:
        await service.record_decision(
            campaign.id,
            detail.id,
            manager,
            payload.model_copy(
                update={
                    "expected_revision": detail.revision,
                    "criterion": original.snapshot["verification_criterion"],
                }
            ),
        )
    assert archived.value.code == "HYPOTHESIS_ARCHIVED"
    items = await service.read.list_for_campaign(manager.id, campaign.id, limit=50, offset=0)
    assert not items.items[0].can_edit and not items.items[0].can_approve


def migration_directory():
    return ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic"))


@asynccontextmanager
async def isolated_schema(db_session, *, head="head"):
    # Full real migrations in an owned schema make committed, competing
    # transactions possible without leaving immutable fixture history behind.
    schema = "hypothesis_lifecycle_" + uuid4().hex
    await db_session.execute(text(f'CREATE SCHEMA "{schema}"'))
    await db_session.commit()
    isolated_engine = create_async_engine(
        settings.database_url, connect_args={"server_settings": {"search_path": schema}}
    )
    revisions = list(reversed(list(migration_directory().walk_revisions(base="base", head=head))))

    def install(connection):
        context = MigrationContext.configure(connection, opts={"transaction_per_migration": True})
        with Operations.context(context):
            for revision in revisions:
                with context.begin_transaction(_per_migration=True):
                    revision.module.upgrade()

    try:
        async with isolated_engine.connect() as connection:
            await connection.run_sync(install)
        yield async_sessionmaker(isolated_engine, expire_on_commit=False), isolated_engine
    finally:
        await isolated_engine.dispose()
        await db_session.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await db_session.commit()


@pytest.mark.parametrize("kind", ["next_version", "approve_reject"])
async def test_real_postgres_competing_version_commands_recheck_locked_head(db_session, kind):
    async with isolated_schema(db_session) as (factory, isolated_engine):
        async with factory() as first, factory() as second:
            _, manager, _, campaign, _ = await setup(first)
            detail = await create(first, manager, campaign)
            if kind == "approve_reject":
                detail = await HypothesisLifecycleService(first).review(
                    campaign.id, detail.id, 1, manager, "SUBMITTED", command(detail)
                )
            payload = HypothesisVersionCreate(
                expected_revision=detail.revision,
                expected_version_id=detail.versions[0].id,
                snapshot=HypothesisSnapshot.model_validate(
                    hypothesis_snapshot() | {"target": "37%"}
                ),
                preserves_causal_identity=True,
                change_summary="Same idea, refined target",
            )
            await first.get(Campaign, campaign.id, with_for_update=True, populate_existing=True)
            contending = asyncio.Event()

            def observe(_conn, _cursor, statement, _params, _ctx, _many):
                if "FROM campaigns" in statement and "FOR UPDATE" in statement:
                    contending.set()

            event.listen(isolated_engine.sync_engine, "before_cursor_execute", observe)

            async def compete(session, *, winner):
                service = HypothesisLifecycleService(session)
                if kind == "next_version":
                    return await service.create_version(campaign.id, detail.id, manager, payload)
                return await service.review(
                    campaign.id,
                    detail.id,
                    1,
                    manager,
                    "APPROVED" if winner else "REJECTED",
                    command(detail),
                )

            loser = asyncio.create_task(compete(second, winner=False))
            try:
                await asyncio.wait_for(contending.wait(), 5)
                assert not loser.done()
                winner = await compete(first, winner=True)
                with pytest.raises(AppError) as stale:
                    await asyncio.wait_for(loser, 5)
                assert stale.value.code == "HYPOTHESIS_STALE_HEAD"
                await second.rollback()
                assert [v.version_number for v in winner.versions] == (
                    [1, 2] if kind == "next_version" else [1]
                )
                assert await first.scalar(select(func.count()).select_from(HypothesisVersion)) == (
                    2 if kind == "next_version" else 1
                )
                assert (
                    await first.scalar(
                        select(func.count())
                        .select_from(HypothesisEvent)
                        .where(
                            HypothesisEvent.event_type
                            == ("VERSION_CREATED" if kind == "next_version" else "APPROVED")
                        )
                    )
                    == 1
                )
                assert (
                    await first.scalar(
                        select(func.count())
                        .select_from(HypothesisEvent)
                        .where(HypothesisEvent.event_type == "REJECTED")
                    )
                    == 0
                )
            finally:
                event.remove(isolated_engine.sync_engine, "before_cursor_execute", observe)
                if not loser.done():
                    loser.cancel()
                    await asyncio.gather(loser, return_exceptions=True)


async def test_real_migration_preserves_legacy_bytes_and_refuses_history_downgrade(db_session):
    async with isolated_schema(db_session, head="20261128_0041") as (factory, _engine):
        async with factory() as session:
            _, manager, _, campaign, _ = await setup(session)
            root = MarketingHypothesis(workspace_id=DEFAULT_WORKSPACE_ID, campaign_id=campaign.id)
            session.add(root)
            await session.flush()
            version = HypothesisVersion(
                hypothesis_id=root.id,
                workspace_id=root.workspace_id,
                campaign_id=campaign.id,
                version_number=1,
                schema_version=1,
                snapshot=hypothesis_snapshot(),
                created_by=manager.id,
                source="legacy-migration-fixture",
            )
            session.add(version)
            await session.commit()
            old = await session.scalar(
                text("SELECT row_to_json(v)::text FROM hypothesis_versions v WHERE id=:id"),
                {"id": version.id},
            )
            module = migration_directory().get_revision("20261202_0042").module

            def upgrade(connection):
                with Operations.context(MigrationContext.configure(connection)):
                    module.upgrade()

            def downgrade(connection):
                with Operations.context(MigrationContext.configure(connection)):
                    module.downgrade()

            await (await session.connection()).run_sync(upgrade)
            assert (
                await session.scalar(
                    text("SELECT row_to_json(v)::text FROM hypothesis_versions v WHERE id=:id"),
                    {"id": version.id},
                )
                == old
            )
            assert await session.scalar(select(func.count()).select_from(HypothesisHead)) == 0
            await (await session.connection()).run_sync(downgrade)
            assert (
                await session.scalar(
                    text("SELECT row_to_json(v)::text FROM hypothesis_versions v WHERE id=:id"),
                    {"id": version.id},
                )
                == old
            )
            await (await session.connection()).run_sync(upgrade)
            await session.commit()
            service = HypothesisLifecycleService(session)
            detail = await service.detail(manager.id, campaign.id, root.id)
            detail = await service.review(
                campaign.id, root.id, 1, manager, "SUBMITTED", command(detail)
            )
            with pytest.raises(
                RuntimeError, match="Refusing to drop recorded hypothesis lifecycle history"
            ):
                await (await session.connection()).run_sync(downgrade)
            assert await session.scalar(select(func.count()).select_from(HypothesisEvent)) == 1
            assert (
                await session.scalar(
                    text("SELECT row_to_json(v)::text FROM hypothesis_versions v WHERE id=:id"),
                    {"id": version.id},
                )
                == old
            )


async def test_experiments_pin_approved_version_and_decisions_freeze_exact_completed_evidence(
    lifecycle_session,
    lifecycle_client,
):
    from app.tests.test_experiments import END, MID, fixture, metric

    session = lifecycle_session
    user, campaign, _, _, action, publications, config = await fixture(session)
    workspace = Workspace(
        id=DEFAULT_WORKSPACE_ID, name="Experiments", slug="experiments", is_default=True
    )
    session.add(workspace)
    await session.flush()
    session.add(
        WorkspaceMembership(
            workspace_id=workspace.id, user_id=user.id, role=WorkspaceRole.MARKETING_MANAGER
        )
    )
    await session.commit()
    service = HypothesisLifecycleService(session)
    detail = await approved(session, user, campaign)
    first = detail.versions[0]
    # A selected formulation is not active just because it has been approved.
    with pytest.raises(AppError) as paused:
        async with session.begin_nested():
            await service.bind_experiment(
                campaign.id,
                first.id,
                MarketingExperiment(
                    id=uuid4(), campaign_id=campaign.id, status=ExperimentStatus.DRAFT
                ),
                user,
            )
    assert paused.value.code == "HYPOTHESIS_NOT_ACTIVE"
    detail = await service.set_status(
        campaign.id,
        detail.id,
        user,
        HypothesisStatusCommand(
            expected_revision=detail.revision,
            status="ACTIVE",
            comment="Plan exact version verification",
        ),
    )
    config.hypothesis_version_id = first.id
    response = await ExperimentService(session).create_from_action(
        campaign.id,
        user,
        ExperimentCreate(source_optimization_action_id=action.id, **config.model_dump()),
    )
    assert response.hypothesis_version_id == first.id and response.status == "DRAFT"
    outsider = await _user(session, UserRole.ADMIN)
    await session.commit()
    _authenticate(lifecycle_client, outsider)
    for method, path in [
        ("GET", f"/api/v1/experiments/{response.id}"),
        ("GET", f"/api/v1/campaigns/{campaign.id}/experiments"),
        ("POST", f"/api/v1/experiments/{response.id}/approve"),
        ("POST", f"/api/v1/experiments/{response.id}/cancel"),
    ]:
        denied = await lifecycle_client.request(method, path)
        assert denied.status_code == 403, denied.text
    idempotent_create = await lifecycle_client.post(
        f"/api/v1/campaigns/{campaign.id}/experiments",
        json=ExperimentCreate(
            source_optimization_action_id=action.id, **config.model_dump()
        ).model_dump(mode="json"),
    )
    assert idempotent_create.status_code == 403
    assert (await session.get(MarketingExperiment, response.id)).status == ExperimentStatus.DRAFT
    detail = await service.detail(user.id, campaign.id, detail.id)
    invalid_decision = HypothesisDecisionCreate(
        expected_revision=detail.revision,
        version_id=first.id,
        result="SUPPORTED",
        criterion=first.snapshot["verification_criterion"],
        evidence_summary="Premature evidence",
        limitations=["Descriptive only"],
        experiment_ids=[response.id],
    )
    with pytest.raises(AppError) as unfinished:
        await service.record_decision(campaign.id, detail.id, user, invalid_decision)
    assert unfinished.value.code == "HYPOTHESIS_DECISION_EXPERIMENT_INVALID"
    # New version/head selection must never rewrite an existing experiment.
    detail = await service.create_version(
        campaign.id,
        detail.id,
        user,
        HypothesisVersionCreate(
            expected_revision=detail.revision,
            expected_version_id=first.id,
            snapshot=HypothesisSnapshot.model_validate(hypothesis_snapshot() | {"target": "37%"}),
            preserves_causal_identity=True,
            change_summary="Refined target with same causal idea",
        ),
    )
    detail = await service.review(campaign.id, detail.id, 2, user, "SUBMITTED", command(detail))
    detail = await service.review(campaign.id, detail.id, 2, user, "APPROVED", command(detail))
    assert detail.approved_version_id == detail.versions[1].id
    assert (await session.get(HypothesisExperiment, response.id)).version_id == first.id
    assert detail.experiments[0].hypothesis_version_id == first.id
    for statement in [
        update(HypothesisExperiment).values(version_id=detail.versions[1].id),
        delete(HypothesisExperiment),
    ]:
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                await session.execute(statement)
    await metric(session, publications[0], MID, 10)
    await metric(session, publications[1], END, 20)
    from app.tests.test_experiments import legacy_approved

    await legacy_approved(session, response.id, user)
    await ExperimentService(session).advance(now=END)
    experiment = await session.get(MarketingExperiment, response.id)
    assert experiment.status == ExperimentStatus.COMPLETED
    with pytest.raises(AppError) as wrong_version:
        await service.record_decision(
            campaign.id,
            detail.id,
            user,
            invalid_decision.model_copy(
                update={"expected_revision": detail.revision, "version_id": detail.versions[1].id}
            ),
        )
    assert wrong_version.value.code == "HYPOTHESIS_DECISION_EXPERIMENT_INVALID"
    with pytest.raises(AppError) as insufficient:
        await service.record_decision(
            campaign.id,
            detail.id,
            user,
            invalid_decision.model_copy(update={"expected_revision": detail.revision}),
        )
    assert insufficient.value.code == "HYPOTHESIS_DECISION_INSUFFICIENT_EVIDENCE"
    detail = await service.record_decision(
        campaign.id,
        detail.id,
        user,
        invalid_decision.model_copy(
            update={
                "expected_revision": detail.revision,
                "result": HypothesisDecisionResult.INCONCLUSIVE,
                "evidence_summary": "Human reviewed descriptive experiment and stated limitations",
            }
        ),
    )
    decision = detail.decisions[0]
    assert decision.version_id == first.id and decision.experiment_ids == [response.id]
    assert decision.experiment_results[str(response.id)]["result_data"]["absolute_delta"] == 10
    await session.execute(text("SET CONSTRAINTS verify_hypothesis_decision_links IMMEDIATE"))
    # Database enforcement also rejects evidence encoded only as JSON, without
    # the authoritative exact-version FK relation. No invalid event survives.
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            _, head = await service._locked(user, campaign.id, detail.id, detail.revision)
            event = await service._event(
                head, user, "DECISION_RECORDED", "Invalid raw database client", version_id=first.id
            )
            session.add(
                HypothesisDecision(
                    version_id=first.id,
                    workspace_id=DEFAULT_WORKSPACE_ID,
                    campaign_id=campaign.id,
                    event_id=event.id,
                    result="SUPPORTED",
                    criterion=first.snapshot["verification_criterion"],
                    evidence_summary="Missing typed evidence link",
                    limitations=["Descriptive only"],
                    experiment_results={str(response.id): {}},
                    recorded_by=user.id,
                )
            )
            await session.flush()
            await session.execute(
                text("SET CONSTRAINTS verify_hypothesis_decision_links IMMEDIATE")
            )
    assert len((await service.detail(user.id, campaign.id, detail.id)).decisions) == 1
    experiment.result_data = {"changed_after_decision": True}
    await session.commit()
    assert (await service.detail(user.id, campaign.id, detail.id)).decisions[0] == decision


async def test_cross_campaign_experiment_and_unapproved_version_are_rejected(lifecycle_session):
    session = lifecycle_session
    _, manager, _, campaign, other = await setup(session)
    service = HypothesisLifecycleService(session)
    detail = await approved(session, manager, campaign)
    detail = await service.set_status(
        campaign.id,
        detail.id,
        manager,
        HypothesisStatusCommand(
            expected_revision=detail.revision, status="ACTIVE", comment="Plan this campaign"
        ),
    )
    for target_campaign, version_id in [(other.id, detail.versions[0].id), (campaign.id, uuid4())]:
        with pytest.raises(AppError) as mismatch:
            await service.bind_experiment(
                target_campaign,
                version_id,
                MarketingExperiment(
                    id=uuid4(), campaign_id=target_campaign, status=ExperimentStatus.DRAFT
                ),
                manager,
            )
        assert mismatch.value.code == "HYPOTHESIS_VERSION_NOT_FOUND"
    with pytest.raises(AppError) as cross:
        await service.bind_experiment(
            campaign.id,
            detail.versions[0].id,
            MarketingExperiment(id=uuid4(), campaign_id=other.id, status=ExperimentStatus.DRAFT),
            manager,
        )
    assert cross.value.code == "HYPOTHESIS_EXPERIMENT_INVALID"


async def test_imported_opaque_legacy_stays_immutable_and_requires_complete_successor(db_session):
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as session:
            _, manager, _, campaign, _ = await setup(session)
            root = MarketingHypothesis(workspace_id=DEFAULT_WORKSPACE_ID, campaign_id=campaign.id)
            session.add(root)
            await session.flush()
            version_id = uuid4()
            # Only this disposable, randomly named schema gets an explicitly
            # malformed historical import. The mutation-rejection trigger stays
            # enabled. Normal 0034 inserts already reject such snapshots.
            await session.execute(
                text("ALTER TABLE hypothesis_versions DISABLE TRIGGER validate_hypothesis_version")
            )
            await session.execute(
                HypothesisVersion.__table__.insert().values(
                    id=version_id,
                    hypothesis_id=root.id,
                    workspace_id=root.workspace_id,
                    campaign_id=campaign.id,
                    version_number=1,
                    schema_version=1,
                    snapshot={"legacy_text": "Opaque imported idea"},
                    snapshot_hash="f" * 64,
                    created_by=manager.id,
                    source="legacy-opaque-import",
                )
            )
            await session.execute(
                text("ALTER TABLE hypothesis_versions ENABLE TRIGGER validate_hypothesis_version")
            )
            await session.commit()
            service = HypothesisLifecycleService(session)
            detail = await service.detail(manager.id, campaign.id, root.id)
            assert detail.versions[0].snapshot == {"legacy_text": "Opaque imported idea"}
            with pytest.raises(AppError) as incomplete:
                await service.review(campaign.id, root.id, 1, manager, "SUBMITTED", command(detail))
            assert incomplete.value.code == "HYPOTHESIS_FORMULATION_INCOMPLETE"
            await session.rollback()
            await session.refresh(manager)
            await session.refresh(campaign)
            await session.refresh(root)
            detail = await service.create_version(
                campaign.id,
                root.id,
                manager,
                HypothesisVersionCreate(
                    expected_revision=0,
                    expected_version_id=version_id,
                    snapshot=HypothesisSnapshot.model_validate(hypothesis_snapshot()),
                    preserves_causal_identity=True,
                    change_summary="Explicit complete formulation of imported idea",
                ),
            )
            detail = await service.review(
                campaign.id, root.id, 2, manager, "SUBMITTED", command(detail)
            )
            detail = await service.review(
                campaign.id, root.id, 2, manager, "APPROVED", command(detail)
            )
            assert detail.approved_version_id == detail.versions[1].id
            assert detail.versions[0].snapshot == {"legacy_text": "Opaque imported idea"}
            assert detail.versions[0].snapshot_hash == "f" * 64


async def test_bound_experiment_cancel_rechecks_membership_after_concurrent_link(db_session):
    from app.tests.test_experiments import fixture

    async with isolated_schema(db_session) as (factory, isolated_engine):
        async with factory() as first, factory() as second:
            user, campaign, _, _, action, _, config = await fixture(first)
            first.add(
                WorkspaceMembership(
                    workspace_id=DEFAULT_WORKSPACE_ID,
                    user_id=user.id,
                    role=WorkspaceRole.MARKETING_MANAGER,
                )
            )
            outsider = await _user(first, UserRole.ADMIN)
            await first.commit()
            service = HypothesisLifecycleService(first)
            detail = await approved(first, user, campaign)
            detail = await service.set_status(
                campaign.id,
                detail.id,
                user,
                HypothesisStatusCommand(
                    expected_revision=detail.revision,
                    status="ACTIVE",
                    comment="Plan exact verification",
                ),
            )
            response = await ExperimentService(first).create_from_action(
                campaign.id,
                user,
                ExperimentCreate(source_optimization_action_id=action.id, **config.model_dump()),
            )
            assert response.hypothesis_version_id is None
            await first.get(Campaign, campaign.id, with_for_update=True, populate_existing=True)
            contender = asyncio.Event()

            def observe(_conn, _cursor, statement, _params, _ctx, _many):
                if "FROM campaigns" in statement and "FOR UPDATE" in statement:
                    contender.set()

            event.listen(isolated_engine.sync_engine, "before_cursor_execute", observe)
            cancel = asyncio.create_task(ExperimentService(second).cancel(response.id, outsider))
            try:
                await asyncio.wait_for(contender.wait(), 5)
                assert not cancel.done()
                detail = await service.link_experiment(
                    campaign.id,
                    detail.id,
                    user,
                    HypothesisExperimentLink(
                        expected_revision=detail.revision,
                        version_id=detail.versions[0].id,
                        experiment_id=response.id,
                        comment="Bind exact subject before cancellation can claim",
                    ),
                )
                with pytest.raises(AppError) as denied:
                    await asyncio.wait_for(cancel, 5)
                assert denied.value.code == "FORBIDDEN"
                await second.rollback()
                row = await first.get(MarketingExperiment, response.id, populate_existing=True)
                assert row.status == ExperimentStatus.DRAFT and row.cancelled_by_user_id is None
                assert detail.experiments[0].hypothesis_version_id == detail.versions[0].id
                # Membership permits stopping even while the root is paused.
                detail = await service.set_status(
                    campaign.id,
                    detail.id,
                    user,
                    HypothesisStatusCommand(
                        expected_revision=detail.revision,
                        status="PAUSED",
                        comment="Pause new verification work",
                    ),
                )
                cancelled = await ExperimentService(first).cancel(response.id, user)
                assert cancelled.status == ExperimentStatus.CANCELLED
            finally:
                event.remove(isolated_engine.sync_engine, "before_cursor_execute", observe)
                if not cancel.done():
                    cancel.cancel()
                    await asyncio.gather(cancel, return_exceptions=True)


@pytest.mark.parametrize("revocation", ["membership", "user"])
async def test_command_waiting_for_campaign_lock_rechecks_current_authorization(
    db_session, revocation
):
    async with isolated_schema(db_session) as (factory, isolated_engine):
        async with factory() as first, factory() as second:
            _, manager, _, campaign, _ = await setup(first)
            detail = await create(first, manager, campaign)
            await first.get(Campaign, campaign.id, with_for_update=True, populate_existing=True)
            blocked = asyncio.Event()

            def observe(_conn, _cursor, statement, _params, _ctx, _many):
                if "FROM campaigns" in statement and "FOR UPDATE" in statement:
                    blocked.set()

            event.listen(isolated_engine.sync_engine, "before_cursor_execute", observe)
            submit = asyncio.create_task(
                HypothesisLifecycleService(second).review(
                    campaign.id, detail.id, 1, manager, "SUBMITTED", command(detail)
                )
            )
            try:
                await asyncio.wait_for(blocked.wait(), 5)
                assert not submit.done()
                if revocation == "membership":
                    await first.execute(
                        update(WorkspaceMembership)
                        .where(WorkspaceMembership.user_id == manager.id)
                        .values(is_active=False)
                    )
                else:
                    await first.execute(
                        update(User).where(User.id == manager.id).values(is_active=False)
                    )
                await first.commit()
                with pytest.raises(AppError) as denied:
                    await asyncio.wait_for(submit, 5)
                assert denied.value.code == "FORBIDDEN"
                await second.rollback()
                assert await first.scalar(select(func.count()).select_from(HypothesisEvent)) == 1
                assert await first.scalar(select(func.count()).select_from(HypothesisVersion)) == 1
            finally:
                event.remove(isolated_engine.sync_engine, "before_cursor_execute", observe)
                if not submit.done():
                    submit.cancel()
                    await asyncio.gather(submit, return_exceptions=True)


async def test_decisions_enforce_explicit_workspace_campaign_and_bulk_history_queries(
    lifecycle_session,
):
    session = lifecycle_session
    _, manager, _, campaign, other = await setup(session)
    foreign_workspace = Workspace(name="Other scope", slug=uuid4().hex)
    session.add(foreign_workspace)
    await session.commit()
    service = HypothesisLifecycleService(session)
    detail = await approved(session, manager, campaign)
    version_id = detail.versions[0].id
    criterion = detail.versions[0].snapshot["verification_criterion"]
    protected_hash = detail.versions[0].snapshot_hash
    for workspace_id, campaign_id in [
        (foreign_workspace.id, campaign.id),
        (DEFAULT_WORKSPACE_ID, other.id),
    ]:
        with pytest.raises(IntegrityError) as denied:
            async with session.begin_nested():
                _, head = await service._locked(manager, campaign.id, detail.id, detail.revision)
                event_row = await service._event(
                    head,
                    manager,
                    "DECISION_RECORDED",
                    "Wrong explicit scope",
                    version_id=version_id,
                )
                session.add(
                    HypothesisDecision(
                        version_id=version_id,
                        workspace_id=workspace_id,
                        campaign_id=campaign_id,
                        event_id=event_row.id,
                        result="INCONCLUSIVE",
                        criterion=criterion,
                        evidence_summary="Scope rejection fixture",
                        limitations=["Insufficient observations"],
                        experiment_results={},
                        recorded_by=manager.id,
                    )
                )
                await session.flush()
        assert denied.value.orig.sqlstate == "23503"
    detail = await service.detail(manager.id, campaign.id, detail.id)
    assert detail.decisions == [] and detail.versions[0].snapshot_hash == protected_hash
    counts = []
    for index in range(4):
        detail = await service.record_decision(
            campaign.id,
            detail.id,
            manager,
            HypothesisDecisionCreate(
                expected_revision=detail.revision,
                version_id=version_id,
                result="INCONCLUSIVE",
                criterion=criterion,
                evidence_summary=f"Human review {index}",
                limitations=["Insufficient observations"],
            ),
        )
        if index in {0, 3}:
            statements = []

            def capture(_conn, _cursor, statement, _params, _ctx, _many, captured=statements):
                captured.append(statement.lstrip().upper())

            connection = await session.connection()
            event.listen(connection.sync_connection, "before_cursor_execute", capture)
            try:
                reread = await service.detail(manager.id, campaign.id, detail.id)
            finally:
                event.remove(connection.sync_connection, "before_cursor_execute", capture)
            assert all(statement.startswith("SELECT") for statement in statements)
            counts.append(len(statements))
    assert counts[0] == counts[1] and counts[0] <= 12
    assert len(reread.decisions) == 4
    assert all(
        decision.workspace_id == DEFAULT_WORKSPACE_ID and decision.campaign_id == campaign.id
        for decision in reread.decisions
    )
