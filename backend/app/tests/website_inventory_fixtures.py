"""Synthetic stored receipts for disposable tests; no CMS or model transport is invoked."""

import copy
from uuid import uuid4

from sqlalchemy import select

from app.integrations.studio_wordpress import WordPressPost, WordPressTarget
from app.models.studio_wordpress import StudioWordPressDelivery
from app.schemas.website_content import WebsitePreparationApprove, WebsitePreparationCreate
from app.services.studio_wordpress import (
    StudioWordPressService,
    WordPressConfirmation,
    WordPressPublicationConfirmation,
)
from app.tests.test_website_content_manager import execute
from app.tests.website_content_fixtures import seed_scope
from app.workers.studio_wordpress_worker import run_next_wordpress_operation


async def seed_inventory(session, factory):
    scope = await seed_scope(session)
    scope.factory = factory
    catalog = copy.deepcopy(scope.site.snapshot["catalog"])
    catalog["pages"][0]["type"] = "pages"
    catalog["pages"].append(
        {
            "id": 71,
            "type": "posts",
            "url": scope.site.origin + "/verified-service/",
            "title": "Synthetic managed article",
            "excerpt": "Isolated stored fixture only",
            "modified_gmt": "2026-12-01T10:00:00",
        }
    )
    scope.site = await scope.service.store_site_snapshot(scope.user, scope.campaign.id, catalog)
    scope.preparation = await scope.service.create(
        scope.user,
        scope.campaign.id,
        WebsitePreparationCreate(
            source_content_version_id=scope.version.id,
            site_snapshot_id=scope.site.id,
            brief="Synthetic inventory preparation, no provider calls.",
            command_id=uuid4(),
        ),
    )
    response = await execute(scope)
    response = await scope.service.approve(
        response.id,
        scope.user,
        WebsitePreparationApprove(
            expected_preparation_hash=response.preparation_hash,
            expected_studio_version_id=response.studio_version_id,
            expected_studio_hash=response.studio_snapshot_hash,
        ),
    )
    service = StudioWordPressService(session)
    confirmation = {"target_url": scope.site.origin, "target_author_id": "7"}
    await service.request_draft(
        scope.user.id,
        scope.campaign.id,
        response.studio_version_id,
        WordPressConfirmation(**confirmation),
    )
    await session.commit()

    class LocalTransportDouble:
        """Local transport double; real approvals, leases and transitions stay active."""

        target = WordPressTarget(scope.site.origin, 7)
        before_write = None
        write_attempted = False
        calls = []

        async def verify_actor(self):
            assert self.target.author_id == 7

        async def create_draft(self, _article):
            assert self.before_write is not None
            await self.before_write()
            self.write_attempted = True
            self.calls.append("LOCAL_DOUBLE_DRAFT")
            return WordPressPost(71)

        async def read_draft(self, _article, post_id):
            assert post_id == 71

        async def publish(self, _article, post_id, featured_id):
            assert post_id == 71 and featured_id == 0 and self.before_write is not None
            await self.before_write()
            self.write_attempted = True
            self.calls.append("LOCAL_DOUBLE_PUBLISH")
            return WordPressPost(71, scope.site.origin + "/verified-service/")

    adapter = LocalTransportDouble()
    assert await run_next_wordpress_operation(factory, adapter)
    await service.request_publication(
        scope.user.id,
        scope.campaign.id,
        response.studio_version_id,
        WordPressPublicationConfirmation(**confirmation),
    )
    await session.commit()
    assert await run_next_wordpress_operation(factory, adapter)
    assert adapter.calls == ["LOCAL_DOUBLE_DRAFT", "LOCAL_DOUBLE_PUBLISH"]
    scope.delivery = await session.scalar(
        select(StudioWordPressDelivery).where(
            StudioWordPressDelivery.article_version_id == response.studio_version_id
        )
    )
    scope.inventory_preparation = response
    return scope
