"""One hotfix trust boundary; all GitHub, registry and cosign I/O is substituted."""

from __future__ import annotations

import copy
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotfix_0045_release as hotfix

BUILD = 41
APPROVAL = 51
PR = 201
MERGE_CI = 47565120290
MERGE = "f" * 40
CONTROL = "a" * 40
APPROVAL_CONTROL = "c" * 40
REPO_ID = 12345


def archive(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as target:
        for name, value in entries.items():
            target.writestr(name, value)
    return stream.getvalue()


class Evidence:
    def __init__(self):
        self.now = datetime.now(UTC)
        self.runs = {
            BUILD: self.run(BUILD, "release-images.yml", CONTROL),
            APPROVAL: self.run(APPROVAL, "approve-release.yml", APPROVAL_CONTROL),
            hotfix.CI_RUN: self.run(hotfix.CI_RUN, "ci.yml", hotfix.APP_SHA),
            MERGE_CI: self.run(MERGE_CI, "ci.yml", MERGE),
        }
        self.runs[hotfix.CI_RUN].update(event="push", head_branch=hotfix.CI_BRANCH,
                                       run_number=hotfix.CI_NUMBER)
        self.runs[MERGE_CI].update(event="push", head_branch=hotfix.MAINTENANCE, run_number=894)
        self.repo = {"id": REPO_ID, "full_name": hotfix.REPO}
        self.pr = {"number": PR, "merged": True, "state": "closed", "merged_at": self.iso(-10),
                   "merge_commit_sha": MERGE,
                   "head": {"sha": hotfix.APP_SHA, "repo": self.repo},
                   "base": {"ref": hotfix.MAINTENANCE, "sha": MERGE, "repo": self.repo},
                   "merged_by": {"login": hotfix.OWNER, "type": "User", "id": hotfix.OWNER_ID}}
        self.commits = {
            MERGE: {"sha": MERGE, "parents": [{"sha": hotfix.BASELINE}, {"sha": hotfix.APP_SHA}],
                    "commit": {"tree": {"sha": hotfix.APP_TREE}}},
            hotfix.APP_SHA: {"sha": hotfix.APP_SHA, "parents": [{"sha": hotfix.BASELINE}],
                             "commit": {"tree": {"sha": hotfix.APP_TREE}}},
        }
        self.protection = {
            "enforce_admins": {"enabled": True}, "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False},
            "required_conversation_resolution": {"enabled": True},
            "required_status_checks": {"strict": True, "contexts": sorted(hotfix.CHECKS)},
            "required_pull_request_reviews": {"required_approving_review_count": 0,
                "dismiss_stale_reviews": True,
                "bypass_pull_request_allowances": {"users": [], "teams": [], "apps": []}},
        }
        self.environment = {"can_admins_bypass": False,
            "deployment_branch_policy": {"protected_branches": True, "custom_branch_policies": False},
            "protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User",
                "reviewer": {"login": hotfix.OWNER, "id": hotfix.OWNER_ID}}]}]}
        self.history = [{"state": "approved", "environments": [{"name": "production"}],
                         "user": {"login": hotfix.OWNER, "type": "User", "id": hotfix.OWNER_ID}}]
        self.source = {"version": 1, "kind": "HOTFIX_0045_SOURCE", "repository": hotfix.REPO,
            "app_sha": hotfix.APP_SHA, "tree": hotfix.APP_TREE, "baseline_sha": hotfix.BASELINE,
            "schema": hotfix.SCHEMA, "ci_run_id": hotfix.CI_RUN, "ci_run_number": hotfix.CI_NUMBER,
            "acceptance_pr": PR, "merge_sha": MERGE, "maintenance_branch": hotfix.MAINTENANCE,
            "control_workflow_sha": CONTROL, "acceptance_ci_run_id": MERGE_CI,
            "acceptance_ci_run_number": 894}
        self.images = {name: f"ghcr.io/{hotfix.REPO}-{name}@sha256:" + digit * 64
                       for name, digit in (("backend", "1"), ("frontend", "2"))}
        self.manifest = {"version": 1, "release_type": "HOTFIX_0045", "repository": hotfix.REPO,
            "release_sha": hotfix.APP_SHA, "build_run_id": BUILD, "build_attempt": 1,
            "build_workflow_sha": CONTROL, "alembic_head": hotfix.SCHEMA,
            "frontend_api_url": hotfix.ops.API_URL, "source": self.source, "images": self.images,
            "policy_gate": "LOCAL_VERIFY_APPROVED_REQUIRED"}
        self.receipt = {"approval_run_id": APPROVAL, "approval_attempt": 1,
            "approval_workflow_sha": APPROVAL_CONTROL, "expected_source_release": hotfix.BASELINE,
            "release": self.manifest}
        self.archives = {}
        self.artifacts = {}
        self.set_artifact(61, BUILD, hotfix.SOURCE_ARTIFACT,
                          {"hotfix-source.json": hotfix.encoded(self.source)})
        for item_id, component in ((62, "backend"), (63, "frontend")):
            record = {"source": self.source, "component": component, "image": self.images[component],
                "platforms": ["linux/amd64", "linux/arm64"], "frontend_api_url": hotfix.ops.API_URL,
                "build_run_id": BUILD, "build_attempt": 1, "build_workflow_sha": CONTROL}
            self.set_artifact(item_id, BUILD, f"hotfix-0045-release-{component}-{hotfix.APP_SHA}",
                              {f"hotfix-release-{component}.json": hotfix.encoded(record)})
        self.update_receipt()
        self.calls = []

    def iso(self, minutes):
        return (self.now + timedelta(minutes=minutes)).isoformat()

    def run(self, run_id, workflow, sha):
        repo = {"id": REPO_ID, "full_name": hotfix.REPO}
        return {"id": run_id, "path": ".github/workflows/" + workflow,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": sha,
                "repository": copy.deepcopy(repo), "head_repository": copy.deepcopy(repo),
                "run_attempt": 1, "status": "completed", "conclusion": "success",
                "run_started_at": self.iso(-8), "updated_at": self.iso(-2)}

    def set_artifact(self, item_id, run_id, name, entries):
        data = archive(entries)
        run = self.runs[run_id]
        self.archives[item_id] = data
        self.artifacts[item_id] = {"id": item_id, "name": name, "digest": hotfix.sha256(data),
            "size_in_bytes": len(data), "expired": False, "created_at": self.iso(-5),
            "updated_at": self.iso(-3), "expires_at": self.iso(1000),
            "workflow_run": {"id": run_id, "head_sha": run["head_sha"], "head_branch": "main",
                             "repository_id": REPO_ID, "head_repository_id": REPO_ID}}

    def update_receipt(self):
        self.set_artifact(64, APPROVAL, hotfix.APPROVED_ARTIFACT,
                          {"hotfix-release.json": hotfix.encoded(self.receipt),
                           "hotfix-release.sigstore.json": b'{"fixture":"cosign is substituted"}'})

    def gh(self, endpoint):
        self.calls.append(endpoint)
        base = endpoint.split("?", 1)[0]
        if base == "branches/main":
            result = {"name": "main", "protected": True, "commit": {"sha": APPROVAL_CONTROL}}
        elif base == "branches/release%2F0045":
            result = {"name": hotfix.MAINTENANCE, "protected": True, "commit": {"sha": MERGE}}
        elif base == "branches/release%2F0045/protection":
            result = self.protection
        elif base == "environments/production":
            result = self.environment
        elif base == f"pulls/{PR}":
            result = self.pr
        elif base.startswith("commits/"):
            result = self.commits[base.rsplit("/", 1)[1]]
        elif base == "actions/workflows/ci.yml/runs":
            result = {"total_count": 1, "workflow_runs": [self.runs[MERGE_CI]]}
        elif base.endswith("/approvals"):
            result = self.history
        elif base.endswith("/attempts/1/jobs"):
            run = self.runs[int(base.split("/")[2])]
            result = {"total_count": len(hotfix.CHECKS), "jobs": [
                {"name": name, "status": "completed", "conclusion": "success",
                 "run_id": run["id"], "head_sha": run["head_sha"]} for name in hotfix.CHECKS]}
        elif base.endswith("/artifacts"):
            run_id = int(base.split("/")[2])
            items = [item for item in self.artifacts.values() if item["workflow_run"]["id"] == run_id]
            result = {"total_count": len(items), "artifacts": items}
        elif base.startswith("actions/artifacts/"):
            result = self.artifacts[int(base.rsplit("/", 1)[1])]
        elif base.startswith("actions/runs/"):
            result = self.runs[int(base.rsplit("/", 1)[1])]
        else:
            raise AssertionError("Unexpected external boundary: " + endpoint)
        return copy.deepcopy(result)

    def mocks(self, stack):
        self.gh_mock = stack.enter_context(patch.object(hotfix.ops, "gh", side_effect=self.gh))
        stack.enter_context(patch.object(hotfix, "download_archive",
                                        side_effect=lambda item_id, path: path.write_bytes(self.archives[item_id])))
        self.accepted = stack.enter_context(patch.object(hotfix.ops, "accepted"))
        self.gates = stack.enter_context(patch.object(hotfix.ops, "gates"))
        self.verify_image = stack.enter_context(patch.object(hotfix.ops, "verify_image"))
        self.schema = stack.enter_context(patch.object(hotfix.ops, "require_image_schema"))
        self.command = stack.enter_context(patch.object(hotfix.ops, "command", return_value=""))


class HotfixTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.evidence = Evidence()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.evidence.mocks(self.stack)

    def assert_blocked(self, function, code):
        with self.assertRaisesRegex(hotfix.ops.ReleaseError, code):
            function()

    def test_source_has_distinct_control_merge_app_and_both_push_ci_runs(self):
        self.assertEqual(hotfix.source(PR, CONTROL), self.evidence.source)
        self.evidence.accepted.assert_called_once_with(CONTROL)
        self.evidence.gates.assert_not_called()
        self.assertFalse(any("/protection" in value or "environments/" in value
                             for value in self.evidence.calls))
        self.assertIn(f"actions/runs/{MERGE_CI}/attempts/1/jobs?per_page=100&page=1",
                      self.evidence.calls)

    def test_acceptance_rejects_hidden_0046_ancestry_tree_wrong_owner_or_source(self):
        cases = [
            (lambda e: e.commits[MERGE]["parents"].insert(0, {"sha": "d" * 40}), "ANCESTRY"),
            (lambda e: e.commits[MERGE]["commit"]["tree"].update(sha="d" * 40), "TREE"),
            (lambda e: e.commits[hotfix.APP_SHA]["parents"].append({"sha": "d" * 40}), "ANCESTRY"),
            (lambda e: e.pr["merged_by"].update(id=7), "OWNER_ACCEPTANCE"),
            (lambda e: e.pr["merged_by"].update(type="Bot"), "OWNER_ACCEPTANCE"),
            (lambda e: e.pr["head"].update(sha="d" * 40), "WRONG_SOURCE"),
            (lambda e: e.pr["base"].update(ref="main"), "WRONG_SOURCE"),
        ]
        for mutation, code in cases:
            with self.subTest(code=code):
                original = self.evidence
                changed = Evidence()
                mutation(changed)
                with patch.object(hotfix.ops, "gh", side_effect=changed.gh):
                    self.assert_blocked(lambda: hotfix.source(PR, CONTROL), code)
                self.evidence = original

    def test_both_ci_runs_require_exact_push_branch_head_attempt_and_success(self):
        for run_id in (hotfix.CI_RUN, MERGE_CI):
            for key, value in (("event", "pull_request"), ("conclusion", "failure"),
                               ("head_sha", "d" * 40), ("head_branch", "main"), ("run_attempt", 2)):
                with self.subTest(run=run_id, field=key):
                    old = self.evidence.runs[run_id][key]
                    self.evidence.runs[run_id][key] = value
                    self.assert_blocked(lambda: hotfix.source(PR, CONTROL), "CI")
                    self.evidence.runs[run_id][key] = old

    def test_full_policy_is_local_and_no_bypass_is_explicit(self):
        hotfix.maintenance_policy()
        for key in ("enforce_admins", "allow_force_pushes", "allow_deletions",
                    "required_conversation_resolution"):
            old = self.evidence.protection[key]
            del self.evidence.protection[key]
            self.assert_blocked(hotfix.maintenance_policy, "BYPASS_POLICY")
            self.evidence.protection[key] = old
        reviews = self.evidence.protection["required_pull_request_reviews"]
        reviews["bypass_pull_request_allowances"]["apps"] = [{"id": 1}]
        self.assert_blocked(hotfix.maintenance_policy, "PR_BYPASS")

    def test_prepare_binds_run_metadata_artifacts_images_schema_without_admin_reads(self):
        result = hotfix.prepare(BUILD, PR, self.root / "manifest.json", "fixture-cosign")
        self.assertEqual(result, self.evidence.manifest)
        self.assertEqual(json.loads((self.root / "manifest.json").read_text()), result)
        self.assertEqual(hotfix.ops.SCHEMA, "20261009_0028")
        self.evidence.gates.assert_not_called()
        self.assertEqual(self.evidence.verify_image.call_count, 2)
        for component, ref, sha, cosign in (call.args for call in self.evidence.verify_image.call_args_list):
            self.assertEqual(ref, self.evidence.images[component])
            self.assertEqual((sha, cosign), (hotfix.APP_SHA, "fixture-cosign"))
        self.evidence.schema.assert_called_once_with(self.evidence.images["backend"], hotfix.SCHEMA)

    def test_prepare_rejects_changed_source_artifact_including_bool_integer_substitution(self):
        for key, value in (("schema", "20261204_0046"), ("version", True), ("app_sha", CONTROL)):
            changed = copy.deepcopy(self.evidence.source)
            changed[key] = value
            self.evidence.set_artifact(61, BUILD, hotfix.SOURCE_ARTIFACT,
                                      {"hotfix-source.json": hotfix.encoded(changed)})
            self.assert_blocked(lambda: hotfix.prepare(BUILD, PR, self.root / "blocked.json"),
                                "SOURCE_ARTIFACT_CHANGED")
            self.assertFalse((self.root / "blocked.json").exists())

    def test_artifact_digest_origin_expiry_and_exact_archive_members_are_checked(self):
        original = copy.deepcopy(self.evidence.artifacts[61])
        for mutation, code in (
            (lambda e: e.artifacts[61].update(digest="sha256:" + "0" * 64), "ARTIFACT_CHANGED"),
            (lambda e: e.artifacts[61]["workflow_run"].update(head_sha=hotfix.APP_SHA), "ARTIFACT_MISMATCH"),
            (lambda e: e.artifacts[61].update(expired=True), "ARTIFACT_EXPIRED"),
        ):
            self.evidence.artifacts[61] = copy.deepcopy(original)
            mutation(self.evidence)
            self.assert_blocked(lambda: hotfix.prepare(BUILD, PR, self.root / "blocked.json"), code)
        self.evidence.set_artifact(61, BUILD, hotfix.SOURCE_ARTIFACT,
                                  {"../hotfix-source.json": hotfix.encoded(self.evidence.source)})
        self.assert_blocked(lambda: hotfix.prepare(BUILD, PR, self.root / "blocked.json"), "UNSAFE_ARCHIVE")

    def test_approval_is_rebuilt_verified_and_keeps_activation_false(self):
        result = hotfix.verify_approved(APPROVAL, self.root / "verified", "fixture-cosign")
        self.assertEqual(result["release"], self.evidence.manifest)
        self.assertEqual(result["app_sha"], hotfix.APP_SHA)
        self.assertIs(result["activation_authorized"], False)
        self.assertEqual(self.evidence.gates.call_count, 2)
        receipt = self.root / "verified" / "hotfix-release.json"
        self.assertEqual(result["approval_receipt_sha256"], hotfix.sha256(receipt.read_bytes()))
        command = self.evidence.command.call_args.args[0]
        self.assertEqual(command[:2], ["fixture-cosign", "verify-blob"])
        self.assertIn(f"https://github.com/{hotfix.REPO}/.github/workflows/approve-release.yml@refs/heads/main", command)
        self.assertIn("https://token.actions.githubusercontent.com", command)

    def test_approval_requires_first_attempt_recent_manual_owner_history_and_baseline(self):
        for mutation, code in (
            (lambda e: e.runs[APPROVAL].update(run_attempt=2), "RERUN_FORBIDDEN"),
            (lambda e: e.runs[APPROVAL].update(event="workflow_run"), "UNTRUSTED_WORKFLOW"),
            (lambda e: e.runs[APPROVAL].update(run_started_at=e.iso(-70), updated_at=e.iso(-61)),
             "APPROVAL_EXPIRED"),
            (lambda e: e.history[0]["user"].update(id=1), "HUMAN_APPROVAL_MISSING"),
            (lambda e: e.receipt.update(expected_source_release=CONTROL), "RECEIPT_CHANGED"),
        ):
            with self.subTest(code=code):
                changed = Evidence()
                mutation(changed)
                changed.update_receipt()
                with ExitStack() as stack:
                    changed.mocks(stack)
                    self.assert_blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked"), code)
                self.assertFalse((self.root / "blocked").exists())

    def test_signed_receipt_does_not_replace_fresh_build_verification(self):
        self.evidence.receipt["release"] = copy.deepcopy(self.evidence.manifest)
        self.evidence.receipt["release"]["images"]["backend"] = self.evidence.images["backend"][:-1] + "3"
        self.evidence.update_receipt()
        self.assert_blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked"),
                            "APPROVED_MANIFEST_CHANGED")
        self.assertFalse((self.root / "blocked").exists())

    def test_cosign_or_image_verification_failure_never_emits_verified_result(self):
        for target in (self.evidence.command, self.evidence.verify_image):
            target.side_effect = hotfix.ops.ReleaseError("EXTERNAL_COMMAND_FAILED")
            self.assert_blocked(lambda: hotfix.verify_approved(APPROVAL, self.root / "blocked"),
                                "EXTERNAL_COMMAND_FAILED")
            self.assertFalse((self.root / "blocked").exists())
            target.side_effect = None

    def test_source_requires_real_current_main_dispatch_context(self):
        self.evidence.runs[BUILD].update(status="in_progress", conclusion=None)
        context = {"GITHUB_REPOSITORY": hotfix.REPO, "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_WORKFLOW_REF": f"{hotfix.REPO}/.github/workflows/release-images.yml@refs/heads/main",
            "GITHUB_RUN_ID": str(BUILD), "GITHUB_SHA": CONTROL}
        with patch.dict(os.environ, context):
            self.assertEqual(hotfix.current_source(PR), self.evidence.source)
        context["GITHUB_SHA"] = hotfix.APP_SHA
        with patch.dict(os.environ, context):
            self.assert_blocked(lambda: hotfix.current_source(PR), "CONTROL_CONTEXT_CHANGED")

    def test_new_output_is_exclusive_and_generic_save_is_not_used(self):
        path = self.root / "one.json"
        hotfix.save_new(path, {"value": 1})
        with self.assertRaises(FileExistsError):
            hotfix.save_new(path, {"value": 2})
        self.assertEqual(json.loads(path.read_text()), {"value": 1})
        with patch.object(hotfix.ops, "save", side_effect=AssertionError("generic atomic forbidden")):
            hotfix.verify_approved(APPROVAL, self.root / "native-verification")


if __name__ == "__main__":
    unittest.main()
