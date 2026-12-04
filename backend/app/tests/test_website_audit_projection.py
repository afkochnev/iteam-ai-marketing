"""Pure retained-evidence audit contracts; no settings, application, database or HTTP imports."""

import copy
import hashlib
import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from app.services.website_audit_projection import project_website_audit

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)
ORIGIN = "https://site.example.test/blog"


def identity(name):
    return str(uuid5(NAMESPACE_URL, name))


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def snapshot_hash(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


CAMPAIGN = identity("campaign")
TARGET = {"origin": ORIGIN, "id": "wp:" + snapshot_hash({"url": ORIGIN, "author_id": 7})[:32]}


def facts(name, text="A retained measured service.", *, observed=None, revision=None):
    receipt = {
        "placement_id": identity(name + ":placement"),
        "server_target_id": TARGET["id"],
        "original_version_id": identity(name + ":original"),
        "current_version_id": identity(name + ":studio"),
        "current_revision_id": revision,
        "current_confirmed_at": (NOW - timedelta(days=1)).isoformat(),
    }
    source = {
        "content_item_id": identity(name + ":core"),
        "content_version_id": identity(name + ":writer"),
        "approval_id": identity(name + ":approval"),
        "version_number": 1,
        "source_snapshot_hash": "a" * 64,
    }
    entry = {
        "key": "placement:" + receipt["placement_id"],
        "title": name,
        "page_type": "posts",
        "post_id": str(sum(map(ord, name)) + 1),
        "canonical_url": ORIGIN + "/" + name + "/",
        "mapping_state": "MANAGED_EXACT_BRIDGE",
        "receipt_ref": receipt,
        "source_ref": source,
        "preparation_ref": {
            "preparation_id": identity(name + ":prep"),
            "preparation_hash": "b" * 64,
            "studio_version_id": receipt["current_version_id"],
            "studio_snapshot_hash": "c" * 64,
        },
    }
    observed = observed or (NOW - timedelta(hours=1))
    scope = {
        "placement_id": receipt["placement_id"],
        "server_target_id": TARGET["id"],
        "origin": ORIGIN,
        "author_id": 7,
        "post_id": int(entry["post_id"]),
        "canonical_url": entry["canonical_url"],
        "current_version_id": receipt["current_version_id"],
        "current_revision_id": revision,
        "current_hash": "c" * 64,
        "publication_operation_id": identity(name + ":publish"),
        "publication_confirmed_at": receipt["current_confirmed_at"],
        "current_revision_confirmed_at": receipt["current_confirmed_at"] if revision else None,
    }
    snapshot = {
        "version": 1,
        "scope": scope,
        "source_ref": copy.deepcopy(source),
        "request": {
            "command_id": identity(name + ":command"),
            "placement_id": receipt["placement_id"],
            "expected_current_version_id": scope["current_version_id"],
            "expected_current_revision_id": revision,
            "expected_current_hash": scope["current_hash"],
            "link_limit": 1,
        },
        "observed_at": observed.isoformat(),
        "body": {
            "html": "<p>" + text + "</p>",
            "text": text,
            "sha256": digest("<p>" + text + "</p>"),
            "hash_scheme": "SHA256_UTF8_RENDERED_HTML",
            "canonical_url": entry["canonical_url"],
            "source": "WORDPRESS_PUBLIC_REST_RENDERED",
            "auth": "PUBLIC_ANONYMOUS",
        },
        "links": [],
        "source_refs": [
            {"type": "publication_operation", "id": scope["publication_operation_id"]},
            {
                "type": "studio_version",
                "id": scope["current_version_id"],
                "hash": scope["current_hash"],
            },
        ],
    }
    row = {
        "id": identity(name + ":observation"),
        "campaign_id": CAMPAIGN,
        "placement_id": receipt["placement_id"],
        "observed_at": observed.isoformat(),
        "snapshot": snapshot,
        "observation_hash": snapshot_hash(snapshot),
    }
    return entry, row


def reseal(row):
    row["observation_hash"] = snapshot_hash(row["snapshot"])


def project(entries, rows, **changes):
    values = {
        "campaign_id": CAMPAIGN,
        "target": TARGET,
        "inventory": {"version": 1, "campaign_id": CAMPAIGN, "entries": entries},
        "observations": rows,
        "now": NOW,
    }
    values.update(changes)
    original = copy.deepcopy(values)
    result = project_website_audit(**values)
    assert values == original
    return result


class AuditProjectionTests(unittest.TestCase):
    def test_exact_as_observed_groups_keep_provenance_without_semantic_or_write_authority(self):
        first, one = facts("one", "Café  measured\nservice.")
        second, two = facts("two", "Cafe\u0301 measured service.")
        result = project([first, second], [one, two])
        self.assertEqual(result["duplicates"]["status"], "EXACT_TEXT_GROUPS_AS_OBSERVED")
        (group,) = result["duplicates"]["groups"]
        self.assertEqual(group["entry_keys"], [first["key"], second["key"]])
        self.assertEqual(group["text_sha256"], digest("Café measured service."))
        self.assertEqual([ref["id"] for ref in group["observation_refs"]], [one["id"], two["id"]])
        self.assertFalse(result["complete_inventory"])
        for key in (
            "semantic_duplicates_status",
            "semantic_topic_gaps_status",
            "semantic_staleness_status",
        ):
            self.assertEqual(result[key], "NOT_ASSESSED")
        self.assertEqual(result["web_metrics_status"], "NOT_IMPLEMENTED")
        self.assertEqual(result["external_reads"], 0)
        self.assertEqual(result["business_mutations"], 0)
        self.assertFalse(result["can_update"] or result["can_restore"])
        result["entries"][0]["source_ref"]["version_number"] = 999
        self.assertEqual(first["source_ref"]["version_number"], 1)

    def test_case_punctuation_semantic_similarity_and_empty_text_are_not_exact_duplicates(self):
        inputs = [
            facts(str(index), text)
            for index, text in enumerate(
                [
                    "Measured service.",
                    "measured service.",
                    "Measured service!",
                    "A quantified offering.",
                    " ",
                ]
            )
        ]
        result = project([pair[0] for pair in inputs], [pair[1] for pair in inputs])
        self.assertEqual(result["duplicates"]["groups"], [])
        self.assertEqual(result["duplicates"]["usable_entries"], 4)
        self.assertIn("EMPTY_STORED_PUBLIC_TEXT", result["entries"][-1]["reasons"])
        only = project([inputs[0][0]], [inputs[0][1]])
        self.assertEqual(only["duplicates"]["status"], "NOT_ASSESSED")

    def test_digest_collision_alone_cannot_group_unequal_text(self):
        one, a = facts("one", "alpha")
        two, b = facts("two", "beta")
        from app.services import website_audit_projection as module

        original_digest = module._digest
        with patch.object(
            module,
            "_digest",
            side_effect=lambda text: "f" * 64
            if text in {"alpha", "beta"}
            else original_digest(text),
        ):
            self.assertEqual(project([one, two], [a, b])["duplicates"]["groups"], [])

    def test_explicit_phrases_are_stable_casefolded_literal_coverage_of_partial_inputs(self):
        entry, observed = facts("one", "A measured SERVICE offers article examples.")
        result = project(
            [entry],
            [observed],
            topics=["  measured   service ", "MEASURED SERVICE", "art", "unobserved topic"],
        )
        topics = result["topic_coverage"]["topics"]
        self.assertEqual(
            [item["phrase"] for item in topics], ["measured service", "art", "unobserved topic"]
        )
        self.assertEqual(
            [item["status"] for item in topics],
            ["PHRASE_OBSERVED", "PHRASE_OBSERVED", "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS"],
        )
        self.assertEqual(topics[0]["entry_keys"], [entry["key"]])
        self.assertEqual(project([entry], [observed])["topic_coverage"]["status"], "NOT_ASSESSED")
        self.assertEqual(
            project([entry], [], topics=["service"])["topic_coverage"]["topics"][0]["status"],
            "NOT_ASSESSED",
        )

    def test_bad_criteria_fail_closed_and_no_implicit_expiration_is_invented(self):
        for topics in ([""], [" "], ["bad\nphrase"], ["x" * 201], ["ok"] * 21, [None], "topic"):
            with self.assertRaises(ValueError):
                project([], [], topics=topics)
        for maximum in (True, 0, -1, "3600", 365 * 86400 + 1):
            with self.assertRaises(ValueError):
                project([], [], max_observation_age_seconds=maximum)
        entry, observed = facts("one")
        self.assertEqual(project([entry], [observed])["entries"][0]["age_review"], "NOT_ASSESSED")

    def test_explicit_age_boundary_is_a_retained_fact_and_old_text_keeps_its_time(self):
        entry, observed = facts("one")
        exact = project([entry], [observed], max_observation_age_seconds=3600)["entries"][0]
        old = project([entry], [observed], max_observation_age_seconds=3599, topics=["measured"])
        self.assertEqual(exact["age_review"], "WITHIN_EXPLICIT_MAX_AGE")
        self.assertEqual(old["entries"][0]["age_review"], "EXCEEDS_EXPLICIT_MAX_AGE")
        self.assertEqual(old["entries"][0]["observation_age_seconds"], 3600)
        self.assertEqual(
            old["topic_coverage"]["topics"][0]["observation_refs"][0]["observed_at"],
            observed["observed_at"],
        )

    def test_fractional_elapsed_age_exceeds_threshold_before_whole_second_display_floor(self):
        for elapsed, expected_review, displayed_age in (
            (timedelta(seconds=3599, microseconds=999999), "WITHIN_EXPLICIT_MAX_AGE", 3599),
            (timedelta(seconds=3600), "WITHIN_EXPLICIT_MAX_AGE", 3600),
            (timedelta(seconds=3600, microseconds=1), "EXCEEDS_EXPLICIT_MAX_AGE", 3600),
            (timedelta(seconds=3600, microseconds=500000), "EXCEEDS_EXPLICIT_MAX_AGE", 3600),
        ):
            entry, row = facts("one", observed=NOW - elapsed)
            result = project([entry], [row], max_observation_age_seconds=3600)["entries"][0]
            self.assertEqual(result["age_review"], expected_review)
            self.assertEqual(result["observation_age_seconds"], displayed_age)

    def test_current_scope_mismatch_cannot_borrow_another_observation(self):
        for key, value in (
            ("current_version_id", identity("other")),
            ("current_revision_id", identity("revision")),
            ("current_hash", "d" * 64),
            ("server_target_id", "wp:" + "a" * 32),
            ("origin", "https://elsewhere.test"),
            ("canonical_url", ORIGIN + "/other/"),
            ("post_id", 999),
        ):
            entry, observed = facts("one")
            observed["snapshot"]["scope"][key] = value
            reseal(observed)
            result = project([entry], [observed])["entries"][0]
            self.assertEqual(result["assessment_state"], "NOT_OBSERVED", key)
            self.assertIsNone(result["observation_ref"])
        entry, observed = facts("one")
        observed["campaign_id"] = identity("foreign")
        self.assertEqual(
            project([entry], [observed])["entries"][0]["assessment_state"], "NOT_OBSERVED"
        )

    def test_newest_matching_corruption_future_time_or_source_never_falls_back_to_old_valid_row(
        self,
    ):
        for mutation, code in (
            (lambda row: row.update(observation_hash="d" * 64), "OBSERVATION_HASH_MISMATCH"),
            (
                lambda row: row["snapshot"]["source_ref"].update(
                    content_version_id=identity("foreign")
                ),
                "OBSERVATION_SOURCE_MISMATCH",
            ),
            (
                lambda row: row["snapshot"]["body"].update(sha256="d" * 64),
                "OBSERVATION_BODY_UNVERIFIED",
            ),
        ):
            entry, old = facts("one")
            _, newest = facts("one", observed=NOW - timedelta(minutes=5))
            newest["id"] = identity("newest")
            mutation(newest)
            if code != "OBSERVATION_HASH_MISMATCH":
                reseal(newest)
            result = project([entry], [old, newest])["entries"][0]
            self.assertEqual(result["reasons"], [code])
            self.assertIsNone(result["observation_ref"])
        for observed_at, code in (
            (NOW + timedelta(seconds=1), "OBSERVATION_TIME_IN_FUTURE"),
            (NOW - timedelta(days=2), "OBSERVATION_PREDATES_CURRENT_RECEIPT"),
        ):
            entry, row = facts("one", observed=observed_at)
            self.assertEqual(project([entry], [row])["entries"][0]["reasons"], [code])

    def test_latest_valid_matching_row_uses_time_then_id_not_input_order(self):
        entry, old = facts("one", "old")
        _, newest = facts("one", "new", observed=NOW - timedelta(minutes=1))
        newest["id"] = identity("newest")
        result = project([entry], [newest, old])["entries"][0]
        self.assertEqual(result["observation_ref"]["id"], newest["id"])
        self.assertEqual(result["text_sha256"], digest("new"))

    def test_newest_current_request_with_malformed_scope_never_reveals_older_valid_observation(
        self,
    ):
        for malformed_scope in (None, [], "invalid", {}):
            entry, older = facts("one")
            _, newer = facts("one", observed=NOW - timedelta(minutes=1))
            newer["id"] = identity("newest-corrupt-scope")
            newer["snapshot"]["scope"] = malformed_scope
            reseal(newer)
            result = project([entry], [older, newer])["entries"][0]
            self.assertEqual(result["assessment_state"], "NOT_OBSERVED")
            self.assertEqual(result["reasons"], ["OBSERVATION_SCOPE_UNVERIFIED"])
            self.assertIsNone(result["observation_ref"])
            self.assertIsNone(result["text_sha256"])

    def test_unknown_newest_envelope_or_request_stays_fail_closed_without_older_fallback(self):
        for malformed_snapshot in (None, []):
            entry, older = facts("one")
            newer = copy.deepcopy(older)
            newer.update(
                id=identity("newest-envelope"),
                observed_at=(NOW - timedelta(minutes=1)).isoformat(),
                snapshot=malformed_snapshot,
            )
            result = project([entry], [older, newer])["entries"][0]
            self.assertEqual(result["reasons"], ["OBSERVATION_CONTRACT_INVALID"])
            self.assertIsNone(result["observation_ref"])
        for malformed_request in (None, [], {}, "unknown"):
            entry, older = facts("one")
            _, newer = facts("one", observed=NOW - timedelta(minutes=1))
            newer["id"] = identity("newest-request")
            newer["snapshot"]["request"] = malformed_request
            reseal(newer)
            result = project([entry], [older, newer])["entries"][0]
            self.assertEqual(result["reasons"], ["OBSERVATION_REQUEST_UNVERIFIED"])
            self.assertIsNone(result["observation_ref"])

    def test_typed_historical_request_is_excluded_but_contradictory_current_scope_is_not(self):
        entry, current = facts("one")
        _, historical = facts("one", "other version", observed=NOW - timedelta(minutes=1))
        historical["id"] = identity("newest-historical-request")
        historical["snapshot"]["request"].update(
            expected_current_version_id=identity("historical-version"),
            expected_current_hash="d" * 64,
        )
        historical["snapshot"]["scope"].update(
            current_version_id=identity("historical-version"), current_hash="d" * 64
        )
        reseal(historical)
        result = project([entry], [current, historical])["entries"][0]
        self.assertEqual(result["observation_ref"]["id"], current["id"])
        historical["snapshot"]["scope"] = copy.deepcopy(current["snapshot"]["scope"])
        reseal(historical)
        result = project([entry], [current, historical])["entries"][0]
        self.assertEqual(result["reasons"], ["OBSERVATION_REQUEST_UNVERIFIED"])
        self.assertIsNone(result["observation_ref"])

    def test_legacy_and_duplicate_receipts_for_one_remote_page_never_create_two_assessed_pages(
        self,
    ):
        entry, observed = facts("one")
        legacy = {**entry, "key": "legacy", "mapping_state": "UNVERIFIED"}
        result = project([legacy, entry, copy.deepcopy(entry)], [observed])
        self.assertEqual(result["entries"][0]["assessment_state"], "NOT_OBSERVED")
        self.assertEqual(
            result["entries"][2]["reasons"], ["DUPLICATE_REMOTE_PAGE_IN_PARTIAL_INPUTS"]
        )
        self.assertEqual(result["duplicates"]["status"], "NOT_ASSESSED")
        self.assertEqual(result["duplicates"]["groups"], [])

    def test_raw_limits_apply_before_invalid_filtering_and_coverage_is_always_partial(self):
        entry, observed = facts("one")
        result = project([entry], [{} for _ in range(100)] + [observed])
        self.assertTrue(result["observation_limit_reached"])
        self.assertIsNone(result["entries"][0]["observation_ref"])
        legacy = {**entry, "mapping_state": "UNVERIFIED"}
        result = project([copy.deepcopy(legacy) for _ in range(100)] + [entry], [observed])
        self.assertTrue(result["inventory_limit_reached"])
        self.assertEqual(len(result["entries"]), 100)
        self.assertEqual(result["duplicates"]["usable_entries"], 0)
        self.assertFalse(result["complete_inventory"])

    def test_link_evidence_is_as_observed_and_never_promotes_unsafe_or_inconsistent_facts(self):
        entry, observed = facts("one")
        source = {
            "site_snapshot_id": identity("site"),
            "snapshot_hash": "e" * 64,
            "page_id": 10,
            "page_type": "pages",
        }
        observed["snapshot"]["links"] = [
            {
                "state": "HTTP_OBSERVED",
                "reason": "NOT_FOUND",
                "http_status": 404,
                "url": ORIGIN + "/missing/",
                "source_ref": source,
            },
            {
                "state": "NOT_OBSERVED",
                "reason": "OUTSIDE_CATALOG_ALLOWLIST",
                "http_status": None,
                "url": "http://169.254.169.254/latest",
                "source_ref": None,
            },
            {
                "state": "HTTP_OBSERVED",
                "reason": "REACHABLE",
                "http_status": 404,
                "url": ORIGIN + "/inconsistent/",
                "source_ref": source,
            },
            {
                "state": "HTTP_OBSERVED",
                "reason": "REACHABLE",
                "http_status": 200,
                "url": "https://user:pw@site.example.test/blog/",
                "source_ref": source,
            },
        ]
        reseal(observed)
        result = project([entry], [observed])["entries"][0]
        self.assertEqual(
            [link["state"] for link in result["links"]],
            ["HTTP_NOT_FOUND_AS_OBSERVED", "NOT_OBSERVED", "UNVERIFIED", "UNVERIFIED"],
        )
        self.assertIsNone(result["links"][1]["url"])
        self.assertIsNone(result["links"][3]["url"])
        self.assertTrue(
            all(link["current_reachability"] == "NOT_OBSERVED" for link in result["links"])
        )
        self.assertFalse(result["links_complete"])

    def test_missing_current_receipt_field_or_changed_campaign_contract_fails_closed(self):
        entry, observed = facts("one")
        del entry["receipt_ref"]["current_revision_id"]
        self.assertEqual(
            project([entry], [observed])["entries"][0]["assessment_state"], "NOT_OBSERVED"
        )
        with self.assertRaises(ValueError):
            project(
                [], [], inventory={"version": 1, "campaign_id": identity("other"), "entries": []}
            )
        with self.assertRaises(ValueError):
            project([], [], now=datetime(2026, 12, 4))

    def test_request_actor_target_and_retained_source_references_are_independently_required(self):
        mutations = (
            (
                lambda row: row["snapshot"]["scope"].update(author_id=8),
                "OBSERVATION_TARGET_UNVERIFIED",
            ),
            (
                lambda row: row["snapshot"]["request"].update(expected_current_hash="e" * 64),
                "OBSERVATION_REQUEST_UNVERIFIED",
            ),
            (
                lambda row: row["snapshot"]["request"].update(link_limit=True),
                "OBSERVATION_REQUEST_UNVERIFIED",
            ),
            (
                lambda row: row["snapshot"].update(source_refs=[]),
                "OBSERVATION_REFERENCES_UNVERIFIED",
            ),
            (
                lambda row: row["snapshot"]["body"].update(auth="AUTHENTICATED"),
                "OBSERVATION_BODY_UNVERIFIED",
            ),
            (
                lambda row: row["snapshot"]["body"].update(source="MODEL_RESPONSE"),
                "OBSERVATION_BODY_UNVERIFIED",
            ),
        )
        for mutate, reason in mutations:
            entry, row = facts("one")
            mutate(row)
            reseal(row)
            result = project([entry], [row])["entries"][0]
            self.assertEqual(result["reasons"], [reason])
            self.assertIsNone(result["observation_ref"])

    def test_successful_revision_receipt_time_and_unorderable_newest_time_are_not_inferred(self):
        entry, observed = facts("one", revision=identity("revision"))
        observed["snapshot"]["scope"]["current_revision_confirmed_at"] = NOW.isoformat()
        reseal(observed)
        self.assertEqual(
            project([entry], [observed])["entries"][0]["reasons"],
            ["OBSERVATION_RECEIPT_TIME_MISMATCH"],
        )
        entry, observed = facts("one")
        invalid = copy.deepcopy(observed)
        invalid["id"] = identity("unorderable")
        invalid["observed_at"] = "unknown"
        result = project([entry], [observed, invalid])["entries"][0]
        self.assertEqual(result["reasons"], ["OBSERVATION_TIME_INVALID"])
        self.assertIsNone(result["observation_ref"])

    def test_stored_link_failures_limits_and_errors_keep_their_actual_scope_and_no_current_claim(
        self,
    ):
        entry, observed = facts("one")
        source = {
            "site_snapshot_id": identity("site"),
            "snapshot_hash": "e" * 64,
            "page_id": 10,
            "page_type": "pages",
        }
        template = {"url": ORIGIN + "/linked/", "source_ref": source}
        observed["snapshot"]["links"] = [
            {
                **template,
                "state": "NOT_OBSERVED",
                "reason": "CONNECTION_FAILED",
                "http_status": None,
            },
            {**template, "state": "NOT_OBSERVED", "reason": "RESPONSE_LIMIT", "http_status": 200},
            {
                **template,
                "state": "NOT_OBSERVED",
                "reason": "READ_LIMIT_NOT_AUTHORIZED",
                "http_status": None,
            },
            {
                **template,
                "state": "NOT_OBSERVED",
                "reason": "CONNECTION_FAILED",
                "http_status": 200,
            },
            {
                **template,
                "state": "HTTP_OBSERVED",
                "reason": "REDIRECT_NOT_FOLLOWED",
                "http_status": 302,
            },
            {**template, "state": "HTTP_OBSERVED", "reason": "HTTP_ERROR", "http_status": 503},
        ]
        reseal(observed)
        links = project([entry], [observed])["entries"][0]["links"]
        self.assertEqual(
            [link["state"] for link in links],
            [
                "NOT_OBSERVED",
                "NOT_OBSERVED",
                "NOT_OBSERVED",
                "UNVERIFIED",
                "REDIRECT_AS_OBSERVED",
                "HTTP_ERROR_AS_OBSERVED",
            ],
        )
        observed["snapshot"]["links"] = [template] * 51
        reseal(observed)
        result = project([entry], [observed])["entries"][0]
        self.assertEqual(len(result["links"]), 50)
        self.assertTrue(result["stored_link_limit_reached"])
        self.assertFalse(result["links_complete"])

    def test_missing_target_and_retained_review_reasons_do_not_invent_full_metadata_freshness(self):
        entry, row = facts("one")
        entry["reasons"] = ["SOURCE_VERSION_CHANGED", "PREPARATION_NOT_CURRENT"]
        result = project([entry], [row])
        self.assertEqual(result["entries"][0]["retained_source_review_reasons"], entry["reasons"])
        self.assertEqual(result["authenticated_metadata_freshness"], "NOT_ASSESSED")
        result = project([entry], [row], target=None)
        self.assertEqual(result["entries"][0]["assessment_state"], "NOT_OBSERVED")
        self.assertIsNone(result["entries"][0]["source_ref"])


if __name__ == "__main__":
    unittest.main()
