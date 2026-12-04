"""Pure observation semantics; runs without a database or any external calls."""

import copy
import unittest
from datetime import UTC, datetime

from app.services.website_inventory_projection import project_inventory, safe_url

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)
TARGET = {"origin": "https://site.example.test/blog", "id": "wp:target"}


def placement():
    return {
        "placement_id": "receipt",
        "server_target_id": TARGET["id"],
        "site_url": TARGET["origin"],
        "post_id": "7",
        "canonical_url": TARGET["origin"] + "/article/",
        "current_title": "Article",
        "original_version_id": "original",
        "current_version_id": "current",
        "current_revision_id": None,
        "current_confirmed_at": "2026-12-03T10:00:00Z",
        "published_at": "2026-12-03T10:00:00Z",
    }


def catalog():
    return {
        "id": "snapshot",
        "snapshot_hash": "a" * 64,
        "observed_at": "2026-12-04T10:00:00Z",
        "pages": [
            {
                "id": 7,
                "type": "posts",
                "url": placement()["canonical_url"],
                "title": "Article",
                "modified_gmt": "2026-12-03T09:00:00",
            }
        ],
    }


def material():
    return {
        "mapping_valid": True,
        "source_ref": {"content_version_id": "writer-source"},
        "preparation_ref": {"preparation_id": "prepared"},
        "reasons": [],
        "internal_links": [{"page_id": 7, "url": placement()["canonical_url"], "anchor": "Read"}],
    }


def project(**changes):
    values = {
        "campaign_id": "campaign",
        "target": TARGET,
        "placements": [placement()],
        "catalog": catalog(),
        "materials": {"receipt": material()},
        "now": NOW,
    }
    values.update(changes)
    before = copy.deepcopy(values)
    result = project_inventory(**values)
    assert values == before  # A GET projection never edits its source facts.
    return result


