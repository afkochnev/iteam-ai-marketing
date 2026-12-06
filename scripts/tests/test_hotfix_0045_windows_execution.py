"""Pure controller fault injection; no native, database, network or live adapter."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotfix_0045_windows_execution as execution


NOW = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
OWNER_HASH = "a" * 64


def authorization():
    return {
        "status": "AUTHORIZED", "operation_id": "0045-hotfix-" + "1" * 32,
        "source_release_sha": execution.SOURCE_SHA, "release_sha": execution.TARGET_SHA,
        "schema": execution.SCHEMA, "package_sha256": "b" * 64,
        "plan_sha256": "c" * 64, "owner_sha256": OWNER_HASH,
        "approval_receipt_sha256": "sha256:" + "d" * 64,
        "approval_run_id": 987654, "valid_until_utc": (NOW + timedelta(minutes=45)).isoformat(),
        "emergency_containment_seconds": 600,
    }


class Clock:
    def __init__(self):
        self.value = NOW

    def __call__(self):
        return self.value


class Backend:
    """Fixtures only enter through the programmatic unit-test boundary."""
    def __init__(self, clock):
        self.clock = clock
        self.auth = authorization()
        self.calls = []
        self.authorizations = 0
        self.steps = 0
        self.fail_step = None
        self.fail_authorization = None
        self.change_binding_at = None
        self.expire_after_step = None
        self.alter_proof = None
        self.emergency_value = None

    def authorize(self):
        self.calls.append("authorize")
        self.authorizations += 1
        if self.authorizations == self.fail_authorization:
            raise execution.ExecutionError("OFFICIAL_GATE_UNAVAILABLE")
        result = copy.deepcopy(self.auth)
        if self.authorizations == self.change_binding_at:
            result["package_sha256"] = "e" * 64
        return result

    def _step(self, phase):
        self.calls.append(phase)
        index = self.steps
        self.steps += 1
        if index == self.fail_step:
            raise execution.ExecutionError("INJECTED_PHASE_FAILURE")
        evidence = {key: "f" * 64 if value is execution.HASH_RE else value
                    for key, value in execution.PHASE_EVIDENCE[phase].items()}
        result = execution.phase_proof(self.auth, phase, evidence)
        if self.alter_proof is not None:
            self.alter_proof(phase, result)
        if index == self.expire_after_step:
            self.clock.value = NOW + timedelta(hours=2)
        return result

    def __getattr__(self, name):
        if name in execution.PHASE_EVIDENCE and not name.startswith("fence_"):
            return lambda: self._step(name)
        raise AttributeError(name)

    def fence(self, enabled):
        assert type(enabled) is bool
        return self._step("fence_on" if enabled else "fence_off")

    def emergency(self, reason):
        self.calls.append("emergency")
        self.emergency_reason = reason
        if isinstance(self.emergency_value, BaseException):
            raise self.emergency_value
        if self.emergency_value is not None:
            return copy.deepcopy(self.emergency_value)
        return {"status": "CONTAINED", "binding_sha256": execution.digest(self.auth),
                "emergency_containment_seconds": 600, "errors": [],
                **dict.fromkeys(execution.EMERGENCY_FLAGS, True)}


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.clock = Clock()
        self.backend = Backend(self.clock)
        self.journal = self.root / "operation.json"
        self.lock = self.root / "execution.lock"

    def controller(self, backend=None, *, journal=None):
        return execution.Controller(backend or self.backend, journal or self.journal,
                                    self.lock, OWNER_HASH, now=self.clock)

    def test_exact_order_requires_fresh_authorization_before_each_mutation(self):
        result = self.controller().execute()
        self.assertEqual("READY", result["status"])
        expected = ["authorize"]
        for phase, mutation in execution.STEPS:
            if mutation:
                expected.append("authorize")
            expected.append(phase)
        self.assertEqual(expected, self.backend.calls)
        self.assertEqual(12, result["applications"])
        self.assertFalse(self.lock.exists())
        journal = json.loads(self.journal.read_bytes())
        self.assertEqual("READY", journal["phase"])
        self.assertTrue(journal["mutation_started"])
        self.assertEqual(hashlib.sha256(self.journal.read_bytes()).hexdigest(), result["journal_sha256"])

    def test_every_cutpoint_stops_and_never_automatically_retries(self):
        for cutpoint in range(len(execution.STEPS)):
            with self.subTest(cutpoint=cutpoint):
                clock = Clock()
                backend = Backend(clock)
                backend.fail_step = cutpoint
                journal = self.root / f"cut-{cutpoint}.json"
                result = execution.Controller(backend, journal, self.lock, OWNER_HASH, now=clock).execute()
                self.assertEqual("BLOCKED", result["status"])
                self.assertEqual(cutpoint != 0, result["mutation_started"])
                self.assertEqual(1 if cutpoint else 0, backend.calls.count("emergency"))
                self.assertEqual(cutpoint + 1, backend.steps)
                self.assertFalse(result["automatic_retry_performed"])
                self.assertFalse(result["automatic_rollback_performed"])

    def test_preflight_invalid_proof_never_calls_runtime_mutation_or_emergency(self):
        self.backend.alter_proof = lambda phase, proof: proof.update(status=True)
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertFalse(result["mutation_started"])
        self.assertEqual(["authorize", "preflight"], self.backend.calls)

    def test_authorization_failure_before_first_mutation_has_no_emergency(self):
        self.backend.fail_authorization = 2
        result = self.controller().execute()
        self.assertEqual("OFFICIAL_GATE_UNAVAILABLE", result["code"])
        self.assertFalse(result["mutation_started"])
        self.assertNotIn("close_barrier", self.backend.calls)
        self.assertNotIn("emergency", self.backend.calls)

    def test_authorization_failure_after_mutation_enters_containment(self):
        self.backend.fail_authorization = 3
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertEqual("CONTAINED", result["emergency"]["status"])
        self.assertEqual(["authorize", "preflight", "authorize", "close_barrier",
                          "authorize", "emergency"], self.backend.calls)

    def test_expiry_after_side_effect_cannot_block_already_approved_emergency(self):
        self.backend.expire_after_step = 1
        result = self.controller().execute()
        self.assertEqual("APPROVAL_EXPIRED_OR_INVALID", result["code"])
        self.assertEqual("CONTAINED", result["emergency"]["status"])
        self.assertEqual("emergency", self.backend.calls[-1])
        self.assertEqual(2, self.backend.authorizations)
        self.assertNotIn("disable_task", self.backend.calls)

    def test_initial_expired_approval_has_no_journal_or_mutation(self):
        self.backend.auth["valid_until_utc"] = NOW.isoformat()
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertEqual(["authorize"], self.backend.calls)
        self.assertFalse(self.journal.exists())

    def test_changed_authorized_binding_is_denied_before_next_mutation(self):
        self.backend.change_binding_at = 3
        result = self.controller().execute()
        self.assertEqual("AUTHORIZATION_BINDING_CHANGED", result["code"])
        self.assertNotIn("disable_task", self.backend.calls)
        self.assertEqual("CONTAINED", result["emergency"]["status"])

    def test_boolean_cannot_stand_in_for_integer_proof(self):
        def alter(phase, proof):
            if phase == "preflight":
                proof["evidence"]["applications"] = True
        self.backend.alter_proof = alter
        result = self.controller().execute()
        self.assertEqual("PHASE_EVIDENCE_INVALID", result["code"])
        self.assertFalse(result["mutation_started"])

    def test_missing_extra_or_wrong_phase_proof_is_rejected(self):
        for alteration in (lambda p: p.pop("evidence"),
                           lambda p: p.update(extra=True),
                           lambda p: p.update(phase="mark_ready"),
                           lambda p: p.update(binding_sha256="0" * 64),
                           lambda p: p["evidence"].update(extra=True)):
            with self.subTest(alteration=alteration):
                clock = Clock()
                backend = Backend(clock)
                backend.alter_proof = lambda phase, proof: alteration(proof)
                result = execution.Controller(backend, self.root / f"proof-{id(alteration)}.json",
                                              self.lock, OWNER_HASH, now=clock).execute()
                self.assertEqual("BLOCKED", result["status"])
                self.assertFalse(result["mutation_started"])

    def test_partial_emergency_is_preserved_and_cannot_become_ready(self):
        self.backend.fail_step = 1
        partial = self.backend.emergency("setup")
        self.backend.calls.clear()
        partial.update(status="PARTIAL_REVIEW_REQUIRED", applications_stopped=False,
                       errors=["OWNED_APPLICATION_STOP_FAILED"])
        self.backend.emergency_value = partial
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertEqual("PARTIAL_REVIEW_REQUIRED", result["emergency"]["status"])
        self.assertFalse(result["emergency"]["applications_stopped"])

    def test_unproven_emergency_does_not_claim_containment(self):
        for value in (True, {"status": "CONTAINED"}, RuntimeError("private value")):
            with self.subTest(value=type(value)):
                clock = Clock()
                backend = Backend(clock)
                backend.fail_step = 1
                backend.emergency_value = value
                result = execution.Controller(backend, self.root / f"emergency-{type(value).__name__}.json",
                                              self.lock, OWNER_HASH, now=clock).execute()
                self.assertEqual({"status": "UNCONFIRMED_REVIEW_REQUIRED"}, result["emergency"])

    def test_existing_journal_is_never_overwritten(self):
        self.journal.write_bytes(b"old operation\n")
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertEqual(b"old operation\n", self.journal.read_bytes())
        self.assertNotIn("preflight", self.backend.calls)

    def test_existing_host_lock_is_never_removed(self):
        self.lock.write_bytes(b"other operation\n")
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertEqual(b"other operation\n", self.lock.read_bytes())
        self.assertFalse(self.journal.exists())

    def test_same_operation_cannot_be_repeated(self):
        first = self.controller().execute()
        second = self.controller().execute()
        self.assertEqual("READY", first["status"])
        self.assertEqual("BLOCKED", second["status"])
        self.assertEqual(1, self.backend.calls.count("mark_ready"))

    def test_unknown_exception_values_are_not_recorded(self):
        self.backend.preflight = lambda: (_ for _ in ()).throw(RuntimeError("secret://private"))
        result = self.controller().execute()
        self.assertEqual("EXECUTION_FAILED_REVIEW_REQUIRED", result["code"])
        self.assertNotIn("secret", self.journal.read_text())

    def test_no_migration_rollback_replay_or_purge_step_exists(self):
        phases = {name for name, _ in execution.STEPS}
        self.assertFalse(phases & {"migrate", "rollback", "replay", "purge", "restore_source"})
        sequence = [name for name, _ in execution.STEPS]
        self.assertLess(sequence.index("prepare_activation"), sequence.index("fence_off"))
        self.assertLess(sequence.index("fence_off"), sequence.index("start_ordered"))


class ValidationTests(unittest.TestCase):
    def test_authorization_exact_types_identity_and_fields(self):
        cases = (("approval_run_id", True), ("emergency_containment_seconds", True),
                 ("emergency_containment_seconds", 601), ("release_sha", execution.SOURCE_SHA),
                 ("schema", "20261202_0042"), ("approval_receipt_sha256", "d" * 64),
                 ("valid_until_utc", "2026-12-06T22:30:00"), ("operation_id", "arbitrary"))
        for field, value in cases:
            with self.subTest(field=field):
                auth = authorization()
                auth[field] = value
                with self.assertRaises(execution.ExecutionError):
                    execution.validate_authorization(auth, OWNER_HASH, NOW)
        extra = authorization()
        extra["fixture"] = True
        with self.assertRaises(execution.ExecutionError):
            execution.validate_authorization(extra, OWNER_HASH, NOW)

    def test_fake_contained_proof_with_failed_flag_is_rejected(self):
        backend = Backend(Clock())
        proof = backend.emergency("setup")
        proof["database_read_only"] = False
        with self.assertRaises(execution.ExecutionError):
            execution.validate_emergency(proof, backend.auth)

    def test_review_file_validation_does_not_allow_parent_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with self.assertRaises(execution.ExecutionError):
                execution.validate_package_files(root, {"package_files": {"../outside": "a" * 64}})

    def test_package_fingerprint_requires_exact_file_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "example.py").write_bytes(b"safe\n")
            files = {"example.py": hashlib.sha256(b"safe\n").hexdigest()}
            expected = execution.digest({"version": 1, "files": files})
            self.assertEqual(expected, execution.validate_package_files(root, {"package_files": files}))
            (root / "example.py").write_bytes(b"changed\n")
            with self.assertRaises(execution.ExecutionError):
                execution.validate_package_files(root, {"package_files": files})

    def test_cli_has_no_fixture_or_plugin_authority(self):
        with patch.object(execution, "prepare_review", return_value={"status": "READY_FOR_REVIEW"}) as review:
            with patch("builtins.print"):
                self.assertEqual(0, execution.main(["prepare-review", "--root", "root", "--package", "package",
                                                    "--plan", "plan", "--output", "output"]))
            review.assert_called_once()
        for flag in ("--fixture", "--backend", "--verified-json", "--skip-verification"):
            with self.subTest(flag=flag), patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    execution.main(["execute", flag, "value"])


class SharedHostLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.directory = self.root / "private/hotfix-0045-execution"
        self.directory.mkdir(parents=True)
        self.lock = self.directory / "execution.lock"
        self.clock = Clock()
        self.backend = Backend(self.clock)
        self.backend.root = self.root

    def controller(self, *, lock=None):
        return execution.Controller(self.backend, self.directory / "operation.json",
                                    lock or self.lock, OWNER_HASH, now=self.clock)

    def test_controller_and_standalone_startup_share_one_fixed_lock(self):
        with execution.host_lock(self.root) as path:
            self.assertEqual(self.lock, path)
            self.assertTrue(self.lock.is_file())
            old = self.lock.read_bytes()
            result = self.controller().execute()
            self.assertEqual("BLOCKED", result["status"])
            self.assertFalse(result["mutation_started"])
            self.assertNotIn("preflight", self.backend.calls)
            self.assertEqual(old, self.lock.read_bytes())
        self.assertFalse(self.lock.exists())

    def test_controller_holds_shared_lock_through_emergency(self):
        self.backend.fail_step = 1
        original = self.backend.emergency
        def emergency(reason):
            self.assertTrue(self.lock.is_file())
            with self.assertRaises(execution.ExecutionError):
                with execution.host_lock(self.root):
                    self.fail("concurrent lifecycle startup acquired the host lock")
            return original(reason)
        self.backend.emergency = emergency
        result = self.controller().execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertEqual("CONTAINED", result["emergency"]["status"])
        self.assertFalse(self.lock.exists())

    def test_production_root_cannot_select_an_alternate_lifecycle_lock(self):
        result = self.controller(lock=self.root / "alternate.lock").execute()
        self.assertEqual("BLOCKED", result["status"])
        self.assertFalse(result["mutation_started"])
        self.assertNotIn("preflight", self.backend.calls)
        self.assertFalse(self.lock.exists())

    def test_stale_lock_is_preserved_and_no_startup_authority_is_inferred(self):
        self.lock.write_bytes(b"stale operation requires review\n")
        with self.assertRaises(execution.ExecutionError):
            with execution.host_lock(self.root):
                self.fail("stale lock was accepted")
        self.assertEqual(b"stale operation requires review\n", self.lock.read_bytes())

    def test_missing_operation_directory_is_not_implicitly_created(self):
        missing_root = self.root / "other-installation"
        missing_root.mkdir()
        with self.assertRaises(execution.ExecutionError):
            with execution.host_lock(missing_root):
                self.fail("missing operation directory was accepted")
        self.assertFalse((missing_root / "private").exists())


if __name__ == "__main__":
    unittest.main()
