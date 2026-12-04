"""Controlled local image/transport replay for PG guards, never real CMS/provider evidence."""

import copy
import hashlib
from io import BytesIO
from uuid import uuid4

from PIL import Image

from app.integrations.creative_media import store_creative_image
from app.integrations.studio_wordpress import WordPressPost
from app.schemas.content_asset import IllustrationDraft, IllustrationProvenance
from app.schemas.website_content import WebsitePreparationApprove, WebsitePreparationCreate
from app.services.campaign_studio_service import CampaignStudioService
from app.tests.test_website_content_manager import execute
from app.tests.website_content_fixtures import result_payload
from app.tests.website_maintenance_fixtures import LocalRevisionTransportDouble


async def prepare_local_image_candidate(scope):
    """Existing upload/approval/WCM services; bytes are a clearly synthetic test PNG."""
    with BytesIO() as data, Image.new("RGB", (26, 20), "green") as image:
        image.save(data, format="PNG")
        stored = await store_creative_image(data.getvalue())
    studio = CampaignStudioService(scope.session)
    visual = await studio.create_illustration(
        scope.user.id,
        scope.campaign.id,
        IllustrationDraft(
            title="Controlled local guard image",
            brief="A local synthetic test rectangle; no model or external image request.",
            brand_profile="Synthetic green rectangle",
            alt_text="A green rectangle used by the local fixture",
            caption="Controlled local test caption",
            usage_rights="Synthetic pixels created by this test fixture.",
            source_version_id=scope.original_preparation.studio_version_id,
        ),
        stored,
        IllustrationProvenance(source="UPLOAD"),
    )
    visual = await studio.approve(scope.user.id, scope.campaign.id, visual.id)
    await scope.session.commit()
    scope.site = await scope.service.store_site_snapshot(
        scope.user, scope.campaign.id, copy.deepcopy(scope.site.snapshot["catalog"])
    )
    scope.preparation = await scope.service.create(
        scope.user,
        scope.campaign.id,
        WebsitePreparationCreate(
            source_content_version_id=scope.version.id,
            site_snapshot_id=scope.site.id,
            command_id=uuid4(),
            brief="Controlled local SDK replay including the separately approved local image.",
        ),
    )
    payload = result_payload(scope)
    payload["article_proposal"]["website"]["illustrations"] = [
        {
            "asset_version_id": str(visual.id),
            "snapshot_hash": visual.snapshot_hash,
            "alt": visual.payload.alt_text,
            "caption": visual.payload.caption,
            "placement": "featured",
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
    scope.candidate_preparation = await scope.service.approve(
        prepared.id,
        scope.user,
        WebsitePreparationApprove(
            expected_preparation_hash=prepared.preparation_hash,
            expected_studio_version_id=prepared.studio_version_id,
            expected_studio_hash=prepared.studio_snapshot_hash,
        ),
    )
    scope.local_image_version = visual
    await scope.session.commit()
    return scope.candidate_preparation


class LocalRichRevisionTransportDouble(LocalRevisionTransportDouble):
    """Existing adapter shape with local bytes/receipts and all before-write callbacks active."""

    def __init__(self, scope, *, after_image_write=None, after_write=None):
        super().__init__(scope, after_write=after_write)
        self.after_image_write = after_image_write
        self.uploaded = {}

    async def read_published(self, previous, post_id, previous_media_id, post_url):
        assert self.scope.remote == previous
        assert post_id == 71 and previous_media_id == 0
        assert post_url == self.scope.site.origin + "/verified-service/"
        self.calls.append("LOCAL_READ_PUBLISHED")

    async def find_image(self, image, post_id):
        assert post_id == 71
        return next(
            (remote_id for remote_id, row in self.uploaded.items() if row["image"] == image), None
        )

    async def upload_image(self, image, post_id, data):
        assert post_id == 71 and hashlib.sha256(data).hexdigest() == image.sha256
        assert len(data) == image.size and self.before_write is not None
        await self.before_write()
        self.write_attempted = True
        remote_id = 101 + len(self.uploaded)
        self.uploaded[remote_id] = {"image": image, "sha256": hashlib.sha256(data).hexdigest()}
        self.calls.append("LOCAL_IMAGE_UPLOAD")
        if self.after_image_write:
            await self.after_image_write()
        return remote_id

    async def verified_image_url(self, image, post_id, remote_id):
        assert post_id == 71 and self.uploaded[remote_id]["image"] == image
        self.calls.append("LOCAL_IMAGE_READBACK")
        return f"{self.scope.site.origin}/uploads/{remote_id}.webp"

    async def replace_publication(
        self, previous, replacement, post_id, previous_media_id, replacement_media_id, post_url
    ):
        assert self.scope.remote == previous
        assert post_id == 71 and previous_media_id == 0 and replacement_media_id in self.uploaded
        assert self.before_write is not None
        await self.before_write()
        self.write_attempted = True
        self.scope.remote = replacement
        self.calls.append("LOCAL_RICH_REPLACE")
        if self.after_write:
            await self.after_write()
        return WordPressPost(post_id, post_url)
