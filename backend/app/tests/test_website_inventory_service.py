"""Exact bridge rejection and read-only projection, with no external I/O."""

import copy
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from uuid import uuid4

from app.models.approval import Approval
from app.models.content_asset import ContentAssetApproval, ContentAssetVersion
from app.models.website_content import WebsitePreparation, WebsiteSiteSnapshot
from app.models.workspace import DEFAULT_WORKSPACE_ID
from app.services.analysis_freshness import sha256
from app.services.website_inventory_service import WebsiteInventoryService
from app.services.website_preparation_service import WebsitePreparationService

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)


def facts():
    campaign, item, core, studio, prep_id, site_id, approved, actor = [uuid4() for _ in range(8)]
    origin = "https://site.example.test"
    subject = {
        "content_version_id": str(core),
        "content_hash": hashlib.sha256(b"Body").hexdigest(),
        "title": "Title",
    }
    source = {
        "content_item_id": str(item),
        "content_version_id": str(core),
        "version_number": 1,
        "title": "Title",
        "body": "Body",
        "structured_content": {},
        "content_sha256": hashlib.sha256(b"Body").hexdigest(),
        "approval_id": str(approved),
        "approval_snapshot": subject,
        "approved_by": str(actor),
        "approved_at": NOW.isoformat(),
    }
    source_ref = {
        key: source[key]
        for key in ("content_item_id", "content_version_id", "version_number", "approval_id")
    }
    source_ref["source_snapshot_hash"] = sha256(source)
    source["source_ref"] = source_ref
    site = SimpleNamespace(
        id=site_id,
        campaign_id=campaign,
        origin=origin,
        server_target_id="target",
        snapshot={
            "catalog": {"origin": origin, "capabilities": {}, "pages": []},
            "media_assets": [],
            "observed_at": NOW.isoformat(),
        },
    )
    site.snapshot_hash = sha256(site.snapshot)
    frozen_site = {
        "id": str(site.id),
        "origin": site.origin,
        "server_target_id": site.server_target_id,
        "snapshot_hash": site.snapshot_hash,
        **site.snapshot,
    }
    article = {"title": "Title", "body": "Body", "website": {"internal_links": []}}
    result = {
        "schema_version": 1,
        "sufficient": True,
        "article_proposal": article,
        "source_ref": source_ref,
        "site_ref": {
            "server_target_id": site.server_target_id,
            "capability_snapshot_id": str(site.id),
        },
    }
    prep = SimpleNamespace(
        id=prep_id,
        campaign_id=campaign,
        status="APPROVED",
        approved_by=actor,
        approved_at=NOW,
        studio_version_id=studio,
        source_content_version_id=core,
        source_approval_id=approved,
        studio_snapshot_hash="a" * 64,
        site_snapshot_id=site_id,
        input_snapshot={"source": source, "site": frozen_site},
        result=result,
    )
    prep.input_digest = sha256(prep.input_snapshot)
    prep.preparation_hash = sha256(
        {
            "input_digest": prep.input_digest,
            "result": result,
            "support": WebsitePreparationService.support(frozen_site),
        }
    )
    bridge = SimpleNamespace(
        preparation_id=prep_id,
        studio_version_id=studio,
        studio_snapshot_hash=prep.studio_snapshot_hash,
        preparation_hash=prep.preparation_hash,
        source_content_version_id=core,
        source_approval_id=approved,
        source_snapshot_hash=source_ref["source_snapshot_hash"],
    )
    version = SimpleNamespace(
        id=studio,
        campaign_id=campaign,
        workspace_id=DEFAULT_WORKSPACE_ID,
        kind="ARTICLE",
        snapshot_hash=prep.studio_snapshot_hash,
        payload=article,
    )
    approval = SimpleNamespace(
        campaign_id=campaign,
        workspace_id=DEFAULT_WORKSPACE_ID,
        snapshot_hash=prep.studio_snapshot_hash,
    )
    source_approval = SimpleNamespace(
        object_type="CONTENT_ITEM",
        object_id=item,
        subject_version=1,
        subject_snapshot=subject,
        status="APPROVED",
        reviewed_by_user_id=actor,
        resolved_at=NOW,
    )
    current = SimpleNamespace(
        content="Body",
        structured_content={},
        content_item_id=item,
        version_number=1,
        campaign_id=campaign,
        title="Title",
        status="APPROVED",
        current_version_id=core,
        content_type="ARTICLE",
        slug="writer",
    )
    values = {
        WebsitePreparation: prep,
        ContentAssetVersion: version,
        ContentAssetApproval: approval,
        WebsiteSiteSnapshot: site,
        Approval: source_approval,
    }
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[bridge, approved]),
        get=AsyncMock(side_effect=lambda model, _id: values.get(model)),
        execute=AsyncMock(return_value=SimpleNamespace(one_or_none=lambda: current)),
        commit=AsyncMock(side_effect=AssertionError("READ_MUST_NOT_COMMIT")),
        add=AsyncMock(side_effect=AssertionError("READ_MUST_NOT_ADD")),
    )
    return SimpleNamespace(
        campaign=campaign,
        studio=studio,
        bridge=bridge,
        prep=prep,
        site=site,
        version=version,
        source_approval=source_approval,
        current=current,
        session=session,
        placement={"site_url": origin, "server_target_id": site.server_target_id},
        target={"origin": origin, "id": site.server_target_id},
    )


