"""Independent regressions for target identity and pre-filter truncation findings."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.services.analysis_freshness import sha256
from app.services.website_inventory_projection import project_inventory
from app.services.website_inventory_service import WebsiteInventoryService
from app.services.website_preparation_service import WebsitePreparationService
from app.services.wordpress_page_placement import WordPressPagePlacementService
from app.tests.test_website_inventory_service import facts

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)
ORIGIN = "https://site.example.test"


def target_id(author_id):
    return "wp:" + sha256({"url": ORIGIN, "author_id": author_id})[:32]


def bind_target(data, author_id):
    identity = target_id(author_id)
    data.site.server_target_id = identity
    data.target["id"] = identity
    data.placement["server_target_id"] = identity
    data.prep.input_snapshot["site"]["server_target_id"] = identity
    data.prep.result["site_ref"]["server_target_id"] = identity
    data.prep.input_digest = sha256(data.prep.input_snapshot)
    data.prep.preparation_hash = sha256(
        {
            "input_digest": data.prep.input_digest,
            "result": data.prep.result,
            "support": WebsitePreparationService.support(data.prep.input_snapshot["site"]),
        }
    )
    data.bridge.preparation_hash = data.prep.preparation_hash


def receipt(placement_id, version_id, *, origin=ORIGIN, server_target_id=None):
    return {
        "placement_id": placement_id,
        "server_target_id": server_target_id or target_id(7),
        "site_url": origin,
        "post_id": "71",
        "canonical_url": origin + "/article/",
        "current_title": "Synthetic receipt",
        "original_version_id": version_id,
        "current_version_id": version_id,
        "current_revision_id": None,
        "current_confirmed_at": "2026-12-03T10:00:00Z",
        "published_at": "2026-12-03T10:00:00Z",
    }


class TargetIdentityRegressions(IsolatedAsyncioTestCase):
    async def test_same_version_receipts_on_two_targets_keep_mapping_in_both_orders(self):
        version_id = str(uuid4())
        valid_id, other_id = str(uuid4()), str(uuid4())
        valid = receipt(valid_id, version_id)
        other = receipt(
            other_id,
            version_id,
            origin="https://other.example.test",
            server_target_id="wp:other-target",
        )

        async def material(_campaign, _version, placement, _latest, _target, *, retained_history):
            self.assertTrue(retained_history)
            if placement["placement_id"] != valid_id:
                return {}
            return {
                "mapping_valid": True,
                "source_ref": {"content_version_id": "writer-source"},
                "reasons": [],
            }

        for rows in ([valid, other], [other, valid]):
            session = SimpleNamespace(scalar=AsyncMock(return_value=None))
            placements = SimpleNamespace(
                source_limit_reached=False,
                model_dump=lambda _rows=rows, **_options: {
                    "placements": [dict(row) for row in _rows]
                },
            )
            with (
                patch(
                    "app.services.website_inventory_service.configured_wordpress_target",
                    return_value=SimpleNamespace(url=ORIGIN, author_id=7),
                ),
                patch(
                    "app.services.website_inventory_service.CampaignStudioService.require_campaign_access",
                    new=AsyncMock(),
                ),
                patch.object(
                    WordPressPagePlacementService, "read", new=AsyncMock(return_value=placements)
                ),
                patch.object(
                    WebsiteInventoryService, "_material", new=AsyncMock(side_effect=material)
                ),
            ):
                response = await WebsiteInventoryService(session).read(uuid4(), uuid4())
            by_receipt = {row["receipt_ref"]["placement_id"]: row for row in response["entries"]}
            self.assertEqual(by_receipt[valid_id]["mapping_state"], "MANAGED_EXACT_BRIDGE")
            self.assertEqual(by_receipt[other_id]["mapping_state"], "UNVERIFIED")
            self.assertIsNone(by_receipt[other_id]["source_ref"])

    async def test_same_origin_different_receipt_author_cannot_inherit_prepared_bridge(self):
        for receipt_author in (7, 8):
            data = facts()
            bind_target(data, 7)
            data.placement["server_target_id"] = target_id(receipt_author)
            result = await WebsiteInventoryService(data.session)._material(
                data.campaign, data.studio, data.placement, data.site, data.target
            )
            if receipt_author == 7:
                self.assertTrue(result["mapping_valid"])
            else:
                self.assertEqual(result, {})

    async def test_changed_approval_actor_or_time_requires_review_of_retained_mapping(self):
        for field, value in (
            ("reviewed_by_user_id", uuid4()),
            ("resolved_at", NOW + timedelta(seconds=1)),
        ):
            data = facts()
            setattr(data.source_approval, field, value)
            result = await WebsiteInventoryService(data.session)._material(
                data.campaign, data.studio, data.placement, data.site, data.target
            )
            self.assertTrue(result["mapping_valid"])
            self.assertIn("SOURCE_APPROVAL_NOT_CURRENT", result["reasons"])
            self.assertEqual(result["source_ref"], data.prep.input_snapshot["source"]["source_ref"])

    async def test_malformed_frozen_capabilities_are_unverified_instead_of_raising(self):
        data = facts()
        data.site.snapshot["catalog"]["capabilities"] = None
        data.site.snapshot_hash = sha256(data.site.snapshot)
        data.prep.input_snapshot["site"] = {
            "id": str(data.site.id),
            "origin": data.site.origin,
            "server_target_id": data.site.server_target_id,
            "snapshot_hash": data.site.snapshot_hash,
            **data.site.snapshot,
        }
        data.prep.input_digest = sha256(data.prep.input_snapshot)
        result = await WebsiteInventoryService(data.session)._material(
            data.campaign, data.studio, data.placement, data.site, data.target
        )
        self.assertEqual(result, {})

    async def test_receipt_reader_retains_exact_author_hash_and_raw_source_limit(self):
        common = {
            "placement_id": uuid4(),
            "site_url": ORIGIN,
            "author_id": 7,
            "post_id": 71,
            "canonical_url": ORIGIN + "/article/",
            "article_asset_id": uuid4(),
            "original_version_id": uuid4(),
            "current_version_id": uuid4(),
            "current_version_number": 1,
            "current_title": "Synthetic receipt",
            "current_revision_id": None,
            "published_at": NOW,
        }
        # An invalid target is filtered after the bounded SQL result has arrived.
        # One surviving row must not erase the fact that the source limit was reached.
        rows = [SimpleNamespace(**{**common, "site_url": "invalid"}) for _ in range(100)]
        rows.append(SimpleNamespace(**common))
        session = SimpleNamespace(execute=AsyncMock(return_value=rows))
        with patch(
            "app.services.wordpress_page_placement.CampaignStudioService.require_campaign_access",
            new=AsyncMock(),
        ):
            result = await WordPressPagePlacementService(session).read(uuid4(), uuid4(), limit=101)
        self.assertEqual(len(result.placements), 1)
        self.assertEqual(result.placements[0].server_target_id, target_id(7))
        self.assertTrue(result.source_limit_reached)


class CatalogTruncationRegressions(TestCase):
    def test_same_origin_other_author_catalog_stays_separate_from_historical_receipt(self):
        row = receipt(str(uuid4()), str(uuid4()))
        catalog = {
            "id": str(uuid4()),
            "snapshot_hash": "a" * 64,
            "observed_at": "2026-12-04T10:00:00Z",
            "pages": [
                {
                    "id": 71,
                    "type": "posts",
                    "url": row["canonical_url"],
                    "title": "Same URL on another exact server target",
                }
            ],
        }
        response = project_inventory(
            campaign_id=str(uuid4()),
            target={"origin": ORIGIN, "id": target_id(8)},
            placements=[row],
            catalog=catalog,
            materials={row["placement_id"]: {"mapping_valid": True, "reasons": []}},
            now=NOW,
        )
        self.assertEqual(len(response["entries"]), 2)
        receipt_row = next(item for item in response["entries"] if item["receipt_ref"] is not None)
        catalog_row = next(item for item in response["entries"] if item["receipt_ref"] is None)
        self.assertIsNone(receipt_row["catalog_ref"])
        self.assertIn("TARGET_CHANGED", receipt_row["reasons"])
        self.assertEqual(catalog_row["mapping_state"], "UNVERIFIED")
        self.assertEqual(catalog_row["catalog_ref"]["snapshot_id"], catalog["id"])

    def test_unhashable_catalog_page_type_is_excluded_without_a_server_error(self):
        snapshot = {
            "catalog": {
                "origin": ORIGIN,
                "pages": [
                    {"id": 71, "type": [], "url": ORIGIN + "/article/", "title": "Malformed"}
                ],
            },
            "observed_at": "2026-12-04T10:00:00Z",
        }
        target = {"origin": ORIGIN, "id": target_id(7)}
        row = SimpleNamespace(
            id=uuid4(),
            origin=ORIGIN,
            server_target_id=target["id"],
            snapshot=snapshot,
            snapshot_hash=sha256(snapshot),
        )
        reasons = []
        catalog = WebsiteInventoryService._catalog(row, target, reasons)
        self.assertEqual(catalog["pages"], [])
        self.assertEqual(reasons, ["CATALOG_ENTRY_UNVERIFIED"])

    def test_invalid_boundary_row_does_not_hide_unexamined_catalog_entries(self):
        pages = [
            {"id": index, "type": "posts", "url": ORIGIN + f"/page-{index}/", "title": "Page"}
            for index in range(1, 103)
        ]
        pages[100]["id"] = True  # Invalid raw row 101; row 102 remains beyond the bound.
        snapshot = {
            "catalog": {"origin": ORIGIN, "pages": pages},
            "observed_at": "2026-12-04T10:00:00Z",
        }
        target = {"origin": ORIGIN, "id": target_id(7)}
        row = SimpleNamespace(
            id=uuid4(),
            origin=ORIGIN,
            server_target_id=target["id"],
            snapshot=snapshot,
            snapshot_hash=sha256(snapshot),
        )
        reasons = []
        catalog = WebsiteInventoryService._catalog(row, target, reasons)
        self.assertEqual(len(catalog["pages"]), 100)
        response = project_inventory(
            campaign_id=str(uuid4()),
            target=target,
            placements=[],
            catalog=catalog,
            materials={},
            now=NOW,
            reasons=reasons,
        )
        self.assertTrue(response["catalog_limit_reached"])
        self.assertIn("CATALOG_ENTRY_UNVERIFIED", response["reasons"])
        self.assertFalse(response["complete_inventory"])

    def test_filtered_receipt_limit_flag_survives_an_empty_receipt_projection(self):
        response = project_inventory(
            campaign_id=str(uuid4()),
            target=None,
            placements=[],
            catalog=None,
            materials={},
            now=NOW,
            receipt_limit_reached=True,
        )
        self.assertTrue(response["receipt_limit_reached"])
        self.assertFalse(response["complete_inventory"])
