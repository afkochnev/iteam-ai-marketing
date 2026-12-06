"""Binding preparation contracts; verifier is mocked, no GitHub/Docker/signing."""

from __future__ import annotations

import copy
import importlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
binding = importlib.import_module("hotfix_0045_binding")
from hotfix_0045_profiles import DIAGNOSTIC_PROFILE, LEGACY_PROFILE, get_profile

APPROVAL_RUN = 987654
CONTROL_SHA = "9" * 40


def release_manifest(profile=LEGACY_PROFILE):
    selected = get_profile(profile)
    result = {
        "version": 1,
        "repository": binding.REPOSITORY,
        "app_sha": binding.APPLICATION_SHA,
        "images": {
            name: f"ghcr.io/{binding.REPOSITORY}-{name}@sha256:{mark * 64}"
            for name, mark in (("backend", "a"), ("frontend", "b"))
        },
    }
    if profile != LEGACY_PROFILE:
        result.pop("app_sha")
        result.update(
            version=selected.version,
            **selected.identity,
            release_type="HOTFIX_0045",
            release_sha=selected.app_sha,
            source={
                "version": selected.version, **selected.identity, "app_sha": selected.app_sha,
                "tree": selected.app_tree, "baseline_sha": binding.SOURCE_SHA,
                "schema": binding.SCHEMA, "app_parent_sha": selected.app_parent,
                "acceptance_base_sha": selected.acceptance_base,
            },
        )
    return result


