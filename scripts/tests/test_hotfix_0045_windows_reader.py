"""Focused Windows-reader contracts. Every native subprocess is mocked."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotfix_0045_windows_reader as reader

PINS = {name: "a" * 64 for name in reader.SOURCE_FILES}
REFS = {part: "ghcr.io/afkochnev/iteam-ai-marketing-" + part + "@sha256:" + digit * 64
        for part, digit in (("backend", "1"), ("frontend", "2"))}
SECRET = "DO_NOT_EXPOSE_PASSWORD_OR_RAW_EXCEPTION"
PUB_ID = "00000000-0000-0000-0000-000000000001"
RUN_ID = "00000000-0000-0000-0000-000000000002"


class NativeFixture:
    def __init__(self):
        self.calls = []
        self.rows = {}
        index = 1
        for project, services in reader.PROJECTS.items():
            for service in sorted(services):
                identity = format(index, "064x")
                index += 1
                component = "frontend" if service == "frontend" else "backend"
                environment = ["AI_AUTOMATION_ENABLED=false", "BUILD_SHA=" + reader.SOURCE]
                if service == "backend":
                    environment += ["DATABASE_URL=postgresql+asyncpg://iteam:" + SECRET + "@postgres:5432/iteam",
                                    "REDIS_URL=redis://:" + SECRET + "@redis:6379/0"]
                if service in {"publication_worker", "publication_control_worker", "publication_scheduler"}:
                    environment += ["PUBLICATION_AUTO_DISPATCH_MAX_LATENESS_SECONDS=3600"]
                self.rows[identity] = {
                    "Id": identity, "Image": reader.SOURCE_IMAGES[component],
                    "Config": {"Labels": {"com.docker.compose.project": project,
                                         "com.docker.compose.service": service},
                               "Env": environment, "Cmd": ["python", "-m", "worker"]},
                    "State": {"Running": True, "StartedAt": "2026-12-06T00:00:00Z"},
                    "Mounts": [], "NetworkSettings": {"Networks": {reader.NETWORK: {}}},
                    "HostConfig": {"RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}},
                }
        self.publication = {"id": PUB_ID, "status": "FAILED", "private_payload": SECRET}
        self.run = {"id": RUN_ID, "status": "QUEUED", "private_payload": SECRET}
        self.plan = {
            "database": "iteam", "database_user": "iteam",
            "publication_exception_row_hashes": {PUB_ID: reader.row_hash(self.publication)},
            "historical_cancelled_queued_run_hashes": {RUN_ID: reader.row_hash(self.run)},
        }
        self.binding = {"release_sha": reader.SOURCE,
                        "components": {key: {"local_image_id": value}
                                       for key, value in reader.SOURCE_IMAGES.items()}}
        self.ready = {"build_sha": reader.SOURCE, "admission_mode": "active",
                      "admission_protocol": 1, "business_ready": True, "schema": "ok"}
        self.queue = {
            "status": "PASS", "queues": {key: {"count": 0, "sha256": "a" * 64}
                                        for key in reader.QUEUE_NAMES},
            "unacked": [], "unknown_nonempty_lists": [], "historical_consumer": False,
            "observations": [],
            "discovery": {"scan_calls": 1, "returned_keys": 0, "unique_keys": 0,
                          "duplicate_keys": 0, "type_pipeline_batches": 0,
                          "metadata_pipeline_batches": 0, "max_unique_keys": 100000,
                          "cursor_complete": True, "elapsed_seconds": 0.01},
        }

    def raw(self, service):
        return next(value for value in self.rows.values()
                    if value["Config"]["Labels"]["com.docker.compose.service"] == service)

    def image(self, reference):
        component = next((key for key, value in REFS.items() if value == reference), None)
        target = component is not None
        if not target:
            component = next(key for key, value in reader.SOURCE_IMAGES.items() if value == reference)
        sha = reader.TARGET if target else reader.SOURCE
        identity = "sha256:" + ("c" if component == "backend" else "d") * 64 if target else reference
        return [{"Id": identity, "RepoDigests": [reference] if target else [],
                 "Os": "linux", "Architecture": "amd64",
                 "Config": {"Env": ["BUILD_SHA=" + sha] if component == "backend" else ["PATH=/usr/bin"],
                            "Labels": {"org.opencontainers.image.revision": sha,
                                       "org.opencontainers.image.source": reader.REPOSITORY}}}]

    def native(self, arguments, **options):
        self.calls.append((copy.deepcopy(arguments), copy.deepcopy(options)))
        if arguments[0] == "powershell.exe":
            if arguments != ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle",
                             "Hidden", "-Command", reader.TASK_READER]:
                raise AssertionError("Unexpected task command")
            value = {"state": "Ready", "xml_sha256": "b" * 64}
        else:
            if arguments[:3] != ["docker", "--context", "desktop-linux"]:
                raise AssertionError("Unexpected native command")
            action = arguments[3:]
            if action == ["context", "inspect", "desktop-linux"]:
                value = [{"Name": "desktop-linux",
                          "Endpoints": {"docker": {"Host": "npipe:////./pipe/dockerDesktopLinuxEngine"}}}]
            elif action[:2] == ["ps", "-aq"]:
                if len(action) != 5 or action[2:4] != ["--no-trunc", "--filter"]:
                    raise AssertionError("Unexpected inventory command")
                project = action[4].removeprefix("label=com.docker.compose.project=")
                if project not in reader.PROJECTS:
                    raise AssertionError("Unexpected project")
                data = "\n".join(key for key, row in self.rows.items()
                                 if row["Config"]["Labels"]["com.docker.compose.project"] == project).encode()
                return subprocess.CompletedProcess(arguments, 0, data, b"")
            elif action[0] == "inspect":
                value = [self.rows[key] for key in action[1:]]
            elif action == ["network", "inspect", reader.NETWORK]:
                value = [{"Id": "e" * 64, "Name": reader.NETWORK, "Internal": True,
                          "Driver": "bridge", "Options": {}, "Labels": {},
                          "Containers": {key: {} for key in self.rows}}]
            elif action[:2] == ["image", "inspect"] and len(action) == 3:
                value = self.image(action[2])
            elif action[:2] == ["exec", "-i"]:
                payload = options.get("input")
                if action[2] == self.raw("postgres")["Id"] and action[3:] == [
                    "psql", "-X", "-qAt", "--no-password", "-v", "ON_ERROR_STOP=1",
                    "--username", "iteam", "--dbname", "iteam"]:
                    if not payload.startswith(b"BEGIN READ ONLY;") or not payload.endswith(b"ROLLBACK;\n"):
                        raise AssertionError("Transaction must remain read-only")
                    value = {"schema": reader.SCHEMA, "database_read_only": "off",
                             "counts": {key: 0 for key in reader.COUNT_FIELDS},
                             "publication_rows": [self.publication], "historical_rows": [self.run]}
                elif action[2] == self.raw("backend")["Id"] and action[3:] == ["python", "-B", "-"]:
                    if payload == reader.READY_READER.encode():
                        value = self.ready
                    elif payload == reader.QUEUE_OBSERVER.encode():
                        value = self.queue
                    else:
                        raise AssertionError("Unexpected Python payload")
                else:
                    raise AssertionError("Unexpected exec target")
            else:
                raise AssertionError("Mutation or unrecognised native command")
        return subprocess.CompletedProcess(arguments, 0, json.dumps(value).encode(), b"")


class WindowsReaderTests(unittest.TestCase):
    def setUp(self):
        self.blocker = patch.object(reader.subprocess, "run",
                                    side_effect=AssertionError("Unmocked native read"))
        self.native = self.blocker.start()
        self.addCleanup(self.blocker.stop)

    def new_reader(self):
        value = reader.WindowsReader(".", expected_source_hashes=PINS)
        value.deadline = time.monotonic() + 300
        return value

    @contextmanager
    def fixture(self, native=None):
        native = native or NativeFixture()
        subject = self.new_reader()
        def source(relative):
            if relative == "windows/0045-plan.json":
                return json.dumps(native.plan).encode()
            if relative == "windows/release-binding.json":
                return json.dumps(native.binding).encode()
            raise AssertionError("Unexpected source read")
        with (patch.object(subject, "_files", return_value=dict(PINS)),
              patch.object(subject, "_file_bytes", side_effect=source),
              patch.object(reader.os, "name", "nt"),
              patch.dict(os.environ, {"DOCKER_HOST": ""}),
              patch.object(reader.subprocess, "run", side_effect=native.native)):
            yield subject, native

    def test_complete_native_path_has_fixed_read_routes_and_no_lifecycle(self):
        with self.fixture() as (subject, transport):
            result = subject.observe(REFS)
        self.assertEqual(len(result["applications"]), 12)
        self.assertEqual(set(result["datastores"]), {"postgres", "redis"})
        self.assertEqual(result["schema"], reader.SCHEMA)
        self.assertFalse(result["ready"]["database_read_only"])
        self.assertIsNone(result["target_images"]["frontend"]["build_sha"])
        self.assertEqual(result["business"]["publication_exception_hashes"],
                         transport.plan["publication_exception_row_hashes"])
        self.assertEqual(result["source_file_hashes"], PINS)
        self.assertEqual(len(transport.calls), 35)
        for arguments, options in transport.calls:
            self.assertGreater(options["timeout"], 0)
            self.assertLessEqual(options["timeout"], 45)
            self.assertIs(options["check"], False)
            self.assertNotIn(SECRET, repr(arguments))
            if arguments[0] == "docker":
                if arguments[3] == "ps":
                    self.assertEqual(arguments[4:7], ["-aq", "--no-trunc", "--filter"])
                self.assertNotIn(arguments[3], {"run", "pull", "start", "stop", "restart",
                                               "rm", "compose", "build", "create", "update"})
        self.assertNotIn(SECRET, json.dumps(result))

    def test_sql_is_bounded_readonly_and_keeps_exception_rows_private(self):
        with self.fixture() as (subject, transport):
            result = subject.observe(REFS)
        queries = [options["input"].decode() for args, options in transport.calls if "psql" in args]
        self.assertEqual(len(queries), 1)
        sql = queries[0]
        self.assertTrue(sql.startswith("BEGIN READ ONLY;\n"))
        self.assertTrue(sql.endswith("ROLLBACK;\n"))
        self.assertIn("SET LOCAL statement_timeout='5000ms';", sql)
        self.assertIn("SET LOCAL lock_timeout='1000ms';", sql)
        self.assertIn("current_setting('default_transaction_read_only')", sql)
        self.assertNotRegex(sql, r"\b(INSERT|UPDATE|DELETE|ALTER|DROP|TRUNCATE|CREATE|GRANT)\b")
        self.assertNotIn("publication_rows", result["business"])
        self.assertNotIn("historical_rows", result["business"])
        self.assertNotIn(SECRET, repr(result))

    def test_sql_rejects_identifier_uuid_or_hash_injection_before_native_call(self):
        fixture = NativeFixture()
        cases = [
            ("database", "iteam;DROP DATABASE x"), ("database_user", "iteam --"),
            ("database", "a/b"), ("database_user", None),
            ("publication_exception_row_hashes", {"x' OR true--": "a" * 64}),
            ("historical_cancelled_queued_run_hashes", {RUN_ID: "';DROP"}),
        ]
        for key, bad in cases:
            plan = copy.deepcopy(fixture.plan)
            plan[key] = bad
            with self.subTest(key=key, bad=bad), self.assertRaises(reader.WindowsReadError):
                self.new_reader()._database({"id": "1" * 64}, plan)
        self.native.assert_not_called()

    def test_strict_json_rejects_duplicate_nan_bad_shape_and_limits(self):
        for raw in ('{"x":1,"x":2}', "NaN", "Infinity", "", "{", None, 1):
            with self.subTest(raw=raw), self.assertRaises(reader.WindowsReadError):
                reader.parse(raw)
        with patch.object(reader, "MAX_BYTES", 8), self.assertRaisesRegex(
                reader.WindowsReadError, "READ_BOUND"):
            reader.parse(b" " * 9)
        self.native.assert_not_called()

    def test_native_error_and_stderr_never_expose_secret_or_argv(self):
        subject = self.new_reader()
        self.native.side_effect = RuntimeError(SECRET)
        with self.assertRaisesRegex(reader.WindowsReadError, "^HOTFIX_WINDOWS_NATIVE_READ_FAILED$") as caught:
            subject._run(["docker", "inspect", SECRET])
        self.assertNotIn(SECRET, str(caught.exception))
        self.native.side_effect = None
        self.native.return_value = subprocess.CompletedProcess(["docker"], 1, SECRET.encode(), SECRET.encode())
        with self.assertRaisesRegex(reader.WindowsReadError, "^HOTFIX_WINDOWS_NATIVE_READ_FAILED$"):
            subject._run(["docker", "inspect", "known"])

    def test_mandatory_source_pins_reject_none_missing_extra_bool_or_bad_hash(self):
        bad = [None, {}, {**PINS, "private/owner.json": "a" * 64},
               {**PINS, next(iter(PINS)): True}, {**PINS, next(iter(PINS)): "wrong"}]
        for pins in bad:
            with self.subTest(pins=pins), self.assertRaisesRegex(reader.WindowsReadError, "SOURCE_HASH_PINS_REQUIRED"):
                reader.WindowsReader(".", expected_source_hashes=pins)
        self.native.assert_not_called()

    def test_source_file_drift_fails_before_context_or_sql(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            pins = {}
            for name in reader.SOURCE_FILES:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"approved source")
                pins[name] = hashlib.sha256(b"approved source").hexdigest()
            (root / "windows/0045-plan.json").write_bytes(b"changed")
            subject = reader.WindowsReader(root, expected_source_hashes=pins)
            with patch.object(subject, "_context") as context, self.assertRaisesRegex(
                    reader.WindowsReadError, "SOURCE_FILES_CHANGED"):
                subject.observe(REFS)
            context.assert_not_called()
        self.native.assert_not_called()

    def test_remote_context_and_host_override_fail_closed(self):
        subject = self.new_reader()
        remote = [{"Name": "desktop-linux", "Endpoints": {"docker": {"Host": "tcp://remote:2376"}}}]
        with (patch.object(reader.os, "name", "nt"),
              patch.dict(os.environ, {"DOCKER_HOST": ""}),
              patch.object(subject, "_docker", return_value=json.dumps(remote).encode()),
              self.assertRaisesRegex(reader.WindowsReadError, "LOCAL_NPIPE_REQUIRED")):
            subject._context()
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://remote:2376"}), self.assertRaisesRegex(
                reader.WindowsReadError, "LOCAL_CONTEXT_REQUIRED"):
            subject._docker("ps", "-aq")
        self.native.assert_not_called()

    def test_task_read_exposes_only_fixed_fields_and_has_no_mutation(self):
        subject = self.new_reader()
        self.native.side_effect = None
        self.native.return_value = subprocess.CompletedProcess([], 0, json.dumps(
            {"state": "Ready", "xml_sha256": "b" * 64}).encode(), b"")
        self.assertEqual(subject._task(), {"state": "Ready", "xml_sha256": "b" * 64})
        command = self.native.call_args.args[0]
        self.assertEqual(command[-1], reader.TASK_READER)
        self.assertIn("Get-ScheduledTask", reader.TASK_READER)
        self.assertIn("Export-ScheduledTask", reader.TASK_READER)
        self.assertNotRegex(reader.TASK_READER, r"(Register|Unregister|Set|Start|Stop|Enable|Disable)-ScheduledTask")
        for value in ({"state": "Running", "xml_sha256": "b" * 64},
                      {"state": "Ready", "xml_sha256": "b" * 64, "xml": SECRET}):
            self.native.return_value.stdout = json.dumps(value).encode()
            with self.assertRaises(reader.WindowsReadError):
                subject._task()

    def test_connection_target_changes_and_malformed_ports_fail_before_sql(self):
        fixture = NativeFixture()
        environment = reader.WindowsReader._environment(fixture.raw("backend"))
        good_database, good_redis = environment["DATABASE_URL"], environment["REDIS_URL"]
        reader.WindowsReader._validate_connections(environment, fixture.plan)
        cases = [
            ("DATABASE_URL", good_database.replace("@postgres:", "@remote:")),
            ("DATABASE_URL", good_database.replace(":5432/", ":6432/")),
            ("DATABASE_URL", good_database.replace("/iteam", "/other")),
            ("DATABASE_URL", good_database.replace("iteam:", "other:", 1)),
            ("DATABASE_URL", good_database + "?sslmode=off"),
            ("DATABASE_URL", good_database + "#fragment"),
            ("DATABASE_URL", good_database.replace(":5432/", ":invalid/")),
            ("REDIS_URL", good_redis.replace("@redis:", "@remote:")),
            ("REDIS_URL", good_redis.replace(":6379/", ":6380/")),
            ("REDIS_URL", good_redis.replace("/0", "/1")),
            ("REDIS_URL", good_redis + "?decode=true"),
            ("REDIS_URL", good_redis + "#fragment"),
        ]
        for field, value in cases:
            bad = {**environment, field: value}
            with self.subTest(field=field, value=value), self.assertRaises(reader.WindowsReadError) as caught:
                reader.WindowsReader._validate_connections(bad, fixture.plan)
            self.assertNotIn(SECRET, str(caught.exception))
        self.native.assert_not_called()

    def test_publication_window_guard_covers_all_three_roles(self):
        for role in ("publication_worker", "publication_control_worker", "publication_scheduler"):
            fixture = NativeFixture()
            row = fixture.raw(role)
            row["Config"]["Env"] = [value.replace("=3600", "=7200") for value in row["Config"]["Env"]]
            with self.subTest(role=role), self.assertRaisesRegex(reader.WindowsReadError,
                                                               "PUBLICATION_LATENESS_WINDOW_CHANGED"):
                self.new_reader()._validate_source_profile(
                    {key: value for key, value in fixture.rows.items()
                     if value["Config"]["Labels"]["com.docker.compose.service"] != "backend"} |
                    {"iteam_windows_transfer/backend": fixture.raw("backend")}, fixture.plan)
        self.native.assert_not_called()

    def test_historical_flags_cannot_hide_in_nonheartbeat_service_commands(self):
        for role in ("user_post_worker", "studio_wordpress_worker"):
            for command in (["worker", "--queues=ai"], ["worker", "-Q", "metrics"],
                            ["worker", "--queues", "publication,ai_control"],
                            ["worker", "-Qai_live_test"], ["worker", "-Q=ai"]):
                fixture = NativeFixture()
                fixture.raw(role)["Config"]["Cmd"] = command
                rows = {"iteam_windows_transfer/backend": fixture.raw("backend"), "other": fixture.raw(role)}
                with self.subTest(role=role, command=command), self.assertRaisesRegex(
                        reader.WindowsReadError, "HISTORICAL_QUEUE_CONSUMER_FORBIDDEN"):
                    self.new_reader()._validate_source_profile(rows, fixture.plan)
        self.native.assert_not_called()

    def test_frozen_queue_literal_has_original_payload_digest(self):
        self.assertEqual(hashlib.sha256(reader.QUEUE_OBSERVER.encode()).hexdigest(),
                         "754236c109459b6f819ffedffb2383fee5a682933bb7dedaffc9e13d79a9e3e4")
        self.native.assert_not_called()

    def test_source_race_detected_after_complete_native_observation(self):
        transport = NativeFixture()
        with self.fixture(transport) as (subject, _):
            changed = dict(PINS)
            changed[next(iter(changed))] = "f" * 64
            with patch.object(subject, "_files", side_effect=[dict(PINS), changed]), self.assertRaisesRegex(
                    reader.WindowsReadError, "SOURCE_CHANGED_DURING_READ"):
                subject.observe(REFS)


if __name__ == "__main__":
    unittest.main()
