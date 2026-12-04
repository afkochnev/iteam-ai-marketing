"""Pure Windows/internal-network ingress and full-table fingerprint regressions."""

import ast
import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch


def load(name):
    path = Path(__file__).resolve().parents[3] / "scripts/acceptance" / (name + ".py")
    spec = importlib.util.spec_from_file_location("tested_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LoopbackFenceTests(TestCase):
    def setUp(self):
        self.module = load("inventory_loopback_proxy")
        self.campaign = "00000000-0000-0000-0000-000000000001"
        self.fence = self.module.ReadFence(self.campaign)

    def test_only_read_paths_and_bounded_normal_login_are_forwardable(self):
        path = f"/api/v1/campaigns/{self.campaign}/website-inventory"
        for method in ("GET", "HEAD", "OPTIONS"):
            self.assertTrue(self.fence.allows(method, path, 0))
        for method in ("POST", "PUT", "PATCH", "DELETE", "TRACE", "CONNECT"):
            self.assertFalse(self.fence.allows(method, path, 0))
        for path in (
            "/api/v1/marketing-conversations/" + self.campaign + "/messages",
            f"/api/v1/campaigns/{self.campaign}/website-observations/capture",
            f"/api/v1/website-revision-proposals/{self.campaign}/execute",
        ):
            for method in ("GET", "POST"):
                self.assertFalse(self.fence.allows(method, path, 0))

    def test_aliases_userinfo_other_campaigns_and_oversized_packets_are_rejected(self):
        for path in (
            "http://user:pw@localhost/api/v1/auth/me",
            "//localhost/api/v1/auth/me",
            "/api/v1/%61uth/me",
            "/api/v1/auth/me#fragment",
            "/api/v1/auth/me\n",
            "/api/v1/auth/../auth/me",
            "/api/v1/auth\\me",
            "/api/v1/campaigns/00000000-0000-0000-0000-000000000002/website-inventory",
        ):
            self.assertFalse(self.fence.allows("GET", path, 0))
        for length in (-1, 16385, True):
            self.assertFalse(self.fence.allows("POST", "/api/v1/auth/login", length))
        self.assertFalse(self.fence.allows("POST", "/api/v1/auth/login?secret=value", 10))

    def test_login_budget_is_atomic_under_concurrent_requests(self):
        with ThreadPoolExecutor(max_workers=12) as executor:
            results = list(
                executor.map(
                    lambda _: self.fence.allows("POST", "/api/v1/auth/login", 10), range(30)
                )
            )
        self.assertEqual(sum(results), 5)
        self.assertEqual(self.fence.login_attempts, 5)

    def metadata(self):
        config = SimpleNamespace(
            container_id="a" * 64,
            network_id="b" * 64,
            image_id="sha256:" + "c" * 64,
            nonce="d" * 32,
            source_digest="e" * 64,
        )
        label = {"iteam.wcm-b.nonce": config.nonce}
        container = {
            "id": config.container_id,
            "name": "/wcm-b-api-" + config.nonce[:12],
            "image": config.image_id,
            "labels": label.copy(),
            "running": True,
            "mounts": [],
            "networks": {"owned": {"NetworkID": config.network_id}},
        }
        network = {"id": config.network_id, "internal": True, "labels": label.copy()}
        image = {
            "id": config.image_id,
            "labels": {**label, "iteam.wcm-b.source": config.source_digest},
        }
        return config, container, network, image

    def test_exact_nonce_image_internal_network_and_no_mounts_are_required(self):
        def verify(config, container, network, image):
            def inspect(arguments):
                self.assertNotIn(".Config.Env", " ".join(arguments))
                return (
                    image
                    if arguments[0] == "image"
                    else network
                    if arguments[0] == "network"
                    else container
                )

            self.module.validate_owned(config, inspect=inspect)

        verify(*self.metadata())
        mutations = [
            lambda c, n, i: c.update(running=False),
            lambda c, n, i: c["labels"].update({"iteam.wcm-b.nonce": "other"}),
            lambda c, n, i: c["networks"].update(external={"NetworkID": "f" * 64}),
            lambda c, n, i: c.update(mounts=[{"Type": "bind"}]),
            lambda c, n, i: n.update(internal=False),
            lambda c, n, i: i["labels"].update({"iteam.wcm-b.source": "wrong"}),
        ]
        for mutate in mutations:
            config, container, network, image = self.metadata()
            mutate(container, network, image)
            with self.assertRaisesRegex(RuntimeError, "EXACT_INTERNAL_NONCE_OWNERSHIP_REQUIRED"):
                verify(config, container, network, image)


class ModulePathRegression(TestCase):
    def test_absolute_script_discovers_app_only_with_the_declared_module_path(self):
        root = Path(__file__).resolve().parents[3]
        preparation = ast.parse(
            (root / "scripts/acceptance/prepare_wcm_inventory_lab.py").read_text(encoding="utf-8")
        )
        declared = [
            value.value
            for node in ast.walk(preparation)
            if isinstance(node, ast.Dict)
            for key, value in zip(node.keys, node.values, strict=True)
            if isinstance(key, ast.Constant)
            and key.value == "PYTHONPATH"
            and isinstance(value, ast.Constant)
        ]
        self.assertEqual(declared, ["/app/backend"])
        self.assertIn(
            "PYTHONPATH=/app/backend",
            (root / "scripts/acceptance/Dockerfile.wcm-inventory-test").read_text(encoding="utf-8"),
        )
        with tempfile.TemporaryDirectory(prefix="wcm-import-reproducer-") as temporary:
            directory = Path(temporary).resolve()
            self.assertEqual(directory.parent, Path(tempfile.gettempdir()).resolve())
            script = directory / "probe.py"
            script.write_text(
                "import importlib.util; print(importlib.util.find_spec('app') is not None)\n",
                encoding="utf-8",
            )
            environment = {
                key: os.environ[key] for key in ("SystemRoot", "SYSTEMROOT") if key in os.environ
            }
            command = [sys.executable, "-S", str(script)]
            before = subprocess.check_output(
                command, cwd=root / "backend", env=environment, text=True, timeout=10
            ).strip()
            after = subprocess.check_output(
                command,
                cwd=root / "backend",
                env={**environment, "PYTHONPATH": str(root / "backend")},
                text=True,
                timeout=10,
            ).strip()
            self.assertEqual(before, "False")
            self.assertEqual(after, "True")


class ForwardPacketTests(TestCase):
    def test_cookie_and_login_payload_stay_on_stdin_not_in_shell_arguments(self):
        module = load("inventory_loopback_proxy")
        config = SimpleNamespace(container_id="a" * 64)
        observed = {}

        def execute(arguments, **options):
            observed.update(arguments=arguments, options=options)
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "status": 200,
                        "headers": [["Set-Cookie", "synthetic-cookie-value"]],
                        "body": base64.b64encode(b"{}").decode(),
                    }
                ).encode(),
            )

        with (
            patch.object(module, "validate_owned"),
            patch.object(module.subprocess, "run", side_effect=execute),
        ):
            result = module.forward(
                config,
                "POST",
                "/api/v1/auth/login",
                {"Cookie": "synthetic-cookie-value", "Host": "discarded"},
                b'{"password":"synthetic-login-value"}',
            )
        self.assertEqual(result["status"], 200)
        self.assertEqual(
            observed["arguments"][:6],
            ["docker", "--context", "desktop-linux", "exec", "-i", config.container_id],
        )
        self.assertNotIn("shell", observed["options"])
        self.assertNotIn("synthetic-cookie-value", str(observed["arguments"]))
        self.assertNotIn("synthetic-login-value", str(observed["arguments"]))
        packet = json.loads(observed["options"]["input"])
        self.assertEqual(packet["headers"], {"Cookie": "synthetic-cookie-value"})
        self.assertEqual(base64.b64decode(packet["body"]), b'{"password":"synthetic-login-value"}')

    def test_transport_error_never_exposes_raw_stderr_or_cookie_logs(self):
        module = load("inventory_loopback_proxy")
        with (
            patch.object(module, "validate_owned"),
            patch.object(
                module.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=1, stderr=b"Cookie: synthetic-private-value"
                ),
            ),
        ):
            with self.assertRaises(RuntimeError) as failure:
                module.forward(SimpleNamespace(container_id="a" * 64), "GET", "/health", {}, b"")
        self.assertEqual(str(failure.exception), "ISOLATED_INGRESS_TRANSPORT_FAILED")


