"""Exact Windows admission preflight contracts; no native, GitHub or signature I/O.

Only the official-verifier and Windows-reader boundaries are substituted.
Snapshot, pair, pinned-image and dependency validators remain production code.
Synthetic local image/config IDs intentionally differ from registry digests.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotfix_0045_binding as binding
import hotfix_0045_windows_admission as admission
from hotfix_0045_profiles import get_profile

APPROVAL_RUN = 987654
CONTROL_SHA = "9" * 40
REPOSITORY = "afkochnev/iteam-ai-marketing"
REJECTIONS = (admission.AdmissionError, binding.BindingPreparationError, admission.ops.ReleaseError)


def empty_queue_hash(name):
    result = hashlib.sha256()
    for priority in (0, 3, 6, 9):
        key = name if priority == 0 else name + "\x06\x16" + str(priority)
        result.update(key.encode())
    return result.hexdigest()


def image(identifier, reference, release):
    return {
        "id": identifier, "repo_digests": [reference] if reference else [],
        "os": "linux", "architecture": "amd64", "revision": release,
        "source": "https://github.com/" + REPOSITORY, "build_sha": release,
    }


def snapshot():
    inventory = copy.deepcopy(admission.load_source_baseline()["inventory"])
    applications = inventory["applications"]
    queues = copy.deepcopy(admission.HISTORICAL_QUEUES)
    queues.update({name: {"count": 0, "sha256": empty_queue_hash(name)}
                   for name in admission.ACTIVE_QUEUES})
    heartbeats = [
        {"kind": kind, "role": role, "build_sha": admission.SOURCE_SHA,
         "queues": list(subscriptions), "instance_id": f"{index:032x}",
         "observed_at": datetime.fromisoformat(
             applications[key]["started_at"].replace("Z", "+00:00")).timestamp() + 60,
         "age_seconds": 1.0}
        for index, ((kind, role), (key, subscriptions)) in enumerate(admission.HEARTBEATS.items(), 1)
    ]
    targets = {
        name: image("sha256:" + digit * 64, admission.TARGET_REFS[name], admission.TARGET_SHA)
        for name, digit in (("backend", "c"), ("frontend", "d"))
    }
    # The accepted exact frontend runner has no BUILD_SHA environment value.
    targets["frontend"]["build_sha"] = None
    recovery = {
        name: image(identifier, None, admission.SOURCE_SHA)
        for name, identifier in admission.SOURCE_IMAGES.items()
    }
    recovery["frontend"]["build_sha"] = None
    return {
        "context": {"name": "desktop-linux", "endpoint": "npipe:////./pipe/dockerDesktopLinuxEngine"},
        **inventory,
        "ready": {"build_sha": admission.SOURCE_SHA, "admission_mode": "active",
                  "admission_protocol": 1, "business_ready": True, "schema": "ok",
                  "database_read_only": False},
        "schema": admission.SCHEMA, "task": {"state": "Ready", "xml_sha256": admission.TASK_XML_SHA256},
        "source_file_hashes": dict(admission.SOURCE_FILES), "automation_off": True,
        "business": {"counts": dict.fromkeys(admission.BUSINESS_COUNTS, 0),
                     "publication_exception_hashes": dict(admission.EXCEPTIONS),
                     "historical_run_hashes": dict(admission.HISTORICAL_RUNS)},
        "queue_snapshot": {
            "status": "PASS", "queues": queues, "unacked": [],
            "unknown_nonempty_lists": [], "historical_consumer": False,
            "observations": heartbeats,
            "discovery": {"cursor_complete": True, "scan_calls": 1, "returned_keys": 0,
                          "unique_keys": 0, "duplicate_keys": 0, "elapsed_seconds": 0.001},
        },
        "target_images": targets, "recovery_images": recovery,
    }


def verified_release(approval_run_id, proof, cosign="cosign", *, profile):
    # This fixture is valid only because the trusted live verifier call is mocked.
    # Production offers no input option for a claimed verified JSON document.
    selected = get_profile(profile)
    source = {
        "version": selected.version, **selected.identity, "kind": "HOTFIX_0045_SOURCE",
        "repository": REPOSITORY, "app_sha": selected.app_sha, "tree": selected.app_tree,
        "baseline_sha": admission.SOURCE_SHA, "schema": admission.SCHEMA,
        "app_parent_sha": selected.app_parent, "acceptance_base_sha": selected.acceptance_base,
        "ci_run_id": selected.ci_run, "ci_run_number": selected.ci_number,
        "acceptance_pr": 132, "acceptance_ci_run_id": 47600000001,
        "acceptance_ci_run_number": 903, "merge_sha": "f" * 40,
        "maintenance_branch": "release/0045", "control_workflow_sha": CONTROL_SHA,
    }
    manifest = {
        "version": selected.version, **selected.identity, "release_type": "HOTFIX_0045",
        "repository": REPOSITORY, "release_sha": selected.app_sha,
        "build_run_id": admission.BUILD_RUN, "build_attempt": 1,
        "build_workflow_sha": CONTROL_SHA, "alembic_head": admission.SCHEMA,
        "frontend_api_url": "http://localhost:8000/api/v1", "source": source,
        "images": dict(admission.TARGET_REFS), "policy_gate": "LOCAL_VERIFY_APPROVED_REQUIRED",
    }
    receipt = {
        "approval_run_id": approval_run_id, "approval_attempt": 1,
        "approval_workflow_sha": CONTROL_SHA, "expected_source_release": admission.SOURCE_SHA,
        "release": manifest,
    }
    raw = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    result = {
        "version": selected.version, **selected.identity,
        "result_type": "VERIFIED_HOTFIX_0045_RELEASE", "app_sha": selected.app_sha,
        "expected_source_release": admission.SOURCE_SHA, "schema": admission.SCHEMA,
        "approval_run_id": approval_run_id, "approval_workflow_sha": CONTROL_SHA,
        "release": manifest, "approval_receipt_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "activation_authorized": False,
    }
    proof.mkdir()
    (proof / "hotfix-release.json").write_bytes(raw)
    (proof / "hotfix-release.sigstore.json").write_text(json.dumps({"fixture_only": True}))
    (proof / "verified-hotfix-0045-release.json").write_text(json.dumps(result))
    return result


def change(value, path, replacement):
    target = value
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = replacement


class WindowsAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.root = self.directory / "source"
        self.root.mkdir()
        self.output = self.directory / "review"

    @contextmanager
    def boundaries(self, *, observations=None, mutate_verified=None, observe=None,
                   policy_error=None, updated_at=None):
        events = []
        proofs = []
        observations = observations if observations is not None else [snapshot(), snapshot()]

        def verify(*args, **kwargs):
            events.append("verify")
            proofs.append(args[1])
            value = verified_release(*args, **kwargs)
            if mutate_verified:
                mutate_verified(value)
            return value

        def observation(refs):
            index = events.count("observe")
            events.append("observe")
            self.assertEqual(refs, admission.TARGET_REFS)
            if observe:
                return observe(index, proofs)
            return copy.deepcopy(observations[index])

        def policy(run_id):
            events.append("policy")
            self.assertEqual(run_id, APPROVAL_RUN)
            if policy_error:
                raise admission.ops.ReleaseError(policy_error)
            return {
                "id": APPROVAL_RUN, "head_sha": CONTROL_SHA,
                "updated_at": updated_at or (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat(),
            }

        with (patch.object(admission, "verify_approved", side_effect=verify) as verifier,
              patch.object(admission, "WindowsReader") as reader,
              patch.object(admission, "final_policy", side_effect=policy) as final_policy):
            reader.return_value.observe.side_effect = observation
            yield events, proofs, verifier, reader, final_policy

    def prepare(self):
        return admission.prepare(APPROVAL_RUN, self.root, self.output, "fixture-cosign")

    def test_exact_pins_real_dependency_identity_and_valid_distinct_local_image_ids(self):
        self.assertEqual(admission.SOURCE_SHA, "b17f629fcb3d354b2c41ef137db4a434ddfec90f")
        self.assertEqual(admission.TARGET_SHA, "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9")
        self.assertEqual(admission.SCHEMA, "20261203_0045")
        self.assertEqual(admission.PROFILE, "cta-diag-0515-v2")
        self.assertEqual(len(admission.APPLICATIONS), 12)
        self.assertEqual(len(admission.SOURCE_FILES), 10)
        self.assertEqual(len(admission.EXCEPTIONS), 2)
        self.assertEqual(len(admission.HISTORICAL_RUNS), 5)
        self.assertEqual(len(admission.BUSINESS_COUNTS), 9)
        self.assertIsNone(admission.validate_verifier_files())
        value = snapshot()
        self.assertIsNone(admission.validate_snapshot(value))
        for name, row in value["target_images"].items():
            self.assertNotEqual(row["id"], admission.TARGET_REFS[name].split("@", 1)[1])

    def test_prepare_calls_real_validators_and_writes_only_a_separate_review_result(self):
        with self.boundaries() as (events, _, verify, reader, policy):
            result = self.prepare()
        self.assertEqual(events, ["verify", "observe", "observe", "policy"])
        self.assertEqual(verify.call_args.args[0], APPROVAL_RUN)
        self.assertEqual(verify.call_args.args[2], "fixture-cosign")
        self.assertEqual(verify.call_args.kwargs, {"profile": admission.PROFILE})
        reader.assert_called_once_with(self.root, expected_source_hashes=admission.SOURCE_FILES)
        self.assertEqual(reader.return_value.observe.call_count, 2)
        policy.assert_called_once_with(APPROVAL_RUN)
        self.assertEqual(result["result_type"], "HOTFIX_0045_WINDOWS_ADMISSION_PREFLIGHT")
        self.assertEqual(result["status"], "PASS_FOR_REVIEW")
        for key in ("activation_authorized", "installation_authorized", "working_binding_modified",
                    "automatic_rollback_authorized", "schema_migration_required",
                    "frontend_runtime_metadata_observed"):
            self.assertIs(result[key], False)
        self.assertEqual(result["required_future_passive_frontend_environment"],
                         {"BUILD_SHA": admission.TARGET_SHA, "NEXT_PUBLIC_BUILD_SHA": admission.TARGET_SHA})
        self.assertEqual(result["failure_policy"], admission.RECOVERY_POLICY)
        self.assertEqual(result["target_local_images"], snapshot()["target_images"])
        saved = json.loads((self.output / "windows-hotfix-admission-review.json").read_text())
        self.assertEqual(saved, result)
        self.assertTrue((self.output / "verified-approval/hotfix-release.json").is_file())
        self.assertFalse((self.root / "windows").exists())
        self.assertFalse((self.output / "release-binding.json").exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_review_result_does_not_expose_mutable_global_pins(self):
        with self.boundaries():
            result = self.prepare()
        self.assertIsNot(result["source_file_hashes"], admission.SOURCE_FILES)
        self.assertIsNot(result["required_installation_gates"], admission.INSTALLATION_GATES)

    def test_untrusted_or_changed_verifier_identity_is_rejected_without_output(self):
        cases = (
            (("version",), True), (("profile",), "cta-e8-v1"),
            (("profile_sha256",), "sha256:" + "0" * 64),
            (("result_type",), "SELF_ASSERTED_VERIFIED"),
            (("app_sha",), "d" * 40), (("expected_source_release",), "d" * 40),
            (("schema",), "20261204_0046"), (("approval_run_id",), APPROVAL_RUN + 1),
            (("activation_authorized",), True),
            (("release", "profile"), "cta-e8-v1"),
            (("release", "source", "app_sha"), "d" * 40),
            (("release", "build_run_id"), admission.BUILD_RUN + 1),
            (("release", "images", "backend"), admission.TARGET_REFS["frontend"]),
            (("release", "images", "frontend"), "ghcr.io/" + REPOSITORY + "-frontend:latest"),
            (("release", "images", "backend"), "ghcr.io/" + REPOSITORY + "-backend@sha256:" + "0" * 64),
        )
        for path, replacement in cases:
            with self.subTest(path=path):
                def mutate(value):
                    change(value, path, replacement)
                with self.boundaries(mutate_verified=mutate):
                    with self.assertRaises(REJECTIONS):
                        self.prepare()
                self.assertFalse(self.output.exists())

    def test_wrong_local_signed_digest_revision_platform_or_build_metadata_is_rejected(self):
        for name in ("backend", "frontend"):
            for key, replacement in (
                ("repo_digests", []), ("revision", admission.SOURCE_SHA),
                ("source", "https://github.com/foreign/repo"), ("os", "windows"),
                ("architecture", "arm64"), ("id", "mutable-tag"), ("build_sha", admission.SOURCE_SHA),
            ):
                changed = snapshot()
                changed["target_images"][name][key] = replacement
                with self.subTest(component=name, field=key), self.assertRaises(admission.AdmissionError):
                    admission.validate_snapshot(changed)
        for name in ("backend", "frontend"):
            for key, replacement in (("id", "sha256:" + "0" * 64), ("architecture", "arm64"),
                                     ("revision", admission.TARGET_SHA),
                                     ("source", "https://github.com/foreign/repo"),
                                     ("build_sha", admission.TARGET_SHA)):
                changed = snapshot()
                changed["recovery_images"][name][key] = replacement
                with self.subTest(recovery=name, field=key), self.assertRaises(admission.AdmissionError):
                    admission.validate_snapshot(changed)

    def test_exact_twelve_source_apps_and_two_unique_datastore_anchors_are_required(self):
        key = next(iter(sorted(admission.APPLICATIONS)))
        cases = (
            (("applications", key, "image"), "sha256:" + "0" * 64),
            (("applications", key, "running"), False),
            (("applications", key, "running"), 1),
            (("applications", key, "project"), "foreign"),
            (("applications", key, "networks"), []),
            (("datastores", "postgres", "project"), "foreign"),
            (("datastores", "redis", "running"), False),
            (("core_network", "Internal"), False),
            (("core_network", "Driver"), "host"),
            (("core_network", "Name"), "other"),
        )
        for path, replacement in cases:
            changed = snapshot()
            change(changed, path, replacement)
            with self.subTest(path=path), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)
        for kind, removed in (("applications", key), ("datastores", "redis")):
            changed = snapshot()
            del changed[kind][removed]
            with self.subTest(removed=removed), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)
        for right in (("applications", key), ("datastores", "redis")):
            changed = snapshot()
            changed[right[0]][right[1]]["id"] = changed["datastores"]["postgres"]["id"]
            with self.subTest(duplicate=right), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)

    def test_source_must_be_healthy_active_b17_schema_0045_with_idle_owned_task(self):
        cases = (
            (("schema",), "20261204_0046"), (("automation_off",), False),
            (("automation_off",), 1), (("ready", "build_sha"), admission.TARGET_SHA),
            (("ready", "admission_mode"), "passive"), (("ready", "admission_protocol"), True),
            (("ready", "business_ready"), False), (("ready", "database_read_only"), True),
            (("ready", "schema"), "mismatch"), (("task", "state"), "Running"),
            (("task", "xml_sha256"), "not-a-hash"), (("context", "name"), "default"),
            (("context", "endpoint"), "tcp://foreign:2375"),
        )
        for path, replacement in cases:
            changed = snapshot()
            change(changed, path, replacement)
            with self.subTest(path=path), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)

    def test_every_pinned_source_file_business_exception_and_historical_run_is_required(self):
        for category, values in (
            ("source_file_hashes", admission.SOURCE_FILES),
            ("publication_exception_hashes", admission.EXCEPTIONS),
            ("historical_run_hashes", admission.HISTORICAL_RUNS),
        ):
            for key in values:
                changed = snapshot()
                target = changed[category] if category == "source_file_hashes" else changed["business"][category]
                target[key] = "0" * 64
                with self.subTest(category=category, key=key), self.assertRaises(admission.AdmissionError):
                    admission.validate_snapshot(changed)
        for name in admission.BUSINESS_COUNTS:
            for replacement in (1, False, 0.0):
                changed = snapshot()
                changed["business"]["counts"][name] = replacement
                with self.subTest(count=name, value=replacement), self.assertRaises(admission.AdmissionError):
                    admission.validate_snapshot(changed)

    def test_complete_queue_discovery_preserves_historical_payloads_and_no_active_work(self):
        cases = (
            (("queue_snapshot", "status"), "FAIL"),
            (("queue_snapshot", "discovery", "cursor_complete"), False),
            (("queue_snapshot", "historical_consumer"), True),
            (("queue_snapshot", "unacked"), [{"key_sha256": "a" * 64, "count": 1}]),
            (("queue_snapshot", "unknown_nonempty_lists"), [{"key_sha256": "b" * 64, "count": 0}]),
        )
        for path, replacement in cases:
            changed = snapshot()
            change(changed, path, replacement)
            with self.subTest(path=path), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)
        for name in admission.HISTORICAL_QUEUES:
            changed = snapshot()
            changed["queue_snapshot"]["queues"][name]["sha256"] = "0" * 64
            with self.subTest(historical=name), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)
        for name in admission.ACTIVE_QUEUES:
            changed = snapshot()
            changed["queue_snapshot"]["queues"][name]["count"] = 1
            with self.subTest(active=name), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)

    def test_source_heartbeats_are_unique_fresh_and_after_the_exact_container_start(self):
        started_at = snapshot()["queue_snapshot"]["observations"][0]["observed_at"] - 60
        for key, replacement in (
            ("observed_at", started_at - 1), ("age_seconds", 61),
            ("age_seconds", float("nan")), ("age_seconds", True),
            ("build_sha", admission.TARGET_SHA), ("queues", ["ai"]),
            ("instance_id", "not-a-process-instance"),
        ):
            changed = snapshot()
            changed["queue_snapshot"]["observations"][0][key] = replacement
            with self.subTest(field=key), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)
        for missing in (True, False):
            changed = snapshot()
            observations = changed["queue_snapshot"]["observations"]
            observations.pop() if missing else observations.append(copy.deepcopy(observations[0]))
            with self.subTest(missing=missing), self.assertRaises(admission.AdmissionError):
                admission.validate_snapshot(changed)

    def test_pair_allows_only_observation_clock_metrics_to_change(self):
        before, after = snapshot(), snapshot()
        after["queue_snapshot"]["discovery"]["elapsed_seconds"] = 2.0
        for row in after["queue_snapshot"]["observations"]:
            row["observed_at"] += 1
            row["age_seconds"] += 1
        self.assertIsNone(admission.validate_pair(before, after))
        key = next(iter(sorted(admission.APPLICATIONS)))
        cases = (
            (("applications", key, "id"), "b" * 64),
            (("datastores", "postgres", "id"), "c" * 64),
            (("core_network", "Id"), "d" * 64),
            (("task", "xml_sha256"), "e" * 64),
            (("target_images", "backend", "id"), "sha256:" + "e" * 64),
            (("applications", key, "restart_policy", "Name"), "no"),
            (("queue_snapshot", "queues", "celery", "sha256"), "e" * 64),
        )
        for path, replacement in cases:
            altered = snapshot()
            change(altered, path, replacement)
            with self.subTest(path=path), self.assertRaises(admission.AdmissionError):
                admission.validate_pair(before, altered)

    def test_prepare_rejects_reader_alias_drift_and_does_not_mutate_observations(self):
        shared = snapshot()
        original = copy.deepcopy(shared)

        def observe(index, proofs):
            if index:
                shared["applications"]["iteam_windows_transfer/frontend"]["id"] = "b" * 64
            return shared

        with self.boundaries(observe=observe):
            with self.assertRaises(admission.AdmissionError):
                self.prepare()
        self.assertFalse(self.output.exists())
        self.assertNotEqual(shared, original)
        good = snapshot()
        frozen = copy.deepcopy(good)
        with self.boundaries(observations=[good, good]):
            self.prepare()
        self.assertEqual(good, frozen)

    def test_expired_or_failed_fresh_approval_and_receipt_change_never_write_output(self):
        for code in ("APPROVAL_EXPIRED", "HUMAN_APPROVAL_MISSING", "PRODUCTION_ADMIN_BYPASS"):
            with self.subTest(code=code), self.boundaries(policy_error=code):
                with self.assertRaises(admission.ops.ReleaseError):
                    self.prepare()
            self.assertFalse(self.output.exists())
        expired = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with self.boundaries(updated_at=expired):
            with self.assertRaisesRegex(admission.AdmissionError, "APPROVAL_EXPIRED"):
                self.prepare()
        self.assertFalse(self.output.exists())

        def observe(index, proofs):
            if index:
                (proofs[0] / "hotfix-release.json").write_bytes(b"{}")
            return snapshot()

        with self.boundaries(observe=observe):
            with self.assertRaisesRegex(admission.AdmissionError, "RECEIPT_BYTES_CHANGED"):
                self.prepare()
        self.assertFalse(self.output.exists())

    def test_failed_or_overlong_native_observation_and_dependency_mutation_deny_before_output(self):
        def observe(index, proofs):
            raise RuntimeError("SECRET native failure")

        with self.boundaries(observe=observe):
            with self.assertRaises(RuntimeError):
                self.prepare()
        self.assertFalse(self.output.exists())
        with self.boundaries(), patch.object(admission.time, "monotonic", side_effect=[0, 301]):
            with self.assertRaisesRegex(admission.AdmissionError, "BOUNDED_OBSERVATION"):
                self.prepare()
        self.assertFalse(self.output.exists())
        original = Path.read_bytes

        def changed(path):
            if path.name == "hotfix_0045_release.py":
                return b"tampered dependency"
            return original(path)

        with self.boundaries() as (_, _, verify, reader, _), patch.object(Path, "read_bytes", new=changed):
            with self.assertRaisesRegex(admission.AdmissionError, "VERIFIER_IDENTITY_REQUIRED"):
                self.prepare()
        verify.assert_not_called()
        reader.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_two_equal_substituted_source_anchors_are_not_the_reviewed_baseline(self):
        cases = (
            ("applications", "iteam_windows_transfer/frontend", "id"),
            ("datastores", "postgres", "id"),
            ("core_network", "Id"),
        )
        for path in cases:
            changed = snapshot()
            change(changed, path, "0" * 64)
            with self.subTest(anchor=path):
                with self.assertRaisesRegex(admission.AdmissionError, "REVIEWED_SOURCE_ANCHORS_CHANGED"):
                    admission.validate_pair(changed, copy.deepcopy(changed))
                with self.boundaries(observations=[changed, changed]) as (_, _, _, _, policy):
                    with self.assertRaisesRegex(admission.AdmissionError, "REVIEWED_SOURCE_ANCHORS_CHANGED"):
                        self.prepare()
                policy.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_pinned_source_baseline_file_tamper_fails_before_verifier_or_native_reader(self):
        original = Path.read_bytes

        def changed(path):
            if path.name == "hotfix-0045-windows-source-baseline.json":
                return b"{}"
            return original(path)

        with self.boundaries() as (_, _, verify, reader, _), patch.object(Path, "read_bytes", new=changed):
            with self.assertRaisesRegex(admission.AdmissionError, "REVIEWED_SOURCE_BASELINE_CHANGED"):
                self.prepare()
        verify.assert_not_called()
        reader.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_existing_or_live_output_and_link_paths_are_rejected_before_io(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("unchanged")
        with self.boundaries() as (_, _, verify, reader, _):
            with self.assertRaises(admission.AdmissionError):
                self.prepare()
        verify.assert_not_called()
        reader.assert_not_called()
        self.assertEqual(marker.read_text(), "unchanged")
        for name in ("WiNdOwS", "PrIvAtE", ".GiT", "ToOlS"):
            parent = self.directory / name
            parent.mkdir()
            with self.subTest(directory=name), self.boundaries() as (_, _, verify, _, _):
                with self.assertRaises(admission.AdmissionError):
                    admission.prepare(APPROVAL_RUN, self.root, parent / "review")
            verify.assert_not_called()
        original_link = Path.is_symlink
        for linked in (self.root, self.directory):
            def is_link(path):
                return path == linked or original_link(path)
            with self.subTest(linked=linked), patch.object(Path, "is_symlink", new=is_link), self.boundaries() as (_, _, verify, _, _):
                with self.assertRaises(admission.AdmissionError):
                    admission.prepare(APPROVAL_RUN, self.root, self.directory / "linked-review")
            verify.assert_not_called()

    def test_cli_has_no_verified_json_profile_or_binding_override_and_invalid_run_is_closed(self):
        for flag in ("--verified-json", "--binding", "--profile", "--source-sha"):
            with self.subTest(flag=flag), patch.object(admission, "prepare") as prepare, \
                    redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    admission.main(["--approval-run", str(APPROVAL_RUN), "--root", str(self.root),
                                    "--output", str(self.output), flag, "claimed.json"])
            self.assertEqual(error.exception.code, 2)
            prepare.assert_not_called()
        for value in (True, 0, -1, "987654"):
            with self.subTest(run=value), self.boundaries() as (_, _, verify, _, _):
                with self.assertRaises(admission.AdmissionError):
                    admission.prepare(value, self.root, self.output)
            verify.assert_not_called()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
