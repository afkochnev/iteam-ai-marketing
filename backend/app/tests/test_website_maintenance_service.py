"""Scoped decision/expiry/history regressions with no database or CMS transport."""

import copy
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.sql.dml import Insert

from app.core.errors import AppError
from app.integrations.studio_wordpress import WordPressTarget
from app.models.website_maintenance import WebsiteObservation, WebsiteRevisionProposal
from app.schemas.content_asset import ArticleVersionData
from app.schemas.website_maintenance import (
    WebsiteObservationCapture,
    WebsiteProposalIdentity,
    WebsiteRevisionProposalApprove,
    WebsiteRevisionProposalExecute,
)
from app.services.analysis_freshness import sha256
from app.services.website_maintenance_service import PlacementContext, WebsiteMaintenanceService


def article(text="Body"):
    return ArticleVersionData.model_validate(
        {
            "title": "Title",
            "body": text,
            "website": {
                "seo_title": "SEO",
                "meta_description": "Description",
                "excerpt": "Excerpt",
                "slug": "article",
                "blocks": [{"key": "body", "kind": "paragraph", "text": text}],
            },
        }
    )


def setup(mode="update", approved=False):
    now = datetime.now(UTC)
    actor, campaign, placement, old_version, new_version, core_item, observation_id = [
        uuid4() for _ in range(7)
    ]
    source = {
        "content_item_id": str(core_item),
        "content_version_id": str(uuid4()),
        "version_number": 1,
        "approval_id": str(uuid4()),
        "source_snapshot_hash": "a" * 64,
    }
    candidate_source = {**source, "content_version_id": str(uuid4()), "version_number": 2}
    old_article, candidate_article = article(), article("New body")
    old_prep_ref = {
        "preparation_id": str(uuid4()),
        "preparation_hash": "a" * 64,
        "studio_version_id": str(old_version),
        "studio_snapshot_hash": "c" * 64,
    }
    new_prep_ref = {
        "preparation_id": str(uuid4()),
        "preparation_hash": "b" * 64,
        "studio_version_id": str(new_version),
        "studio_snapshot_hash": "d" * 64,
    }
    old = SimpleNamespace(
        id=old_version, snapshot_hash="c" * 64, payload=old_article.model_dump(mode="json")
    )
    candidate = SimpleNamespace(
        id=new_version, snapshot_hash="d" * 64, payload=candidate_article.model_dump(mode="json")
    )
    context = PlacementContext(
        WordPressTarget("https://site.example.test", 7),
        SimpleNamespace(id=placement),
        SimpleNamespace(
            id=uuid4(),
            remote_id=71,
            remote_url="https://site.example.test/article/",
            finished_at=now,
        ),
        None,
        old,
        {"source_ref": source, "preparation_ref": old_prep_ref},
        old_article,
        [],
    )
    request = {
        "command_id": str(uuid4()),
        "placement_id": str(placement),
        "observation_id": str(observation_id),
        "mode": mode,
        "expected_current_version_id": str(old_version),
        "expected_current_revision_id": None,
        "expected_current_hash": "c" * 64,
        "candidate_preparation_id": new_prep_ref["preparation_id"],
        "expected_candidate_preparation_hash": "b" * 64,
        "expected_candidate_studio_hash": "d" * 64,
    }
    row = WebsiteRevisionProposal(
        id=uuid4(),
        campaign_id=campaign,
        placement_id=placement,
        observation_id=observation_id,
        source_content_item_id=core_item,
        current_version_id=old_version,
        candidate_version_id=new_version,
        command_id=uuid4(),
        requested_by=actor,
        mode=mode,
        snapshot={
            "version": 1,
            "campaign_id": str(campaign),
            "request": request,
            "scope": context.scope(),
            "observation_hash": "e" * 64,
            "candidate_version_id": str(new_version),
            "source_ref": source,
            "candidate_source_ref": candidate_source,
            "current_preparation_ref": old_prep_ref,
            "candidate_preparation_ref": new_prep_ref,
            "current_payload": copy.deepcopy(old.payload),
            "candidate_payload": copy.deepcopy(candidate.payload),
        },
        diff=[
            {
                "field": "body",
                "before": "Body",
                "after": "New body",
                "unified_diff": "-Body\n+New body",
            }
        ],
        expires_at=now + timedelta(hours=24),
        approved_by=None,
        approved_at=None,
        approval_snapshot=None,
        cancelled_at=None,
        cancelled_by=None,
        execution_revision_id=None,
        created_at=now,
    )
    rehash(row)
    if approved:
        row.approved_by, row.approved_at = actor, now
        row.approval_snapshot = {
            "proposal_hash": row.proposal_hash,
            "actor_id": str(actor),
            "approved_at": now.isoformat(),
            "acknowledges_diff": True,
            "acknowledges_historical_source": mode == "restore",
        }
    session = SimpleNamespace(
        get=AsyncMock(return_value=None),
        scalar=AsyncMock(return_value=None),
        commit=AsyncMock(),
        flush=AsyncMock(),
        add=Mock(),
    )
    service = WebsiteMaintenanceService(session)
    service.studio = SimpleNamespace(require_campaign_access=AsyncMock())
    service.current = AsyncMock(return_value=context)
    service.retained = AsyncMock(
        return_value=(
            candidate,
            candidate_article,
            {"source_ref": candidate_source, "preparation_ref": new_prep_ref},
        )
    )
    service.proposal = AsyncMock(return_value=row)
    return SimpleNamespace(
        service=service,
        session=session,
        row=row,
        context=context,
        actor=actor,
        candidate=candidate,
        candidate_article=candidate_article,
    )