class InventoryProjectionTests(unittest.TestCase):
    def test_exact_mapping_and_partial_membership_never_claim_marketing_or_remote_body(self):
        response = project()
        (row,) = response["entries"]
        self.assertEqual(row["mapping_state"], "MANAGED_EXACT_BRIDGE")
        self.assertEqual(row["source_ref"]["content_version_id"], "writer-source")
        self.assertEqual(row["links"][0]["catalog_state"], "IN_STORED_CATALOG")
        self.assertEqual(row["links"][0]["reachability"], "NOT_OBSERVED")
        self.assertEqual(row["review_status"], "NOT_OBSERVED")
        self.assertEqual(row["observation_age_seconds"], 7200)
        self.assertFalse(response["complete_inventory"])
        self.assertEqual(response["web_metrics_status"], "NOT_IMPLEMENTED")
        self.assertFalse(row["can_update"] or row["can_restore"])
        self.assertEqual(response["external_reads"], 0)

    def test_original_bridge_does_not_map_an_unbridged_current_revision(self):
        response = project(materials={"original": material()})
        (row,) = response["entries"]
        self.assertEqual(row["mapping_state"], "UNVERIFIED")
        self.assertIsNone(row["source_ref"])
        self.assertIn("EXACT_SOURCE_BRIDGE_UNVERIFIED", row["reasons"])

    def test_url_or_numeric_id_without_exact_type_and_url_cannot_merge_legacy_row(self):
        for field, value in [("type", "pages"), ("url", TARGET["origin"] + "/other/")]:
            observed = catalog()
            observed["pages"][0][field] = value
            response = project(catalog=observed)
            self.assertEqual(len(response["entries"]), 2)
            self.assertEqual(response["entries"][1]["mapping_state"], "UNVERIFIED")
            self.assertIsNone(response["entries"][1]["receipt_ref"])

    def test_missing_partial_catalog_member_is_never_labelled_deleted_or_broken(self):
        observed = catalog()
        observed["pages"] = []
        (row,) = project(catalog=observed)["entries"]
        self.assertIn("PAGE_NOT_IN_BOUNDED_CATALOG", row["reasons"])
        self.assertEqual(row["links"][0]["catalog_state"], "NOT_IN_BOUNDED_CATALOG")
        self.assertEqual(row["links"][0]["reachability"], "NOT_OBSERVED")
        self.assertNotIn("BROKEN", str(row))

    def test_source_change_requires_review_and_preserves_original_provenance(self):
        facts = material()
        facts["reasons"] = ["SOURCE_VERSION_CHANGED", "SOURCE_APPROVAL_NOT_CURRENT"]
        (row,) = project(materials={"receipt": facts})["entries"]
        self.assertEqual(row["mapping_state"], "MANAGED_EXACT_BRIDGE")
        self.assertEqual(row["review_status"], "REVIEW_REQUIRED")
        self.assertEqual(row["source_ref"]["content_version_id"], "writer-source")

    def test_catalog_predating_receipt_cannot_claim_remote_drift(self):
        observed = catalog()
        observed["observed_at"] = "2026-12-03T09:00:00Z"
        observed["pages"][0]["modified_gmt"] = "2026-12-04T10:00:00"
        (row,) = project(catalog=observed)["entries"]
        self.assertIn("CATALOG_PREDATES_RECEIPT", row["reasons"])
        self.assertNotIn("REMOTE_MODIFIED_AFTER_RECEIPT", row["reasons"])

    def test_later_metadata_is_only_review_reason_and_not_body_comparison(self):
        observed = catalog()
        observed["pages"][0]["modified_gmt"] = "2026-12-04T09:00:00"
        (row,) = project(catalog=observed)["entries"]
        self.assertIn("REMOTE_MODIFIED_AFTER_RECEIPT", row["reasons"])
        self.assertIn("REMOTE_BODY_NOT_OBSERVED", row["reasons"])
        self.assertEqual(row["review_status"], "REVIEW_REQUIRED")

    def test_future_observation_does_not_become_zero_age_or_drift_proof(self):
        observed = catalog()
        observed["observed_at"] = "2026-12-05T10:00:00Z"
        observed["pages"][0]["modified_gmt"] = "2026-12-05T09:00:00"
        (row,) = project(catalog=observed)["entries"]
        self.assertIsNone(row["observation_age_seconds"])
        self.assertIn("CATALOG_TIME_IN_FUTURE", row["reasons"])
        self.assertNotIn("REMOTE_MODIFIED_AFTER_RECEIPT", row["reasons"])

    def test_independent_source_limits_always_report_partial_coverage(self):
        observed = catalog()
        observed["pages"] = [{**observed["pages"][0], "id": index + 10} for index in range(101)]
        rows = [{**placement(), "placement_id": str(index)} for index in range(101)]
        response = project(catalog=observed, placements=rows)
        self.assertEqual(len(response["entries"]), 200)
        self.assertTrue(response["receipt_limit_reached"])
        self.assertTrue(response["catalog_limit_reached"])
        self.assertFalse(response["complete_inventory"])

    def test_no_catalog_or_target_never_synthesizes_observation(self):
        response = project(catalog=None, target=None)
        self.assertIn("CATALOG_NOT_OBSERVED", response["reasons"])
        self.assertIn("TARGET_NOT_CONFIGURED", response["reasons"])
        self.assertIsNone(response["entries"][0]["catalog_ref"])

    def test_url_scope_rejects_host_prefix_credentials_wrong_scheme_and_controls(self):
        for value in [
            "https://site.example.test.evil/blog/a",
            "https://user:pw@site.example.test/blog/a",
            "https://site.example.test/elsewhere/a",
            "javascript:alert(1)",
            "https://site.example.test/blog/a\n",
            "https://site.example.test/blog/a#token",
        ]:
            self.assertFalse(safe_url(value, TARGET["origin"]), value)
        self.assertTrue(safe_url(TARGET["origin"] + "/a", TARGET["origin"]))


if __name__ == "__main__":
    unittest.main()
