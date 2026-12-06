"""Observe only existing probes; no Docker, sockets or destinations leave the fixture."""

from __future__ import annotations

import inspect
import io
import json
import sys
import unittest
from contextlib import ExitStack, redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import migration_writer_barrier as barrier
from test_migration_writer_barrier import Docker, FakeAudit

ORIGINAL_CONNECTS = barrier.WriterBarrier._connects
FIELDS = {"event", "version", "phase", "probe_ordinal", "address_family", "safe_class",
          "connected", "elapsed_ms"}
SECRET = "never-log-host-env-command-exception-secret"


class ProbeAbort(BaseException):
    pass


class BrokenStream:
    def __init__(self, *, write=False, flush=False):
        self.fail_write = write
        self.fail_flush = flush

    def write(self, value):
        if self.fail_write:
            raise ProbeAbort(SECRET)
        return len(value)

    def flush(self):
        if self.fail_flush:
            raise ProbeAbort(SECRET)


class ProbeDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.output = self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.docker = Docker()
        self.stack.enter_context(patch.object(barrier.ops, "command", side_effect=self.docker.command))
        self.stack.enter_context(patch.object(barrier, "EventAudit", FakeAudit))
        self.connects = self.stack.enter_context(patch.object(barrier.WriterBarrier, "_connects",
                                                             return_value=True))
        self.value = barrier.WriterBarrier(self.docker, "operation-diagnostic", deadline_seconds=1)

    def records(self):
        result = [json.loads(line) for line in self.output.getvalue().splitlines()]
        for record in result:
            self.assertEqual(set(record), FIELDS)
            self.assertEqual((record["event"], record["version"]), ("writer_barrier_host_probe", 1))
        return result

    def clear_output(self):
        self.output.seek(0)
        self.output.truncate(0)

    def two_bindings(self):
        self.docker.postgres["NetworkSettings"]["Ports"]["5432/tcp"] = [
            {"HostIp": "::", "HostPort": "25432"},
            {"HostIp": "0.0.0.0", "HostPort": "25432"},
        ]

    def stopped(self):
        self.value.capture()
        self.value.stop_schedulers()
        self.value.drain_workers()
        self.value.stop_writers()

    def test_original_connects_source_and_socket_contract_are_unchanged(self):
        expected = (
            "    @staticmethod\n"
            "    def _connects(host: str, port: int) -> bool:\n"
            "        try:\n"
            "            with socket.create_connection((host, port), timeout=1):\n"
            "                return True\n"
            "        except OSError:\n"
            "            return False\n"
        )
        self.assertEqual(inspect.getsource(ORIGINAL_CONNECTS), expected)
        connection = MagicMock()
        with patch.object(barrier.socket, "create_connection", return_value=connection) as network:
            self.assertIs(ORIGINAL_CONNECTS("127.0.0.1", 25432), True)
            network.assert_called_once_with(("127.0.0.1", 25432), timeout=1)
            connection.__enter__.assert_called_once_with()
            connection.__exit__.assert_called_once()
        with patch.object(barrier.socket, "create_connection", side_effect=OSError(SECRET)) as network:
            self.assertIs(ORIGINAL_CONNECTS("::1", 25432), False)
            network.assert_called_once_with(("::1", 25432), timeout=1)

    def test_capture_false_preserves_guard_short_circuit_and_exact_call_arguments(self):
        self.two_bindings()
        self.connects.side_effect = [False, True]
        with self.assertRaisesRegex(barrier.ops.ReleaseError, "WRITER_BARRIER_HOST_PROBE_FAILED"):
            self.value.capture()
        self.connects.assert_called_once_with("127.0.0.1", 25432)
        self.assertEqual(self.value._phase, "new")
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["phase"], records[0]["probe_ordinal"],
                          records[0]["address_family"], records[0]["safe_class"], records[0]["connected"]),
                         ("baseline", 1, "ipv4", "loopback", False))

    def test_capture_order_and_ordinals_match_only_called_existing_probes(self):
        self.two_bindings()
        self.connects.side_effect = [True, False]
        with self.assertRaisesRegex(barrier.ops.ReleaseError, "WRITER_BARRIER_HOST_PROBE_FAILED"):
            self.value.capture()
        self.assertEqual(self.connects.call_args_list,
                         [call("127.0.0.1", 25432), call("::1", 25432)])
        self.assertEqual([(r["probe_ordinal"], r["connected"]) for r in self.records()],
                         [(1, True), (2, False)])

    def test_fenced_true_preserves_guard_and_intentionally_unsorted_short_circuit(self):
        self.stopped()
        self.docker.postgres["NetworkSettings"]["Networks"] = {}
        self.value._host_probes = [("::1", 61999), ("127.0.0.1", 25432)]
        self.connects.reset_mock()
        self.connects.side_effect = [True, False]
        self.clear_output()
        with self.assertRaisesRegex(barrier.ops.ReleaseError, "WRITER_BARRIER_HOST_PROBE_FAILED"):
            self.value._fence_checks()
        self.connects.assert_called_once_with("::1", 61999)
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["phase"], records[0]["probe_ordinal"],
                          records[0]["address_family"], records[0]["connected"]),
                         ("fenced", 1, "ipv6", True))

    def test_fenced_success_preserves_unsorted_order_and_no_deadline_clock_calls(self):
        self.stopped()
        self.docker.postgres["NetworkSettings"]["Networks"] = {}
        self.value._host_probes = [("::1", 61999), ("127.0.0.1", 25432)]
        self.connects.reset_mock()
        self.connects.side_effect = [False, False]
        self.clear_output()
        with patch.object(barrier.time, "monotonic", side_effect=AssertionError("deadline clock")), \
                patch.object(barrier.time, "perf_counter_ns", side_effect=[0, 5_000_000, 8_000_000, 13_000_000]):
            result = self.value._fence_checks()
        self.assertEqual(set(result), barrier.ops.ALL)
        self.assertEqual(self.connects.call_args_list,
                         [call("::1", 61999), call("127.0.0.1", 25432)])
        self.assertEqual([(r["probe_ordinal"], r["address_family"], r["connected"], r["elapsed_ms"])
                          for r in self.records()], [(1, "ipv6", False, 5), (2, "ipv4", False, 5)])

    def test_redaction_uses_only_closed_address_classification_and_never_exception_text(self):
        self.value.operation_id = SECRET
        self.value.postgres_id = "a" * 64
        self.connects.side_effect = ProbeAbort(SECRET)
        with self.assertRaises(ProbeAbort):
            self.value._observed_connects("baseline", 1, (SECRET + ".example", 61999))
        text = self.output.getvalue()
        for forbidden in (SECRET, ".example", "61999", "a" * 64, "must-not-persist", "ProbeAbort"):
            self.assertNotIn(forbidden, text)
        record = self.records()[0]
        self.assertEqual((record["address_family"], record["safe_class"], record["connected"]),
                         ("nonliteral", "nonliteral", None))
        self.assertNotIn("errno", record)

    def test_classification_is_pure_and_does_not_make_additional_network_calls(self):
        probes = [("127.0.0.1", "ipv4", "loopback"), ("::1", "ipv6", "loopback"),
                  ("10.0.0.1", "ipv4", "private"), ("fe80::1", "ipv6", "link_local")]
        for ordinal, (host, family, safe_class) in enumerate(probes, 1):
            self.value._observed_connects("baseline", ordinal, (host, 61999))
        self.assertEqual(self.connects.call_args_list, [call(p[0], 61999) for p in probes])
        self.assertEqual([(r["address_family"], r["safe_class"]) for r in self.records()],
                         [(p[1], p[2]) for p in probes])

    def failure(self, name):
        if name == "clock":
            return patch.object(barrier.time, "perf_counter_ns", side_effect=ProbeAbort(SECRET))
        if name == "serialize":
            return patch.object(barrier.json, "dumps", side_effect=ProbeAbort(SECRET))
        if name == "write":
            return patch.object(barrier.sys, "stderr", BrokenStream(write=True))
        if name == "flush":
            return patch.object(barrier.sys, "stderr", BrokenStream(flush=True))
        return patch.object(barrier, "_probe_diagnostic", side_effect=ProbeAbort(SECRET))

    def test_diagnostic_clock_serialize_write_flush_failures_preserve_actual_result(self):
        for location in ("clock", "serialize", "write", "flush", "observer"):
            for result in (True, False):
                with self.subTest(location=location, connected=result):
                    self.connects.reset_mock()
                    self.connects.return_value = result
                    with self.failure(location):
                        self.assertIs(self.value._observed_connects("baseline", 1, ("::1", 61999)), result)
                    self.connects.assert_called_once_with("::1", 61999)

    def test_diagnostic_failures_cannot_mask_the_original_base_exception(self):
        original = ProbeAbort(SECRET)
        self.connects.side_effect = original
        for location in ("clock", "serialize", "write", "flush", "observer"):
            with self.subTest(location=location):
                self.connects.reset_mock()
                with self.failure(location):
                    with self.assertRaises(ProbeAbort) as caught:
                        self.value._observed_connects("fenced", 2, ("::1", 61999))
                self.assertIs(caught.exception, original)
                self.connects.assert_called_once_with("::1", 61999)


if __name__ == "__main__":
    unittest.main()
