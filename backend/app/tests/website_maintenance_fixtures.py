"""Deterministic B2 decisions through real services/Worker; no provider or CMS I/O."""

import copy
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

from app.integrations.studio_wordpress import WordPressPost, WordPressTarget
from app.models.approval import Approval, ApprovalObjectType, ApprovalStatus
from app.models.content import ContentVersion
from app.schemas.website_content import WebsitePreparationApprove, WebsitePreparationCreate
from app.schemas.website_maintenance import WebsiteObservationCapture, WebsiteRevisionProposalCreate
from app.services.website_maintenance_service import WebsiteMaintenanceService, normalized_visible
from app.tests.test_website_content_manager import execute
from app.tests.website_inventory_fixtures import seed_inventory
from app.workers.studio_wordpress_execution import render_article


async def seed_maintenance(session, factory):
    scope = await seed_inventory(session, factory)
    scope.maintenance = WebsiteMaintenanceService(session)
    scope.original_preparation = scope.inventory_preparation
    scope.original_version = scope.version
    original = await scope.maintenance.current(scope.user.id, scope.campaign.id, scope.delivery.id)
    scope.remote = render_article("", original.article)
    body = scope.version.content + "\n\nA separately reviewed updated service statement."
    scope.version = ContentVersion(
        content_item_id=scope.item.id,
        version_number=2,
        content=body,
        structured_content=copy.deepcopy(scope.version.structured_content),
        created_by_agent_id=scope.writer.id,
    )
    session.add(scope.version)
    await session.flush()
    scope.item.current_version_id = scope.version.id
    scope.candidate_approval = Approval(
        object_type=ApprovalObjectType.CONTENT_ITEM,
        object_id=scope.item.id,
        subject_version=2,
        status=ApprovalStatus.APPROVED,
        requested_by_agent_id=scope.writer.id,
        reviewed_by_user_id=scope.user.id,
        resolved_at=datetime.now(UTC),
        metadata_={},
        subject_snapshot={
            "content_version_id": str(scope.version.id),
            "title": scope.item.title,
            "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        },
    )
    session.add(scope.candidate_approval)
    await session.commit()
    scope.preparation = await scope.service.create(
        scope.user,
        scope.campaign.id,
        WebsitePreparationCreate(
            source_content_version_id=scope.version.id,
            site_snapshot_id=scope.site.id,
            command_id=uuid4(),
            brief="Isolated B2 update from a separately approved exact Writer version.",
        ),
    )
    prepared = await execute(scope)
    scope.candidate_preparation = await scope.service.approve(
        prepared.id,
        scope.user,
        WebsitePreparationApprove(
            expected_preparation_hash=prepared.preparation_hash,
            expected_studio_version_id=prepared.studio_version_id,
            expected_studio_hash=prepared.studio_snapshot_hash,
        ),
    )
    return scope


async def observed_body(scope):
    return {
        "html": scope.remote.html,
        "text": normalized_visible(scope.remote.html),
        "title": scope.remote.title,
        "canonical_url": scope.site.origin + "/verified-service/",
        "remote_id": 71,
        "modified_gmt": "2026-12-04T10:00:00",
        "response_sha256": "a" * 64,
        "auth": "PUBLIC_ANONYMOUS",
        "links": [],
    }


async def propose(scope, monkeypatch, *, mode="update", candidate=None):
    async def reader(*_args, **_kwargs):
        return await observed_body(scope)

    monkeypatch.setattr(
        "app.services.website_maintenance_service.read_public_wordpress_article", reader
    )
    current = await scope.maintenance.current(scope.user.id, scope.campaign.id, scope.delivery.id)
    expectation = {
        "expected_current_version_id": current.version.id,
        "expected_current_revision_id": current.revision.id if current.revision else None,
        "expected_current_hash": current.version.snapshot_hash,
    }
    capture = WebsiteObservationCapture(
        command_id=uuid4(), placement_id=scope.delivery.id, **expectation
    )
    observation = await scope.maintenance.capture(scope.user.id, scope.campaign.id, capture)
    # Same immutable capture command reuses the recorded observation and performs no second read.
    assert (await scope.maintenance.capture(scope.user.id, scope.campaign.id, capture))[
        "id"
    ] == observation["id"]
    selected = candidate or scope.candidate_preparation
    request = WebsiteRevisionProposalCreate(
        command_id=uuid4(),
        placement_id=scope.delivery.id,
        observation_id=observation["id"],
        mode=mode,
        candidate_preparation_id=selected.id,
        expected_candidate_preparation_hash=selected.preparation_hash,
        expected_candidate_studio_hash=selected.studio_snapshot_hash,
        **expectation,
    )
    proposal = await scope.maintenance.create(scope.user.id, scope.campaign.id, request)
    assert (await scope.maintenance.create(scope.user.id, scope.campaign.id, request))[
        "id"
    ] == proposal["id"]
    return proposal


class LocalRevisionTransportDouble:
    """Only a local transport double; approval/queue/lease/pre-write gates remain real."""

    def __init__(self, scope, *, after_write=None, before_write_attempt=None):
        self.scope = scope
        self.target = WordPressTarget(scope.site.origin, 7)
        self.before_write = None
        self.write_attempted = False
        self.after_write = after_write
        self.before_write_attempt = before_write_attempt
        self.calls = []

    async def verify_actor(self):
        self.calls.append("LOCAL_VERIFY_ACTOR")

    async def replace_publication(
        self, previous, replacement, post_id, previous_media_id, replacement_media_id, post_url
    ):
        assert self.scope.remote == previous
        assert post_id == 71 and previous_media_id == replacement_media_id == 0
        assert post_url == self.scope.site.origin + "/verified-service/"
        assert self.before_write is not None
        if self.before_write_attempt:
            await self.before_write_attempt()
        await self.before_write()
        self.write_attempted = True
        self.calls.append("LOCAL_REPLACE")
        self.scope.remote = replacement
        if self.after_write:
            await self.after_write()
        return WordPressPost(post_id, post_url)

    async def find_replacement(self, previous, replacement, post_id, _before, _after, post_url):
        self.calls.append("LOCAL_GET_RECONCILE")
        assert self.scope.remote in (previous, replacement)
        return WordPressPost(post_id, post_url) if self.scope.remote == replacement else None
