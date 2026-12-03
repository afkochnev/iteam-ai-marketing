"""Canonical inline-only preparation uses the real DB queue/claim/worker sequence."""

import copy
import hashlib
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.integrations.creative_media import store_creative_image
from app.integrations.studio_wordpress import WordPressPost, WordPressTarget
from app.models.content_asset import ContentAssetVersion
from app.models.studio_wordpress import StudioWordPressOperation, WordPressAction, WordPressState
from app.schemas.content_asset import IllustrationDraft, IllustrationProvenance
from app.schemas.website_content import WebsitePreparationApprove, WebsitePreparationCreate
from app.services.studio_wordpress import (
    StudioWordPressService,
    WordPressConfirmation,
    WordPressPublicationConfirmation,
)
from app.tests.test_campaign_studio import sample_png
from app.tests.test_website_content_manager import execute
from app.tests.test_website_content_manager import wcm_scope as _wcm_scope
from app.tests.website_content_fixtures import result_payload
from app.workers.studio_wordpress_worker import run_next_wordpress_operation


@pytest.fixture(name="wcm_scope")
async def inline_scope(db_session, monkeypatch):
    async for scope in _wcm_scope.__wrapped__(db_session, monkeypatch):
        yield scope


async def test_inline_only_first_asset_fallback_enqueues_image_before_publish(
    wcm_scope, tmp_path, monkeypatch
):
    scope = wcm_scope
    monkeypatch.setattr(settings, "creative_media_root", tmp_path)
    visual = await scope.service.studio.create_illustration(
        scope.user.id,
        scope.campaign.id,
        IllustrationDraft(
            title="Inline source",
            brief="An existing inline illustration",
            brand_profile="Green",
            alt_text="Inline alt",
            caption="Inline caption",
            usage_rights="Synthetic original artwork",
        ),
        await store_creative_image(sample_png()),
        IllustrationProvenance(source="UPLOAD"),
    )
    await scope.service.studio.approve(scope.user.id, scope.campaign.id, visual.id)
    await scope.session.commit()
    site = await scope.service.store_site_snapshot(
        scope.user, scope.campaign.id, copy.deepcopy(scope.site.snapshot["catalog"])
    )
    scope.site = site
    scope.preparation = await scope.service.create(
        scope.user,
        scope.campaign.id,
        WebsitePreparationCreate(
            source_content_version_id=scope.version.id,
            site_snapshot_id=site.id,
            command_id=uuid4(),
            brief="Inline image only; no featured image.",
        ),
    )
    payload = result_payload(scope)
    payload["article_proposal"]["website"]["illustrations"] = [
        {
            "asset_version_id": str(visual.id),
            "snapshot_hash": visual.snapshot_hash,
            "alt": "Inline alt",
            "caption": "Inline caption",
            "placement": "inline",
            "after_block_key": "main",
        }
    ]
    payload["source_refs"].append(
        {
            "proposal_path": "/article_proposal/website/illustrations/0",
            "source_version_id": str(scope.version.id),
            "source_id": "asset:" + str(visual.id),
        }
    )
    prepared = await execute(scope, payload)
    article = await scope.session.get(ContentAssetVersion, prepared.studio_version_id)
    assert (
        article.illustration_version_id == visual.id
    )  # Legacy queue pointer uses first inline asset.
    await scope.service.approve(
        prepared.id,
        scope.user,
        WebsitePreparationApprove(
            expected_preparation_hash=prepared.preparation_hash,
            expected_studio_version_id=article.id,
            expected_studio_hash=article.snapshot_hash,
        ),
    )
    service = StudioWordPressService(scope.session)
    confirmation = {"target_url": site.origin, "target_author_id": "7"}
    await service.request_draft(
        scope.user.id, scope.campaign.id, article.id, WordPressConfirmation(**confirmation)
    )
    await scope.session.commit()

    class TransportDouble:
        """Only remote transport is doubled; source/approval/queue/worker gates are real."""

        target = WordPressTarget(site.origin, 7)
        before_write = None
        write_attempted = False
        uploaded = False
        calls = []

        async def verify_actor(self):
            assert self.target.author_id == 7

        async def create_draft(self, value):
            self.calls.append("draft")
            return WordPressPost(17)

        async def read_draft(self, value, post_id):
            assert post_id == 17

        async def find_image(self, image, post_id):
            return 55 if self.uploaded else None

        async def upload_image(self, image, post_id, content):
            assert (
                hashlib.sha256(content).hexdigest() == image.sha256 and len(content) == image.size
            )
            self.uploaded = True
            self.calls.append("image")
            return 55

        async def verified_image_url(self, image, post_id, media_id):
            assert self.uploaded and media_id == 55
            return site.origin + "/inline.webp"

        async def publish(self, value, post_id, featured_id):
            assert (
                self.uploaded and featured_id == 0
            )  # Fallback pointer does not invent featured media.
            assert (
                '<img src="' + site.origin + '/inline.webp" alt="Inline alt" '
                'style="max-width:100%;height:auto">'
            ) in value.html
            assert "<figcaption>Inline caption</figcaption>" in value.html
            self.calls.append("publish")
            return WordPressPost(17, site.origin + "/inline-post/")

    adapter = TransportDouble()
    assert await run_next_wordpress_operation(scope.factory, adapter)
    await service.request_publication(
        scope.user.id,
        scope.campaign.id,
        article.id,
        WordPressPublicationConfirmation(**confirmation),
    )
    await scope.session.commit()
    actions = list(await scope.session.scalars(select(StudioWordPressOperation)))
    assert {row.action for row in actions} == {
        WordPressAction.DRAFT,
        WordPressAction.IMAGE,
        WordPressAction.PUBLISH,
    }
    assert await run_next_wordpress_operation(scope.factory, adapter)
    assert adapter.calls == ["draft", "image"]
    await scope.session.refresh(
        next(row for row in actions if row.action == WordPressAction.PUBLISH)
    )
    assert (
        next(row for row in actions if row.action == WordPressAction.PUBLISH).status
        == WordPressState.QUEUED
    )
    assert await run_next_wordpress_operation(scope.factory, adapter)
    assert adapter.calls == ["draft", "image", "publish"]
