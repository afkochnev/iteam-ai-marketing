"""Exact b17 -> 0515/schema0045 Windows execution controller.

Preparation does not contact Docker, GitHub or the installed adapter. Execution
requires the built-in native backend, a new exact owner approval, and the fresh
official release gates. There is no plug-in, fixture, retry or resume CLI.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re


SOURCE_SHA = "b17f629fcb3d354b2c41ef137db4a434ddfec90f"
TARGET_SHA = "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9"
SCHEMA = "20261203_0045"
HASH_RE = re.compile(r"[a-f0-9]{64}")
OPERATION_RE = re.compile(r"0045-hotfix-[a-f0-9]{32}")
MAX_FILE_BYTES = 4 * 1024 * 1024
AUTH_KEYS = frozenset({
    "status", "operation_id", "source_release_sha", "release_sha", "schema",
    "package_sha256", "plan_sha256", "owner_sha256", "approval_receipt_sha256",
    "approval_run_id", "valid_until_utc", "emergency_containment_seconds",
})
EMERGENCY_FLAGS = (
    "barrier_blocked", "task_disabled", "applications_stopped", "database_read_only",
    "datastores_unchanged", "network_unchanged", "owned_startup_tree_contained",
)

# These are observations, not instructions that could select another operation.
# Values equal to HASH_RE require a bare SHA256; bools and ints use exact types.
PHASE_EVIDENCE = {
    "preflight": {"applications": 12, "source_observation_sha256": HASH_RE,
                  "task_state": "Ready", "local_images_verified": True,
                  "datastores_unchanged": True, "network_unchanged": True},
    "close_barrier": {"barrier": "BLOCKED"},
    "disable_task": {"task_state": "Disabled"},
    "stop_all": {"applications_stopped": 12, "graceful_shutdown": True},
    "quiescent": {"writers_stopped": True, "database_sessions": 0,
                  "active_queues_empty": True, "historical_queues_unchanged": True,
                  "datastores_unchanged": True, "network_unchanged": True},
    "fence_on": {"database_read_only": True},
    "checkpoint_restore": {"archive_sha256": HASH_RE, "baseline_sha256": HASH_RE,
                           "restore_proof_sha256": HASH_RE, "restored_schema": SCHEMA,
                           "owned_restore_removed": True, "plaintext_dump_written": False,
                           "persistent_database_writes": 0},
    "install_passive": {"package_installed": True, "passive_build_sha": TARGET_SHA,
                        "business_ready": False, "database_read_only": True},
    "verify_passive_history": {"comparison_proof_sha256": HASH_RE,
                               "history_unchanged": True, "queues_unchanged": True,
                               "roles_acl_unchanged": True},
    "prepare_activation": {"barrier": "START_ALLOWED"},
    "fence_off": {"database_read_only": False},
    "start_ordered": {"applications_started": 12},
    "verify_active": {"applications": 12, "schema": SCHEMA, "business_ready": True,
                      "new_generation_heartbeats": True, "frontend_metadata_verified": True,
                      "datastores_unchanged": True, "network_unchanged": True},
    "task_ready": {"task_state": "Ready", "task_semantics_unchanged": True},
    "mark_ready": {"barrier": "READY"},
}
# prepare_activation removes the sole passive API and creates its active-mode
# replacement stopped; the database fence is removed only after that step.
STEPS = (
    ("preflight", False), ("close_barrier", True), ("disable_task", True),
    ("stop_all", True), ("quiescent", False), ("fence_on", True),
    ("quiescent", False), ("checkpoint_restore", True), ("install_passive", True),
    ("verify_passive_history", False), ("quiescent", False),
    ("prepare_activation", True), ("fence_off", True), ("start_ordered", True),
    ("verify_active", False), ("task_ready", True), ("mark_ready", True),
)


class ExecutionError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise ExecutionError(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def phase_proof(auth, phase, evidence):
    """The native backend may use the same deterministic proof envelope."""
    return {"status": "VERIFIED", "phase": phase, "binding_sha256": digest(auth),
            "evidence": evidence}


def _utc(value):
    require(type(value) is str and len(value) <= 64, "APPROVAL_TIME_INVALID")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ExecutionError("APPROVAL_TIME_INVALID") from None
    require(parsed.tzinfo is not None, "APPROVAL_TIME_INVALID")
    return parsed.astimezone(timezone.utc)


def validate_authorization(value, owner_sha256, now):
    require(type(value) is dict and set(value) == AUTH_KEYS, "AUTHORIZATION_SCHEMA_INVALID")
    require(value["status"] == "AUTHORIZED" and value["source_release_sha"] == SOURCE_SHA
            and value["release_sha"] == TARGET_SHA and value["schema"] == SCHEMA,
            "AUTHORIZATION_IDENTITY_INVALID")
    require(type(value["operation_id"]) is str and OPERATION_RE.fullmatch(value["operation_id"]),
            "AUTHORIZATION_OPERATION_INVALID")
    require(all(type(value[name]) is str and HASH_RE.fullmatch(value[name])
                for name in ("package_sha256", "plan_sha256", "owner_sha256")),
            "AUTHORIZATION_HASH_INVALID")
    require(type(value["approval_receipt_sha256"]) is str
            and re.fullmatch(r"sha256:[a-f0-9]{64}", value["approval_receipt_sha256"]),
            "AUTHORIZATION_HASH_INVALID")
    require(type(owner_sha256) is str and HASH_RE.fullmatch(owner_sha256)
            and value["owner_sha256"] == owner_sha256, "EXPLICIT_OWNER_HASH_MISMATCH")
    require(type(value["approval_run_id"]) is int and value["approval_run_id"] > 0,
            "AUTHORIZATION_RUN_INVALID")
    require(type(value["emergency_containment_seconds"]) is int
            and value["emergency_containment_seconds"] == 600,
            "EMERGENCY_SCOPE_INVALID")
    require(isinstance(now, datetime) and now.tzinfo is not None, "UTC_CLOCK_REQUIRED")
    seconds = (_utc(value["valid_until_utc"]) - now).total_seconds()
    require(0 < seconds <= 3600, "APPROVAL_EXPIRED_OR_INVALID")
    return value


def validate_phase(value, phase, auth):
    require(type(value) is dict
            and set(value) == {"status", "phase", "binding_sha256", "evidence"}
            and value["status"] == "VERIFIED" and value["phase"] == phase
            and value["binding_sha256"] == digest(auth), "PHASE_PROOF_INVALID")
    expected = PHASE_EVIDENCE[phase]
    evidence = value["evidence"]
    require(type(evidence) is dict and set(evidence) == set(expected), "PHASE_EVIDENCE_INVALID")
    for key, wanted in expected.items():
        actual = evidence[key]
        if wanted is HASH_RE:
            require(type(actual) is str and HASH_RE.fullmatch(actual), "PHASE_EVIDENCE_INVALID")
        else:
            require(type(actual) is type(wanted) and actual == wanted, "PHASE_EVIDENCE_INVALID")
    return value


def validate_emergency(value, auth):
    expected = {"status", "binding_sha256", "emergency_containment_seconds", "errors"} | set(EMERGENCY_FLAGS)
    require(type(value) is dict and set(value) == expected, "EMERGENCY_PROOF_INVALID")
    require(value["binding_sha256"] == digest(auth)
            and type(value["emergency_containment_seconds"]) is int
            and value["emergency_containment_seconds"] == 600,
            "EMERGENCY_PROOF_INVALID")
    require(all(type(value[key]) is bool for key in EMERGENCY_FLAGS)
            and type(value["errors"]) is list and len(value["errors"]) <= 32
            and all(type(item) is str and re.fullmatch(r"[A-Z0-9_]{1,100}", item)
                    for item in value["errors"]), "EMERGENCY_PROOF_INVALID")
    complete = all(value[key] for key in EMERGENCY_FLAGS) and not value["errors"]
    require(value["status"] == ("CONTAINED" if complete else "PARTIAL_REVIEW_REQUIRED"),
            "EMERGENCY_PROOF_INVALID")
    return value


def _safe_code(error):
    value = getattr(error, "code", "")
    return value if type(value) is str and re.fullmatch(r"[A-Z0-9_]{1,100}", value) else "EXECUTION_FAILED_REVIEW_REQUIRED"


def _host_lock_path(root):
    root = Path(root)
    require(root.is_absolute() and root.is_dir() and root.resolve() == root,
            "EXCLUSIVE_OPERATION_PATHS_REQUIRED")
    return root / "private/hotfix-0045-execution/execution.lock"


@contextmanager
def _exclusive_lock(path):
    """Never remove a pre-existing/stale lock or silently recover another run."""
    path = Path(path)
    require(path.is_absolute() and path.parent.is_dir()
            and path.parent.resolve() == path.parent and not path.exists()
            and not path.is_symlink(), "NEW_EXCLUSIVE_OPERATION_REQUIRED")
    descriptor = None
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(descriptor, canonical({"version": 1, "result_type": "HOTFIX_0045_WINDOWS_HOST_LOCK"}))
        os.fsync(descriptor)
        yield path
    finally:
        if descriptor is not None:
            os.close(descriptor)
            path.unlink()


@contextmanager
def host_lock(root):
    """Serialize controller and standalone lifecycle startup on the same host.

    The operation directory must already exist following authorization. Merely
    acquiring this lock cannot approve startup or create/recover an operation.
    A read-only bridge attachment does not acquire this lifecycle lock.
    """
    with _exclusive_lock(_host_lock_path(root)) as path:
        yield path


class Controller:
    """No retry/resume. A failed operation always needs a new reviewed decision."""
    def __init__(self, backend, journal_path, lock_path, owner_sha256, *, now=None):
        self.backend = backend
        self.journal_path, self.lock_path = Path(journal_path), Path(lock_path)
        self.owner_sha256 = owner_sha256
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.auth = None
        self.events = []
        self.mutation_started = False
        self._emergency_attempted = False
        self._emergency_proof = None
        self._journal = None

    def _fresh(self, *, refresh):
        value = self.backend.authorize() if refresh else self.auth
        validate_authorization(value, self.owner_sha256, self.now())
        if self.auth is None:
            # Canonical roundtrip prevents mutable backend references from changing
            # the controller's already-authorized identity after validation.
            self.auth = json.loads(canonical(value))
        else:
            require(value == self.auth, "AUTHORIZATION_BINDING_CHANGED")

    @contextmanager
    def _claim(self):
        require(self.journal_path.is_absolute() and self.lock_path.is_absolute()
                and self.journal_path != self.lock_path, "EXCLUSIVE_OPERATION_PATHS_REQUIRED")
        require(self.journal_path.parent.is_dir() and self.lock_path.parent.is_dir()
                and self.journal_path.parent.resolve() == self.journal_path.parent
                and self.lock_path.parent.resolve() == self.lock_path.parent,
                "EXCLUSIVE_OPERATION_PATHS_REQUIRED")
        require(not self.journal_path.exists() and not self.journal_path.is_symlink()
                and not self.lock_path.exists() and not self.lock_path.is_symlink(),
                "NEW_EXCLUSIVE_OPERATION_REQUIRED")
        root = getattr(self.backend, "root", None)
        if root is not None:
            require(self.lock_path == _host_lock_path(root), "EXCLUSIVE_OPERATION_PATHS_REQUIRED")
            lock_context = host_lock(root)
        else:
            # Only programmatic test backends have no installed-root identity.
            # Production offers no backend selection/import option.
            lock_context = _exclusive_lock(self.lock_path)
        with lock_context:
            try:
                self._journal = self.journal_path.open("x", encoding="utf-8", newline="\n")
                yield
            finally:
                if self._journal is not None:
                    self._journal.close()
                    self._journal = None

    def _event(self, phase, proof=None):
        self.events.append({"phase": phase, "at_utc": self.now().astimezone(timezone.utc).isoformat(),
                            "proof": proof})
        record = {"version": 1, "result_type": "HOTFIX_0045_WINDOWS_EXECUTION_JOURNAL",
                  "operation_id": self.auth["operation_id"], "release_sha": TARGET_SHA,
                  "binding_sha256": digest(self.auth), "mutation_started": self.mutation_started,
                  "phase": phase, "events": self.events}
        require(self._journal is not None, "EXCLUSIVE_JOURNAL_REQUIRED")
        self._journal.seek(0)
        self._journal.write(canonical(record).decode("utf-8") + "\n")
        self._journal.truncate()
        self._journal.flush()
        os.fsync(self._journal.fileno())

    def _step(self, phase, mutation):
        self._fresh(refresh=mutation)
        if mutation:
            # Even a partial/throwing first mutation must enter containment.
            self.mutation_started = True
        if phase in {"fence_on", "fence_off"}:
            value = self.backend.fence(phase == "fence_on")
        else:
            value = getattr(self.backend, phase)()
        validate_phase(value, phase, self.auth)
        self._fresh(refresh=False)
        self._event(phase, value)

    def _failure(self, error):
        code = _safe_code(error)
        emergency = None
        if self.mutation_started and not self._emergency_attempted:
            self._emergency_attempted = True
            try:
                # The already-approved emergency budget remains usable after
                # expiry. Never put a new network/owner gate before containment.
                self._emergency_proof = validate_emergency(self.backend.emergency(code), self.auth)
            except BaseException:
                self._emergency_proof = {"status": "UNCONFIRMED_REVIEW_REQUIRED"}
        if self.mutation_started:
            emergency = self._emergency_proof
        result = {"status": "BLOCKED", "code": code, "release_sha": TARGET_SHA,
                  "mutation_started": self.mutation_started, "emergency": emergency,
                  "automatic_rollback_performed": False, "automatic_retry_performed": False}
        if self._journal is not None:
            try:
                self._event("FAILED_REVIEW_REQUIRED", result)
            except BaseException:
                result["journal_failure"] = True
        return result

    def execute(self):
        try:
            self._fresh(refresh=True)
            with self._claim():
                try:
                    self._event("AUTHORIZED")
                    for phase, mutation in STEPS:
                        self._step(phase, mutation)
                    self._event("READY")
                    return {"status": "READY", "release_sha": TARGET_SHA, "schema": SCHEMA,
                            "operation_id": self.auth["operation_id"], "applications": 12,
                            "binding_sha256": digest(self.auth), "journal_sha256": hashlib.sha256(
                                self.journal_path.read_bytes()).hexdigest()}
                except BaseException as error:
                    return self._failure(error)
        except BaseException as error:
            return self._failure(error)


def _plain_bytes(path):
    path = Path(path)
    require(path.is_absolute() and path.is_file() and not path.is_symlink()
            and path.resolve() == path and 0 < path.stat().st_size <= MAX_FILE_BYTES,
            "REVIEW_FILE_UNSAFE")
    data = path.read_bytes()
    require(0 < len(data) <= MAX_FILE_BYTES, "REVIEW_FILE_UNSAFE")
    return data


def validate_package_files(package, plan):
    package = Path(package)
    require(package.is_absolute() and package.is_dir() and package.resolve() == package,
            "REVIEW_PACKAGE_UNSAFE")
    for relative, expected in plan["package_files"].items():
        parsed = PurePosixPath(relative)
        require(type(relative) is str and not parsed.is_absolute()
                and parsed.as_posix() == relative and ".." not in parsed.parts
                and "\\" not in relative, "REVIEW_PACKAGE_PATH_INVALID")
        data = _plain_bytes(package.joinpath(*parsed.parts))
        require(hashlib.sha256(data).hexdigest() == expected, "REVIEW_PACKAGE_FILE_CHANGED")
    return digest({"version": 1, "files": plan["package_files"]})


def prepare_review(root, package, plan_path, output):
    """Validate already-prepared local files; never observe or mutate the runtime."""
    from hotfix_0045_windows_execution_contract import validate_plan
    root, package, plan_path, output = map(Path, (root, package, plan_path, output))
    raw = _plain_bytes(plan_path)
    plan = validate_plan(json.loads(raw))
    require(raw == canonical(plan), "CANONICAL_PLAN_BYTES_REQUIRED")
    require(root.is_absolute() and root.is_dir() and root.resolve() == root
            and str(root) == plan["target_root"], "EXACT_TARGET_ROOT_REQUIRED")
    package_hash = validate_package_files(package, plan)
    require(hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == plan["controller_sha256"],
            "RUNNING_CONTROLLER_NOT_PACKAGE_BOUND")
    require(output.is_absolute() and output.parent.is_dir()
            and output.parent.resolve() == output.parent and not output.exists()
            and not output.is_symlink() and output != root
            and not output.is_relative_to(package)
            and not {"windows", "private", "tools", ".git"}.intersection(
                part.casefold() for part in output.parts), "NEW_REVIEW_OUTPUT_REQUIRED")
    record = {"version": 1, "result_type": "HOTFIX_0045_WINDOWS_EXECUTION_REVIEW",
              "status": "READY_FOR_REVIEW", "source_release_sha": SOURCE_SHA,
              "release_sha": TARGET_SHA, "schema": SCHEMA,
              "plan_sha256": hashlib.sha256(raw).hexdigest(), "package_sha256": package_hash,
              "controller_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "reviewed_phase_order": [phase for phase, _ in STEPS],
              "installation_authorized": False, "activation_authorized": False,
              "native_observations_performed": False, "working_system_modified": False,
              "owner_approval_created": False, "official_receipt_refreshed": False}
    output.mkdir(mode=0o700)
    (output / "execution-review.json").write_bytes(canonical(record) + b"\n")
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("prepare-review", help="validate local review files only")
    execute = commands.add_parser("execute", help="future owner-approved native execution")
    for command in (review, execute):
        command.add_argument("--root", required=True, type=Path)
        command.add_argument("--package", required=True, type=Path)
        command.add_argument("--plan", required=True, type=Path)
    review.add_argument("--output", required=True, type=Path)
    execute.add_argument("--owner", required=True, type=Path)
    execute.add_argument("--owner-sha256", required=True)
    execute.add_argument("--approval-run", required=True, type=int)
    execute.add_argument("--cosign", required=True)
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "prepare-review":
            result = prepare_review(arguments.root, arguments.package, arguments.plan, arguments.output)
        else:
            # Import only the built-in implementation; no module/callback selection
            # or claimed PASS artifact is exposed through production arguments.
            from hotfix_0045_windows_native import NativeBackend
            require(arguments.root.is_absolute() and arguments.root.resolve() == arguments.root,
                    "EXACT_TARGET_ROOT_REQUIRED")
            backend = NativeBackend(arguments.root, arguments.package, arguments.plan,
                                    arguments.owner, arguments.owner_sha256,
                                    arguments.approval_run, arguments.cosign)
            auth = backend.authorize()
            validate_authorization(auth, arguments.owner_sha256, datetime.now(timezone.utc))
            directory = arguments.root / "private/hotfix-0045-execution"
            require(directory.resolve() == directory, "EXCLUSIVE_OPERATION_PATHS_REQUIRED")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            result = Controller(backend, directory / (auth["operation_id"] + ".json"),
                                directory / "execution.lock", arguments.owner_sha256).execute()
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in {"READY_FOR_REVIEW", "READY"} else 1
    except BaseException as error:
        print(json.dumps({"status": "BLOCKED", "code": _safe_code(error)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
