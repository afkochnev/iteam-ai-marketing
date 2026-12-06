"""Bounded Windows admission reads only; no lifecycle or installation interface.

Raw Docker inspect, SQL rows and health responses are kept in memory only.
Errors expose fixed codes. Importing this module performs no native work.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from hotfix_0045_windows_queue_observer import QUEUE_OBSERVER

SOURCE = "b17f629fcb3d354b2c41ef137db4a434ddfec90f"
TARGET = "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9"
SCHEMA = "20261203_0045"
REPOSITORY = "https://github.com/afkochnev/iteam-ai-marketing"
NETWORK = "iteam_windows_transfer_default"
SOURCE_IMAGES = {
    "backend": "sha256:f1b4973dc5e3be911725b6e189d375e8beab0818361ec4f8994947a345158840",
    "frontend": "sha256:d547a6f6f16a46f14b9ff5f3442c9a89609389ae1348e1913a48b80a83a32d07",
}
PROJECTS = {
    "iteam_windows_transfer": {"backend", "frontend", "postgres", "redis"},
    "iteam_windows_publishing": {"publication_worker", "publication_control_worker", "publication_scheduler"},
    "iteam_windows_metrics": {"metrics_worker", "marketing_experiments_worker"},
    "iteam_windows_user_posts": {"user_post_worker"},
    "iteam_windows_wordpress": {"studio_wordpress_worker"},
    "iteam_windows_ai": {"ai_worker", "ai_control_worker", "ai_scheduler"},
}
SOURCE_FILES = (
    "tools/windows_0045_rollout.py",
    "tools/windows_0045_contract.py",
    "tools/windows_0045_inventory.py",
    "tools/windows_0045_compare.py",
    "tools/windows_0045_publishing_runtime.py",
    "windows/release-binding.json",
    "windows/0045-plan.json",
    "windows/0045-admission.json",
    "windows/queue-preservation-baseline.json",
    "windows/compose.windows.yaml",
)
QUEUE_NAMES = {
    "ai", "ai_control", "ai_live_test", "metrics", "ai_execution", "ai_orchestration",
    "ai_isolated", "publication", "publication_control", "provider_metrics",
    "marketing_experiments", "user_posts", "studio_wordpress", "unrouted", "celery",
}
COUNT_FIELDS = {
    "tasks", "runs", "publishing", "due", "wordpress_operations",
    "wordpress_revisions", "experiments", "creative_jobs", "publication_attempts",
}
HEX = re.compile(r"[0-9a-f]{64}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")
MAX_BYTES = 16 * 1024 * 1024
WINDOW_SECONDS = 300

TASK_READER = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$tasks=@(Get-ScheduledTask -TaskName 'iTeam AI Marketing - Auto Start' -ErrorAction Stop)
if($tasks.Count -ne 1){throw 'TASK_COUNT'}
$t=$tasks[0]
$x=Export-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -ErrorAction Stop
$h=[Security.Cryptography.SHA256]::Create()
try{$digest=([BitConverter]::ToString($h.ComputeHash([Text.Encoding]::UTF8.GetBytes($x)))).Replace('-','').ToLowerInvariant()}
finally{$h.Dispose()}
@{state=[string]$t.State;xml_sha256=$digest}|ConvertTo-Json -Compress
"""
READY_READER = r"""
import json,urllib.request
o=urllib.request.build_opener(urllib.request.ProxyHandler({}))
with o.open('http://127.0.0.1:8000/health/ready',timeout=5) as r:
 b=r.read(65537)
 if len(b)>65536:raise RuntimeError('BOUND')
 d=json.loads(b)
 print(json.dumps({k:d.get(k) for k in ('build_sha','admission_mode','admission_protocol','business_ready','schema')}))
"""


class WindowsReadError(RuntimeError):
    """Fixed public error code; never includes native stderr or payloads."""


def need(value, code):
    if not value:
        raise WindowsReadError("HOTFIX_WINDOWS_" + code)