def rehash(row):
    row.proposal_hash = sha256(
        {"snapshot": row.snapshot, "diff": row.diff, "expires_at": row.expires_at.isoformat()}
    )


@pytest.mark.parametrize("kind", ["wrong_hash", "expired", "cancelled", "no_new_approval"])
async def test_invalid_decision_scope_is_blocked_before_current_or_candidate_reads(kind):
    data = setup()
    expected = data.row.proposal_hash
    if kind == "wrong_hash":
        expected = "0" * 64
    elif kind == "expired":
        data.row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        rehash(data.row)
        expected = data.row.proposal_hash
    elif kind == "cancelled":
        data.row.cancelled_at = datetime.now(UTC)
    with pytest.raises(AppError):
        await data.service.validate(
            data.row, data.actor, expected, approved=kind == "no_new_approval"
        )
    data.service.current.assert_not_called()
    data.session.commit.assert_not_called()


async def test_update_rechecks_current_source_but_restore_uses_new_historical_decision():
    for mode in ("update", "restore"):
        data = setup(mode, approved=True)
        with patch(
            "app.services.website_maintenance_service.WebsitePreparationService.validate_studio_version",
            new=AsyncMock(),
        ) as strict:
            await data.service.validate(data.row, data.actor, data.row.proposal_hash, approved=True)
        assert strict.await_count == (1 if mode == "update" else 0)
        data.service.studio.require_campaign_access.assert_awaited_once_with(
            data.actor, data.row.campaign_id, write=True
        )


@pytest.mark.parametrize(
    "field", ["current_hash", "source_ref", "candidate_payload", "approval_proof"]
)
async def test_source_receipt_candidate_and_new_approval_proof_drift_are_blocked(field):
    data = setup(approved=True)
    if field == "current_hash":
        data.context.version.snapshot_hash = "f" * 64
    elif field == "source_ref":
        data.context.material = copy.deepcopy(data.context.material)
        data.context.material["source_ref"]["content_version_id"] = str(uuid4())
    elif field == "candidate_payload":
        data.candidate.payload = {**data.candidate.payload, "body": "Unapproved"}
    else:
        data.row.approval_snapshot = {"borrowed_old_approval": True}
    with pytest.raises(AppError):
        await data.service.validate(data.row, data.actor, data.row.proposal_hash, approved=True)


async def test_restore_requires_explicit_historical_ack_and_records_exact_new_scope():
    data = setup("restore")
    for acknowledgement in (False, True):
        payload = WebsiteRevisionProposalApprove(
            expected_proposal_hash=data.row.proposal_hash,
            acknowledges_diff=True,
            acknowledges_historical_source=acknowledgement,
        )
        if not acknowledgement:
            with pytest.raises(AppError, match="historical source"):
                await data.service.approve(data.actor, data.row.id, payload)
            assert data.row.approved_at is None
        else:
            result = await data.service.approve(data.actor, data.row.id, payload)
            assert result["status"] == "APPROVED"
            assert data.row.approval_snapshot["proposal_hash"] == data.row.proposal_hash
            assert data.row.approval_snapshot["acknowledges_historical_source"] is True
            assert data.row.execution_revision_id is None


async def test_execution_is_separate_idempotent_and_same_command_cannot_change_current_scope():
    data = setup(approved=True)
    data.row.execution_revision_id = uuid4()
    payload = WebsiteRevisionProposalExecute(
        command_id=data.row.execution_revision_id,
        expected_proposal_hash=data.row.proposal_hash,
        expected_current_version_id=data.context.version.id,
        expected_current_revision_id=None,
        expected_current_hash=data.context.version.snapshot_hash,
    )
    result = await data.service.execute(data.actor, data.row.id, payload)
    assert result["execution_revision_id"] == data.row.execution_revision_id
    data.session.add.assert_not_called()
    data.session.commit.assert_awaited_once()
    changed = payload.model_copy(update={"expected_current_hash": "f" * 64})
    with pytest.raises(AppError):
        await data.service.execute(data.actor, data.row.id, changed)
    data.session.commit.assert_awaited_once()  # No commit for the conflicting command.


