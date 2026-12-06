"""Local contracts for the bounded manual 0045 release profiles; no live calls."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from hotfix_0045_profiles import BASELINE, DIAGNOSTIC_PROFILE, LEGACY_PROFILE, SCHEMA, get_profile

APP_SHA = "e8b5517ec75cfa059f638f3ee2dadaed361d16c4"
BASE_SHA = BASELINE
REPO = "afkochnev/iteam-ai-marketing"
CONTROL_SHA = "a" * 40
PROFILE_NAMES = (LEGACY_PROFILE, DIAGNOSTIC_PROFILE)
OUTPUT_SHA = "${{ needs.hotfix-source.outputs.app_sha }}"
OUTPUT_TREE = "${{ needs.hotfix-source.outputs.app_tree }}"


def jobs(source: str) -> dict[str, str]:
    content = source.split("\njobs:\n", 1)[1]
    matches = list(re.finditer(r"(?m)^  ([A-Za-z0-9_-]+):\n", content))
    return {
        match.group(1): content[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(content)]
        for index, match in enumerate(matches)
    }


def run_blocks(source: str) -> list[str]:
    result: list[str] = []
    lines = source.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)run: \|$", line)
        if not match:
            continue
        width = len(match.group(1)) + 2
        block: list[str] = []
        for candidate in lines[index + 1:]:
            if candidate and not candidate.startswith(" " * width):
                break
            block.append(candidate[width:])
        result.append("\n".join(block))
    return result


def python_blocks(source: str) -> list[str]:
    result = []
    for block in run_blocks(source):
        if "python3 - <<'PYCODE'\n" in block:
            result.append(block.split("python3 - <<'PYCODE'\n", 1)[1].split("\nPYCODE", 1)[0])
    return result


def normalized_hash(body: str) -> str:
    return hashlib.sha256((body.rstrip() + "\n").encode()).hexdigest()


def review_manifest(profile: str = LEGACY_PROFILE) -> dict:
    pinned = get_profile(profile)
    source = {
        "version": pinned.version, **pinned.identity,
        "kind": "HOTFIX_0045_SOURCE", "repository": REPO,
        "app_sha": pinned.app_sha, "tree": pinned.app_tree, "baseline_sha": BASE_SHA,
        "schema": SCHEMA, "ci_run_id": pinned.ci_run, "ci_run_number": pinned.ci_number,
        "acceptance_pr": 130, "merge_sha": "b" * 40, "maintenance_branch": "release/0045",
        "acceptance_ci_run_id": 47565120290, "acceptance_ci_run_number": 894,
        "control_workflow_sha": CONTROL_SHA,
    }
    if pinned.version == 2:
        source.update(app_parent_sha=pinned.app_parent, acceptance_base_sha=pinned.acceptance_base)
    return {
        "expected_source_release": BASE_SHA,
        "release": {
            "version": pinned.version, **pinned.identity,
            "release_type": "HOTFIX_0045", "repository": REPO,
            "release_sha": pinned.app_sha, "build_run_id": 456, "build_attempt": 1,
            "build_workflow_sha": CONTROL_SHA, "alembic_head": SCHEMA,
            "frontend_api_url": "http://localhost:8000/api/v1", "source": source,
            "images": {
                "backend": "ghcr.io/" + REPO + "-backend@sha256:" + "1" * 64,
                "frontend": "ghcr.io/" + REPO + "-frontend@sha256:" + "2" * 64,
            },
            "policy_gate": "LOCAL_VERIFY_APPROVED_REQUIRED",
        },
    }


class Hotfix0045WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.images = (ROOT / ".github/workflows/release-images.yml").read_text()
        cls.approval = (ROOT / ".github/workflows/approve-release.yml").read_text()
        cls.image_jobs = jobs(cls.images)
        cls.approval_jobs = jobs(cls.approval)
        cls.receipt_code = next(code for code in python_blocks(cls.approval) if "HOTFIX_APPROVAL_RECEIPT_MISMATCH" in code)
        cls.prepare_code = next(code for code in python_blocks(cls.approval) if "HOTFIX_REVIEW_MISMATCH" in code)
        cls.output_code = next(code for code in python_blocks(cls.image_jobs["hotfix-source"]) if "GITHUB_OUTPUT" in code)
        cls.binding_code = next(code for code in python_blocks(cls.image_jobs["hotfix-images"]) if "HOTFIX_SOURCE_BINDING_MISMATCH" in code)
        cls.record_code = next(code for code in python_blocks(cls.image_jobs["hotfix-images"]) if "HOTFIX_BUILD_RECORD_MISMATCH" in code)

    def test_yaml_is_parseable_when_yaml_is_available(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML unavailable; literal contracts remain covered")
        for source in (self.images, self.approval):
            parsed = yaml.load(source, Loader=yaml.BaseLoader)
            self.assertIn("on", parsed)
            self.assertIn("jobs", parsed)
            self.assertEqual(len(parsed["jobs"]), len(jobs(source)))

    def test_legacy_job_bodies_are_unchanged_except_mode_guards(self):
        legacy_images = self.image_jobs["images"].replace("if: github.event_name == 'workflow_run' && ", "if: ", 1)
        prefix = "if: (inputs.release_mode == '' || inputs.release_mode == 'standard') && "
        legacy_prepare = self.approval_jobs["prepare"].replace(prefix, "if: ", 1)
        legacy_approve = self.approval_jobs["approve"].replace(prefix, "if: ", 1)
        self.assertEqual(normalized_hash(legacy_images), "6c32de0489ab3c99156360ccb21765de9da5d79ebfb79e8a72b2dcec8242e7f1")
        self.assertEqual(normalized_hash(legacy_prepare), "6b7191d9e16a28698b4425a070f1ce086cf23dc6f989c1f58971b20fff7f41c7")
        self.assertEqual(normalized_hash(legacy_approve), "bd89f0f39c435a41f246676bed3642c546dfec40689dbc9f70df4a96668a9cf5")

    def test_only_bounded_manual_main_first_attempt_builds_hotfix(self):
        self.assertEqual(set(self.image_jobs), {"images", "hotfix-source", "hotfix-images"})
        triggers = self.images.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
        self.assertEqual(re.findall(r"(?m)^  ([a-z_]+):", triggers), ["workflow_run", "workflow_dispatch"])
        dispatch = triggers.split("  workflow_dispatch:\n", 1)[1]
        self.assertEqual(set(re.findall(r"(?m)^      ([a-z0-9_]+):", dispatch)),
                         {"acceptance_pr", "release_profile"})
        self.assertIn("if: github.event_name == 'workflow_run' && ", self.image_jobs["images"])
        guard = (
            "if: github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
            " && github.run_attempt == 1 && github.repository == '" + REPO + "'"
        )
        for name in ("hotfix-source", "hotfix-images"):
            self.assertIn(guard, self.image_jobs[name])
        self.assertIn("    needs: hotfix-source\n", self.image_jobs["hotfix-images"])
        self.assertNotIn("id-token: write", self.image_jobs["hotfix-source"])
        self.assertNotIn("packages: write", self.image_jobs["hotfix-source"])

    def test_profile_inputs_allow_only_two_catalog_ids_and_default_to_legacy(self):
        for workflow in (self.images, self.approval):
            inputs = workflow.split("    inputs:\n", 1)[1].split("\npermissions:\n", 1)[0]
            profile_input = inputs.split("      release_profile:\n", 1)[1]
            profile_input = re.split(r"\n      [a-z0-9_]+:\n", profile_input, maxsplit=1)[0]
            self.assertIn("        type: choice", profile_input)
            self.assertIn("        default: " + LEGACY_PROFILE, profile_input)
            self.assertEqual(re.findall(r"(?m)^          - (.+)$", profile_input), list(PROFILE_NAMES))
            self.assertNotRegex(inputs, r"(?m)^      (?:app_sha|source_sha|source_ref|image|digest|profile_path):")

    def test_control_and_app_checkouts_and_build_identity_are_distinct_and_pinned(self):
        source = self.image_jobs["hotfix-source"]
        body = self.image_jobs["hotfix-images"]
        self.assertIn("ref: ${{ github.sha }}\n          path: control", body)
        self.assertIn("ref: " + OUTPUT_SHA + "\n          path: source", body)
        self.assertIn('test "$(git -C control rev-parse HEAD)" = "$GITHUB_SHA"', body)
        self.assertIn('test "$(git -C source rev-parse HEAD)" = "$SOURCE_SHA"', body)
        self.assertIn('test "$(git -C source rev-parse HEAD^{tree})" = "$SOURCE_TREE"', body)
        self.assertIn("SOURCE_SHA: " + OUTPUT_SHA, body)
        self.assertIn("SOURCE_TREE: " + OUTPUT_TREE, body)
        self.assertIn("context: source/${{ matrix.component }}", body)
        self.assertIn("component: [backend, frontend]", body)
        self.assertIn("platforms: linux/amd64,linux/arm64", body)
        self.assertIn("BUILD_SHA=" + OUTPUT_SHA, body)
        self.assertIn("org.opencontainers.image.revision=" + OUTPUT_SHA, body)
        self.assertIn(":sha-" + OUTPUT_SHA, body)
        self.assertIn("NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1", body)
        self.assertIn("provenance: mode=max", body)
        self.assertIn("sbom: true", body)
        self.assertIn("'build_workflow_sha': os.environ['GITHUB_SHA']", body)
        self.assertIn("'source': source", body)
        self.assertIn("name: hotfix-0045-release-${{ matrix.component }}-" + OUTPUT_SHA, body)
        self.assertIn("name: hotfix-0045-source-" + OUTPUT_SHA, body)
        self.assertIn("app_sha: ${{ steps.verified_profile.outputs.app_sha }}", source)
        self.assertIn("app_tree: ${{ steps.verified_profile.outputs.app_tree }}", source)
        self.assertIn("get_profile", self.output_code)
        self.assertLess(source.index(" source --"), source.index("GITHUB_OUTPUT"))
        self.assertEqual(body.count("persist-credentials: false"), 2)

    def test_source_and_prepare_use_only_verified_control_and_quoted_inputs(self):
        source = self.image_jobs["hotfix-source"]
        prepare = self.approval_jobs["hotfix-prepare"]
        self.assertIn('source --acceptance-pr "$ACCEPTANCE_PR"', source)
        self.assertIn('prepare --build-run "$BUILD_RUN"', prepare)
        self.assertIn('--output "$SOURCE_OUTPUT"', source)
        self.assertIn('--acceptance-pr "$ACCEPTANCE_PR"', prepare)
        self.assertIn('--output "$RELEASE_OUTPUT"', prepare)
        for body in (source, prepare):
            self.assertIn('--profile "$RELEASE_PROFILE"', body)
        self.assertIn('test "$EXPECTED_SOURCE" = ' + BASE_SHA, prepare)
        for body in (source, prepare):
            self.assertIn("ref: ${{ github.sha }}", body)
            self.assertIn("path: control", body)
            self.assertIn("working-directory: control", body)
            self.assertIn('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"', body)
            self.assertIn("RELEASE_PROFILE: ${{ inputs.release_profile }}", body)
            self.assertNotIn("id-token: write", body)
        for block in run_blocks(self.images) + run_blocks(self.approval):
            self.assertNotIn("${{", block)
            self.assertNotRegex(block, r"\b(?:ssh|scp|sftp|pg_restore|psql)\b")
            self.assertNotRegex(block, r"\brelease_ops\.py\s+apply\b")
            self.assertNotRegex(block, r"\bdocker\s+(?:compose|stack)\b")

    def test_hotfix_approval_is_main_first_attempt_manual_production_only(self):
        self.assertEqual(set(self.approval_jobs), {"prepare", "approve", "hotfix-prepare", "hotfix-approve"})
        inputs = self.approval.split("    inputs:\n", 1)[1].split("\npermissions:\n", 1)[0]
        self.assertEqual(set(re.findall(r"(?m)^      ([a-z0-9_]+):", inputs)),
                         {"build_run_id", "expected_current_release_sha", "release_mode", "acceptance_pr", "release_profile"})
        self.assertIn("default: standard", inputs)
        self.assertIn("          - standard\n          - hotfix_0045", inputs)
        guard = (
            "if: inputs.release_mode == 'hotfix_0045' && github.ref == 'refs/heads/main'"
            " && github.run_attempt == 1 && github.repository == '" + REPO + "'"
        )
        for name in ("hotfix-prepare", "hotfix-approve"):
            self.assertIn(guard, self.approval_jobs[name])
        approve = self.approval_jobs["hotfix-approve"]
        self.assertIn("    needs: hotfix-prepare\n", approve)
        self.assertIn("    environment: production\n", approve)
        self.assertIn("      id-token: write\n", approve)
        self.assertNotIn("packages: write", approve)
        self.assertIn("validate_profile_binding", self.prepare_code)
        self.assertIn("validate_profile_binding", self.receipt_code)
        self.assertIn("RELEASE_PROFILE: ${{ inputs.release_profile }}", approve)

    def test_review_is_downloaded_by_id_and_exact_hash_before_signing(self):
        prepare = self.approval_jobs["hotfix-prepare"]
        approve = self.approval_jobs["hotfix-approve"]
        self.assertIn("review_artifact_id: ${{ steps.review_artifact.outputs.artifact-id }}", prepare)
        self.assertIn("review_sha256: ${{ steps.review_hash.outputs.sha256 }}", prepare)
        self.assertIn("artifact-ids: ${{ needs.hotfix-prepare.outputs.review_artifact_id }}", approve)
        self.assertIn("REVIEW_SHA256: ${{ needs.hotfix-prepare.outputs.review_sha256 }}", approve)
        self.assertIn("HOTFIX_REVIEW_BYTES_CHANGED", approve)
        self.assertLess(approve.index("HOTFIX_REVIEW_BYTES_CHANGED"), approve.index("cosign sign-blob"))
        self.assertIn("name: approved-hotfix-0045-release", approve)
        self.assertIn("            hotfix-release.json\n            hotfix-release.sigstore.json", approve)
        self.assertIn("'approval_workflow_sha': os.environ['GITHUB_SHA']", approve)
        self.assertIn("'approval_attempt': int(os.environ['GITHUB_RUN_ATTEMPT'])", approve)

    def test_actions_are_pinned_and_only_repository_token_is_requested(self):
        for source in (self.images, self.approval):
            uses = re.findall(r"(?m)^\s+(?:-\s+)?uses:\s+([^\s#]+)", source)
            self.assertTrue(uses)
            for action in uses:
                self.assertRegex(action, r"^[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
            self.assertEqual(set(re.findall(r"secrets\.([A-Za-z0-9_]+)", source)), {"GITHUB_TOKEN"})
            for code in python_blocks(source):
                ast.parse(code)
        new_bodies = "\n".join(self.image_jobs[name] for name in ("hotfix-source", "hotfix-images"))
        new_bodies += "\n".join(self.approval_jobs[name] for name in ("hotfix-prepare", "hotfix-approve"))
        self.assertNotIn("branches/main/protection", new_bodies)
        self.assertNotIn("environments/production", new_bodies)
        self.assertNotIn("administration:", new_bodies)

    def _execute_inline(self, code, directory, environment):
        previous = Path.cwd()
        previous_path = list(sys.path)
        try:
            os.chdir(directory)
            with patch.dict(os.environ, environment):
                exec(compile(code, "hotfix-profile-workflow", "exec"), {})
        finally:
            os.chdir(previous)
            sys.path[:] = previous_path

    def _source_stage(self, source, profile, *, stage="outputs", source_sha=None, source_tree=None):
        pinned = get_profile(profile) if profile in PROFILE_NAMES else get_profile(LEGACY_PROFILE)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "hotfix-source.json").write_text(json.dumps(source))
            environment = {
                "RELEASE_PROFILE": profile, "GITHUB_SHA": CONTROL_SHA,
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "456",
                "SOURCE_OUTPUT": str(root / "hotfix-source.json"),
                "GITHUB_OUTPUT": str(root / "outputs"),
                "SOURCE_SHA": source_sha if source_sha is not None else pinned.app_sha,
                "SOURCE_TREE": source_tree if source_tree is not None else pinned.app_tree,
                "COMPONENT": "backend", "DIGEST": "sha256:" + "1" * 64,
                "IMAGE": "ghcr.io/" + REPO + "-backend",
            }
            code = {"outputs": self.output_code, "binding": self.binding_code, "record": self.record_code}[stage]
            try:
                self._execute_inline(code, root, environment)
            except BaseException:
                self.assertFalse((root / "outputs").exists())
                self.assertFalse((root / "hotfix-release-backend.json").exists())
                raise
            if stage == "outputs":
                return (root / "outputs").read_text()
            if stage == "record":
                return json.loads((root / "hotfix-release-backend.json").read_text())
            return None

    def _prepare_review(self, reviewed, profile):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "hotfix-release-prepared.json"
            path.write_text(json.dumps(reviewed["release"]))
            environment = {
                "RELEASE_PROFILE": profile, "EXPECTED_SOURCE": reviewed["expected_source_release"],
                "RELEASE_OUTPUT": str(path), "REVIEW_OUTPUT": str(root / "hotfix-review.json"),
            }
            try:
                self._execute_inline(self.prepare_code, root, environment)
            except BaseException:
                self.assertFalse((root / "hotfix-review.json").exists())
                raise
            return json.loads((root / "hotfix-review.json").read_text())

    def _seal_receipt(self, reviewed: dict, profile: str = LEGACY_PROFILE,
                      *, expected_hash: str | None = None) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / "hotfix-0045-review"
            artifact.mkdir()
            raw = (json.dumps(reviewed, sort_keys=True, indent=2) + "\n").encode()
            (artifact / "hotfix-review.json").write_bytes(raw)
            environment = {
                "RELEASE_PROFILE": profile,
                "RUNNER_TEMP": folder, "REVIEW_SHA256": expected_hash or hashlib.sha256(raw).hexdigest(),
                "GITHUB_RUN_ID": "789", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "c" * 40,
            }
            try:
                self._execute_inline(self.receipt_code, root, environment)
            except BaseException:
                self.assertFalse((root / "hotfix-release.json").exists())
                raise
            return json.loads((root / "hotfix-release.json").read_text())

    def test_both_profile_sources_emit_only_the_catalog_identity_and_bound_records(self):
        for profile in PROFILE_NAMES:
            with self.subTest(profile=profile):
                pinned = get_profile(profile)
                source = review_manifest(profile)["release"]["source"]
                output = self._source_stage(source, profile)
                self.assertEqual(dict(line.split("=", 1) for line in output.splitlines()),
                                 {"app_sha": pinned.app_sha, "app_tree": pinned.app_tree})
                self._source_stage(source, profile, stage="binding")
                record = self._source_stage(source, profile, stage="record")
                self.assertEqual(record["source"], source)
                self.assertEqual(record["image"], "ghcr.io/" + REPO + "-backend@sha256:" + "1" * 64)
                self.assertEqual(record["build_workflow_sha"], CONTROL_SHA)
                self.assertEqual(record["build_attempt"], 1)

    def test_both_profiles_prepare_and_seal_the_same_reviewed_release(self):
        for profile in PROFILE_NAMES:
            with self.subTest(profile=profile):
                reviewed = review_manifest(profile)
                self.assertEqual(self._prepare_review(reviewed, profile), reviewed)
                receipt = self._seal_receipt(reviewed, profile)
                self.assertEqual(set(receipt), {
                    "approval_run_id", "approval_attempt", "approval_workflow_sha", "expected_source_release", "release",
                })
                self.assertEqual(receipt["release"], reviewed["release"])
                self.assertEqual(receipt["expected_source_release"], BASE_SHA)
                self.assertEqual(receipt["approval_workflow_sha"], "c" * 40)
                self.assertNotEqual(receipt["approval_workflow_sha"], get_profile(profile).app_sha)
                self.assertEqual(receipt["approval_attempt"], 1)
        self.assertNotIn("profile", review_manifest()["release"])
        self.assertNotIn("profile", review_manifest()["release"]["source"])
        diagnostic = review_manifest(DIAGNOSTIC_PROFILE)
        self.assertEqual(diagnostic["release"]["profile"], DIAGNOSTIC_PROFILE)
        self.assertEqual(diagnostic["release"]["source"]["profile_sha256"], get_profile(DIAGNOSTIC_PROFILE).identity["profile_sha256"])

    def test_mixed_profiles_and_unknown_profile_cannot_export_build_prepare_or_seal(self):
        for selected, supplied in ((LEGACY_PROFILE, DIAGNOSTIC_PROFILE), (DIAGNOSTIC_PROFILE, LEGACY_PROFILE)):
            reviewed = review_manifest(supplied)
            for stage in ("outputs", "binding", "record"):
                with self.subTest(profile=selected, supplied=supplied, stage=stage), self.assertRaises(SystemExit):
                    self._source_stage(reviewed["release"]["source"], selected, stage=stage)
            for function in (self._prepare_review, self._seal_receipt):
                with self.subTest(profile=selected, function=function.__name__), self.assertRaises(SystemExit):
                    function(reviewed, selected)
        reviewed = review_manifest()
        for stage in ("outputs", "binding", "record"):
            with self.subTest(profile="unknown", stage=stage), self.assertRaises((SystemExit, ValueError)):
                self._source_stage(reviewed["release"]["source"], "unreviewed-profile", stage=stage)
        for function in (self._prepare_review, self._seal_receipt):
            with self.subTest(profile="unknown", function=function.__name__), self.assertRaises(SystemExit):
                function(reviewed, "unreviewed-profile")

    def test_source_outputs_or_checkout_values_cannot_override_the_selected_catalog(self):
        for profile in PROFILE_NAMES:
            source = review_manifest(profile)["release"]["source"]
            for keyword in ("source_sha", "source_tree"):
                with self.subTest(profile=profile, field=keyword), self.assertRaises(SystemExit):
                    self._source_stage(source, profile, stage="binding", **{keyword: "d" * 40})
            for key, value in (("app_sha", "d" * 40), ("tree", "d" * 40),
                               ("ci_run_id", 1), ("ci_run_number", 1),
                               ("control_workflow_sha", "d" * 40), ("version", True)):
                changed = copy.deepcopy(source)
                changed[key] = value
                for stage in ("outputs", "binding", "record"):
                    with self.subTest(profile=profile, field=key, stage=stage), self.assertRaises(SystemExit):
                        self._source_stage(changed, profile, stage=stage)

    def test_changed_review_bytes_are_rejected_before_receipt_write(self):
        for profile in PROFILE_NAMES:
            with self.subTest(profile=profile), self.assertRaisesRegex(SystemExit, "HOTFIX_REVIEW_BYTES_CHANGED"):
                self._seal_receipt(review_manifest(profile), profile, expected_hash="0" * 64)

    def test_wrong_app_baseline_tree_schema_ci_or_policy_cannot_be_sealed(self):
        mutations = (
            ("expected_source_release", None, "d" * 40),
            ("release_sha", "release", "d" * 40),
            ("alembic_head", "release", "20261205_0046"),
            ("policy_gate", "release", "SKIP_POLICY"),
            ("build_attempt", "release", 2),
            ("tree", "source", "d" * 40),
            ("baseline_sha", "source", "d" * 40),
            ("app_sha", "source", "d" * 40),
            ("schema", "source", "20261205_0046"),
            ("ci_run_id", "source", 1),
            ("ci_run_number", "source", 892),
            ("control_workflow_sha", "source", "d" * 40),
            ("version", "release", True),
        )
        for profile in PROFILE_NAMES:
            for key, level, value in mutations:
                with self.subTest(profile=profile, field=key):
                    reviewed = copy.deepcopy(review_manifest(profile))
                    target = reviewed if level is None else reviewed["release"] if level == "release" else reviewed["release"]["source"]
                    target[key] = value
                    with self.assertRaisesRegex(SystemExit, "HOTFIX_APPROVAL_RECEIPT_MISMATCH"):
                        self._seal_receipt(reviewed, profile)

    def test_diagnostic_profile_identity_and_ancestry_cannot_be_replaced(self):
        for key in ("profile", "profile_sha256", "app_parent_sha", "acceptance_base_sha"):
            changed = copy.deepcopy(review_manifest(DIAGNOSTIC_PROFILE))
            changed["release"]["source"][key] = "unreviewed-value"
            for stage in ("outputs", "binding", "record"):
                with self.subTest(field=key, stage=stage), self.assertRaises(SystemExit):
                    self._source_stage(changed["release"]["source"], DIAGNOSTIC_PROFILE, stage=stage)
            for function in (self._prepare_review, self._seal_receipt):
                with self.subTest(field=key, function=function.__name__), self.assertRaises(SystemExit):
                    function(changed, DIAGNOSTIC_PROFILE)
        for key in ("profile", "profile_sha256"):
            changed = copy.deepcopy(review_manifest(DIAGNOSTIC_PROFILE))
            changed["release"][key] = "unreviewed-value"
            with self.subTest(top_field=key), self.assertRaises(SystemExit):
                self._seal_receipt(changed, DIAGNOSTIC_PROFILE)


    def test_legacy_profile_cannot_acquire_v2_identity_or_ancestry(self):
        values = {
            "profile": DIAGNOSTIC_PROFILE,
            "profile_sha256": get_profile(DIAGNOSTIC_PROFILE).identity["profile_sha256"],
            "app_parent_sha": get_profile(DIAGNOSTIC_PROFILE).app_parent,
            "acceptance_base_sha": get_profile(DIAGNOSTIC_PROFILE).acceptance_base,
        }
        for key, value in values.items():
            changed = copy.deepcopy(review_manifest())
            changed["release"]["source"][key] = value
            for stage in ("outputs", "binding", "record"):
                with self.subTest(field=key, stage=stage), self.assertRaises(SystemExit):
                    self._source_stage(changed["release"]["source"], LEGACY_PROFILE, stage=stage)
            for function in (self._prepare_review, self._seal_receipt):
                with self.subTest(field=key, function=function.__name__), self.assertRaises(SystemExit):
                    function(changed, LEGACY_PROFILE)
        for key in ("profile", "profile_sha256"):
            changed = copy.deepcopy(review_manifest())
            changed["release"][key] = values[key]
            with self.subTest(top_field=key), self.assertRaises(SystemExit):
                self._seal_receipt(changed, LEGACY_PROFILE)

if __name__ == "__main__":
    unittest.main()
