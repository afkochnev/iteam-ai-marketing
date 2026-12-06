"""Pure, exact b17 -> signed-0515 Windows plan and human-approval contract.

This module cannot create approval, contact GitHub, inspect native state or mutate
an installation. The executor must authenticate every claimed official release
field afresh. A hash of caller-supplied JSON is never an authority by itself.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import PurePosixPath, PureWindowsPath
import re
from types import MappingProxyType

from hotfix_0045_profiles import get_profile
from hotfix_0045_windows_admission import (
    APPLICATIONS, BUILD_RUN, PROFILE, RECOVERY_POLICY, SCHEMA, SOURCE_BASELINE_SHA256,
    SOURCE_FILES as _SOURCE_FILES, SOURCE_IMAGES as _SOURCE_IMAGES, SOURCE_SHA,
    TARGET_REFS as _TARGET_REFS, TARGET_SHA, TASK_XML_SHA256,
)

PLAN_TYPE = "HOTFIX_0045_WINDOWS_EXECUTION_PLAN"
OWNER_TYPE = "HOTFIX_0045_WINDOWS_OWNER_APPROVAL"
OPERATION = "apply-hotfix-0045-0515"
OWNER_SCOPE = "windows-hotfix-0045-0515-execution"
CONTROLLER_PATH = "scripts/hotfix_0045_windows_execution.py"
ALLOWED_PACKAGE_FILES = frozenset({
    "scripts/" + name + ".py" for name in (
        "hotfix_0045_windows_execution", "hotfix_0045_windows_execution_contract",
        "hotfix_0045_windows_native", "hotfix_0045_windows_start",
        "hotfix_0045_windows_admission", "hotfix_0045_windows_reader",
        "hotfix_0045_windows_queue_observer", "hotfix_0045_release",
        "hotfix_0045_profiles", "hotfix_0045_binding", "release_ops",
    )
}) | frozenset({
    "infra/release/" + name + ".json" for name in (
        "hotfix-0045-windows-source-baseline", "hotfix-0045-protection",
        "main-protection", "production-environment",
    )
})
SOURCE_ANCHORS_SHA256 = "554a351f6c25968c7ec3236dc71913061234de0ac3ccc5e36d0e7b309addc9af"
SOURCE_BRIDGE = MappingProxyType({
    "pid": 20744,
    "created_ticks": 134410223315679863,
    "executable": r"C:\Users\Aleksandr\AppData\Local\Python\pythoncore-3.13-64\python.exe",
    "script_sha256": "3842fd4c9dae49a87f77fe06d1e374d6fbf8305ba182888b79667d7f470aa819",
    "profile_sha256": "17b631c87f78b12d102504bcd9060f1866541ec400c5f3ef9df560365a74efa9",
})
BRIDGE_PORTS = (3000, 8000)
TARGET_TREE = get_profile(PROFILE).app_tree
PROFILE_SHA256 = get_profile(PROFILE).identity["profile_sha256"]
TARGET_REFS = MappingProxyType(dict(_TARGET_REFS))
SOURCE_IMAGES = MappingProxyType(dict(_SOURCE_IMAGES))
SOURCE_FILES = MappingProxyType(dict(_SOURCE_FILES))
EMERGENCY_SCOPE = ("CLOSE_BARRIER", "STOP_OWNED_APPLICATIONS", "VERIFY_STOPPED", "FENCE_DATABASE_READONLY")
SAFETY_FLAGS = MappingProxyType({
    "all_12_writers_stop": True,
    "database_default_readonly_fence": True,
    "fresh_checkpoint_before_install": True,
    "actual_restore_before_install": True,
    "no_ddl": True,
    "no_downgrade": True,
    "no_replay_or_purge": True,
    "preserve_datastore_anchors": True,
    "automation_enabled": False,
    "target_restart_policy": "no",
    "passive_provider_credentials_empty": True,
    "passive_internal_network_only": True,
    "new_paid_model_calls": 0,
    "new_publication_tests": 0,
    "new_business_records": 0,
    "physical_windows_reboot": False,
})
PLAN_FIELDS = frozenset({
    "version", "result_type", "operation", "target_root", "source_release_sha", "release_sha",
    "source_schema", "target_schema", "target_tree", "profile", "profile_sha256", "build_run_id",
    "target_refs", "target_local_images", "source_recovery_images", "source_baseline_sha256",
    "source_file_hashes", "source_preflight_sha256", "source_observation_sha256", "source_task_sha256",
    "private_bindings_sha256", "source_anchors", "source_bridge", "application_services", "controller_sha256", "package_files",
    "approval_run_id", "approval_receipt_sha256", "approval_valid_until_utc", "maintenance_window_minutes",
    "emergency_containment_seconds", "emergency_scope", "failure_policy",
}) | frozenset(SAFETY_FLAGS)
OWNER_COPIED_FIELDS = (
    "approval_run_id", "approval_receipt_sha256", "source_release_sha", "release_sha",
    "source_schema", "target_schema", "profile", "profile_sha256", "build_run_id", "failure_policy",
    "maintenance_window_minutes", "emergency_containment_seconds", "emergency_scope",
)
OWNER_FIELDS = frozenset({
    "version", "result_type", "approved", "scope", "operation_id", "plan_sha256", "package_sha256",
    "issued_at_utc", "expires_at_utc", *OWNER_COPIED_FIELDS,
})
IMAGE_FIELDS = frozenset({"id", "repo_digests", "os", "architecture", "revision", "source", "build_sha"})
REPOSITORY = "https://github.com/afkochnev/iteam-ai-marketing"


class ExecutionContractError(RuntimeError):
    """Fixed errors only: no caller values, paths, credentials or raw JSON."""


def require(value, code):
    if not value:
        raise ExecutionContractError("HOTFIX0045_EXECUTION_" + code)


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise ExecutionContractError("HOTFIX0045_EXECUTION_CANONICAL_JSON_INVALID") from None


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _hash(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _prefixed_hash(value):
    return type(value) is str and re.fullmatch(r"sha256:[a-f0-9]{64}", value) is not None


def _same(left, right):
    # Python equality accepts True == 1. Canonical JSON preserves that difference.
    return canonical(left) == canonical(right)


def _utc(value):
    require(type(value) is str and 0 < len(value) <= 64, "UTC_TIMESTAMP_REQUIRED")
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ExecutionContractError("HOTFIX0045_EXECUTION_UTC_TIMESTAMP_REQUIRED") from None
    require(stamp.tzinfo is not None and stamp.utcoffset() == timedelta(0), "UTC_TIMESTAMP_REQUIRED")
    return stamp.astimezone(timezone.utc)


def _root(value):
    require(type(value) is str and 0 < len(value) <= 2048 and not any(c in value for c in "\r\n\0%"),
            "EXACT_LOCAL_WINDOWS_ROOT_REQUIRED")
    path = PureWindowsPath(value)
    require(path.is_absolute() and re.fullmatch(r"[A-Za-z]:", path.drive)
            and ".." not in path.parts and len(path.parts) > 1, "EXACT_LOCAL_WINDOWS_ROOT_REQUIRED")


def _files(value, controller_hash):
    require(type(value) is dict and 1 <= len(value) <= 256, "PACKAGE_FILE_HASHES_REQUIRED")
    normalized = set()
    for name, fingerprint in value.items():
        require(type(name) is str and name in ALLOWED_PACKAGE_FILES and 0 < len(name) <= 240 and "\\" not in name
                and ":" not in name and not any(c in name for c in "\r\n\0"), "PACKAGE_PATH_INVALID")
        path = PurePosixPath(name)
        require(not path.is_absolute() and str(path) == name and not {".", "..", "private", ".git", ".env"}.intersection(
            part.casefold() for part in path.parts) and _hash(fingerprint), "PACKAGE_PATH_INVALID")
        require(name.casefold() not in normalized, "PACKAGE_PATH_DUPLICATE")
        normalized.add(name.casefold())
    require(value.get(CONTROLLER_PATH) == controller_hash, "CONTROLLER_PACKAGE_BINDING_REQUIRED")


def _images(images, *, target):
    require(type(images) is dict and set(images) == {"backend", "frontend"}, "BOTH_IMAGE_IDENTITIES_REQUIRED")
    for component, row in images.items():
        require(type(row) is dict and set(row) == IMAGE_FIELDS and _prefixed_hash(row.get("id"))
                and type(row["repo_digests"]) is list and len(row["repo_digests"]) <= 64
                and all(type(ref) is str and 0 < len(ref) <= 512 for ref in row["repo_digests"])
                and len(set(row["repo_digests"])) == len(row["repo_digests"])
                and row["os"] == "linux" and row["architecture"] == "amd64" and row["source"] == REPOSITORY,
                "LOCAL_IMAGE_IDENTITY_INVALID")
        expected = TARGET_SHA if target else SOURCE_SHA
        require(row["revision"] == expected and (row["build_sha"] == expected if component == "backend"
                else row["build_sha"] in (None, expected)), "LOCAL_IMAGE_REVISION_INVALID")
        if target:
            require(TARGET_REFS[component] in row["repo_digests"], "EXACT_TARGET_REGISTRY_DIGEST_REQUIRED")
        else:
            require(row["id"] == SOURCE_IMAGES[component], "EXACT_SOURCE_RECOVERY_IMAGE_REQUIRED")


def validate_plan(plan):
    require(type(plan) is dict and set(plan) == PLAN_FIELDS, "EXACT_PLAN_FIELDS_REQUIRED")
    exact = {
        "version": 1, "result_type": PLAN_TYPE, "operation": OPERATION,
        "source_release_sha": SOURCE_SHA, "release_sha": TARGET_SHA,
        "source_schema": SCHEMA, "target_schema": SCHEMA, "target_tree": TARGET_TREE,
        "profile": PROFILE, "profile_sha256": PROFILE_SHA256, "build_run_id": BUILD_RUN,
        "target_refs": dict(TARGET_REFS), "source_baseline_sha256": SOURCE_BASELINE_SHA256,
        "source_file_hashes": dict(SOURCE_FILES), "source_task_sha256": TASK_XML_SHA256,
        "source_bridge": dict(SOURCE_BRIDGE),
        "emergency_containment_seconds": 600, "emergency_scope": list(EMERGENCY_SCOPE),
        "failure_policy": RECOVERY_POLICY, **SAFETY_FLAGS,
    }
    require(all(_same(plan.get(key), value) for key, value in exact.items()), "EXACT_0515_PLAN_REQUIRED")
    _root(plan["target_root"])
    require(all(_hash(plan[key]) for key in (
        "source_preflight_sha256", "source_observation_sha256", "private_bindings_sha256", "controller_sha256")),
        "FROZEN_PLAN_BINDINGS_REQUIRED")
    require(type(plan["source_anchors"]) is dict and set(plan["source_anchors"]) == {
        "applications", "datastores", "core_network"} and digest(plan["source_anchors"]) == SOURCE_ANCHORS_SHA256,
        "REVIEWED_SOURCE_ANCHORS_REQUIRED")
    services = plan["application_services"]
    require(type(services) is list and len(services) == 12 and all(type(v) is str for v in services)
            and set(services) == APPLICATIONS, "EXACT_12_APPLICATIONS_REQUIRED")
    require(type(plan["approval_run_id"]) is int and plan["approval_run_id"] > 0
            and _prefixed_hash(plan["approval_receipt_sha256"]), "OFFICIAL_APPROVAL_BINDING_REQUIRED")
    _utc(plan["approval_valid_until_utc"])
    require(type(plan["maintenance_window_minutes"]) is int and 1 <= plan["maintenance_window_minutes"] <= 90,
            "BOUNDED_WINDOW_REQUIRED")
    _images(plan["target_local_images"], target=True)
    _images(plan["source_recovery_images"], target=False)
    _files(plan["package_files"], plan["controller_sha256"])
    return deepcopy(plan)


def _parse_owner(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "DUPLICATE_OWNER_FIELD")
            value[key] = item
        return value
    def constant(_):
        raise ExecutionContractError("HOTFIX0045_EXECUTION_OWNER_JSON_INVALID")
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs, parse_constant=constant)
    except ExecutionContractError:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise ExecutionContractError("HOTFIX0045_EXECUTION_OWNER_JSON_INVALID") from None


def validate_owner(raw, expected_sha256, plan, plan_sha256, package_sha256, now_utc):
    """Validate already personally approved bytes; never manufacture approval.

    expected_sha256 is mandatory external input. The executor must obtain it
    from the explicit owner decision, not infer authority from the same JSON.
    Official run/receipt freshness and current native state are rechecked by
    the executor before every normal mutation; this pure validator has no I/O.
    """
    validate_plan(plan)
    require(type(raw) is bytes and 0 < len(raw) <= 128 * 1024, "BOUNDED_OWNER_BYTES_REQUIRED")
    require(all(_hash(value) for value in (expected_sha256, plan_sha256, package_sha256)), "EXPLICIT_OWNER_HASH_REQUIRED")
    require(hashlib.sha256(raw).hexdigest() == expected_sha256, "OWNER_BYTES_HASH_MISMATCH")
    require(digest(plan) == plan_sha256, "PLAN_BYTES_BINDING_MISMATCH")
    require(digest({"version": 1, "files": plan["package_files"]}) == package_sha256, "PACKAGE_BINDING_MISMATCH")
    owner = _parse_owner(raw)
    require(type(owner) is dict and set(owner) == OWNER_FIELDS, "EXACT_OWNER_FIELDS_REQUIRED")
    expected = {"version": 1, "result_type": OWNER_TYPE, "approved": True, "scope": OWNER_SCOPE,
                "plan_sha256": plan_sha256, "package_sha256": package_sha256,
                **{key: plan[key] for key in OWNER_COPIED_FIELDS}}
    require(all(_same(owner.get(key), value) for key, value in expected.items()), "NEW_EXPLICIT_OWNER_SCOPE_REQUIRED")
    require(type(owner["operation_id"]) is str and re.fullmatch(r"0045-hotfix-[a-f0-9]{32}", owner["operation_id"]),
            "FRESH_OPERATION_ID_REQUIRED")
    require(type(now_utc) is datetime and now_utc.tzinfo is not None and now_utc.utcoffset() == timedelta(0),
            "TRUSTED_UTC_CLOCK_REQUIRED")
    issued, expires = _utc(owner["issued_at_utc"]), _utc(owner["expires_at_utc"])
    official_expires = _utc(plan["approval_valid_until_utc"])
    require(official_expires - timedelta(hours=1) <= issued <= now_utc < expires <= official_expires
            and issued < expires <= issued + timedelta(minutes=plan["maintenance_window_minutes"]),
            "OWNER_OR_OFFICIAL_APPROVAL_EXPIRED")
    return deepcopy(owner)