class FullFingerprintTests(IsolatedAsyncioTestCase):
    async def test_every_public_table_is_read_and_identifiers_are_quoted(self):
        module = load("seed_wcm_inventory_browser")
        calls = []

        class Session:
            async def scalars(self, statement, params=None):
                sql = str(statement)
                calls.append((sql, params))
                return (
                    ["ordinary", 'quote"table'] if "pg_catalog.pg_tables" in sql else ['{"row":1}']
                )

        result = await module.fingerprints(Session())
        self.assertEqual(set(result), {"ordinary", 'quote"table'})
        self.assertEqual(calls[0][1], {"schema": "public"})
        self.assertIn('FROM "public"."quote""table" AS t', calls[2][0])
        self.assertTrue(
            all(
                not any(word in sql.upper() for word in ("INSERT", "UPDATE", "DELETE"))
                for sql, _ in calls
            )
        )

    async def test_table_hashes_are_row_order_independent_and_export_no_raw_rows(self):
        module = load("seed_wcm_inventory_browser")

        class Session:
            def __init__(self, rows):
                self.rows = rows

            async def scalars(self, statement, params=None):
                return ["users"] if "pg_catalog.pg_tables" in str(statement) else self.rows

        first = await module.fingerprints(
            Session(['{"private_fixture_field":"one"}', '{"private_fixture_field":"two"}'])
        )
        second = await module.fingerprints(
            Session(['{"private_fixture_field":"two"}', '{"private_fixture_field":"one"}'])
        )
        self.assertEqual(first, second)
        self.assertEqual(first["users"]["rows"], 2)
        self.assertNotIn("private_fixture_field", str(first))
