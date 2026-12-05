"""Binding preparation contracts; verifier is mocked, no GitHub/Docker/signing."""

from __future__ import annotations

import copy
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
binding = importlib.import_module("hotfix_0045_binding")

APPROVAL_RUN = 987654
CONTROL_SHA = "9" * 40


def release_manifest():
    return {
        "version": 1,
        "repository": binding.REPOSITORY,
        "app_sha": binding.APPLICATION_SHA,
        "images": {
            name: f"ghcr.io/{binding.REPOSITORY}-{name}@sha256:{mark * 64}"
            for name, mark in (("backend", "a"), ("frontend", "b"))
        },
    }


def verified_fixture(approval_run_id, output, cosign="cosign"):
    # Synthetic proof bytes are accepted only because the trusted verifier call
    # is replaced by this test fixture. Production has no verified-JSON input.
    output.mkdir()
    manifest = release_manifest()
    receipt_bytes = binding.encoded({"release": manifest})
    (output / "hotfix-release.json").write_bytes(receipt_bytes)
    (output / "hotfix-release.sigstore.json").write_text(json.dumps({"test_only": True}))
    return {
        "version": 1,
        "result_type": "VERIFIED_HOTFIX_0045_RELEASE",
        "app_sha": binding.APPLICATION_SHA,
        "expected_source_release": binding.SOURCE_SHA,
        "schema": binding.SCHEMA,
        "approval_run_id": approval_run_id,
        "approval_workflow_sha": CONTROL_SHA,
        "release": manifest,
        "approval_receipt_sha256": binding.sha256(receipt_bytes),
        "activation_authorized": False,
    }