async def test_cancelled_unknown_operation_keeps_independent_execution_state_and_evidence():
    data = setup(approved=True)
    data.row.execution_revision_id = uuid4()
    data.row.cancelled_at = datetime.now(UTC)
    data.session.get.return_value = SimpleNamespace(
        status="unknown",
        failure_code="LATE_RESULT",
        website_result_evidence=[{"receipt": {"id": 71}, "phase": "replace"}],
    )
    result = await data.service.proposal_response(data.row)
    assert result["status"] == "UNKNOWN" and result["execution_status"] == "UNKNOWN"
    assert result["cancelled_at"] is not None and result["execution_evidence"]


@pytest.mark.parametrize("kind", ["execute", "cancel"])
async def test_failed_idempotent_response_does_not_commit_or_add_partial_state(kind):
    data = setup(approved=True)
    data.row.execution_revision_id = uuid4()
    data.service.proposal_response = AsyncMock(side_effect=RuntimeError("LOCAL_RESPONSE_FAILURE"))
    if kind == "execute":
        payload = WebsiteRevisionProposalExecute(
            command_id=data.row.execution_revision_id,
            expected_proposal_hash=data.row.proposal_hash,
            expected_current_version_id=data.context.version.id,
            expected_current_revision_id=None,
            expected_current_hash=data.context.version.snapshot_hash,
        )
    else:
        data.row.cancelled_at = datetime.now(UTC)
        payload = WebsiteProposalIdentity(expected_proposal_hash=data.row.proposal_hash)
    with pytest.raises(RuntimeError, match="LOCAL_RESPONSE_FAILURE"):
        await getattr(data.service, kind)(data.actor, data.row.id, payload)
    data.session.commit.assert_not_called()
    data.session.add.assert_not_called()


async def test_queued_cancel_is_idempotent_and_cannot_erase_terminal_history():
    data = setup(approved=True)
    data.row.execution_revision_id = uuid4()
    revision = SimpleNamespace(status="queued", failure_code=None, website_result_evidence=None)
    data.session.get.return_value = revision

    async def confirm_revocation_before_revision_change(rows):
        assert rows == [data.row] and data.row.cancelled_at is not None
        assert revision.status == "queued"

    data.session.flush.side_effect = confirm_revocation_before_revision_change
    payload = WebsiteProposalIdentity(expected_proposal_hash=data.row.proposal_hash)
    await data.service.cancel(data.actor, data.row.id, payload)
    assert revision.status == "failed" and revision.started_at == revision.finished_at
    data.session.flush.assert_awaited_once_with([data.row])
    before = data.session.commit.await_count
    await data.service.cancel(data.actor, data.row.id, payload)
    assert data.session.commit.await_count == before + 1
    data = setup(approved=True)
    data.row.execution_revision_id = uuid4()
    data.session.get.return_value = SimpleNamespace(status="succeeded")
    with pytest.raises(AppError):
        await data.service.cancel(
            data.actor,
            data.row.id,
            WebsiteProposalIdentity(expected_proposal_hash=data.row.proposal_hash),
        )


async def test_capture_hashes_exact_utf8_html_and_only_explicit_capture_calls_public_reader():
    data = setup()
    data.context.article = article("Точный текст")
    html = "<p>Точный текст</p>"
    captured = {}

    async def scalar(statement):
        if isinstance(statement, Insert):
            captured.update(statement.compile().params)
            return captured["id"]
        return None

    async def get(_model, _identity):
        return WebsiteObservation(**captured)

    data.session.scalar = AsyncMock(side_effect=scalar)
    data.session.get = AsyncMock(side_effect=get)
    payload = WebsiteObservationCapture(
        command_id=uuid4(),
        placement_id=data.context.delivery.id,
        expected_current_version_id=data.context.version.id,
        expected_current_revision_id=None,
        expected_current_hash=data.context.version.snapshot_hash,
        link_limit=0,
    )
    body = {
        "html": html,
        "text": "Точный текст",
        "title": "Title",
        "links": [],
        "canonical_url": data.context.post_url,
    }
    with patch(
        "app.services.website_maintenance_service.read_public_wordpress_article",
        new=AsyncMock(return_value=body),
    ) as read:
        result = await data.service.capture(data.actor, data.row.campaign_id, payload)
    assert result["body"]["sha256"] == hashlib.sha256(html.encode("utf-8")).hexdigest()
    assert result["body"]["hash_scheme"] == "SHA256_UTF8_RENDERED_HTML"
    assert read.await_count == 1 and data.service.current.await_count == 2