def verified_fixture(approval_run_id, output, cosign="cosign", *, profile=LEGACY_PROFILE):
    # Synthetic proof bytes are accepted only because the trusted verifier call
    # is replaced by this test fixture. Production has no verified-JSON input.
    selected = get_profile(profile)
    output.mkdir()
    manifest = release_manifest(profile)
    receipt_bytes = binding.encoded({"release": manifest})
    (output / "hotfix-release.json").write_bytes(receipt_bytes)
    (output / "hotfix-release.sigstore.json").write_text(json.dumps({"test_only": True}))
    return {
        "version": selected.version,
        **selected.identity,
        "result_type": "VERIFIED_HOTFIX_0045_RELEASE",
        "app_sha": selected.app_sha,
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
            self.assertEqual(saved["version"], 1)
            self.assertNotIn("profile", saved)
            self.assertNotIn("profile_sha256", saved)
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


    def test_new_profile_freshly_verifies_and_binds_0515_without_authority(self):
        selected = get_profile(DIAGNOSTIC_PROFILE)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"
            with patch.object(binding, "verify_approved", side_effect=verified_fixture) as verify:
                saved = binding.prepare_binding(APPROVAL_RUN, output, "official-cosign",
                                                profile=DIAGNOSTIC_PROFILE)
            verify.assert_called_once_with(APPROVAL_RUN, output / "verified-approval",
                                           "official-cosign", profile=DIAGNOSTIC_PROFILE)
            self.assertEqual(saved["version"], 2)
            self.assertEqual({key: saved[key] for key in selected.identity}, selected.identity)
            self.assertEqual(saved["target_application_sha"],
                             "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9")
            self.assertEqual(saved["expected_source_release_sha"], binding.SOURCE_SHA)
            self.assertEqual((saved["source_schema"], saved["target_schema"]),
                             ("20261203_0045", "20261203_0045"))
            self.assertFalse(saved["schema_migration_required"])
            self.assertEqual(saved["required_frontend_runtime_metadata"], {
                "BUILD_SHA": selected.app_sha, "NEXT_PUBLIC_BUILD_SHA": selected.app_sha,
            })
            self.assertTrue(all(value is False for value in saved["authority"].values()))
            self.assertFalse(saved["compatibility"]["local_image_mapping_verified"])
            self.assertFalse(saved["compatibility"]["legacy_exact_b17_windows_binding_accepted"])
            self.assertFalse((output / "release-binding.json").exists())
            receipt = (output / "verified-approval" / "hotfix-release.json").read_bytes()
            self.assertEqual(saved["approval"]["receipt_sha256"], binding.sha256(receipt))
            manifest = json.loads(receipt)["release"]
            self.assertEqual(saved["release_manifest_sha256"], binding.canonical_hash(manifest))

    def test_cross_profile_verified_results_cannot_be_substituted(self):
        for selected, returned in ((LEGACY_PROFILE, DIAGNOSTIC_PROFILE),
                                   (DIAGNOSTIC_PROFILE, LEGACY_PROFILE)):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary).resolve() / "review"

                def verifier(*args, **kwargs):
                    return verified_fixture(*args, profile=returned)

                with patch.object(binding, "verify_approved", side_effect=verifier):
                    with self.assertRaises(binding.BindingPreparationError):
                        binding.prepare_binding(APPROVAL_RUN, output, profile=selected)
                self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_new_profile_rejects_mixed_versions_hashes_and_source_identities(self):
        mutations = [
            lambda r: r.update(version=1),
            lambda r: r.update(profile=LEGACY_PROFILE),
            lambda r: r.update(profile_sha256="sha256:" + "0" * 64),
            lambda r: r.update(app_sha=binding.APPLICATION_SHA),
            lambda r: r["release"].update(version=1),
            lambda r: r["release"].update(profile=LEGACY_PROFILE),
            lambda r: r["release"].update(profile_sha256="sha256:" + "0" * 64),
            lambda r: r["release"].update(release_sha=binding.APPLICATION_SHA),
            lambda r: r["release"]["source"].update(version=True),
            lambda r: r["release"]["source"].update(profile=LEGACY_PROFILE),
            lambda r: r["release"]["source"].update(profile_sha256="sha256:" + "0" * 64),
            lambda r: r["release"]["source"].update(app_sha=binding.APPLICATION_SHA),
        ]
        for number, mutate in enumerate(mutations):
            with self.subTest(case=number), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary).resolve() / "review"

                def verifier(*args, **kwargs):
                    result = verified_fixture(*args, **kwargs)
                    mutate(result)
                    return result

                with patch.object(binding, "verify_approved", side_effect=verifier):
                    with self.assertRaises(binding.BindingPreparationError):
                        binding.prepare_binding(APPROVAL_RUN, output, profile=DIAGNOSTIC_PROFILE)
                self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_new_profile_still_requires_exact_verified_receipt_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"

            def verifier(*args, **kwargs):
                result = verified_fixture(*args, **kwargs)
                result["release"]["images"]["backend"] = (
                    f"ghcr.io/{binding.REPOSITORY}-backend@sha256:" + "c" * 64
                )
                return result

            with patch.object(binding, "verify_approved", side_effect=verifier):
                with self.assertRaisesRegex(binding.BindingPreparationError, "MANIFEST_RECEIPT_MISMATCH"):
                    binding.prepare_binding(APPROVAL_RUN, output, profile=DIAGNOSTIC_PROFILE)
            self.assertFalse((output / binding.BINDING_FILENAME).exists())

    def test_unknown_profile_is_rejected_before_output_and_cli_choices_are_fixed(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary).resolve() / "review"
            arbitrary_sha = "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9"
            with patch.object(binding, "verify_approved") as verify:
                with self.assertRaisesRegex(binding.BindingPreparationError, "PROFILE_INVALID"):
                    binding.prepare_binding(APPROVAL_RUN, output, profile=arbitrary_sha)
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    binding.main(["prepare", "--approval-run", str(APPROVAL_RUN),
                                  "--output", str(output), "--profile", arbitrary_sha])
            verify.assert_not_called()
            self.assertFalse(output.exists())
            with patch.object(binding, "prepare_binding",
                              return_value={"status": "PREPARED_FOR_REVIEW_NOT_ADMITTED"}) as prepare:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(binding.main(["prepare", "--approval-run", str(APPROVAL_RUN),
                        "--output", str(output), "--profile", DIAGNOSTIC_PROFILE]), 0)
                prepare.assert_called_once_with(APPROVAL_RUN, output, "cosign",
                                                profile=DIAGNOSTIC_PROFILE)


if __name__ == "__main__":
    unittest.main()
