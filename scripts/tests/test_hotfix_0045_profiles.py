"""Pinned V2 trust contracts; all external boundaries use fixture evidence."""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hotfix_0045_release as hotfix
import hotfix_0045_binding as binding
from hotfix_0045_profiles import DIAGNOSTIC_PROFILE, LEGACY_PROFILE, PROFILES, get_profile
from test_hotfix_0045_release import APPROVAL, BUILD, CONTROL, MERGE, MERGE_CI, PR, Evidence

PROFILE = DIAGNOSTIC_PROFILE
PINNED = get_profile(PROFILE)


class DiagnosticEvidence(Evidence):
    def __init__(self):
        super().__init__()
        self.runs[PINNED.ci_run] = self.run(PINNED.ci_run, "ci.yml", PINNED.app_sha)
        self.runs[PINNED.ci_run].update(event="push", head_branch=PINNED.ci_branch,
                                       run_number=PINNED.ci_number)
        self.pr["head"]["sha"] = PINNED.app_sha
        self.commits[MERGE] = {"sha": MERGE,
            "parents": [{"sha": PINNED.acceptance_base}, {"sha": PINNED.app_sha}],
            "commit": {"tree": {"sha": PINNED.app_tree}}}
        self.commits[PINNED.app_sha] = {"sha": PINNED.app_sha,
            "parents": [{"sha": PINNED.app_parent}],
            "commit": {"tree": {"sha": PINNED.app_tree}}}
        self.source.update(version=2, **PINNED.identity, app_sha=PINNED.app_sha,
            tree=PINNED.app_tree, app_parent_sha=PINNED.app_parent,
            acceptance_base_sha=PINNED.acceptance_base,
            ci_run_id=PINNED.ci_run, ci_run_number=PINNED.ci_number)
        self.manifest.update(version=2, **PINNED.identity, release_sha=PINNED.app_sha)
        self.set_artifact(61, BUILD, "hotfix-0045-source-" + PINNED.app_sha,
                          {"hotfix-source.json": hotfix.encoded(self.source)})
        for item_id, component in ((62, "backend"), (63, "frontend")):
            record = {"source": self.source, "component": component,
                "image": self.images[component], "platforms": ["linux/amd64", "linux/arm64"],
                "frontend_api_url": hotfix.ops.API_URL, "build_run_id": BUILD,
                "build_attempt": 1, "build_workflow_sha": CONTROL}
            self.set_artifact(item_id, BUILD, f"hotfix-0045-release-{component}-{PINNED.app_sha}",
                              {f"hotfix-release-{component}.json": hotfix.encoded(record)})
        self.update_receipt()


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.evidence = DiagnosticEvidence()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.evidence.mocks(self.stack)

    def blocked(self, callback, code):
        with self.assertRaisesRegex(hotfix.ops.ReleaseError, code):
            callback()

    def test_only_two_immutable_profiles_and_original_v1_pins_are_available(self):
        self.assertEqual(set(PROFILES), {LEGACY_PROFILE, PROFILE})
        with self.assertRaises(TypeError):
            PROFILES["unreviewed"] = PINNED
        with self.assertRaises(FrozenInstanceError):
            PINNED.app_sha = "d" * 40
        for unreviewed in (PINNED.app_sha, "main", "0046", None, {}, True):
            with self.subTest(value=unreviewed), self.assertRaisesRegex(ValueError, "UNKNOWN_PROFILE"):
                get_profile(unreviewed)
        self.assertEqual(get_profile().identity, {})
        self.assertEqual(get_profile().app_sha, hotfix.APP_SHA)
        self.assertEqual(PINNED.app_parent, hotfix.APP_SHA)
        self.assertEqual(PINNED.acceptance_base, "af4a7e507884cce6da5de1f20f77452b023da74c")
        self.assertNotEqual(PINNED.acceptance_base, hotfix.BASELINE)
        changed = PINNED.identity
        changed["profile_sha256"] = "changed"
        self.assertRegex(PINNED.identity["profile_sha256"], r"^sha256:[0-9a-f]{64}$")

    def test_v2_source_separates_app_parent_acceptance_base_and_running_b17(self):
        result = hotfix.source(PR, CONTROL, profile=PROFILE)
        self.assertEqual(result, self.evidence.source)
        self.assertEqual(result["baseline_sha"], hotfix.BASELINE)
        self.assertEqual(result["ci_run_id"], 47581875538)
        self.assertEqual(result["ci_run_number"], 900)
        self.assertNotIn("actions/runs/47575803601", self.evidence.calls)  # CI899 remains untouched
        for run_id in (PINNED.ci_run, MERGE_CI):
            self.assertIn(f"actions/runs/{run_id}/attempts/1/jobs?per_page=100&page=1",
                          self.evidence.calls)

    def test_v2_requires_its_exact_sha_tree_parents_and_owner_merge(self):
        changes = (
            (lambda e: e.commits[MERGE]["parents"][0].update(sha=hotfix.BASELINE), "ANCESTRY"),
            (lambda e: e.commits[MERGE]["parents"][1].update(sha=hotfix.APP_SHA), "ANCESTRY"),
            (lambda e: e.commits[MERGE]["commit"]["tree"].update(sha=hotfix.APP_TREE), "TREE"),
            (lambda e: e.commits[PINNED.app_sha]["parents"][0].update(sha=hotfix.BASELINE), "ANCESTRY"),
            (lambda e: e.commits[PINNED.app_sha]["commit"]["tree"].update(sha=hotfix.APP_TREE), "TREE"),
            (lambda e: e.pr["head"].update(sha=hotfix.APP_SHA), "WRONG_SOURCE"),
            (lambda e: e.pr["merged_by"].update(id=1), "OWNER_ACCEPTANCE"),
        )
        for mutation, code in changes:
            with self.subTest(code=code):
                evidence = DiagnosticEvidence()
                mutation(evidence)
                with patch.object(hotfix.ops, "gh", side_effect=evidence.gh):
                    self.blocked(lambda: hotfix.source(PR, CONTROL, profile=PROFILE), code)

    def test_v2_source_and_acceptance_ci_both_require_attempt_one_and_five_green_checks(self):
        for run_id in (PINNED.ci_run, MERGE_CI):
            for field, value in (("run_attempt", 2), ("event", "pull_request"),
                                 ("head_sha", hotfix.APP_SHA), ("conclusion", "failure"),
                                 ("head_branch", "main")):
                with self.subTest(run=run_id, field=field):
                    original = self.evidence.runs[run_id][field]
                    self.evidence.runs[run_id][field] = value
                    self.blocked(lambda: hotfix.source(PR, CONTROL, profile=PROFILE), "CI")
                    self.evidence.runs[run_id][field] = original
            for check in hotfix.CHECKS:
                for missing in (True, False):
                    def gh(endpoint):
                        result = self.evidence.gh(endpoint)
                        if endpoint.startswith(f"actions/runs/{run_id}/attempts/1/jobs"):
                            for job in result["jobs"]:
                                if job["name"] == check:
                                    job["conclusion"] = "failure"
                            if missing:
                                result["jobs"] = [j for j in result["jobs"] if j["name"] != check]
                                result["total_count"] -= 1
                        return result
                    with self.subTest(run=run_id, check=check, missing=missing), \
                            patch.object(hotfix.ops, "gh", side_effect=gh):
                        self.blocked(lambda: hotfix.source(PR, CONTROL, profile=PROFILE), "CHECKS")

    def test_v2_manifest_verifier_and_signature_subject_keep_the_profile(self):
        result = hotfix.prepare(BUILD, PR, self.root / "manifest.json", profile=PROFILE)
        self.assertEqual(result, self.evidence.manifest)
        self.assertEqual(result["source"]["profile_sha256"], result["profile_sha256"])
        for call in self.evidence.verify_image.call_args_list:
            self.assertEqual(call.args[2], PINNED.app_sha)
        verified = hotfix.verify_approved(APPROVAL, self.root / "verified", profile=PROFILE)
        self.assertEqual(verified["release"], result)
        self.assertEqual(verified["version"], 2)
        self.assertEqual(verified["profile_sha256"], PINNED.identity["profile_sha256"])
        self.assertIs(verified["activation_authorized"], False)
        command = self.evidence.command.call_args.args[0]
        self.assertIn(f"https://github.com/{hotfix.REPO}/.github/workflows/approve-release.yml@refs/heads/main", command)
        self.assertIn("https://token.actions.githubusercontent.com", command)

    def test_v2_verified_receipt_flows_into_review_only_binding_without_profile_loss(self):
        candidate = binding.prepare_binding(APPROVAL, self.root / "binding", profile=PROFILE)
        self.assertEqual(candidate["version"], 2)
        self.assertEqual(candidate["profile_sha256"], PINNED.identity["profile_sha256"])
        self.assertEqual(candidate["target_application_sha"], PINNED.app_sha)
        self.assertEqual(candidate["expected_source_release_sha"], hotfix.BASELINE)
        self.assertEqual(candidate["release_manifest_sha256"],
                         binding.canonical_hash(self.evidence.manifest))
        self.assertEqual(candidate["status"], "PREPARED_FOR_REVIEW_NOT_ADMITTED")
        self.assertTrue(all(value is False for value in candidate["authority"].values()))
        self.assertFalse((self.root / "binding/release-binding.json").exists())

    def test_mixed_profiles_in_source_build_review_or_signed_receipt_are_rejected(self):
        for key, value in (("profile", LEGACY_PROFILE), ("profile_sha256", "sha256:" + "0" * 64),
                           ("version", 1), ("app_parent_sha", hotfix.BASELINE),
                           ("acceptance_base_sha", hotfix.BASELINE)):
            with self.subTest(field=key):
                altered = copy.deepcopy(self.evidence.source)
                altered[key] = value
                self.evidence.set_artifact(61, BUILD, "hotfix-0045-source-" + PINNED.app_sha,
                                          {"hotfix-source.json": hotfix.encoded(altered)})
                self.blocked(lambda: hotfix.prepare(BUILD, PR, self.root / "blocked.json", profile=PROFILE),
                             "SOURCE_ARTIFACT_CHANGED")
        self.evidence.set_artifact(61, BUILD, "hotfix-0045-source-" + PINNED.app_sha,
                                  {"hotfix-source.json": hotfix.encoded(self.evidence.source)})
        for source_side in (False, True):
            altered = copy.deepcopy(self.evidence.manifest)
            (altered["source"] if source_side else altered)["profile"] = LEGACY_PROFILE
            self.blocked(lambda: hotfix.validate_profile_binding(altered, PROFILE), "PROFILE_BINDING")
            self.evidence.receipt["release"] = altered
            self.evidence.update_receipt()
            self.blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked", profile=PROFILE),
                         "APPROVED_MANIFEST_CHANGED")
        self.assertFalse((self.root / "blocked").exists())
        self.assertFalse((self.root / "blocked.json").exists())

    def test_v2_still_rejects_bad_signatures_policy_owner_history_and_approval_retry(self):
        for target in (self.evidence.verify_image, self.evidence.command):
            target.side_effect = hotfix.ops.ReleaseError("BAD_SIGNATURE")
            self.blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked", profile=PROFILE),
                         "BAD_SIGNATURE")
            target.side_effect = None
        self.evidence.runs[APPROVAL]["run_attempt"] = 2
        self.blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked", profile=PROFILE),
                     "RERUN_FORBIDDEN")
        self.evidence.runs[APPROVAL]["run_attempt"] = 1
        self.evidence.history[0]["user"]["id"] = 1
        self.blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked", profile=PROFILE),
                     "HUMAN_APPROVAL_MISSING")
        self.evidence.history[0]["user"]["id"] = hotfix.OWNER_ID
        self.evidence.protection["allow_force_pushes"]["enabled"] = True
        self.blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked", profile=PROFILE),
                     "BYPASS_POLICY")
        self.assertFalse((self.root / "blocked").exists())

    def test_original_receipt_format_and_default_profile_remain_identical(self):
        original = Evidence()
        with ExitStack() as stack:
            original.mocks(stack)
            manifest = hotfix.prepare(BUILD, PR, self.root / "v1.json")
            self.assertEqual(hotfix.encoded(manifest), hotfix.encoded(original.manifest))
            verified = hotfix.verify_approved(APPROVAL, self.root / "v1")
            self.assertEqual(verified["version"], 1)
            self.assertNotIn("profile", verified)
            self.assertNotIn("profile", verified["release"])
            self.assertEqual((self.root / "v1/hotfix-release.json").read_bytes(), hotfix.encoded(original.receipt))
        self.assertEqual(get_profile().app_sha, hotfix.APP_SHA)
        hybrid = copy.deepcopy(original.manifest)
        hybrid["source"]["app_parent_sha"] = PINNED.app_parent
        self.blocked(lambda: hotfix.validate_profile_binding(hybrid), "PROFILE_BINDING")


if __name__ == "__main__":
    unittest.main()
