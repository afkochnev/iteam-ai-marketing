"""Offline native/compose boundary fixtures. No real subprocess is ever used.

Transport-only cases prime internal dispatch state, never an approval callback.
Authorization cases run the real strict owner/plan/image validators with only
GitHub/signature calls replaced at their official API boundary. Every root and
private byte belongs to a fresh temporary fixture.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from copy import deepcopy
import ctypes
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hotfix_0045_release as release
import hotfix_0045_windows_admission as admission
import hotfix_0045_windows_execution_contract as contract
import hotfix_0045_windows_native as native
import hotfix_0045_windows_execution as execution
import hotfix_0045_windows_start as start
from test_hotfix_0045_windows_execution_contract import plan_fixture, owner_fixture
from test_hotfix_0045_windows_admission import verified_release, snapshot as source_snapshot

SECRET = "SYNTHETIC_PRIVATE_PASSWORD_TOKEN_9f4d"
NPIPE = "npipe:////./pipe/dockerDesktopLinuxEngine"
OPERATION = "0045-hotfix-" + "7" * 32
HELD_PROCESS_IMPLEMENTATION = start.held_process
REPOSITORY = Path(__file__).resolve().parents[2]


def raw_application(key="iteam_windows_transfer/backend", identifier=None):
    row = admission.load_source_baseline()["inventory"]["applications"][key]
    project, service = key.split("/")
    cid = identifier or row["id"]
    result = {
        "Id": cid, "Name": "/" + project + "-" + service + "-1", "Image": row["image"],
        "Config": {"Hostname": cid[:12], "Domainname": "", "User": "10001", "WorkingDir": "/app",
                   "Image": row["image"], "Entrypoint": None,
                   "Cmd": ["python", "-c", "print('$literal')"],
                   "Env": ["AI_AUTOMATION_ENABLED=false", "APP_ENV=production", "BUILD_SHA=" + admission.SOURCE_SHA,
                           "DATABASE_URL=postgresql+asyncpg://fixture:" + SECRET + "@postgres:5432/fixture",
                           "OPENAI_API_KEY=" + SECRET, "TELEGRAM_BOT_TOKEN=" + SECRET,
                           "STUDIO_WORDPRESS_CREDENTIALS_FILE=/private/fixture-wp.json",
                           "TELEGRAM_PUBLISHING_ENABLED=true", "HTTP_PROXY=", "HTTPS_PROXY=", "ALL_PROXY=", "NO_PROXY=*"],
                   "Labels": {"com.docker.compose.project": project, "com.docker.compose.service": service},
                   "Healthcheck": {"Test": ["CMD", "python", "-c", "print('healthy')"],
                                   "Interval": 30000000000, "Timeout": 5000000000, "Retries": 3}},
        "State": {"Running": row["running"], "StartedAt": row["started_at"], "OOMKilled": False, "ExitCode": 0},
        "Mounts": [],
        "HostConfig": {"NetworkMode": native.NETWORK, "RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
                       "ReadonlyRootfs": True, "IpcMode": "private", "CgroupnsMode": "private", "Runtime": "runc",
                       "Isolation": "default", "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"],
                       "PortBindings": {}, "Tmpfs": {"/tmp": "rw,size=64m"}},
        "NetworkSettings": {"Networks": {native.NETWORK: {"Aliases": [service, cid[:12]], "GwPriority": 0},
                                         "fixture_egress": {"Aliases": [service], "GwPriority": 1}}},
    }
    if service == "frontend":
        result["Config"]["Env"] = ["NODE_ENV=production", "BUILD_SHA=" + admission.SOURCE_SHA,
                                    "PORT=3000", "HOSTNAME=0.0.0.0"]
        result["Config"]["Cmd"] = ["node", "server.js"]
    return result


class Clock:
    def __init__(self):
        self.value = 1000.0
    def __call__(self):
        return self.value


class CommandFixture:
    def __init__(self, processes=None):
        self.calls = []
        self.processes = {} if processes is None else processes
        self.endpoint = NPIPE
        self.rows = {row["id"]: raw_application(key) for key, row in
                     admission.load_source_baseline()["inventory"]["applications"].items()}
        inventory = admission.load_source_baseline()["inventory"]
        for key, metadata in {**inventory["applications"], **inventory["datastores"]}.items():
            if key in inventory["applications"]:
                row = self.rows[metadata["id"]]
            else:
                row = {"Id": metadata["id"], "Image": metadata["image"], "Name": "/fixture-" + key,
                       "Config": {"Labels": {"com.docker.compose.project": metadata["project"], "com.docker.compose.service": metadata["service"]}},
                       "State": {"Running": metadata["running"], "StartedAt": metadata["started_at"]}, "HostConfig": {}}
                self.rows[metadata["id"]] = row
            row["Mounts"] = deepcopy(metadata["mounts"])
            row["HostConfig"]["RestartPolicy"] = deepcopy(metadata["restart_policy"])
            row["NetworkSettings"] = {"Networks": {name: {"Aliases": [metadata["service"]], "GwPriority": 0} for name in metadata["networks"]}}
        self.network = deepcopy(inventory["core_network"])
        self.network["Containers"] = {identifier: {} for identifier in self.rows}
        self.extra_project_ids = {}
        self.inspect_errors = set()
        self.task_xml = None
        self.registered_enabled = []
        self.task_state = "Ready"
        self.discovery = {}

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), deepcopy(kwargs)))
        tail = args[3:] if args[1:3] == ["--context", "desktop-linux"] else []
        result = b""
        code = 0
        if tail[:3] == ["context", "inspect", "desktop-linux"]:
            result = json.dumps([{"Name": "desktop-linux", "Endpoints": {"docker": {"Host": self.endpoint}}}]).encode()
        elif tail[:1] == ["inspect"]:
            if any(cid not in self.rows or cid in self.inspect_errors for cid in tail[1:]):
                code = 1
            else:
                result = json.dumps([self.rows[cid] for cid in tail[1:]]).encode()
        elif tail[:1] == ["ps"]:
            project = next(value.split("=", 2)[2] for value in tail if value.startswith("label=com.docker.compose.project="))
            service = next((value.split("=", 2)[2] for value in tail if value.startswith("label=com.docker.compose.service=")), None)
            if service:
                result = self.discovery.get(project + "/" + service, "").encode()
            else:
                identifiers = [identifier for identifier, row in self.rows.items()
                               if row["Config"]["Labels"]["com.docker.compose.project"] == project]
                result = "\n".join([*identifiers, *self.extra_project_ids.get(project, [])]).encode()
        elif tail[:1] == ["stop"]:
            for cid in tail[3:]:
                if cid in self.rows:
                    self.rows[cid]["State"]["Running"] = False
        elif tail[:3] == ["network", "inspect", native.NETWORK]:
            result = json.dumps([self.network]).encode()
        elif tail[:1] == ["exec"] and "psql" in tail:
            if kwargs.get("input", b"").startswith(b"BEGIN READ ONLY;SHOW default_transaction_read_only;"):
                result = b"on"
        elif Path(args[0]).name.lower() == "taskkill.exe":
            self.processes.pop(int(args[args.index("/PID") + 1]), None)
        elif Path(args[0]).name.lower() == "powershell.exe":
            script = args[-1]
            if "Register-ScheduledTask" in script:
                self.task_xml = Path(kwargs["env"]["ITEAM_XML"]).read_bytes()
                enabled = ET.fromstring(self.task_xml).find("t:Settings/t:Enabled", native.NS).text
                self.registered_enabled.append(enabled)
                self.task_state = "Ready" if enabled == "true" else "Disabled"
            elif "Disable-ScheduledTask" in script or "Enable-ScheduledTask" in script:
                enabled = "true" if "Enable-ScheduledTask" in script else "false"
                self.task_state = "Ready" if enabled == "true" else "Disabled"
                if self.task_xml is not None:
                    tree = ET.fromstring(self.task_xml)
                    tree.find("t:Settings/t:Enabled", native.NS).text = enabled
                    self.task_xml = ET.tostring(tree, encoding="utf-8")
            elif "Export-ScheduledTask" in script:
                result = self.task_xml or b""
            elif "Get-ScheduledTask" in script:
                result = self.task_state.encode()
        return subprocess.CompletedProcess(args, code, result, b"")


def make_backend(root, runner, clock):
    return native.NativeBackend(root, root / "package", root / "plan.json", root / "owner.json",
                                "0" * 64, 123456789, "fixture-cosign", runner=runner,
                                process_factory=lambda *a, **k: (_ for _ in ()).throw(AssertionError("NO_REAL_PROCESS")),
                                clock=clock)


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.process_identities = {contract.SOURCE_BRIDGE["pid"]: {
            key: contract.SOURCE_BRIDGE[key] for key in ("pid", "created_ticks", "executable")}}
        @contextmanager
        def held_identity(pid):
            yield deepcopy(self.process_identities.get(pid))
        for module in (native, start):
            holder = patch.object(module, "held_process", side_effect=held_identity)
            holder.start()
            self.addCleanup(holder.stop)
            observer = patch.object(module, "process_identity",
                                    side_effect=lambda pid: deepcopy(self.process_identities.get(pid)))
            observer.start()
            self.addCleanup(observer.stop)
        # start.serve_bound also imports subprocess locally. Both that import
        # and this explicit start-module handle point to the guarded module.
        start_transport = patch.object(start, "subprocess", subprocess, create=True)
        start_transport.start()
        self.addCleanup(start_transport.stop)
        # Fail before any OS/GitHub command if an unexpected production path is
        # reached; subject transports must use the explicitly injected fixture.
        for name in ("run", "Popen"):
            guard = patch.object(subprocess, name, side_effect=AssertionError("UNMOCKED_PROCESS_FORBIDDEN"))
            guard.start()
            self.addCleanup(guard.stop)


class NativeTransportTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory(prefix="iteam-native-offline-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.runner, self.clock = CommandFixture(self.process_identities), Clock()
        self.backend = make_backend(self.root, self.runner, self.clock)
        # Only the internal command dispatcher is exercised in these cases.
        self.backend.plan = plan_fixture()
        self.backend.auth = {"operation_id": OPERATION}
        self.backend.deadline = self.clock() + 1800
        self.backend.pg_id = self.backend.plan["source_anchors"]["datastores"]["postgres"]["id"]
        self.backend.source_plan = {"database": "fixture", "database_user": "fixture"}
        self.backend.sidecar = self.root / "sidecar"
        self.app_id = next(iter(self.backend.plan["source_anchors"]["applications"].values()))["id"]

    def test_constructor_performs_no_native_or_private_read(self):
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_actual_held_process_wrapper_access_denied_is_not_absence(self):
        # Invoke the actual generator wrapper, with every kernel function a
        # mock. Never call WinDLL/OpenProcess against the real process PID.
        for last_error in (5, 87):
            with self.subTest(last_error=last_error):
                kernel = Mock()
                kernel.OpenProcess.return_value = 0
                with patch.object(ctypes, "WinDLL", return_value=kernel, create=True) as library, \
                     patch.object(ctypes, "get_last_error", return_value=last_error, create=True):
                    if last_error == 5:
                        with self.assertRaises(start.StartError) as caught:
                            with HELD_PROCESS_IMPLEMENTATION(contract.SOURCE_BRIDGE["pid"]):
                                self.fail("access denied cannot establish process absence")
                        self.assertEqual(str(caught.exception), "HOTFIX0045_START_PROCESS_IDENTITY_UNCONFIRMED")
                    else:
                        with HELD_PROCESS_IMPLEMENTATION(contract.SOURCE_BRIDGE["pid"]) as identity:
                            self.assertIsNone(identity)
                library.assert_called_once_with("kernel32", use_last_error=True)
                kernel.OpenProcess.assert_called_once_with(4096, False, contract.SOURCE_BRIDGE["pid"])
                kernel.CloseHandle.assert_not_called()

    def test_explicit_docker_context_and_closed_host_environment(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": SECRET, "DATABASE_URL": SECRET}, clear=False):
            self.backend.docker(["context", "inspect", "desktop-linux"])
        args, kwargs = self.runner.calls[-1]
        self.assertEqual(args[:3], [native.DOCKER, "--context", "desktop-linux"])
        self.assertNotIn(SECRET, json.dumps(args))
        self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
        self.assertNotIn("DATABASE_URL", kwargs["env"])
        self.assertTrue(kwargs["capture_output"])
        self.assertFalse(kwargs["check"])
        self.assertLessEqual(kwargs["timeout"], 60)

    def test_remote_or_missing_context_transport_is_rejected(self):
        for args in (["docker", "--context", "remote", "ps"], ["docker", "ps"],
                     ["docker", "--host", "tcp://remote:2375", "ps"]):
            with self.subTest(args=args):
                before = len(self.runner.calls)
                with self.assertRaises(native.NativeError):
                    self.backend._run(args)
                self.assertEqual(len(self.runner.calls), before)

    def test_lifecycle_requires_owned_full_id_never_name_or_foreign_id(self):
        self.backend.docker(["stop", "--time", "210", self.app_id])
        self.assertFalse(self.runner.rows[self.app_id]["State"]["Running"])
        for action in ("stop", "start", "rm"):
            for target in ("iteam_windows_transfer-backend-1", self.app_id[:12], "f" * 64):
                with self.subTest(action=action, target=target):
                    before = len(self.runner.calls)
                    argv = [action, "--time", "210", target] if action == "stop" else [action, target]
                    with self.assertRaises(native.NativeError):
                        self.backend.docker(argv)
                    # No lifecycle call may reach the native boundary.
                    extra = self.runner.calls[before:]
                    self.assertFalse(any(call[0][3:4] == [action] for call in extra))

    def test_emergency_uses_positive_exact_grammar(self):
        self.backend.emergency_until = self.clock() + 600
        self.backend.docker(["inspect", self.app_id])
        self.backend.docker(["stop", "--time", "210", self.app_id])
        self.backend._task("disable")
        self.backend._task("state")
        self.assertTrue(self.runner.calls)

    def test_emergency_cannot_create_start_restore_or_remove(self):
        self.backend.emergency_until = self.clock() + 600
        cases = (["start", self.app_id], ["create", "--pull=never", admission.TARGET_REFS["backend"]],
                 ["rm", self.app_id], ["exec", self.app_id, "pg_restore", "archive"],
                 ["network", "inspect", native.NETWORK, "foreign"])
        for args in cases:
            with self.subTest(args=args):
                with self.assertRaises(native.NativeError):
                    self.backend.docker(args)
        self.assertEqual(self.runner.calls, [])

    def test_emergency_cannot_stop_datastores_or_use_foreign_names(self):
        self.backend.emergency_until = self.clock() + 600
        stores = self.backend.plan["source_anchors"]["datastores"]
        for cid in (stores["postgres"]["id"], stores["redis"]["id"], "f" * 64, "backend"):
            with self.subTest(cid=cid):
                with self.assertRaises(native.NativeError):
                    self.backend.docker(["stop", "--time", "210", cid])
        self.assertEqual(self.runner.calls, [])

    def test_emergency_powershell_suffix_and_enable_are_not_allowed(self):
        self.backend.emergency_until = self.clock() + 600
        self.backend._task("disable")
        valid = self.runner.calls[-1][0]
        for script in (valid[-1] + ";Start-ScheduledTask -TaskName $env:ITEAM_TASK",
                       valid[-1].replace("Disable-ScheduledTask", "Enable-ScheduledTask"),
                       "$t=Get-ScheduledTask -TaskName $env:ITEAM_TASK;Start-Process cmd.exe"):
            with self.subTest(script=script):
                before = len(self.runner.calls)
                with self.assertRaises(native.NativeError):
                    self.backend._run([*valid[:-1], script], env={"ITEAM_TASK": native.TASK})
                self.assertEqual(len(self.runner.calls), before)

    def test_emergency_fence_off_is_never_an_admitted_command(self):
        self.backend.emergency_until = self.clock() + 600
        args = ["exec", "-i", self.backend.pg_id, "psql", "-XqAt", "--no-password",
                "--set=ON_ERROR_STOP=1", "--username=fixture", "--dbname=fixture"]
        with self.assertRaises(native.NativeError):
            self.backend.docker(args, input=b"ALTER DATABASE fixture SET default_transaction_read_only=off;")
        self.assertEqual(self.runner.calls, [])

    def target_fixture(self):
        key = "iteam_windows_transfer/backend"
        source = raw_application(key)
        self.backend.source_raw[key] = source
        target = deepcopy(source)
        cid = "e" * 64
        target["Id"] = cid
        target["Image"] = self.backend.plan["target_local_images"]["backend"]["id"]
        target["State"]["Running"] = False
        target["Config"]["Labels"]["iteam.hotfix0045.operation"] = OPERATION
        _, _, expected = start.clone_document(source, target["Image"], OPERATION, mode="active")
        target["Config"]["Env"] = [name + "=" + value for name, value in sorted(expected.items())]
        target["HostConfig"]["RestartPolicy"] = {"Name": "no", "MaximumRetryCount": 0}
        self.runner.rows[cid] = target
        self.runner.discovery[key] = cid
        return key, cid

    def test_compose_candidate_requires_real_readback_and_preserves_exec_health(self):
        key, cid = self.target_fixture()
        proof = self.backend._create(key)
        self.assertEqual(proof["id"], cid)
        self.assertEqual(self.backend.known_targets[key]["image"], self.runner.rows[cid]["Image"])
        calls = [args for args, _ in self.runner.calls if args[3:4] == ["compose"]]
        self.assertEqual(len(calls), 1)
        self.assertIn("--no-build", calls[0])
        self.assertNotIn(SECRET, json.dumps(calls))
        recipe = json.loads((self.backend.sidecar / "recipes/backend-active.json").read_bytes())
        self.assertEqual(recipe["services"]["backend"]["healthcheck"]["test"],
                         self.backend.source_raw[key]["Config"]["Healthcheck"]["Test"])
        self.assertNotIn(SECRET, json.dumps(recipe))

    def test_successful_compose_exit_does_not_override_wrong_actual_image(self):
        key, cid = self.target_fixture()
        self.runner.rows[cid]["Image"] = admission.SOURCE_IMAGES["backend"]
        with self.assertRaises(native.NativeError):
            self.backend._create(key)
        self.assertNotIn(key, self.backend.known_targets)

    def test_runtime_image_change_is_rejected_even_with_matching_local_selfhash(self):
        self.backend.plan_sha, self.backend.package_sha = "1" * 64, "2" * 64
        applications = {}
        for index, key in enumerate(sorted(admission.APPLICATIONS), 900):
            project, service = key.split("/")
            component = "frontend" if service == "frontend" else "backend"
            applications[key] = {"id": format(index, "064x"), "image": self.backend.plan["target_local_images"][component]["id"],
                                 "project": project, "service": service, "config_sha256": "3" * 64}
        applications[sorted(applications)[0]]["image"] = admission.SOURCE_IMAGES["backend"]
        runtime = {"version": 1, "operation_id": OPERATION, "auth": self.backend.auth,
                   "plan_sha256": self.backend.plan_sha, "package_sha256": self.backend.package_sha,
                   "applications": applications, "source_anchors": self.backend.plan["source_anchors"],
                   "plan_path": str(self.backend.plan_path), "owner_path": str(self.backend.owner_path),
                   "owner_sha256": self.backend.owner_sha256, "package": str(self.backend.package),
                   "approval_run_id": self.backend.approval_run_id, "cosign": self.backend.cosign}
        self.backend.sidecar.mkdir()
        path = self.backend.sidecar / "runtime-binding.json"
        raw = contract.canonical(runtime)
        path.write_bytes(raw)
        with self.assertRaises(native.NativeError) as caught:
            self.backend.load_start_binding(path, hashlib.sha256(raw).hexdigest())
        self.assertEqual(caught.exception.code, "HOTFIX0045_NATIVE_SIGNED_RUNTIME_ROLE_BINDING")
        self.assertEqual(self.runner.calls, [])

    def emergency_fixture(self):
        self.clock = Clock()
        self.process_identities[contract.SOURCE_BRIDGE["pid"]] = {
            key: contract.SOURCE_BRIDGE[key] for key in ("pid", "created_ticks", "executable")}
        self.runner = CommandFixture(self.process_identities)
        backend = make_backend(self.root, self.runner, self.clock)
        backend.plan = plan_fixture()
        backend.auth = {"operation_id": OPERATION}
        backend.deadline = self.clock() + 1800
        backend.pg_id = backend.plan["source_anchors"]["datastores"]["postgres"]["id"]
        backend.source_plan = {"database": "fixture", "database_user": "fixture"}
        backend.sidecar = self.root / "sidecar-emergency"
        return backend

    def test_emergency_complete_baseline_and_unknown_or_unread_evidence_is_partial(self):
        backend = self.emergency_fixture()
        baseline = backend.emergency("SYNTHETIC_FAILURE")
        self.assertEqual(baseline["status"], "CONTAINED")
        self.assertEqual(baseline["errors"], [])
        self.assertNotIn(SECRET, json.dumps(baseline))
        deadline = backend.emergency_until
        self.clock.value += 1
        with self.assertRaises(native.NativeError):
            backend.emergency("SECOND_SYNTHETIC_FAILURE")
        self.assertEqual(backend.emergency_until, deadline)
        for case in ("unknown_project_id", "unknown_network_member", "inspect_error"):
            with self.subTest(case=case):
                backend = self.emergency_fixture()
                if case == "unknown_project_id":
                    self.runner.extra_project_ids["iteam_windows_transfer"] = ["f" * 64]
                elif case == "unknown_network_member":
                    self.runner.network["Containers"]["f" * 64] = {}
                else:
                    self.runner.inspect_errors.add(next(iter(backend.plan["source_anchors"]["applications"].values()))["id"])
                result = backend.emergency("SYNTHETIC_FAILURE")
                self.assertEqual(result["status"], "PARTIAL_REVIEW_REQUIRED")
                self.assertTrue(result["errors"])
                self.assertFalse(any(args[3:4] == ["stop"] and "f" * 64 in args for args, _ in self.runner.calls))
                self.assertTrue(any(args[3:4] == ["stop"] for args, _ in self.runner.calls),
                                "confirmed owned applications still require best-effort containment")

    def test_task_xml_layer_registers_disabled_and_preserves_final_enabled_true(self):
        # Task transformation only. Full owner/signature validation has its own
        # NativeAuthorizationTests; no production task XML or hashes are read.
        executable = self.root / "pythonw.exe"
        executable.write_bytes(b"SYNTHETIC_NONEXECUTABLE_FIXTURE")
        namespace = native.NS["t"]
        def element(name):
            return "{" + namespace + "}" + name
        task = ET.Element(element("Task"), {"version": "1.4"})
        settings = ET.SubElement(task, element("Settings"))
        ET.SubElement(settings, element("Enabled")).text = "true"
        ET.SubElement(settings, element("StartWhenAvailable")).text = "true"
        actions = ET.SubElement(task, element("Actions"))
        action = ET.SubElement(actions, element("Exec"))
        ET.SubElement(action, element("Command")).text = str(executable)
        ET.SubElement(action, element("Arguments")).text = "-B old-public-start.py --fixture-only"
        ET.SubElement(action, element("WorkingDirectory")).text = str(self.root)
        self.backend.old_xml = ET.tostring(task, encoding="utf-8")
        self.runner.task_xml = self.backend.old_xml
        self.backend.active_verified = True
        self.backend.runtime_sha = "4" * 64
        self.backend.sidecar.mkdir()
        with patch.object(self.backend, "authorize", return_value=self.backend.auth) as authorize, \
             patch.object(self.backend, "_spawn_bridge", return_value=None):
            proof = self.backend.task_ready()
        self.assertEqual(self.runner.registered_enabled, ["false"])
        self.assertEqual(self.runner.task_state, "Ready")
        final = ET.fromstring(self.runner.task_xml)
        self.assertEqual(final.find("t:Settings/t:Enabled", native.NS).text, "true")
        self.assertEqual(final.find("t:Settings/t:StartWhenAvailable", native.NS).text, "true")
        self.assertEqual(proof["evidence"]["task_state"], "Ready")
        self.assertGreaterEqual(authorize.call_count, 2)

    def test_command_failures_never_expose_captured_or_exception_secrets(self):
        self.backend.runner = lambda *a, **k: (_ for _ in ()).throw(RuntimeError(SECRET))
        with self.assertRaises(native.NativeError) as caught:
            self.backend.docker(["context", "inspect", "desktop-linux"])
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertRegex(caught.exception.code, r"^HOTFIX0045_NATIVE_[A-Z0-9_]+$")


class ComposeBoundaryTests(OfflineCase):
    def test_exec_health_restart_no_and_secret_transport(self):
        row = raw_application()
        document, transport, expected = start.clone_document(row, "sha256:" + "a" * 64, OPERATION)
        service = document["services"]["backend"]
        self.assertEqual(service["restart"], "no")
        self.assertEqual(service["healthcheck"]["test"], row["Config"]["Healthcheck"]["Test"])
        self.assertNotIn(SECRET, json.dumps(document))
        self.assertTrue(any(value == SECRET for value in transport.values()))
        self.assertEqual(expected["OPENAI_API_KEY"], SECRET)
        self.assertEqual(service["image"], "sha256:" + "a" * 64)
        self.assertEqual(service["command"], ["python", "-c", "print('$$literal')"])
        for reference in service["environment"].values():
            self.assertRegex(reference, r"^\$\{ITEAM_HF_[A-F0-9]{64}\?required\}$")
        self.assertEqual(row["HostConfig"]["RestartPolicy"]["Name"], "unless-stopped")

    def test_passive_credentials_empty_core_only_and_no_private_mounts(self):
        row = raw_application()
        row["Mounts"] = [{"Type": "bind", "Source": "C:\\fixture\\provider.json", "Destination": "/private/provider.json", "RW": False}]
        document, transport, expected = start.clone_document(row, "sha256:" + "a" * 64, OPERATION, mode="passive")
        service = document["services"]["backend"]
        self.assertEqual(service["restart"], "no")
        self.assertEqual(expected["RUNTIME_ADMISSION_MODE"], "passive")
        self.assertEqual(expected["OPENAI_API_KEY"], "")
        self.assertEqual(expected["TELEGRAM_BOT_TOKEN"], "")
        self.assertEqual(expected["STUDIO_WORDPRESS_CREDENTIALS_FILE"], "")
        self.assertEqual({row["name"] for row in document["networks"].values()}, {native.NETWORK})
        self.assertNotIn("volumes", service)
        self.assertNotIn("volumes", document)
        self.assertNotIn(SECRET, json.dumps(document))

    def test_frontend_build_metadata_is_explicitly_injected(self):
        row = raw_application("iteam_windows_transfer/frontend")
        document, _, expected = start.clone_document(row, "sha256:" + "b" * 64, OPERATION, mode="passive")
        self.assertEqual(expected["BUILD_SHA"], admission.TARGET_SHA)
        self.assertEqual(expected["NEXT_PUBLIC_BUILD_SHA"], admission.TARGET_SHA)
        self.assertEqual(document["services"]["frontend"]["restart"], "no")
        self.assertEqual(document["services"]["frontend"]["image"], "sha256:" + "b" * 64)

    def test_unknown_nondefault_host_capability_and_unimmutable_image_are_denied(self):
        row = raw_application()
        row["HostConfig"]["Privileged"] = True
        with self.assertRaises(start.StartError):
            start.clone_document(row, "sha256:" + "a" * 64, OPERATION)
        with self.assertRaises(start.StartError):
            start.clone_document(raw_application(), "backend:latest", OPERATION)


class StartupWrapperTests(OfflineCase):
    def test_standalone_start_failure_contains_only_after_first_start_attempt(self):
        # Wrapper fault injection only: owner/image/binding guards are exercised
        # against actual NativeBackend by separate tests. No production hashes
        # are patched to make a synthetic Task XML into an approved source.
        with tempfile.TemporaryDirectory(prefix="iteam-start-wrapper-offline-") as temporary:
            root = Path(temporary).resolve()
            for fail_after_start in (False, True):
                with self.subTest(fail_after_start=fail_after_start):
                    class BackendFixture:
                        def __init__(self):
                            self.root = root
                            self.startup_mutation_started = False
                            self.starts = []
                            self.events = []
                        def authorize(self):
                            self.events.append("authorize-boundary")
                        def load_start_binding(self, path, fingerprint):
                            self.events.append("binding-boundary")
                        def start_ordered(self):
                            if fail_after_start:
                                self.startup_mutation_started = True
                                self.starts.append("a" * 64)
                            raise native.NativeError("SYNTHETIC_START_FAILED")
                        def verify_active(self):
                            raise AssertionError("FAILED_START_MUST_NOT_VERIFY_READY")
                        def _spawn_bridge(self):
                            raise AssertionError("FAILED_START_MUST_NOT_SPAWN_BRIDGE")
                        def emergency(self, reason):
                            self.events.append(reason)
                    backend = BackendFixture()
                    argv = []
                    for key, value in {
                        "root": root, "package": root / "package", "plan": root / "plan.json", "owner": root / "owner.json",
                        "owner-sha256": "1" * 64, "binding": root / "binding.json", "binding-sha256": "2" * 64,
                        "cosign": "fixture-cosign", "approval-run": "123456789",
                    }.items():
                        argv += ["--" + key, str(value)]
                    with patch.object(native, "NativeBackend", return_value=backend), \
                         patch.object(execution, "host_lock", return_value=nullcontext()) as host_lock:
                        with self.assertRaises(native.NativeError):
                            start.main(argv)
                    host_lock.assert_called_once_with(root)
                    self.assertEqual(len(backend.starts), 1 if fail_after_start else 0)
                    self.assertEqual(backend.events.count("STARTUP_FAILED"), 1 if fail_after_start else 0)


@unittest.skipUnless(os.name == "nt", "Windows path/owner fixture; root runs it on native Windows Python")
class NativeAuthorizationTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory(prefix="iteam-native-owner-offline-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.package = self.root / "package"
        self.package.mkdir()
        self.runner, self.clock = CommandFixture(self.process_identities), Clock()
        self.backend = make_backend(self.root, self.runner, self.clock)
        self.plan = plan_fixture()
        self.plan["target_root"] = str(self.root)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.plan["approval_valid_until_utc"] = (self.now + timedelta(minutes=50)).isoformat()
        self.plan["package_files"] = {}
        for relative in contract.ALLOWED_PACKAGE_FILES:
            source, target = REPOSITORY / relative, self.package / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            self.plan["package_files"][relative] = hashlib.sha256(target.read_bytes()).hexdigest()
        self.plan["controller_sha256"] = self.plan["package_files"][contract.CONTROLLER_PATH]
        self._private_fixture()
        with tempfile.TemporaryDirectory() as temporary:
            proof = Path(temporary).resolve() / "verified"
            self.verified = verified_release(self.plan["approval_run_id"], proof, profile=admission.PROFILE)
        self.plan["approval_receipt_sha256"] = self.verified["approval_receipt_sha256"]
        self.owner = owner_fixture(self.plan)
        self.owner["issued_at_utc"] = (self.now - timedelta(seconds=1)).isoformat()
        self.owner["expires_at_utc"] = (self.now + timedelta(minutes=20)).isoformat()
        self.write_owner_plan()

    def _private_fixture(self):
        ordinary = ("private/user-post-runtime.env", "private/studio-wordpress-production.json", "private/source.env")
        hashes = {}
        for relative in (*ordinary, *("private/ai-runtime/" + name + ".env" for name in ("ai_worker", "ai_control_worker", "ai_scheduler"))):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(("SYNTHETIC=" + SECRET).encode())
            hashes[relative] = hashlib.sha256(target.read_bytes()).hexdigest()
        windows = self.root / "windows"
        windows.mkdir()
        manifest = contract.canonical({"version": 1, "files": {name: hashes[name] for name in ordinary}})
        (windows / "existing-private-bindings.json").write_bytes(manifest)
        self.plan["private_bindings_sha256"] = hashlib.sha256(manifest).hexdigest()
        (windows / "ai-runtime.json").write_bytes(contract.canonical({"private_env_sha256": {
            name: hashes["private/ai-runtime/" + name + ".env"]
            for name in ("ai_worker", "ai_control_worker", "ai_scheduler")}}))

    def write_owner_plan(self):
        self.owner["plan_sha256"] = contract.digest(self.plan)
        self.owner["package_sha256"] = contract.digest({"version": 1, "files": self.plan["package_files"]})
        for key in contract.OWNER_COPIED_FIELDS:
            self.owner[key] = deepcopy(self.plan[key])
        self.backend.plan_path.write_bytes(contract.canonical(self.plan))
        raw = contract.canonical(self.owner)
        self.backend.owner_path.write_bytes(raw)
        self.backend.owner_sha256 = hashlib.sha256(raw).hexdigest()

    @contextmanager
    def official_boundaries(self, *, verify_value=None, verify_error=None):
        def verify(run, output, cosign, *, profile):
            self.assertEqual((run, cosign, profile), (self.plan["approval_run_id"], "fixture-cosign", admission.PROFILE))
            if verify_error is not None:
                raise verify_error
            return deepcopy(self.verified if verify_value is None else verify_value)
        run = {"updated_at": (self.now - timedelta(minutes=10)).isoformat()}
        with patch.object(release, "verify_approved", side_effect=verify) as verifier, \
             patch.object(release, "trusted_run", return_value=run) as trusted:
            yield verifier, trusted

    def test_owner_and_actual_official_verifier_are_mandatory_every_authorize(self):
        with self.official_boundaries() as (verify, trusted):
            first = self.backend.authorize()
            second = self.backend.authorize()
        self.assertEqual(first, second)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(trusted.call_count, 2)
        self.assertEqual(first["release_sha"], admission.TARGET_SHA)
        self.assertNotIn(SECRET, json.dumps(first))
        self.assertTrue(all(call[0][3:6] == ["context", "inspect", "desktop-linux"] for call in self.runner.calls))

    def test_missing_false_and_expired_owner_fail_before_official_or_native(self):
        for case in ("missing", "false", "expired"):
            with self.subTest(case=case):
                if case == "missing":
                    self.backend.owner_path.unlink()
                else:
                    self.owner["approved"] = case != "false"
                    self.owner["expires_at_utc"] = (self.now - timedelta(seconds=1) if case == "expired" else self.now + timedelta(minutes=20)).isoformat()
                    self.write_owner_plan()
                with self.official_boundaries() as (verify, _):
                    with self.assertRaises(Exception):
                        self.backend.authorize()
                    self.assertEqual(verify.call_count, 0)
                self.assertEqual(self.runner.calls, [])
                self.owner["approved"] = True
                self.owner["expires_at_utc"] = (self.now + timedelta(minutes=20)).isoformat()
                self.write_owner_plan()

    def test_remote_context_and_docker_host_are_denied(self):
        self.runner.endpoint = "tcp://foreign.example:2375"
        with self.official_boundaries():
            with self.assertRaises(native.NativeError):
                self.backend.authorize()
        self.runner.calls.clear()
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://foreign.example:2375"}), self.official_boundaries() as (verify, _):
            with self.assertRaises(native.NativeError):
                self.backend.authorize()
            self.assertEqual(verify.call_count, 0)
        self.assertEqual(self.runner.calls, [])

    def test_local_pass_json_cannot_replace_the_official_signature_gate(self):
        (self.root / "verified.json").write_text('{"status":"PASS","approved":true}')
        with self.official_boundaries(verify_error=release.ops.ReleaseError("SIGNATURE_DENIED")) as (verify, _):
            with self.assertRaises(release.ops.ReleaseError):
                self.backend.authorize()
            self.assertEqual(verify.call_count, 1)
        self.assertEqual(self.runner.calls, [])
        with self.official_boundaries(verify_value={"status": "PASS", "activation_authorized": True}):
            with self.assertRaises(Exception):
                self.backend.authorize()
        self.assertEqual(self.runner.calls, [])

    def test_cross_profile_and_changed_receipt_are_denied(self):
        wrong = deepcopy(self.verified)
        wrong["profile"] = "cta-e8-v1"
        with self.official_boundaries(verify_value=wrong):
            with self.assertRaises(Exception):
                self.backend.authorize()
        self.assertEqual(self.runner.calls, [])
        wrong = deepcopy(self.verified)
        wrong["approval_receipt_sha256"] = "sha256:" + "0" * 64
        with self.official_boundaries(verify_value=wrong):
            with self.assertRaises(native.NativeError):
                self.backend.authorize()
        self.assertEqual(self.runner.calls, [])

    def test_preflight_actual_signed_ref_mapping_cannot_be_replaced_by_plan_claim(self):
        observation = source_snapshot()
        self.assertNotEqual(observation["target_images"], self.plan["target_local_images"])
        self.plan["source_observation_sha256"] = admission.digest(admission.stable_snapshot(observation))
        self.write_owner_plan()
        with self.official_boundaries(), \
             patch.object(self.backend.reader, "observe", side_effect=[observation, deepcopy(observation)]) as observe:
            with self.assertRaises(native.NativeError) as caught:
                self.backend.preflight()
        self.assertEqual(caught.exception.code, "HOTFIX0045_NATIVE_ACTUAL_SIGNED_LOCAL_MAPPING_CHANGED")
        self.assertEqual(observe.call_count, 2)
        self.assertFalse(any(args[3:4] in (["start"], ["stop"], ["rm"], ["create"], ["compose"]) for args, _ in self.runner.calls))
        self.assertFalse(self.backend.sidecar.exists())

    def test_private_binding_drift_is_denied_before_any_mutation(self):
        with self.official_boundaries():
            self.backend.authorize()
        self.runner.calls.clear()
        (self.root / "private/source.env").write_text("CHANGED=" + SECRET)
        directory = self.root / "private/hotfix-0045-execution"
        journal, lock = directory / "operation.json", directory / "execution.lock"
        controller = execution.Controller(self.backend, journal, lock, self.backend.owner_sha256,
                                          now=lambda: self.now)
        with self.official_boundaries():
            result = controller.execute()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["code"], "HOTFIX0045_NATIVE_PRIVATE_BINDING_CHANGED")
        self.assertFalse(result["mutation_started"])
        self.assertEqual(self.runner.calls, [])
        self.assertFalse(journal.exists())
        self.assertFalse(lock.exists())
        self.assertFalse(directory.exists())
        self.assertFalse(self.backend.sidecar.exists())


if __name__ == "__main__":
    unittest.main()