"""Offline workflow guards: no database, queue runner, credentials or network."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.core.errors import AppError
from app.integrations.studio_wordpress import WordPressPost, WordPressTarget
from app.models.studio_wordpress import (
    StudioWordPressDelivery,
    StudioWordPressRevision,
    WordPressAction,
    WordPressState,
)
from app.schemas.content_asset import ArticleVersionData
from app.services import studio_wordpress as publication
from app.services import studio_wordpress_draft_cta as service
from app.services.studio_wordpress_cta_state import is_cta_revision
from app.workers import studio_wordpress_draft_cta as work
from app.workers import studio_wordpress_worker as publication_worker
from app.workers.studio_wordpress_execution import APPROVED_CTA_MARKDOWN, Claim
from app.workers.studio_wordpress_revision_worker import _record_result

USER = uuid4()
CAMPAIGN = uuid4()
VERSION = UUID("0137c45c-5d8e-4d66-9f19-228d05912ef5")
TARGET = WordPressTarget("https://blog.iteam.ru", 27)
SNAPSHOT = "3d1862e5fe53f8ae8a2a8257a9d0906d9aa86e2162923ae7707eeaf791063bb5"
ARTICLE = ArticleVersionData(
    title="Approved title", body="Approved body\n\n" + APPROVED_CTA_MARKDOWN
)


def delivery():
    return StudioWordPressDelivery(
        id=uuid4(),
        campaign_id=CAMPAIGN,
        article_version_id=VERSION,
        target_url=TARGET.url,
        target_author_id=27,
        illustration_version_id=None,
    )


def confirmation(**changes):
    return service.WordPressDraftCtaConfirmation(
        **{
            "target_url": TARGET.url,
            "target_author_id": "27",
            "command_id": uuid4(),
            "expected_revision_id": None,
            "expected_post_id": 17553,
            "expected_snapshot_hash": SNAPSHOT,
            **changes,
        }
    )


def view(**changes):
    return service.WordPressDraftCtaView(
        **{
            "target_url": TARGET.url,
            "target_author_id": "27",
            "eligible": True,
            "current_revision_id": None,
            "draft_post_id": 17553,
            "snapshot_hash": SNAPSHOT,
            "revisions": [],
            **changes,
        }
    )


def revision(d, command, **changes):
    return StudioWordPressRevision(
        **{
            "id": command.command_id,
            "delivery_id": d.id,
            "article_version_id": VERSION,
            "requested_by": USER,
            "expected_revision_id": None,
            "mode": "update",
            "phase": "replace",
            "status": WordPressState.QUEUED,
            **changes,
        }
    )


def request_service(monkeypatch, d, state):
    monkeypatch.setattr(publication, "configured_wordpress_target", lambda: TARGET)
    session = SimpleNamespace(get=AsyncMock(), execute=AsyncMock())
    subject = service.StudioWordPressDraftCtaService(session)
    subject.studio.require_campaign_access = AsyncMock()
    subject._delivery = AsyncMock(return_value=d)
    subject.cta_status = AsyncMock(return_value=state)
    return subject, session


async def test_request_records_same_approved_version_and_replay_does_not_enqueue(monkeypatch):
    d, command = delivery(), confirmation()
    subject, session = request_service(monkeypatch, d, view())
    row = revision(d, command)
    session.get.side_effect = [None, row]
    await subject.request(USER, CAMPAIGN, VERSION, command)
    subject._delivery.assert_awaited_once_with(CAMPAIGN, VERSION, TARGET.url, lock=True)
    statement = session.execute.await_args.args[0]
    params = statement.compile(dialect=postgresql.dialect()).params
    assert params["article_version_id"] == VERSION
    assert params["delivery_id"] == d.id
    assert params["expected_revision_id"] is None
    assert params["mode"] == "update" and params["phase"] == "replace"
    session.execute.reset_mock()
    session.get.side_effect = None
    session.get.return_value = row
    await subject.request(USER, CAMPAIGN, VERSION, command)
    session.execute.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_post_id": 17554},
        {"expected_snapshot_hash": "a" * 64},
        {"expected_revision_id": uuid4()},
    ],
)
async def test_stale_confirmation_does_not_enqueue(monkeypatch, changes):
    subject, session = request_service(monkeypatch, delivery(), view())
    session.get.return_value = None
    with pytest.raises(AppError):
        await subject.request(USER, CAMPAIGN, VERSION, confirmation(**changes))
    session.execute.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"delivery_id": uuid4()},
        {"requested_by": uuid4()},
        {"article_version_id": uuid4()},
        {"expected_revision_id": uuid4()},
    ],
)
async def test_command_uuid_cannot_be_reused_for_another_source(monkeypatch, changes):
    d, command = delivery(), confirmation()
    subject, session = request_service(monkeypatch, d, view())
    session.get.return_value = revision(d, command, **changes)
    with pytest.raises(AppError):
        await subject.request(USER, CAMPAIGN, VERSION, command)
    session.execute.assert_not_awaited()


@pytest.mark.parametrize("other_action", [WordPressAction.PUBLISH, WordPressAction.IMAGE])
async def test_existing_publish_or_image_disqualifies_format(monkeypatch, other_action):
    d = delivery()
    subject, session = request_service(monkeypatch, d, view())
    # Exercise the actual read-only eligibility method, not the request stub.
    monkeypatch.setattr(service, "configured_wordpress_target", lambda: TARGET)
    version = SimpleNamespace(illustration_version_id=None, snapshot_hash=SNAPSHOT)
    monkeypatch.setattr(
        service, "read_approved_website_article", AsyncMock(return_value=(version, ARTICLE))
    )
    session.scalars = AsyncMock(
        side_effect=[
            [
                SimpleNamespace(action="draft", status="succeeded", remote_id=17553),
                SimpleNamespace(action=other_action, status="failed", remote_id=None),
            ],
            [],
        ]
    )
    session.scalar = AsyncMock(return_value=None)
    result = await service.StudioWordPressDraftCtaService.cta_status(
        subject, USER, CAMPAIGN, VERSION
    )
    assert not result.eligible


async def test_publication_requires_completed_format_receipt_under_delivery_lock(monkeypatch):
    d = delivery()
    monkeypatch.setattr(publication, "configured_wordpress_target", lambda: TARGET)
    monkeypatch.setattr(
        publication, "read_approved_website_article", AsyncMock(return_value=(None, ARTICLE))
    )
    subject = publication.StudioWordPressService(
        SimpleNamespace(scalar=AsyncMock(return_value=None))
    )
    subject.studio.require_campaign_access = AsyncMock()
    subject._delivery = AsyncMock(return_value=d)
    subject._operation = AsyncMock(side_effect=[SimpleNamespace(status="succeeded"), None])
    subject._enqueue = AsyncMock()
    with pytest.raises(AppError, match="CTA"):
        await subject.request_publication(
            USER,
            CAMPAIGN,
            VERSION,
            publication.WordPressPublicationConfirmation(
                target_url=TARGET.url, target_author_id="27"
            ),
        )
    subject._delivery.assert_awaited_once_with(CAMPAIGN, VERSION, TARGET.url, lock=True)
    subject._enqueue.assert_not_awaited()


async def test_worker_load_preserves_approval_and_generates_only_cta_difference(monkeypatch):
    d, command = delivery(), confirmation()
    row = revision(d, command)
    monkeypatch.setattr(work.CampaignStudioService, "require_campaign_access", AsyncMock())
    monkeypatch.setattr(
        work,
        "read_approved_website_article",
        AsyncMock(return_value=(SimpleNamespace(illustration_version_id=None), ARTICLE)),
    )
    session = SimpleNamespace(
        scalars=AsyncMock(
            return_value=[SimpleNamespace(action="draft", status="succeeded", remote_id=17553)]
        ),
        scalar=AsyncMock(return_value=None),
    )
    loaded = await work.load_draft_cta_work(session, Claim(row.id, uuid4(), False), row, d)
    assert loaded.post_id == 17553
    assert loaded.previous.title == loaded.replacement.title == ARTICLE.title
    assert '<a href="https://web.whatsapp.com/send?phone=79091585757">' in loaded.replacement.html
    assert ARTICLE.body.endswith(APPROVED_CTA_MARKDOWN)
    assert is_cta_revision(row, d)
    assert not is_cta_revision(revision(d, command, mode="restore"), d)


async def test_completed_format_allows_separate_publication_request(monkeypatch):
    d = delivery()
    monkeypatch.setattr(publication, "configured_wordpress_target", lambda: TARGET)
    monkeypatch.setattr(
        publication, "read_approved_website_article", AsyncMock(return_value=(None, ARTICLE))
    )
    subject = publication.StudioWordPressService(
        SimpleNamespace(scalar=AsyncMock(return_value=uuid4()))
    )
    subject.studio.require_campaign_access = AsyncMock()
    subject._delivery = AsyncMock(return_value=d)
    subject._operation = AsyncMock(side_effect=[SimpleNamespace(status="succeeded"), None])
    subject._enqueue = AsyncMock()
    subject._view = AsyncMock(return_value="separate-publication-request")
    result = await subject.request_publication(
        USER,
        CAMPAIGN,
        VERSION,
        publication.WordPressPublicationConfirmation(target_url=TARGET.url, target_author_id="27"),
    )
    assert result == "separate-publication-request"
    subject._enqueue.assert_awaited_once_with(
        d.id, WordPressAction.PUBLISH, USER, scheduled_for=None
    )


@pytest.mark.parametrize("formatted", [False, True])
async def test_publication_worker_uses_opt_in_receipt_only_for_this_delivery(
    monkeypatch, formatted
):
    d = delivery()
    claim = Claim(uuid4(), uuid4(), False)
    operation = SimpleNamespace(
        lease_id=claim.lease_id, delivery_id=d.id, requested_by=USER, action=WordPressAction.PUBLISH
    )
    session = SimpleNamespace(
        get=AsyncMock(side_effect=[operation, d]),
        scalar=AsyncMock(return_value=uuid4() if formatted else None),
        scalars=AsyncMock(return_value=[SimpleNamespace(action="draft", remote_id=17553)]),
    )
    monkeypatch.setattr(
        publication_worker.CampaignStudioService, "require_campaign_access", AsyncMock()
    )
    monkeypatch.setattr(
        publication_worker,
        "read_approved_website_article",
        AsyncMock(return_value=(SimpleNamespace(illustration_version_id=None), ARTICLE)),
    )
    monkeypatch.setattr(
        publication_worker, "read_website_illustration", AsyncMock(return_value=None)
    )
    loaded = await publication_worker._load_work(session, claim, TARGET)
    assert loaded.post_id == 17553 and loaded.action == WordPressAction.PUBLISH
    assert ("<a href=" in loaded.article.html) is formatted
    assert loaded.article.title == ARTICLE.title


def test_unknown_requires_read_only_reconciliation_and_keeps_history():
    d, command = delivery(), confirmation()
    row = revision(d, command, started_at=datetime.now(UTC))
    claim = Claim(row.id, uuid4(), False)
    _record_result(row, claim, None, "WORDPRESS_CONNECTION_ERROR", write_attempted=True)
    assert row.status == WordPressState.UNKNOWN
    assert row.article_version_id == VERSION and row.delivery_id == d.id
    _record_result(
        row, Claim(row.id, uuid4(), True), WordPressPost(17553), None, write_attempted=False
    )
    assert row.status == WordPressState.SUCCEEDED
    assert row.reconcile_finished_at is not None
    assert row.article_version_id == VERSION