class HotfixBindingTests(unittest.TestCase):
    def test_preparation_freshly_verifies_then_emits_only_a_review_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"
            with patch.object(binding, "verify_approved", side_effect=verified_fixture) as verify:
                result = binding.prepare_binding(APPROVAL_RUN, output, "official-cosign")
            verify.assert_called_once_with(APPROVAL_RUN, output / "verified-approval", "official-cosign")
            saved = json.loads((output / binding.BINDING_FILENAME).read_text())
            self.assertEqual(saved, result)
            self.assertEqual(saved["binding_type"], "HOTFIX_0045_WINDOWS_BINDING_REVIEW")
            self.assertEqual(saved["target_application_sha"], binding.APPLICATION_SHA)
            self.assertEqual(saved["expected_source_release_sha"], binding.SOURCE_SHA)
            self.assertEqual(saved["source_schema"], saved["target_schema"])
            self.assertFalse(saved["schema_migration_required"])
            self.assertEqual(saved["required_frontend_runtime_metadata"], {
                "BUILD_SHA": binding.APPLICATION_SHA,
                "NEXT_PUBLIC_BUILD_SHA": binding.APPLICATION_SHA,
            })
            self.assertEqual(saved["approval"]["workflow_sha"], CONTROL_SHA)
            self.assertNotEqual(saved["approval"]["workflow_sha"], saved["target_application_sha"])
            self.assertEqual(set(saved["components"]), {"backend", "frontend"})
            self.assertTrue(all(set(component) == {"subject_ref"}
                                for component in saved["components"].values()))
            self.assertFalse(saved["compatibility"]["legacy_exact_b17_windows_binding_accepted"])
            self.assertFalse(saved["compatibility"]["local_image_mapping_verified"])
            self.assertTrue(saved["compatibility"]["separately_reviewed_windows_adapter_required"])
            self.assertTrue(all(value is False for value in saved["authority"].values()))
            self.assertFalse((output / "windows").exists())
            self.assertFalse((output / "release-binding.json").exists())
            self.assertFalse((output / "private").exists())
            verified_bytes = (output / binding.VERIFIED_RESULT_FILENAME).read_bytes()
            self.assertEqual(saved["approval"]["verified_result_sha256"], binding.sha256(verified_bytes))

    def test_untrusted_or_changed_verified_results_are_rejected(self):
        mutations = [
            lambda r: r.update(version=True),
            lambda r: r.update(result_type="SELF_ASSERTED_VERIFIED"),
            lambda r: r.update(app_sha="d" * 40),
            lambda r: r.update(expected_source_release="d" * 40),
            lambda r: r.update(schema="20261204_0046"),
            lambda r: r.update(approval_run_id=APPROVAL_RUN + 1),
            lambda r: r.update(approval_workflow_sha=binding.APPLICATION_SHA),
            lambda r: r.update(approval_workflow_sha="not-a-sha"),
            lambda r: r.update(activation_authorized=True),
            lambda r: r.update(approval_receipt_sha256="unknown"),
            lambda r: r.update(extra_authority="install"),
            lambda r: r["release"]["images"].pop("frontend"),
            lambda r: r["release"]["images"].update(backend="ghcr.io/untrusted/backend@sha256:" + "a" * 64),
            lambda r: r["release"]["images"].update(backend=f"ghcr.io/{binding.REPOSITORY}-backend:latest"),
        ]
        for number, mutate in enumerate(mutations):
            with self.subTest(case=number), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary).resolve() / "review"

                def verifier(*args):
                    result = verified_fixture(*args)
                    mutate(result)
                    return result

                with patch.object(binding, "verify_approved", side_effect=verifier):
                    with self.assertRaises(binding.BindingPreparationError):
                        binding.prepare_binding(APPROVAL_RUN, output)
                self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_manifest_must_equal_the_verified_signed_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"

            def verifier(*args):
                result = verified_fixture(*args)
                result["release"] = copy.deepcopy(result["release"])
                result["release"]["images"]["backend"] = (
                    f"ghcr.io/{binding.REPOSITORY}-backend@sha256:" + "c" * 64
                )
                return result

            with patch.object(binding, "verify_approved", side_effect=verifier):
                with self.assertRaisesRegex(binding.BindingPreparationError, "MANIFEST_RECEIPT_MISMATCH"):
                    binding.prepare_binding(APPROVAL_RUN, output)
            self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_changed_receipt_or_missing_bundle_cannot_prepare_binding(self):
        for missing_bundle in (False, True):
            with self.subTest(missing_bundle=missing_bundle), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary).resolve() / "review"

                def verifier(*args):
                    result = verified_fixture(*args)
                    proof = args[1]
                    if missing_bundle:
                        (proof / "hotfix-release.sigstore.json").unlink()
                    else:
                        (proof / "hotfix-release.json").write_bytes(b"{}")
                    return result

                with patch.object(binding, "verify_approved", side_effect=verifier):
                    with self.assertRaises(binding.BindingPreparationError):
                        binding.prepare_binding(APPROVAL_RUN, output)
                self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_missing_or_unverified_approval_is_not_replaced_by_a_local_claim(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"
            with patch.object(binding, "verify_approved", side_effect=RuntimeError("blocked")) as verify:
                with self.assertRaises(RuntimeError):
                    binding.prepare_binding(APPROVAL_RUN, output)
            verify.assert_called_once()
            self.assertTrue(output.exists())  # retain failure evidence; never retry in place
            self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_existing_output_is_preserved_and_no_verifier_is_called(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"
            output.mkdir()
            marker = output / "keep.txt"
            marker.write_text("unchanged")
            with patch.object(binding, "verify_approved") as verify:
                with self.assertRaisesRegex(binding.BindingPreparationError, "OUTPUT_EXISTS"):
                    binding.prepare_binding(APPROVAL_RUN, output)
            verify.assert_not_called()
            self.assertEqual(marker.read_text(), "unchanged")

    def test_live_binding_path_and_fake_json_input_are_not_interfaces(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "windows").mkdir()
            with patch.object(binding, "verify_approved") as verify:
                with self.assertRaisesRegex(binding.BindingPreparationError, "LIVE_PATH_FORBIDDEN"):
                    binding.prepare_binding(APPROVAL_RUN, root / "windows" / "new")
                for invalid in (True, 0, -1, root / "verified.json"):
                    with self.subTest(invalid=invalid), self.assertRaises(binding.BindingPreparationError):
                        binding.prepare_binding(invalid, root / "review")
            verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
