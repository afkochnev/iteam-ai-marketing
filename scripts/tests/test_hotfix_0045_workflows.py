"""Local contracts for the bounded manual 0045 release route."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
APP_SHA = "e8b5517ec75cfa059f638f3ee2dadaed361d16c4"
APP_TREE = "030b8d5f3f244cf88b05b1478e7d60db85419225"
BASE_SHA = "b17f629fcb3d354b2c41ef137db4a434ddfec90f"
REPO = "afkochnev/iteam-ai-marketing"
CONTROL_SHA = "a" * 40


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


def review_manifest() -> dict:
    source = {
        "version": 1, "kind": "HOTFIX_0045_SOURCE", "repository": REPO,
        "app_sha": APP_SHA, "tree": APP_TREE, "baseline_sha": BASE_SHA,
        "schema": "20261203_0045", "ci_run_id": 47565120289, "ci_run_number": 893,
        "acceptance_pr": 130, "merge_sha": "b" * 40, "maintenance_branch": "release/0045",
        "acceptance_ci_run_id": 47565120290, "acceptance_ci_run_number": 894,
        "control_workflow_sha": CONTROL_SHA,
    }
    return {
        "expected_source_release": BASE_SHA,
        "release": {
            "version": 1, "release_type": "HOTFIX_0045", "repository": REPO,
            "release_sha": APP_SHA, "build_run_id": 456, "build_attempt": 1,
            "build_workflow_sha": CONTROL_SHA, "alembic_head": "20261203_0045",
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
        self.assertEqual(re.findall(r"(?m)^      ([a-z0-9_]+):", dispatch), ["acceptance_pr"])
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

    def test_control_and_app_checkouts_and_build_identity_are_distinct_and_fixed(self):
        body = self.image_jobs["hotfix-images"]
        self.assertIn("ref: ${{ github.sha }}\n          path: control", body)
        self.assertIn("ref: " + APP_SHA + "\n          path: source", body)
        self.assertIn('test "$(git -C control rev-parse HEAD)" = "$GITHUB_SHA"', body)
        self.assertIn('test "$(git -C source rev-parse HEAD)" = ' + APP_SHA, body)
        self.assertIn('test "$(git -C source rev-parse HEAD^{tree})" = ' + APP_TREE, body)
        self.assertIn("context: source/${{ matrix.component }}", body)
        self.assertIn("component: [backend, frontend]", body)
        self.assertIn("platforms: linux/amd64,linux/arm64", body)
        self.assertIn("BUILD_SHA=" + APP_SHA, body)
        self.assertIn("org.opencontainers.image.revision=" + APP_SHA, body)
        self.assertIn(":sha-" + APP_SHA, body)
        self.assertIn("NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1", body)
        self.assertIn("provenance: mode=max", body)
        self.assertIn("sbom: true", body)
        self.assertIn("'build_workflow_sha': os.environ['GITHUB_SHA']", body)
        self.assertIn("'source': source", body)
        self.assertNotIn("inputs.", body)
        self.assertEqual(body.count("persist-credentials: false"), 2)
        self.assertIn("name: hotfix-0045-release-${{ matrix.component }}-" + APP_SHA, body)

    def test_source_and_prepare_use_only_verified_control_and_quoted_inputs(self):
        source = self.image_jobs["hotfix-source"]
        prepare = self.approval_jobs["hotfix-prepare"]
        self.assertIn('source --acceptance-pr "$ACCEPTANCE_PR" --output "$SOURCE_OUTPUT"', source)
        self.assertIn('prepare --build-run "$BUILD_RUN" --acceptance-pr "$ACCEPTANCE_PR" --output "$RELEASE_OUTPUT"', prepare)
        self.assertIn('test "$EXPECTED_SOURCE" = ' + BASE_SHA, prepare)
        for body in (source, prepare):
            self.assertIn("ref: ${{ github.sha }}", body)
            self.assertIn("path: control", body)
            self.assertIn("working-directory: control", body)
            self.assertIn('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"', body)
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
                         {"build_run_id", "expected_current_release_sha", "release_mode", "acceptance_pr"})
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
        self.assertIn("LOCAL_VERIFY_APPROVED_REQUIRED", approve)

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

    def _seal_receipt(self, reviewed: dict, *, expected_hash: str | None = None) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / "hotfix-0045-review"
            artifact.mkdir()
            raw = (json.dumps(reviewed, sort_keys=True, indent=2) + "\n").encode()
            (artifact / "hotfix-review.json").write_bytes(raw)
            environment = {
                "RUNNER_TEMP": folder, "REVIEW_SHA256": expected_hash or hashlib.sha256(raw).hexdigest(),
                "GITHUB_RUN_ID": "789", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "c" * 40,
            }
            previous = Path.cwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, environment):
                    exec(compile(self.receipt_code, "hotfix-approval-workflow", "exec"), {})
                return json.loads((root / "hotfix-release.json").read_text())
            finally:
                os.chdir(previous)

    def test_receipt_seals_the_same_reviewed_release_with_distinct_workflow_sha(self):
        reviewed = review_manifest()
        receipt = self._seal_receipt(reviewed)
        self.assertEqual(set(receipt), {
            "approval_run_id", "approval_attempt", "approval_workflow_sha", "expected_source_release", "release",
        })
        self.assertEqual(receipt["release"], reviewed["release"])
        self.assertEqual(receipt["expected_source_release"], BASE_SHA)
        self.assertEqual(receipt["approval_workflow_sha"], "c" * 40)
        self.assertNotEqual(receipt["approval_workflow_sha"], APP_SHA)
        self.assertEqual(receipt["approval_attempt"], 1)

    def test_changed_review_bytes_are_rejected_before_receipt_write(self):
        with self.assertRaisesRegex(SystemExit, "HOTFIX_REVIEW_BYTES_CHANGED"):
            self._seal_receipt(review_manifest(), expected_hash="0" * 64)

    def test_wrong_app_baseline_tree_schema_ci_or_policy_cannot_be_sealed(self):
        mutations = (
            ("expected_source_release", None, "d" * 40),
            ("release_sha", "release", "d" * 40),
            ("alembic_head", "release", "20261205_0046"),
            ("policy_gate", "release", "SKIP_POLICY"),
            ("tree", "source", "d" * 40),
            ("baseline_sha", "source", "d" * 40),
            ("app_sha", "source", "d" * 40),
            ("schema", "source", "20261205_0046"),
            ("ci_run_id", "source", 1),
            ("ci_run_number", "source", 892),
            ("control_workflow_sha", "source", "d" * 40),
        )
        for key, level, value in mutations:
            with self.subTest(field=key):
                reviewed = copy.deepcopy(review_manifest())
                target = reviewed if level is None else reviewed["release"] if level == "release" else reviewed["release"]["source"]
                target[key] = value
                with self.assertRaisesRegex(SystemExit, "HOTFIX_APPROVAL_RECEIPT_MISMATCH"):
                    self._seal_receipt(reviewed)


if __name__ == "__main__":
    unittest.main()