def parse(raw):
    need(type(raw) in (str, bytes) and 0 < len(raw) <= MAX_BYTES, "READ_BOUND")
    def pairs(items):
        result = {}
        for key, value in items:
            need(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    def constant(_value):
        raise WindowsReadError("HOTFIX_WINDOWS_JSON_INVALID")
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except WindowsReadError:
        raise
    except Exception:
        raise WindowsReadError("HOTFIX_WINDOWS_JSON_INVALID") from None


def row_hash(row):
    return hashlib.sha256(json.dumps(
        row, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")).hexdigest()


class WindowsReader:
    def __init__(self, root, expected_source_hashes=None):
        need(type(expected_source_hashes) is dict and set(expected_source_hashes) == set(SOURCE_FILES)
             and all(type(value) is str and HEX.fullmatch(value)
                     for value in expected_source_hashes.values()), "SOURCE_HASH_PINS_REQUIRED")
        self.root = Path(root).absolute()
        self.expected_source_hashes = dict(expected_source_hashes)
        self.deadline = 0.0

    def _remaining(self, maximum=30):
        remaining = self.deadline - time.monotonic()
        need(remaining > 0, "READ_DEADLINE")
        return min(maximum, remaining)

    def _run(self, arguments, *, payload=None, maximum=30):
        try:
            result = subprocess.run(
                arguments, input=payload, stdin=subprocess.DEVNULL if payload is None else None,
                capture_output=True, check=False, timeout=self._remaining(maximum),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except WindowsReadError:
            raise
        except Exception:
            raise WindowsReadError("HOTFIX_WINDOWS_NATIVE_READ_FAILED") from None
        need(result.returncode == 0, "NATIVE_READ_FAILED")
        need(type(result.stdout) is bytes and len(result.stdout) <= MAX_BYTES, "READ_BOUND")
        return result.stdout

    def _docker(self, *arguments, payload=None, maximum=30):
        need(not os.environ.get("DOCKER_HOST"), "LOCAL_CONTEXT_REQUIRED")
        return self._run(
            ["docker", "--context", "desktop-linux", *arguments],
            payload=payload, maximum=maximum)

    def _file_bytes(self, relative):
        need(relative in SOURCE_FILES, "SOURCE_PATH_NOT_ALLOWED")
        path = self.root / relative
        need(self.root.is_dir() and self.root.resolve() == self.root
             and path.is_file() and not path.is_symlink()
             and path.resolve() == path.absolute()
             and path.resolve().is_relative_to(self.root), "SOURCE_FILE_UNSAFE")
        need(0 < path.stat().st_size <= MAX_BYTES, "SOURCE_FILE_BOUND")
        data = path.read_bytes()
        need(0 < len(data) <= MAX_BYTES, "SOURCE_FILE_BOUND")
        need(hashlib.sha256(data).hexdigest() == self.expected_source_hashes[relative],
             "SOURCE_FILES_CHANGED")
        return data

    def _files(self):
        return {name: hashlib.sha256(self._file_bytes(name)).hexdigest() for name in SOURCE_FILES}

    def _context(self):
        need(os.name == "nt" and not os.environ.get("DOCKER_HOST"), "LOCAL_WINDOWS_REQUIRED")
        values = parse(self._docker("context", "inspect", "desktop-linux"))
        need(type(values) is list and len(values) == 1 and type(values[0]) is dict, "CONTEXT_INVALID")
        value = values[0]
        endpoint = ((value.get("Endpoints") or {}).get("docker") or {}).get("Host")
        need(value.get("Name") == "desktop-linux" and type(endpoint) is str
             and endpoint.startswith("npipe://"), "LOCAL_NPIPE_REQUIRED")
        return {"name": "desktop-linux", "endpoint": endpoint}

    @staticmethod
    def _environment(row):
        config = row.get("Config")
        need(type(config) is dict and type(config.get("Env")) is list, "CONTAINER_CONFIG_INVALID")
        result = {}
        for item in config["Env"]:
            need(type(item) is str and "=" in item, "CONTAINER_CONFIG_INVALID")
            name, value = item.split("=", 1)
            need(name not in result, "DUPLICATE_ENVIRONMENT_KEY")
            result[name] = value
        return result

    @staticmethod
    def _validate_connections(environment, plan):
        try:
            database = urlsplit(environment.get("DATABASE_URL", ""))
            broker = urlsplit(environment.get("REDIS_URL", ""))
            need(database.scheme == "postgresql+asyncpg" and database.hostname == "postgres"
                 and database.port in {None, 5432} and database.path == "/" + plan["database"]
                 and database.username == plan["database_user"] and not database.query
                 and not database.fragment, "EXACT_LOCAL_DATABASE_REQUIRED")
            need(broker.scheme == "redis" and broker.hostname == "redis"
                 and broker.port in {None, 6379} and broker.path == "/0"
                 and not broker.query and not broker.fragment, "EXACT_LOCAL_REDIS_REQUIRED")
        except WindowsReadError:
            raise
        except Exception:
            raise WindowsReadError("HOTFIX_WINDOWS_CONNECTION_PROFILE_INVALID") from None

    def _validate_source_profile(self, rows, plan):
        backend = rows.get("iteam_windows_transfer/backend")
        need(type(backend) is dict, "SOURCE_PROFILE_INVALID")
        self._validate_connections(self._environment(backend), plan)
        historical = {"ai", "ai_control", "ai_live_test", "metrics"}
        for row in rows.values():
            config = row.get("Config")
            need(type(config) is dict and type(config.get("Labels")) is dict,
                 "SOURCE_PROFILE_INVALID")
            role = config["Labels"].get("com.docker.compose.service")
            if role in {"postgres", "redis"}:
                continue
            if role in {"publication_worker", "publication_control_worker", "publication_scheduler"}:
                need(self._environment(row).get("PUBLICATION_AUTO_DISPATCH_MAX_LATENESS_SECONDS")
                     == "3600", "PUBLICATION_LATENESS_WINDOW_CHANGED")
            command = config.get("Cmd")
            need(type(command) is list and all(type(token) is str for token in command),
                 "QUEUE_ARGUMENT_INVALID")
            for index, token in enumerate(command):
                queues = None
                if token.startswith("--queues="):
                    queues = token.split("=", 1)[1]
                elif token in {"--queues", "-Q"}:
                    need(index + 1 < len(command), "QUEUE_ARGUMENT_INVALID")
                    queues = command[index + 1]
                elif token.startswith("-Q") and len(token) > 2:
                    queues = token[2:].removeprefix("=")
                if queues is not None:
                    need(not {name.strip() for name in queues.split(",")} & historical,
                         "HISTORICAL_QUEUE_CONSUMER_FORBIDDEN")

    @staticmethod
    def _safe_row(row):
        need(type(row) is dict and type(row.get("Id")) is str and HEX.fullmatch(row["Id"])
             and type(row.get("Image")) is str and IMAGE_ID.fullmatch(row["Image"]), "CONTAINER_ID_INVALID")
        labels = (row.get("Config") or {}).get("Labels")
        state = row.get("State")
        settings = row.get("NetworkSettings")
        host = row.get("HostConfig")
        need(type(labels) is dict and type(state) is dict and type(settings) is dict
             and type(host) is dict and type(state.get("Running")) is bool
             and type(state.get("StartedAt")) is str and bool(state["StartedAt"])
             and type(settings.get("Networks")) is dict, "CONTAINER_STATE_INVALID")
        project, service = labels.get("com.docker.compose.project"), labels.get("com.docker.compose.service")
        need(project in PROJECTS and service in PROJECTS[project], "CONTAINER_OWNERSHIP_INVALID")
        mounts = row.get("Mounts")
        policy = host.get("RestartPolicy")
        need(type(mounts) is list and len(mounts) <= 32 and type(policy) is dict
             and type(policy.get("Name")) is str and type(policy.get("MaximumRetryCount")) is int,
             "CONTAINER_STATE_INVALID")
        allowed = {"Type", "Name", "Source", "Destination", "Driver", "Mode", "RW", "Propagation"}
        safe_mounts = []
        for mount in mounts:
            need(type(mount) is dict and set(mount) <= allowed
                 and type(mount.get("Type")) is str and type(mount.get("Destination")) is str
                 and type(mount.get("RW")) is bool, "MOUNT_METADATA_INVALID")
            safe_mounts.append(dict(mount))
        networks = sorted(settings["Networks"])
        need(all(type(name) is str for name in networks), "NETWORK_METADATA_INVALID")
        return {
            "id": row["Id"], "image": row["Image"], "project": project, "service": service,
            "running": state["Running"], "started_at": state["StartedAt"],
            "mounts": safe_mounts, "networks": networks,
            "restart_policy": {key: policy[key] for key in ("Name", "MaximumRetryCount")},
        }

    def _inventory(self):
        applications, datastores, raw_rows = {}, {}, {}
        for project, expected in PROJECTS.items():
            raw = self._docker("ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + project)
            try:
                identifiers = raw.decode("ascii").split()
            except Exception:
                raise WindowsReadError("HOTFIX_WINDOWS_CONTAINER_ID_INVALID") from None
            need(len(identifiers) == len(expected) and len(set(identifiers)) == len(identifiers)
                 and all(HEX.fullmatch(item) for item in identifiers), "OWNED_SERVICE_SET_CHANGED")
            rows = parse(self._docker("inspect", *identifiers))
            need(type(rows) is list and len(rows) == len(expected), "OWNED_SERVICE_SET_CHANGED")
            observed = set()
            for row in rows:
                safe = self._safe_row(row)
                need(safe["project"] == project and safe["service"] not in observed
                     and safe["id"] in identifiers and safe["running"] is True, "OWNED_SERVICE_SET_CHANGED")
                observed.add(safe["service"])
                key = project + "/" + safe["service"]
                raw_rows[key] = row
                if project == "iteam_windows_transfer" and safe["service"] in {"postgres", "redis"}:
                    datastores[safe["service"]] = safe
                else:
                    applications[key] = safe
            need(observed == expected, "OWNED_SERVICE_SET_CHANGED")
        need(len(applications) == 12 and set(datastores) == {"postgres", "redis"}, "TOPOLOGY_INVALID")
        values = parse(self._docker("network", "inspect", NETWORK))
        need(type(values) is list and len(values) == 1 and type(values[0]) is dict, "CORE_NETWORK_INVALID")
        network = values[0]
        known = {value["id"] for value in [*applications.values(), *datastores.values()]}
        need(network.get("Name") == NETWORK and network.get("Internal") is True
             and type(network.get("Containers")) is dict and set(network["Containers"]) <= known
             and type(network.get("Id")) is str and HEX.fullmatch(network["Id"])
             and network.get("Driver") == "bridge"
             and type(network.get("Options")) is dict and type(network.get("Labels")) is dict,
             "CORE_NETWORK_INVALID")
        core = {key: network[key] for key in ("Id", "Name", "Internal", "Driver", "Options", "Labels")}
        return {"applications": applications, "datastores": datastores, "core_network": core}, raw_rows

    def _image(self, reference):
        values = parse(self._docker("image", "inspect", reference))
        need(type(values) is list and len(values) == 1 and type(values[0]) is dict, "LOCAL_IMAGE_REQUIRED")
        value = values[0]
        config = value.get("Config")
        need(type(config) is dict and type(config.get("Labels")) is dict, "IMAGE_METADATA_INVALID")
        labels = config["Labels"]
        env = self._environment(value)
        digests = value.get("RepoDigests")
        need(type(value.get("Id")) is str and IMAGE_ID.fullmatch(value["Id"])
             and type(digests) is list and all(type(item) is str for item in digests)
             and len(digests) <= 32 and value.get("Os") == "linux"
             and value.get("Architecture") == "amd64", "IMAGE_METADATA_INVALID")
        return {
            "id": value["Id"], "repo_digests": sorted(digests), "os": value["Os"],
            "architecture": value["Architecture"],
            "revision": labels.get("org.opencontainers.image.revision"),
            "source": labels.get("org.opencontainers.image.source"),
            "build_sha": env.get("BUILD_SHA"),
        }

    @staticmethod
    def _hash_map(value):
        need(type(value) is dict and len(value) <= 16, "BUSINESS_EXCEPTION_PLAN_INVALID")
        need(all(type(key) is str and UUID.fullmatch(key) and type(item) is str
                 and HEX.fullmatch(item) for key, item in value.items()), "BUSINESS_EXCEPTION_PLAN_INVALID")
        return value

    def _database(self, postgres, plan):
        database, user = plan.get("database"), plan.get("database_user")
        need(type(database) is str and IDENTIFIER.fullmatch(database)
             and type(user) is str and IDENTIFIER.fullmatch(user), "DATABASE_IDENTIFIERS_INVALID")
        publications = self._hash_map(plan.get("publication_exception_row_hashes"))
        runs = self._hash_map(plan.get("historical_cancelled_queued_run_hashes"))
        pub_list = ",".join("'" + key + "'" for key in sorted(publications)) or "NULL"
        run_list = ",".join("'" + key + "'" for key in sorted(runs)) or "NULL"
        # Identifier values are argv; only validated UUID literals enter this fixed SELECT.
        sql = """BEGIN READ ONLY;
SET LOCAL statement_timeout='5000ms';
SET LOCAL lock_timeout='1000ms';
SELECT json_build_object(
 'schema',(SELECT version_num FROM alembic_version),
 'database_read_only',current_setting('default_transaction_read_only'),
 'counts',json_build_object(
  'tasks',(SELECT count(*) FROM tasks WHERE upper(status::text) NOT IN ('COMPLETED','APPROVED','CANCELLED','FAILED')),
  'runs',(SELECT count(*) FROM agent_runs r LEFT JOIN tasks t ON t.id=r.task_id WHERE upper(r.status::text) NOT IN ('COMPLETED','CANCELLED','FAILED') AND NOT (upper(r.status::text)='QUEUED' AND coalesce(upper(t.status::text)='CANCELLED',false) AND r.id IN (__RUNS__))),
  'publishing',(SELECT count(*) FROM publications WHERE upper(status::text)='PUBLISHING'),
  'due',(SELECT count(*) FROM publications WHERE upper(status::text)='SCHEDULED' AND scheduled_at<=now() AND scheduled_at>=now()-interval '3600 seconds'),
  'wordpress_operations',(SELECT count(*) FROM studio_wordpress_operations WHERE upper(status::text) IN ('QUEUED','RUNNING','UNKNOWN')),
  'wordpress_revisions',(SELECT count(*) FROM studio_wordpress_revisions WHERE upper(status::text) IN ('QUEUED','RUNNING','UNKNOWN')),
  'experiments',(SELECT count(*) FROM marketing_experiments WHERE upper(status::text) IN ('APPROVED','RUNNING')),
  'creative_jobs',(SELECT count(*) FROM creative_generation_jobs WHERE upper(status::text) IN ('PENDING','RUNNING','UNKNOWN')),
  'publication_attempts',(SELECT count(*) FROM legacy_publication_attempts WHERE upper(status::text) IN ('STARTED','UNKNOWN'))),
 'publication_rows',(SELECT coalesce(json_agg(to_jsonb(p) ORDER BY id),'[]') FROM publications p WHERE id IN (__PUBS__)),
 'historical_rows',(SELECT coalesce(json_agg(to_jsonb(r) ORDER BY id),'[]') FROM agent_runs r WHERE id IN (__RUNS__)));
ROLLBACK;
""".replace("__RUNS__", run_list).replace("__PUBS__", pub_list)
        result = parse(self._docker(
            "exec", "-i", postgres["id"], "psql", "-X", "-qAt", "--no-password",
            "-v", "ON_ERROR_STOP=1", "--username", user, "--dbname", database,
            payload=sql.encode("utf-8"), maximum=30))
        need(type(result) is dict and set(result) == {
            "schema", "database_read_only", "counts", "publication_rows", "historical_rows"},
            "DATABASE_READ_INVALID")
        need(result["schema"] == SCHEMA and result["database_read_only"] in {"on", "off"},
             "SOURCE_SCHEMA_INVALID")
        counts = result["counts"]
        need(type(counts) is dict and set(counts) == COUNT_FIELDS
             and all(type(number) is int and number == 0 for number in counts.values()), "BUSINESS_NOT_IDLE")
        actual = []
        for name in ("publication_rows", "historical_rows"):
            rows = result[name]
            need(type(rows) is list and len(rows) <= 16, "BUSINESS_ROWS_INVALID")
            hashed = {}
            for row in rows:
                need(type(row) is dict and type(row.get("id")) is str and UUID.fullmatch(row["id"])
                     and row["id"] not in hashed, "BUSINESS_ROWS_INVALID")
                hashed[row["id"]] = row_hash(row)
            actual.append(hashed)
        need(actual[0] == publications and actual[1] == runs, "BUSINESS_EXCEPTION_CHANGED")
        return result["schema"], result["database_read_only"] == "on", {
            "counts": counts, "publication_exception_hashes": actual[0], "historical_run_hashes": actual[1]}

    def _task(self):
        value = parse(self._run([
            "powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-Command", TASK_READER]))
        need(type(value) is dict and set(value) == {"state", "xml_sha256"}
             and value["state"] == "Ready" and type(value["xml_sha256"]) is str
             and HEX.fullmatch(value["xml_sha256"]), "TASK_NOT_READY")
        # This is the complete Export-ScheduledTask XML, hashed in memory using
        # UTF-8 without a BOM. The admission contract pins the separately
        # captured current export hash; no stale installed XML is an authority.
        return value

    def _queues(self, backend):
        value = parse(self._docker(
            "exec", "-i", backend["id"], "python", "-B", "-",
            payload=QUEUE_OBSERVER.encode("utf-8"), maximum=45))
        need(type(value) is dict and set(value) == {
            "status", "queues", "unacked", "unknown_nonempty_lists",
            "historical_consumer", "observations", "discovery"}
            and value["status"] == "PASS", "QUEUE_READ_INVALID")
        # No raw Redis messages, key names, error class or exception text is returned.
        need(value["historical_consumer"] is False
             and value["unacked"] == [] and value["unknown_nonempty_lists"] == []
             and type(value["queues"]) is dict and type(value["observations"]) is list
             and type(value["discovery"]) is dict
             and value["discovery"].get("cursor_complete") is True, "QUEUE_STATE_NOT_SAFE")
        need(set(value["queues"]) == QUEUE_NAMES, "QUEUE_READ_INVALID")
        need(all(type(item) is dict and set(item) == {"count", "sha256"}
                 and type(item["count"]) is int and item["count"] >= 0
                 and type(item["sha256"]) is str and HEX.fullmatch(item["sha256"])
                 for item in value["queues"].values()), "QUEUE_READ_INVALID")
        discovery = value["discovery"]
        numeric_fields = {
            "scan_calls", "returned_keys", "unique_keys", "duplicate_keys",
            "type_pipeline_batches", "metadata_pipeline_batches", "max_unique_keys",
        }
        need(set(discovery) == numeric_fields | {"cursor_complete", "elapsed_seconds"}
             and all(type(discovery[key]) is int and 0 <= discovery[key] <= 250000
                     for key in numeric_fields)
             and type(discovery["elapsed_seconds"]) in (int, float)
             and math.isfinite(discovery["elapsed_seconds"])
             and 0 <= discovery["elapsed_seconds"] <= 45, "QUEUE_READ_INVALID")
        need(len(value["observations"]) <= 100, "QUEUE_READ_INVALID")
        for observation in value["observations"]:
            need(type(observation) is dict and set(observation) == {
                "kind", "role", "build_sha", "queues", "instance_id", "observed_at", "age_seconds"},
                "QUEUE_READ_INVALID")
            roles = ({"ai", "ai_control", "publication", "publication_control", "metrics",
                      "marketing_experiments"} if observation["kind"] == "worker"
                     else {"ai", "publication"} if observation["kind"] == "scheduler" else set())
            need(type(observation["role"]) is str and observation["role"] in roles
                 and type(observation["build_sha"]) is str
                 and re.fullmatch(r"[0-9a-f]{40}", observation["build_sha"])
                 and type(observation["instance_id"]) is str
                 and re.fullmatch(r"[0-9a-f]{32}", observation["instance_id"])
                 and type(observation["queues"]) is list and len(observation["queues"]) <= 16
                 and all(type(name) is str and name in QUEUE_NAMES for name in observation["queues"])
                 and all(type(observation[key]) in (int, float)
                         and math.isfinite(observation[key]) and observation[key] >= 0
                         for key in ("observed_at", "age_seconds"))
                 and observation["age_seconds"] <= 60, "QUEUE_READ_INVALID")
        return value

    def observe(self, target_refs: dict[str, str]) -> dict:
        self.deadline = time.monotonic() + WINDOW_SECONDS
        try:
            need(type(target_refs) is dict and set(target_refs) == {"backend", "frontend"},
                 "TARGET_REFS_INVALID")
            for component, reference in target_refs.items():
                need(type(reference) is str and re.fullmatch(
                    r"ghcr\.io/afkochnev/iteam-ai-marketing-" + component
                    + r"@sha256:[0-9a-f]{64}", reference), "TARGET_REFS_INVALID")
            source_hashes = self._files()
            need(source_hashes == self.expected_source_hashes, "SOURCE_FILES_CHANGED")
            context = self._context()
            plan = parse(self._file_bytes("windows/0045-plan.json"))
            binding = parse(self._file_bytes("windows/release-binding.json"))
            need(type(plan) is dict and type(binding) is dict and binding.get("release_sha") == SOURCE
                 and type(binding.get("components")) is dict
                 and set(binding["components"]) == {"backend", "frontend"}, "SOURCE_BINDING_INVALID")
            for component, image in SOURCE_IMAGES.items():
                need(type(binding["components"][component]) is dict
                     and binding["components"][component].get("local_image_id") == image,
                     "SOURCE_BINDING_INVALID")
            inventory, raw_rows = self._inventory()
            backend = inventory["applications"]["iteam_windows_transfer/backend"]
            for row in inventory["applications"].values():
                component = "frontend" if row["service"] == "frontend" else "backend"
                need(row["image"] == SOURCE_IMAGES[component], "SOURCE_IMAGE_CHANGED")
            self._validate_source_profile(raw_rows, plan)
            envs = [self._environment(raw_rows[key]) for key, row in inventory["applications"].items()
                    if row["service"] != "frontend"]
            # The application's documented default is false when this optional flag is absent.
            automation_off = all(env.get("AI_AUTOMATION_ENABLED", "false").lower()
                                 in {"false", "0"} for env in envs)
            need(automation_off, "AUTOMATION_MUST_BE_OFF")
            schema, database_read_only, business = self._database(inventory["datastores"]["postgres"], plan)
            ready = parse(self._docker(
                "exec", "-i", backend["id"], "python", "-B", "-",
                payload=READY_READER.encode("utf-8"), maximum=15))
            need(type(ready) is dict and set(ready) == {
                "build_sha", "admission_mode", "admission_protocol", "business_ready", "schema"}
                and ready["build_sha"] == SOURCE and ready["admission_mode"] == "active"
                and type(ready["admission_protocol"]) is int and ready["admission_protocol"] == 1
                and ready["business_ready"] is True and ready["schema"] == "ok", "SOURCE_NOT_READY")
            # Health omits this field in b17. Observe the role/database default,
            # not transaction_read_only (which is forced on for our own SELECT).
            ready["database_read_only"] = database_read_only
            task = self._task()
            queues = self._queues(backend)
            target_images = {component: self._image(reference) for component, reference in target_refs.items()}
            for component, image in target_images.items():
                need(target_refs[component] in image["repo_digests"]
                     and image["revision"] == TARGET and image["source"] == REPOSITORY
                     and (image["build_sha"] == TARGET if component == "backend"
                          else image["build_sha"] in {None, TARGET}), "TARGET_IMAGE_INVALID")
            recovery_images = {component: self._image(image) for component, image in SOURCE_IMAGES.items()}
            for component, image in recovery_images.items():
                need(image["id"] == SOURCE_IMAGES[component] and image["revision"] == SOURCE
                     and image["source"] == REPOSITORY
                     and (image["build_sha"] == SOURCE if component == "backend"
                          else image["build_sha"] in {None, SOURCE}), "RECOVERY_IMAGE_INVALID")
            final_inventory, _ = self._inventory()
            need(final_inventory == inventory and self._files() == source_hashes, "SOURCE_CHANGED_DURING_READ")
            self._remaining()
            return {
                "context": context, **inventory, "ready": ready, "schema": schema, "task": task,
                "source_file_hashes": source_hashes, "automation_off": automation_off,
                "business": business, "queue_snapshot": queues,
                "target_images": target_images, "recovery_images": recovery_images,
            }
        except WindowsReadError:
            raise
        except Exception:
            raise WindowsReadError("HOTFIX_WINDOWS_NATIVE_READ_INVALID") from None
