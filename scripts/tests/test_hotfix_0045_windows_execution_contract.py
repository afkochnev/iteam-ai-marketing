"""Synthetic in-memory contract fixtures only; no approval/native/API action."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import unittest

import hotfix_0045_windows_admission as admission
import hotfix_0045_windows_execution_contract as contract

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def utc(value):
    return value.isoformat()


def images(*, target):
    result = {}
    for component in ("backend", "frontend"):
        result[component] = {
            "id": "sha256:" + ("a" if component == "backend" else "b") * 64 if target else admission.SOURCE_IMAGES[component],
            "repo_digests": [admission.TARGET_REFS[component]] if target else [],
            "os": "linux", "architecture": "amd64",
            "revision": admission.TARGET_SHA if target else admission.SOURCE_SHA,
            "source": contract.REPOSITORY,
            "build_sha": (admission.TARGET_SHA if target else admission.SOURCE_SHA) if component == "backend" else None,
        }
    return result


def plan_fixture():
    # The fixture reads accepted public baseline bytes, never installed state.
    return {
        "version": 1, "result_type": contract.PLAN_TYPE, "operation": contract.OPERATION,
        "target_root": "C:\\iTeam",
        "source_release_sha": admission.SOURCE_SHA, "release_sha": admission.TARGET_SHA,
        "source_schema": admission.SCHEMA, "target_schema": admission.SCHEMA,
        "target_tree": contract.TARGET_TREE, "profile": admission.PROFILE,
        "profile_sha256": contract.PROFILE_SHA256, "build_run_id": admission.BUILD_RUN,
        "target_refs": dict(admission.TARGET_REFS), "target_local_images": images(target=True),
        "source_recovery_images": images(target=False),
        "source_baseline_sha256": admission.SOURCE_BASELINE_SHA256,
        "source_file_hashes": dict(admission.SOURCE_FILES),
        "source_preflight_sha256": "1" * 64, "source_observation_sha256": "2" * 64,
        "source_task_sha256": admission.TASK_XML_SHA256, "private_bindings_sha256": "3" * 64,
        "source_anchors": deepcopy(admission.load_source_baseline()["inventory"]),
        "source_bridge": dict(contract.SOURCE_BRIDGE),
        "application_services": sorted(admission.APPLICATIONS),
        "controller_sha256": "4" * 64,
        "package_files": {contract.CONTROLLER_PATH: "4" * 64,
                          "scripts/hotfix_0045_windows_native.py": "5" * 64},
        "approval_run_id": 123456789,  # Deliberately synthetic; never an official proof.
        "approval_receipt_sha256": "sha256:" + "6" * 64,
        "approval_valid_until_utc": utc(NOW + timedelta(minutes=50)),
        "maintenance_window_minutes": 30, "emergency_containment_seconds": 600,
        "emergency_scope": list(contract.EMERGENCY_SCOPE), "failure_policy": admission.RECOVERY_POLICY,
        **dict(contract.SAFETY_FLAGS),
    }


def package_sha(plan):
    return contract.digest({"version": 1, "files": plan["package_files"]})


def owner_fixture(plan):
    return {
        "version": 1, "result_type": contract.OWNER_TYPE, "approved": True,
        "scope": contract.OWNER_SCOPE, "operation_id": "0045-hotfix-" + "7" * 32,
        "plan_sha256": contract.digest(plan), "package_sha256": package_sha(plan),
        "issued_at_utc": utc(NOW), "expires_at_utc": utc(NOW + timedelta(minutes=20)),
        **{key: deepcopy(plan[key]) for key in contract.OWNER_COPIED_FIELDS},
    }


class ExecutionContractTests(unittest.TestCase):
    def setUp(self):
        self.plan = plan_fixture()

    def validate_owner(self, owner=None, raw=None, **changes):
        owner = owner_fixture(self.plan) if owner is None else owner
        raw = contract.canonical(owner) if raw is None else raw
        arguments = {
            "raw": raw, "expected_sha256": hashlib.sha256(raw).hexdigest(), "plan": self.plan,
            "plan_sha256": contract.digest(self.plan), "package_sha256": package_sha(self.plan), "now_utc": NOW,
        }
        arguments.update(changes)
        return contract.validate_owner(**arguments)

    def test_exact_plan_and_separate_owner_contract(self):
        self.assertEqual(contract.validate_plan(self.plan), self.plan)
        owner = self.validate_owner()
        self.assertEqual(owner["operation_id"], "0045-hotfix-" + "7" * 32)
        self.assertNotEqual(self.plan["target_local_images"]["backend"]["id"],
                            self.plan["target_refs"]["backend"].split("@", 1)[1])
        self.assertEqual(self.plan["source_schema"], self.plan["target_schema"])
        self.assertTrue(self.plan["no_ddl"])

    def test_returned_values_do_not_alias_original_approval(self):
        approved = owner_fixture(self.plan)
        value = self.validate_owner(approved)
        value["emergency_scope"].clear()
        self.assertEqual(approved["emergency_scope"], list(contract.EMERGENCY_SCOPE))
        copied = contract.validate_plan(self.plan)
        copied["source_anchors"].clear()
        self.assertTrue(self.plan["source_anchors"])

    def test_every_plan_field_is_required_and_no_extra_field_is_accepted(self):
        for name in contract.PLAN_FIELDS:
            with self.subTest(missing=name):
                plan = deepcopy(self.plan)
                del plan[name]
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)
        plan = deepcopy(self.plan)
        plan["installation_authorized"] = True
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)

    def test_review_preflight_cannot_be_renamed_into_execution(self):
        for value in ("HOTFIX_0045_WINDOWS_ADMISSION_PREFLIGHT", "PASS_FOR_REVIEW", "apply-0045"):
            with self.subTest(value=value):
                plan = deepcopy(self.plan)
                plan["result_type" if value != "apply-0045" else "operation"] = value
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)

    def test_release_schema_profile_build_and_ancestry_pins_reject_mutations(self):
        bad = {
            "source_release_sha": admission.TARGET_SHA,
            "release_sha": "e8b5517ec75cfa059f638f3ee2dadaed361d16c4",
            "source_schema": "20261202_0042", "target_schema": "20261203_0046",
            "target_tree": "0" * 40, "profile": "cta-e8-v1", "profile_sha256": "sha256:" + "0" * 64,
            "build_run_id": 47647878196, "source_baseline_sha256": "0" * 64,
            "source_task_sha256": "0" * 64, "failure_policy": "AUTO_ROLLBACK",
        }
        for name, value in bad.items():
            with self.subTest(field=name):
                plan = deepcopy(self.plan)
                plan[name] = value
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)

    def test_bool_and_numeric_type_substitutions_do_not_pass_equality(self):
        for name, value in (("version", True), ("build_run_id", float(admission.BUILD_RUN)),
                            ("approval_run_id", True), ("new_paid_model_calls", False),
                            ("all_12_writers_stop", 1), ("maintenance_window_minutes", True)):
            with self.subTest(field=name):
                plan = deepcopy(self.plan)
                plan[name] = value
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)

    def test_no_safety_flag_may_change(self):
        for name, value in contract.SAFETY_FLAGS.items():
            with self.subTest(flag=name):
                plan = deepcopy(self.plan)
                plan[name] = not value if type(value) is bool else 1
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)

    def test_both_equal_but_substituted_source_anchors_fail(self):
        plan = deepcopy(self.plan)
        first = sorted(plan["source_anchors"]["applications"])[0]
        plan["source_anchors"]["applications"][first]["id"] = "0" * 64
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)
        plan = deepcopy(self.plan)
        plan["source_bridge"]["pid"] += 1
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)

    def test_all_twelve_application_services_are_exact(self):
        for mutate in (lambda p: p["application_services"].pop(),
                       lambda p: p["application_services"].__setitem__(0, p["application_services"][1])):
            plan = deepcopy(self.plan)
            mutate(plan)
            with self.assertRaises(contract.ExecutionContractError):
                contract.validate_plan(plan)

    def test_package_paths_controller_and_case_collisions_fail(self):
        for name in ("../escape.py", "/absolute.py", "C:/outside.py", "scripts\\outside.py",
                     "private/owner.json", "scripts/../escape.py", "./alias.py", ".env",
                     "backend/app/main.py", "scripts/sitecustomize.py"):
            with self.subTest(name=name):
                plan = deepcopy(self.plan)
                plan["package_files"][name] = "a" * 64
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)
        plan = deepcopy(self.plan)
        plan["package_files"][contract.CONTROLLER_PATH] = "0" * 64
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)
        plan = deepcopy(self.plan)
        plan["package_files"][contract.CONTROLLER_PATH.upper()] = "0" * 64
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)

    def test_registry_mapping_revision_platform_and_backend_build_are_required(self):
        for name, value in (("repo_digests", []), ("revision", admission.SOURCE_SHA),
                            ("architecture", "arm64"), ("os", "windows"),
                            ("build_sha", None), ("source", "https://example.invalid/foreign")):
            with self.subTest(field=name):
                plan = deepcopy(self.plan)
                plan["target_local_images"]["backend"][name] = value
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)
        plan = deepcopy(self.plan)
        plan["target_refs"]["frontend"] = plan["target_refs"]["backend"]
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)

    def test_recovery_image_does_not_authorize_another_digest(self):
        plan = deepcopy(self.plan)
        plan["source_recovery_images"]["backend"]["id"] = "sha256:" + "0" * 64
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(plan)

    def test_frontend_missing_baked_metadata_is_explicitly_permitted(self):
        self.assertIsNone(self.plan["target_local_images"]["frontend"]["build_sha"])
        contract.validate_plan(self.plan)
        self.plan["target_local_images"]["frontend"]["build_sha"] = admission.SOURCE_SHA
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(self.plan)

    def test_only_local_absolute_windows_root_is_accepted(self):
        for root in ("iTeam", "/tmp/iTeam", "\\\\server\\share\\iTeam", "C:\\..\\iTeam", "%HOME%\\iTeam", "C:\\"):
            with self.subTest(root=root):
                plan = deepcopy(self.plan)
                plan["target_root"] = root
                with self.assertRaises(contract.ExecutionContractError):
                    contract.validate_plan(plan)

    def test_official_hash_prefix_is_not_silently_normalized(self):
        self.plan["approval_receipt_sha256"] = "6" * 64
        with self.assertRaises(contract.ExecutionContractError):
            contract.validate_plan(self.plan)

    def test_missing_false_or_extra_owner_fields_fail(self):
        for name in contract.OWNER_FIELDS:
            with self.subTest(missing=name):
                owner = owner_fixture(self.plan)
                del owner[name]
                with self.assertRaises(contract.ExecutionContractError):
                    self.validate_owner(owner)
        for value in (False, None, 1, "true"):
            owner = owner_fixture(self.plan)
            owner["approved"] = value
            with self.assertRaises(contract.ExecutionContractError):
                self.validate_owner(owner)
        owner = owner_fixture(self.plan)
        owner["activation_authorized"] = True
        with self.assertRaises(contract.ExecutionContractError):
            self.validate_owner(owner)

    def test_every_owner_identity_is_bound_to_the_reviewed_plan(self):
        for name in contract.OWNER_COPIED_FIELDS:
            with self.subTest(field=name):
                owner = owner_fixture(self.plan)
                owner[name] = None
                with self.assertRaises(contract.ExecutionContractError):
                    self.validate_owner(owner)
        for name, value in (("scope", "iteam-ai-production-cutover"), ("version", True),
                            ("result_type", contract.PLAN_TYPE), ("operation_id", "0045-hotfix-" + "A" * 32)):
            owner = owner_fixture(self.plan)
            owner[name] = value
            with self.assertRaises(contract.ExecutionContractError):
                self.validate_owner(owner)

    def test_external_expected_raw_hash_is_required_and_compared(self):
        for value in (None, "", "0" * 64, "sha256:" + "0" * 64):
            with self.subTest(value=value):
                with self.assertRaises(contract.ExecutionContractError):
                    self.validate_owner(expected_sha256=value)

    def test_plan_and_package_hashes_are_not_self_authenticated_by_receipt(self):
        owner = owner_fixture(self.plan)
        owner["plan_sha256"] = "0" * 64
        with self.assertRaises(contract.ExecutionContractError):
            self.validate_owner(owner, plan_sha256="0" * 64)
        owner = owner_fixture(self.plan)
        owner["package_sha256"] = "0" * 64
        with self.assertRaises(contract.ExecutionContractError):
            self.validate_owner(owner, package_sha256="0" * 64)

    def test_duplicate_keys_nan_invalid_encoding_and_unbounded_raw_fail(self):
        owner = owner_fixture(self.plan)
        raw = contract.canonical(owner)
        for bad in (b'{"approved":true,' + raw[1:], b'{"unused":NaN,' + raw[1:], b"\xff", b"x" * (128 * 1024 + 1)):
            with self.subTest(size=len(bad)):
                with self.assertRaises(contract.ExecutionContractError):
                    self.validate_owner(raw=bad)

    def test_expected_exact_bom_bytes_can_be_approved_without_rewriting(self):
        owner = owner_fixture(self.plan)
        raw = b"\xef\xbb\xbf" + contract.canonical(owner)
        self.assertEqual(self.validate_owner(raw=raw), owner)

    def test_expired_future_issued_and_official_or_maintenance_window_extension_fail(self):
        cases = (
            (NOW, NOW),
            (NOW + timedelta(seconds=1), NOW + timedelta(minutes=10)),
            (NOW - timedelta(minutes=1), NOW + timedelta(minutes=30)),
            (NOW, NOW + timedelta(minutes=51)),
            (NOW - timedelta(minutes=11), NOW + timedelta(minutes=10)),
        )
        for issued, expires in cases:
            with self.subTest(issued=issued, expires=expires):
                owner = owner_fixture(self.plan)
                owner["issued_at_utc"], owner["expires_at_utc"] = utc(issued), utc(expires)
                with self.assertRaises(contract.ExecutionContractError):
                    self.validate_owner(owner)

    def test_owner_expiry_is_bounded_even_with_ninety_minute_plan(self):
        self.plan["maintenance_window_minutes"] = 90
        owner = owner_fixture(self.plan)
        owner["expires_at_utc"] = utc(NOW + timedelta(minutes=60))
        with self.assertRaises(contract.ExecutionContractError):
            self.validate_owner(owner)

    def test_naive_non_utc_and_non_datetime_now_are_denied(self):
        for now in (datetime(2026, 12, 6, 12, 0), NOW.astimezone(timezone(timedelta(hours=1))), utc(NOW)):
            with self.subTest(now=now):
                with self.assertRaises(contract.ExecutionContractError):
                    self.validate_owner(now_utc=now)
        owner = owner_fixture(self.plan)
        owner["expires_at_utc"] = "2026-12-06T13:20:00+01:00"
        with self.assertRaises(contract.ExecutionContractError):
            self.validate_owner(owner)

    def test_emergency_budget_and_scope_cannot_gain_start_restore_or_reset(self):
        for key, value in (("emergency_containment_seconds", 601), ("emergency_containment_seconds", True),
                           ("emergency_scope", [*contract.EMERGENCY_SCOPE, "START_APPLICATIONS"]),
                           ("emergency_scope", ["RESTORE_DATABASE"])):
            plan = deepcopy(self.plan)
            plan[key] = value
            with self.assertRaises(contract.ExecutionContractError):
                contract.validate_plan(plan)

    def test_public_errors_do_not_reveal_untrusted_values(self):
        self.plan["target_root"] = "UNTRUSTED_SECRET_PASSWORD_TOKEN\x00"
        with self.assertRaises(contract.ExecutionContractError) as caught:
            contract.validate_plan(self.plan)
        self.assertNotIn("UNTRUSTED", str(caught.exception))
        self.assertRegex(str(caught.exception), r"^HOTFIX0045_EXECUTION_[A-Z0-9_]+$")


if __name__ == "__main__":
    unittest.main()