"""Failure diagnostics stay allowlisted and do not change the apply contract."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import migration_apply_state as state
import migration_release_apply as apply
import release_ops as ops
from test_migration_release_apply import FakeRuntime, approval_metadata
from test_release_manifest import manifest


OPERATION = "a" * 32


class BrokenStderr(io.StringIO):
    def __init__(self, failure):
        super().__init__()
        self.failure = failure

    def write(self, text):
        if self.failure == "write":
            raise OSError("SECRET stderr write")
        return super().write(text)

    def flush(self):
        if self.failure == "flush":
            raise KeyboardInterrupt("SECRET stderr flush")
        return super().flush()


class MigrationApplyDiagnosticTests(unittest.TestCase):
    def run_case(self, scenario, *, sink=None, disabled=False):
        with tempfile.TemporaryDirectory() as directory:
            journal = state.Journal(Path(directory), OPERATION, manifest(), approval_metadata())
            runtime = FakeRuntime(journal.data["manifest"], journal)
            runtime.container_id = "SECRET container identifier"
            if scenario != "success":
                runtime.failures[("readiness", 1, "before")] = RuntimeError("SECRET primary")
            if scenario == "recovery_failure":
                runtime.failures[("target_preflight", 2, "before")] = RuntimeError("SECRET recovery")
            elif scenario == "containment_failure":
                runtime.failures[("containment", 1, "before")] = ops.ReleaseError("WRITER_BARRIER_CONTINUITY_LOST")
            elif scenario == "unknown_error":
                runtime.failures.clear()
                runtime.failures[("stop_schedulers", 1, "before")] = ops.ReleaseError("SECRET_PASSWORD=/private/env")

            stderr = sink if sink is not None else io.StringIO()
            stdout = io.StringIO()
            phases = []
            with ExitStack() as stack:
                stack.enter_context(redirect_stdout(stdout))
                stack.enter_context(redirect_stderr(stderr))
                stack.enter_context(ops.locked_state(journal.state_dir))
                if disabled:
                    stack.enter_context(patch.object(apply, "_failure_diagnostic"))
                if scenario == "unusable_journal":
                    stack.enter_context(patch.object(journal, "fail_action", side_effect=ops.ReleaseError("MIGRATION_STATE_UNUSABLE")))
                try:
                    result = apply.execute(runtime, journal, progress=phases.append)
                except apply.ApplyFailure as error:
                    result = error.result
            return {
                "result": result, "phases": phases, "calls": runtime.calls,
                "events": runtime.events, "stdout": stdout.getvalue(),
                "stderr": stderr.getvalue(),
            }

    def assert_failure_result(self, value, *, recovery=None, rollback=False, primary="MIGRATION_READINESS_FAILED"):
        self.assertEqual(value, {
            "status": "ROLLED_BACK_PRE_ACTIVATION" if rollback else "OPERATOR_RECOVERY_REQUIRED",
            "operation_id": OPERATION,
            "error_code": primary, "recovery_error_code": recovery,
            "writer_boundary": "PROVEN_CLOSED" if rollback else "UNKNOWN",
            "automatic_retry": False,
        })

    def diagnostic(self, case):
        self.assertEqual(case["stdout"], "")
        self.assertEqual(len(case["stderr"].splitlines()), 1)
        value = json.loads(case["stderr"])
        self.assertEqual(set(value), {
            "event", "version", "primary_action", "primary_error_code",
            "recovery_last_action", "recovery_error_code", "containment_result",
            "operation_status", "writer_boundary",
        })
        self.assertEqual(value["event"], "migration_apply_failure")
        self.assertEqual(value["version"], 1)
        return value

    def test_primary_action_is_distinct_from_failed_recovery_action(self):
        case = self.run_case("recovery_failure")
        self.assert_failure_result(case["result"], recovery="MIGRATION_DOWNGRADE_FAILED")
        diagnostic = self.diagnostic(case)
        self.assertEqual(diagnostic["primary_action"], "readiness")
        self.assertEqual(diagnostic["primary_error_code"], "MIGRATION_READINESS_FAILED")
        self.assertEqual(diagnostic["recovery_last_action"], "downgrade")
        self.assertEqual(diagnostic["recovery_error_code"], "MIGRATION_DOWNGRADE_FAILED")
        self.assertEqual(diagnostic["containment_result"], "returned")
        self.assertEqual(diagnostic["operation_status"], "OPERATOR_RECOVERY_REQUIRED")
        self.assertEqual(diagnostic["writer_boundary"], "UNKNOWN")

    def test_containment_failure_preserves_specific_allowlisted_error(self):
        case = self.run_case("containment_failure")
        self.assert_failure_result(case["result"], recovery="WRITER_BARRIER_CONTINUITY_LOST")
        diagnostic = self.diagnostic(case)
        self.assertEqual(diagnostic["primary_action"], "readiness")
        self.assertEqual(diagnostic["recovery_last_action"], "containment")
        self.assertEqual(diagnostic["recovery_error_code"], "WRITER_BARRIER_CONTINUITY_LOST")
        self.assertEqual(diagnostic["containment_result"], "raised")
        self.assertEqual(case["calls"]["containment"], 1)
        self.assertNotIn("downgrade", case["calls"])

    def test_unusable_journal_reports_direct_containment_without_proving_boundary(self):
        case = self.run_case("unusable_journal")
        self.assert_failure_result(case["result"])
        diagnostic = self.diagnostic(case)
        self.assertEqual(diagnostic["primary_action"], "readiness")
        self.assertEqual(diagnostic["recovery_last_action"], "containment")
        self.assertEqual(diagnostic["containment_result"], "returned")
        self.assertEqual(diagnostic["writer_boundary"], "UNKNOWN")
        self.assertNotIn("containment", case["phases"])
        self.assertEqual(case["calls"]["containment"], 1)
        self.assertNotIn("downgrade", case["calls"])

    def test_logging_and_write_or_flush_failures_preserve_results_and_execution(self):
        for scenario in ("rollback", "recovery_failure", "containment_failure", "unusable_journal"):
            baseline = self.run_case(scenario, disabled=True)
            self.assertEqual(baseline["stderr"], "")
            for failure in (None, "write", "flush"):
                with self.subTest(scenario=scenario, stderr_failure=failure):
                    case = self.run_case(scenario, sink=BrokenStderr(failure) if failure else None)
                    for key in ("result", "phases", "calls", "events", "stdout"):
                        self.assertEqual(case[key], baseline[key], key)
        self.assert_failure_result(self.run_case("rollback")["result"], rollback=True)

    def test_exception_text_and_runtime_identifiers_are_absent(self):
        case = self.run_case("unknown_error")
        self.assert_failure_result(case["result"], primary="UNEXPECTED_MIGRATION_APPLY_ERROR")
        diagnostic = self.diagnostic(case)
        self.assertEqual(diagnostic["primary_action"], "stop_schedulers")
        self.assertEqual(diagnostic["primary_error_code"], "UNEXPECTED_MIGRATION_APPLY_ERROR")
        for secret in ("SECRET", OPERATION, "container", "/private/env", "operation_id"):
            self.assertNotIn(secret, case["stderr"])

    def test_untrusted_diagnostic_values_cannot_escape_fixed_vocabulary(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            apply._failure_diagnostic(
                primary_action="SECRET /path", primary_error_code="SECRET_TOKEN",
                recovery_last_action="SECRET container", recovery_error_code="SECRET_PASSWORD",
                containment_result="SECRET", operation_status="SECRET",
            )
        diagnostic = json.loads(stderr.getvalue())
        self.assertNotIn("SECRET", stderr.getvalue())
        self.assertEqual(diagnostic["primary_action"], "unknown")
        self.assertEqual(diagnostic["primary_error_code"], "UNEXPECTED_MIGRATION_APPLY_ERROR")
        self.assertEqual(diagnostic["recovery_last_action"], "unknown")
        self.assertEqual(diagnostic["recovery_error_code"], "UNEXPECTED_MIGRATION_APPLY_ERROR")
        self.assertEqual(diagnostic["operation_status"], "UNKNOWN")
        self.assertEqual(diagnostic["writer_boundary"], "UNKNOWN")

    def test_untrusted_status_cannot_claim_proven_writer_boundary(self):
        class UntrustedStatus(str):
            pass

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            apply._failure_diagnostic(
                primary_action="readiness", primary_error_code="MIGRATION_READINESS_FAILED",
                recovery_last_action="containment", recovery_error_code=None,
                containment_result="returned",
                operation_status=UntrustedStatus("ROLLED_BACK_PRE_ACTIVATION"),
            )
        diagnostic = json.loads(stderr.getvalue())
        self.assertEqual(diagnostic["operation_status"], "UNKNOWN")
        self.assertEqual(diagnostic["writer_boundary"], "UNKNOWN")

    def test_success_emits_no_failure_diagnostic(self):
        case = self.run_case("success")
        self.assertEqual(case["result"]["status"], "PRE_ACTIVATION_READY")
        self.assertEqual(case["stderr"], "")


if __name__ == "__main__":
    unittest.main()