class InventoryServiceTests(IsolatedAsyncioTestCase):
    async def material(self, data):
        return await WebsiteInventoryService(data.session)._material(
            data.campaign, data.studio, data.placement, data.site, data.target
        )

    async def test_exact_scoped_frozen_bridge_is_readable_without_model_or_mutations(self):
        data = facts()
        result = await self.material(data)
        self.assertTrue(result["mapping_valid"])
        self.assertEqual(result["source_ref"], data.prep.input_snapshot["source"]["source_ref"])
        data.session.commit.assert_not_called()
        data.session.add.assert_not_called()

    async def test_other_campaign_workspace_hash_and_source_cannot_establish_mapping(self):
        mutations = [
            lambda data: setattr(data.prep, "campaign_id", uuid4()),
            lambda data: setattr(data.version, "workspace_id", uuid4()),
            lambda data: setattr(data.bridge, "studio_snapshot_hash", "b" * 64),
            lambda data: setattr(data.bridge, "source_content_version_id", uuid4()),
            lambda data: setattr(data.current, "campaign_id", uuid4()),
            lambda data: setattr(data.source_approval, "object_id", uuid4()),
            lambda data: data.placement.update(site_url="https://other.example.test"),
            lambda data: data.placement.update(server_target_id="same-origin-other-author"),
        ]
        for mutate in mutations:
            data = facts()
            mutate(data)
            self.assertEqual(await self.material(data), {})

    async def test_source_superseded_or_withdrawn_retains_historical_mapping_with_review_reason(
        self,
    ):
        data = facts()
        data.current.current_version_id = uuid4()
        data.source_approval.status = "REJECTED"
        result = await self.material(data)
        self.assertTrue(result["mapping_valid"])
        self.assertIn("SOURCE_VERSION_CHANGED", result["reasons"])
        self.assertIn("SOURCE_APPROVAL_NOT_CURRENT", result["reasons"])

    async def test_retained_cancelled_or_superseded_preparation_keeps_exact_provenance_only(self):
        for status in ("CANCELLED", "SUPERSEDED"):
            data = facts()
            data.prep.status = status
            self.assertEqual(await self.material(data), {})
            data.session.scalar.side_effect = [data.bridge, data.prep.source_approval_id]
            result = await WebsiteInventoryService(data.session)._material(
                data.campaign,
                data.studio,
                data.placement,
                data.site,
                data.target,
                retained_history=True,
            )
            self.assertTrue(result["mapping_valid"])
            self.assertIn("PREPARATION_NOT_CURRENT", result["reasons"])
            self.assertEqual(result["preparation_ref"]["preparation_id"], str(data.prep.id))
            self.assertEqual(result["source_ref"], data.prep.input_snapshot["source"]["source_ref"])
            self.assertEqual(data.prep.status, status)

    async def test_prepared_result_target_and_frozen_source_hash_are_both_required(self):
        data = facts()
        data.prep.result = copy.deepcopy(data.prep.result)
        data.prep.result["site_ref"]["server_target_id"] = "foreign"
        data.prep.preparation_hash = sha256(
            {
                "input_digest": data.prep.input_digest,
                "result": data.prep.result,
                "support": WebsitePreparationService.support(data.prep.input_snapshot["site"]),
            }
        )
        data.bridge.preparation_hash = data.prep.preparation_hash
        self.assertEqual(await self.material(data), {})
        data = facts()
        data.prep.input_snapshot["source"]["body"] = "Changed"
        self.assertEqual(await self.material(data), {})

    async def test_catalog_digest_target_and_safe_page_urls_are_checked(self):
        data = facts()
        reasons = []
        data.site.snapshot_hash = "f" * 64
        self.assertIsNone(WebsiteInventoryService._catalog(data.site, data.target, reasons))
        self.assertEqual(reasons, ["CATALOG_IDENTITY_UNVERIFIED"])
        data = facts()
        reasons = []
        data.site.snapshot["catalog"]["pages"] = [
            {"id": 1, "type": "posts", "url": "http://127.0.0.1/private", "title": "Unsafe"},
            {"id": 2, "type": "pages", "url": data.site.origin + "/safe", "title": "Safe"},
        ]
        data.site.snapshot_hash = sha256(data.site.snapshot)
        catalog = WebsiteInventoryService._catalog(data.site, data.target, reasons)
        self.assertEqual([page["id"] for page in catalog["pages"]], [2])
        self.assertEqual(reasons, ["CATALOG_ENTRY_UNVERIFIED"])
