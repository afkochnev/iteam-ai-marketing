"""Exact b17 -> 0515 Windows preflight; never an installer or activation token.

Only a fresh call to the unchanged official verifier is a release trust input.
Native observations are collected twice through the bounded read-only reader.
There is deliberately no command to apply, stop, start, fence, migrate or recover.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
import time

from hotfix_0045_binding import _validated_images
from hotfix_0045_release import (verify_approved, trusted_run, approval_history,
                                production_policy, maintenance_policy)
import release_ops as ops
from hotfix_0045_windows_reader import WindowsReader, WindowsReadError

SOURCE_SHA = "b17f629fcb3d354b2c41ef137db4a434ddfec90f"
TARGET_SHA = "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9"
VERIFIER_SHA = "89640ed3a1232607f4d5102855412c5015980ef4"
SCHEMA = "20261203_0045"
PROFILE = "cta-diag-0515-v2"
BUILD_RUN = 47647878195
SOURCE_BASELINE_SHA256 = "85d49d32a2cbeb14a93f4edcf3cdc8c2ff9f1e00520d89806761373a0de68a03"
TASK_XML_SHA256 = "b6db7efccaf17ef2da12ec816660f117bf810940c5120cdb69a5e269b2b883fc"
TARGET_REFS = {
    "backend": "ghcr.io/afkochnev/iteam-ai-marketing-backend@sha256:3c58d43307c69d91ea90c2e43ac9427444288545f0f76705b483cee801eaae5d",
    "frontend": "ghcr.io/afkochnev/iteam-ai-marketing-frontend@sha256:2e32883366ac2395937a8d48cd934468e3f57f70df06cd77d504826e3b9254a5",
}
SOURCE_IMAGES = {
    "backend": "sha256:f1b4973dc5e3be911725b6e189d375e8beab0818361ec4f8994947a345158840",
    "frontend": "sha256:d547a6f6f16a46f14b9ff5f3442c9a89609389ae1348e1913a48b80a83a32d07",
}
# Public accepted source package fingerprints, not registry/config-digest claims.
SOURCE_FILES = {
    "tools/windows_0045_rollout.py": "f75663e12b2d005244f1910da475ced9f415240875952649938c734809f97cd8",
    "tools/windows_0045_contract.py": "2aff1a6750211179c5e2a6a34b94c138e88ef6f793ccd84ec4d5a952908abc0b",
    "tools/windows_0045_inventory.py": "9d4385f0af422155e1b84be82b85340eaab00c054957712a29d8d7f3e16f35fa",
    "tools/windows_0045_compare.py": "fea223927f37d7ab345d0c50b4b953d3ff927cfabe2a3ecae2bedb7a9d45355d",
    "tools/windows_0045_publishing_runtime.py": "d34b1d6d46040b662a341731e285560b19dd372f92e82d51207e2f4d93e79e49",
    "windows/release-binding.json": "37e869cdcab5ed0c1aa31214984274fbe7e340f1283feac5b5044fc0209f534a",
    "windows/0045-plan.json": "0f48bc0b5cd5b8bc65ff3dbf18c7da612910a8626d50ef22b27355aa2d127d78",
    "windows/0045-admission.json": "f76203b6fcd315d3d0e4e0c78c94a3bf6177589bbeeb6382b27ebad0953c05e3",
    "windows/queue-preservation-baseline.json": "9b3237df9e06092d44b94d77db03f3d1f6ca46e3598112f29308d75d14441220",
    "windows/compose.windows.yaml": "c24ffe0d5ec1cfbadbe482dc48f6fd4bca12815f54b3c3c22b72d102f0b32370",
}
VERIFIER_FILES = {
    "hotfix_0045_release.py": "6b6acf2cfea3c4f53b39060abc396665eb6c6843a739d2b5d49ad45eecb09ba2",
    "hotfix_0045_profiles.py": "d8e5d0cfbcaf137932c97e811ba37c158b1597d6dcba11099ca4558f22c45550",
    "hotfix_0045_binding.py": "b688fbbad43068c63667572d73c5885b617568c5611a000e49b47dfd69d5142e",
    "release_ops.py": "0b46a2e50158e25d45c5352ada032e17ac03c01348ad30caf86d973a59f5fcfb",
}
EXCEPTIONS = {
    "39f2104f-d6a3-48a3-9584-7d4bac1690a1": "e5fe6333096a324f76f714bb3c53476970c667e3e86318984b4f8b72a6aaa17a",
    "fa976a7e-db5a-4a58-9ad5-d374fc921e56": "c208b26ff7bfa0b4d86d9c4c3aa61ccc551dac46e575688296844b83b44fdc06",
}
HISTORICAL_RUNS = {
    "32b8fe78-2eec-4a12-80da-250bf04fdd78": "ca507393f8a45c1b8ba0f0b116ca1b85ffe82242850aa4152ea1994fff5469cc",
    "6213083e-d8de-4c3f-aaa3-c67abda81862": "9ada9c05d714d2f4e2380431ae8b65f47be6e4a816c7c3657e15836c4dde7d65",
    "634145bd-2edc-4789-89ca-b811a30b3d55": "ea512677268b033a52478cb2828cd0e0e6306cb1bd41a6441c3f9d06971647db",
    "8467dbde-7dfc-4ec1-bbee-2698a9bdbb9b": "faf0370aebf092aa3b02ad46268b81a7f20ee266fe9370e9c007436d20e99ba5",
    "8d4655e1-9682-4e39-9867-47b020c6009b": "4b6a12c9827e715ca0c3ff3af7d6247cb5c9412d00164676e8511141d2888054",
}
HISTORICAL_QUEUES = {
    "ai": {"count": 1, "sha256": "43c44e3fa546b5904164a0bfd216cc62537179e0081d51257e5e327c9018cb2e"},
    "ai_control": {"count": 0, "sha256": "1f7c5d114ddc6ec2853d7628d26c604e9c85cc8de113364b561eff1141315981"},
    "ai_live_test": {"count": 1, "sha256": "c777f7d83a7e48eb2ed84af7384094d7bd6e151b5c64c7b0809bbf9ccec4a157"},
    "metrics": {"count": 84, "sha256": "fb95e500991047990aba71836ba52a7e10611a40e19dc2042feb1f4248303f3f"},
}
ACTIVE_QUEUES = frozenset({"ai_execution", "ai_orchestration", "ai_isolated", "publication",
                         "publication_control", "provider_metrics", "marketing_experiments",
                         "user_posts", "studio_wordpress", "unrouted", "celery"})
BUSINESS_COUNTS = frozenset({"tasks", "runs", "publishing", "due", "wordpress_operations",
                             "wordpress_revisions", "experiments", "creative_jobs", "publication_attempts"})
PROJECTS = {
    "iteam_windows_transfer": {"backend", "frontend"},
    "iteam_windows_publishing": {"publication_worker", "publication_control_worker", "publication_scheduler"},
    "iteam_windows_metrics": {"metrics_worker", "marketing_experiments_worker"},
    "iteam_windows_user_posts": {"user_post_worker"},
    "iteam_windows_wordpress": {"studio_wordpress_worker"},
    "iteam_windows_ai": {"ai_worker", "ai_control_worker", "ai_scheduler"},
}
APPLICATIONS = frozenset(p + "/" + s for p, ss in PROJECTS.items() for s in ss)
HEARTBEATS = {
    ("worker", "publication"): ("iteam_windows_publishing/publication_worker", ["publication"]),
    ("worker", "publication_control"): ("iteam_windows_publishing/publication_control_worker", ["publication_control"]),
    ("worker", "metrics"): ("iteam_windows_metrics/metrics_worker", ["provider_metrics"]),
    ("worker", "marketing_experiments"): ("iteam_windows_metrics/marketing_experiments_worker", ["marketing_experiments"]),
    ("worker", "ai"): ("iteam_windows_ai/ai_worker", ["ai_execution"]),
    ("worker", "ai_control"): ("iteam_windows_ai/ai_control_worker", ["ai_orchestration"]),
    ("scheduler", "publication"): ("iteam_windows_publishing/publication_scheduler", []),
    ("scheduler", "ai"): ("iteam_windows_ai/ai_scheduler", []),
}
RECOVERY_POLICY = "CONTAIN_APPLICATIONS_FAIL_FORWARD_NEW_RECOVERY_APPROVAL"
INSTALLATION_GATES = ["NEW_EXPLICIT_WINDOWS_OWNER_APPROVAL", "FRESH_OFFICIAL_VERIFIER_PASS",
    "REOBSERVE_EXACT_SOURCE_AND_LOCAL_IMAGES", "CLOSE_BARRIER", "DISABLE_OWNED_TASK",
    "STOP_ALL_12_WRITERS", "VERIFY_QUIESCENCE_AND_EMPTY_ACTIVE_QUEUES", "DATABASE_READONLY_FENCE",
    "FRESH_CHECKPOINT_AND_ACTUAL_ISOLATED_RESTORE_SCHEMA_0045", "PRESERVE_DATASTORE_AND_NETWORK_ANCHORS",
    "NO_DDL_NO_DOWNGRADE_NO_REPLAY_NO_PURGE", "PASSIVE_0515_RUNTIME_METADATA_AND_HISTORY_CHECK",
    "OWNER_APPROVAL_AND_RECEIPT_STILL_FRESH_BEFORE_ACTIVATION"]


class AdmissionError(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise AdmissionError("HOTFIX0045_WINDOWS_" + code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def valid_hash(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def load_source_baseline():
    path = Path(__file__).resolve().parents[1] / "infra/release/hotfix-0045-windows-source-baseline.json"
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024 * 1024,
            "REVIEWED_SOURCE_BASELINE_REQUIRED")
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(raw).hexdigest() == SOURCE_BASELINE_SHA256, "REVIEWED_SOURCE_BASELINE_CHANGED")
    record = json.loads(raw)
    require(type(record) is dict and set(record) == {"version", "source_release_sha", "schema", "inventory"}
            and type(record["version"]) is int and record["version"] == 1
            and record["source_release_sha"] == SOURCE_SHA and record["schema"] == SCHEMA
            and type(record["inventory"]) is dict
            and set(record["inventory"]) == {"applications", "datastores", "core_network"},
            "REVIEWED_SOURCE_BASELINE_REQUIRED")
    return record

def validate_verifier_files():
    root = Path(__file__).resolve().parent
    for name, expected in VERIFIER_FILES.items():
        path = root / name
        require(path.is_file() and not path.is_symlink(), "VERIFIER_IDENTITY_REQUIRED")
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        require(hashlib.sha256(raw).hexdigest() == expected, "VERIFIER_IDENTITY_REQUIRED")


def validate_snapshot(value):
    require(type(value) is dict, "OBSERVATION_REQUIRED")
    required = {"context", "applications", "datastores", "core_network", "ready", "schema", "task",
                "source_file_hashes", "automation_off", "business", "queue_snapshot", "target_images", "recovery_images"}
    require(set(value) == required, "COMPLETE_OBSERVATION_REQUIRED")
    reviewed = load_source_baseline()["inventory"]
    require({k: value[k] for k in reviewed} == reviewed, "REVIEWED_SOURCE_ANCHORS_CHANGED")
    context = value["context"]
    require(type(context) is dict and context.get("name") == "desktop-linux"
            and type(context.get("endpoint")) is str and context["endpoint"].startswith("npipe://"), "LOCAL_DESKTOP_REQUIRED")
    require(value["source_file_hashes"] == SOURCE_FILES, "SOURCE_PACKAGE_CHANGED")
    require(value["schema"] == SCHEMA and value["automation_off"] is True, "SOURCE_SCHEMA_OR_AUTOMATION_CHANGED")
    ready = value["ready"]
    require(type(ready) is dict and ready.get("build_sha") == SOURCE_SHA
            and ready.get("schema") == "ok" and ready.get("admission_mode") == "active"
            and type(ready.get("admission_protocol")) is int and ready["admission_protocol"] == 1
            and ready.get("business_ready") is True and ready.get("database_read_only") is False,
            "ACTIVE_HEALTHY_B17_REQUIRED")
    task = value["task"]
    require(type(task) is dict and task.get("state") == "Ready" and task.get("xml_sha256") == TASK_XML_SHA256, "SOURCE_TASK_REQUIRED")
    apps, stores = value["applications"], value["datastores"]
    require(type(apps) is dict and set(apps) == APPLICATIONS and type(stores) is dict
            and set(stores) == {"postgres", "redis"}, "EXACT_TOPOLOGY_REQUIRED")
    rows = [*apps.values(), *stores.values()]
    require(len({r.get("id") for r in rows if type(r) is dict}) == 14, "UNIQUE_CONTAINERS_REQUIRED")
    for key, row in {**apps, **stores}.items():
        require(type(row) is dict and valid_hash(row.get("id")) and row.get("running") is True
                and type(row.get("started_at")) is str and row["started_at"]
                and type(row.get("mounts")) is list and type(row.get("networks")) is list
                and "iteam_windows_transfer_default" in row["networks"]
                and type(row.get("restart_policy")) is dict, "RUNNING_OWNED_CONTAINER_REQUIRED")
        if key in apps:
            component = "frontend" if row.get("service") == "frontend" else "backend"
            require(row.get("project", "") + "/" + row.get("service", "") == key
                    and row.get("image") == SOURCE_IMAGES[component], "EXACT_B17_APPLICATION_REQUIRED")
        else:
            require(row.get("project") == "iteam_windows_transfer" and row.get("service") == key
                    and type(row.get("image")) is str and row["image"].startswith("sha256:"), "DATASTORE_ANCHOR_REQUIRED")
    network = value["core_network"]
    require(type(network) is dict and valid_hash(network.get("Id"))
            and network.get("Name") == "iteam_windows_transfer_default"
            and network.get("Internal") is True and network.get("Driver") == "bridge", "CORE_NETWORK_REQUIRED")
    business = value["business"]
    require(type(business) is dict and type(business.get("counts")) is dict
            and set(business["counts"]) == BUSINESS_COUNTS
            and all(type(v) is int and v == 0 for v in business["counts"].values())
            and business.get("publication_exception_hashes") == EXCEPTIONS
            and business.get("historical_run_hashes") == HISTORICAL_RUNS, "BUSINESS_IDLE_AND_HISTORY_REQUIRED")
    queues = value["queue_snapshot"]
    require(type(queues) is dict and queues.get("status") == "PASS"
            and type(queues.get("discovery")) is dict and queues["discovery"].get("cursor_complete") is True
            and queues.get("historical_consumer") is False
            and queues.get("unacked") == [] and queues.get("unknown_nonempty_lists") == [], "COMPLETE_IDLE_QUEUES_REQUIRED")
    actual = queues.get("queues")
    require(type(actual) is dict and set(actual) == set(HISTORICAL_QUEUES) | ACTIVE_QUEUES, "EXACT_QUEUES_REQUIRED")
    for name, row in actual.items():
        require(type(row) is dict and type(row.get("count")) is int and valid_hash(row.get("sha256")), "QUEUE_FINGERPRINT_REQUIRED")
        require(row == HISTORICAL_QUEUES[name] if name in HISTORICAL_QUEUES else row["count"] == 0, "QUEUE_PRESERVATION_REQUIRED")
    observations = queues.get("observations")
    require(type(observations) is list, "FRESH_SOURCE_HEARTBEATS_REQUIRED")
    for (kind, role), (key, subscriptions) in HEARTBEATS.items():
        try:
            started = datetime.fromisoformat(apps[key]["started_at"].replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            raise AdmissionError("HOTFIX0045_WINDOWS_SOURCE_START_TIME_INVALID") from None
        current = [r for r in observations if type(r) is dict and r.get("kind") == kind and r.get("role") == role]
        require(len(current) == 1, "FRESH_SOURCE_HEARTBEATS_REQUIRED")
        row = current[0]
        require(all(type(row.get(k)) in (int, float) and math.isfinite(row[k]) for k in ("observed_at", "age_seconds"))
                and row["observed_at"] >= started and 0 <= row["age_seconds"] <= 60
                and row.get("build_sha") == SOURCE_SHA and row.get("queues") == subscriptions
                and type(row.get("instance_id")) is str and re.fullmatch(r"[a-f0-9]{32}", row["instance_id"]),
                "FRESH_SOURCE_HEARTBEATS_REQUIRED")
    images, recovery = value["target_images"], value["recovery_images"]
    require(type(images) is dict and set(images) == {"backend", "frontend"}
            and type(recovery) is dict and set(recovery) == set(images), "BOTH_LOCAL_IMAGES_REQUIRED")
    for name, reference in TARGET_REFS.items():
        row = images[name]
        require(type(row) is dict and type(row.get("id")) is str and re.fullmatch(r"sha256:[a-f0-9]{64}", row["id"])
                and type(row.get("repo_digests")) is list and reference in row["repo_digests"]
                and row.get("os") == "linux" and row.get("architecture") == "amd64"
                and row.get("revision") == TARGET_SHA
                and row.get("source") == "https://github.com/afkochnev/iteam-ai-marketing", "SIGNED_LOCAL_IMAGE_MAPPING_REQUIRED")
        require(row.get("build_sha") == TARGET_SHA if name == "backend" else row.get("build_sha") in (None, TARGET_SHA), "LOCAL_BUILD_METADATA_REQUIRED")
        old = recovery[name]
        require(type(old) is dict and old.get("id") == SOURCE_IMAGES[name]
                and old.get("os") == "linux" and old.get("architecture") == "amd64" and old.get("revision") == SOURCE_SHA and old.get("source") == "https://github.com/afkochnev/iteam-ai-marketing" and (old.get("build_sha") == SOURCE_SHA if name == "backend" else old.get("build_sha") in (None, SOURCE_SHA)), "RECOVERY_IMAGE_REQUIRED")


def stable_snapshot(value):
    result = deepcopy(value)
    queues = result["queue_snapshot"]
    queues.pop("discovery", None)
    queues["observations"] = sorted(({k: v for k, v in row.items() if k not in {"observed_at", "age_seconds"}}
                                     for row in queues["observations"]), key=lambda r: canonical(r))
    return result


def validate_pair(before, after):
    validate_snapshot(before)
    validate_snapshot(after)
    require(stable_snapshot(before) == stable_snapshot(after), "SOURCE_OR_LOCAL_IMAGES_CHANGED_DURING_OBSERVATION")


def validate_output(root, output):
    require(root.is_absolute() and root.is_dir() and root.resolve() == root, "EXPLICIT_ROOT_REQUIRED")
    output = output.absolute()
    require(output.parent.is_dir() and output.parent.resolve() == output.parent and ".." not in output.parts and not output.exists() and not output.is_symlink(), "NEW_SEPARATE_OUTPUT_REQUIRED")
    require(output != root and not {"windows", "private", ".git", "tools"}.intersection(p.casefold() for p in output.parts), "LIVE_OUTPUT_FORBIDDEN")
    for path in [root, *root.parents, output, *output.parents]:
        require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)(), "LINK_PATH_FORBIDDEN")
    return output


def final_policy(approval_run_id):
    run = trusted_run(approval_run_id, "approve-release.yml")
    ops.accepted(run["head_sha"])
    approval_history(run)
    production_policy()
    maintenance_policy()
    return run


def prepare(approval_run_id, root, output, cosign="cosign"):
    require(type(approval_run_id) is int and approval_run_id > 0, "APPROVAL_RUN_REQUIRED")
    root, output = Path(root), Path(output)
    output = validate_output(root, output)
    validate_verifier_files()
    load_source_baseline()
    with tempfile.TemporaryDirectory(prefix="iteam-0045-windows-admission-") as temporary:
        proof = Path(temporary) / "verified"
        verified = verify_approved(approval_run_id, proof, cosign, profile=PROFILE)
        images = _validated_images(verified, approval_run_id, profile=PROFILE)
        require(images == TARGET_REFS and verified["release"].get("build_run_id") == BUILD_RUN,
                "EXACT_SIGNED_BUILD_67_REQUIRED")
        reader = WindowsReader(root, expected_source_hashes=SOURCE_FILES)
        start = time.monotonic()
        before = deepcopy(reader.observe(TARGET_REFS))
        after = deepcopy(reader.observe(TARGET_REFS))
        require(0 <= time.monotonic() - start <= 300, "BOUNDED_OBSERVATION_REQUIRED")
        validate_pair(before, after)
        run = final_policy(approval_run_id)
        validate_verifier_files()
        # Official verifier wrote these bytes; no claimed PASS JSON is accepted.
        receipt = (proof / "hotfix-release.json").read_bytes()
        require("sha256:" + hashlib.sha256(receipt).hexdigest() == verified["approval_receipt_sha256"], "RECEIPT_BYTES_CHANGED")
        updated = datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
        require(updated.tzinfo is not None, "APPROVAL_TIMESTAMP_REQUIRED")
        expires = updated.timestamp() + 3600
        now = datetime.now(timezone.utc).timestamp()
        require(0 <= expires - now <= 3600, "APPROVAL_EXPIRED")
        result = {
            "version": 1, "result_type": "HOTFIX_0045_WINDOWS_ADMISSION_PREFLIGHT",
            "status": "PASS_FOR_REVIEW", "source_root": str(root), "source_baseline_sha256": SOURCE_BASELINE_SHA256, "source_release_sha": SOURCE_SHA, "release_sha": TARGET_SHA,
            "schema": SCHEMA, "profile": PROFILE, "verifier_sha": VERIFIER_SHA,
            "approval_run_id": approval_run_id, "approval_receipt_sha256": verified["approval_receipt_sha256"],
            "approval_valid_until_utc": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "observed_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
            "source_observation_sha256": digest(stable_snapshot(after)), "source_file_hashes": deepcopy(SOURCE_FILES),
            "source_task_sha256": after["task"]["xml_sha256"],
            "target_local_images": after["target_images"], "source_recovery_images": after["recovery_images"],
            "frontend_runtime_metadata_observed": False,
            "required_future_passive_frontend_environment": {"BUILD_SHA": TARGET_SHA, "NEXT_PUBLIC_BUILD_SHA": TARGET_SHA},
            "required_installation_gates": list(INSTALLATION_GATES),
            "failure_policy": RECOVERY_POLICY, "automatic_rollback_authorized": False,
            "schema_migration_required": False, "activation_authorized": False,
            "installation_authorized": False, "working_binding_modified": False,
        }
        # A new isolated directory only. This filename is not a legacy binding.
        output.mkdir(mode=0o700)
        shutil.copytree(proof, output / "verified-approval")
        (output / "windows-hotfix-admission-review.json").write_bytes(canonical(result) + b"\n")
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--approval-run", type=int, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cosign", default="cosign")
    args = parser.parse_args(argv)
    try:
        result = prepare(args.approval_run, args.root, args.output, args.cosign)
        print(json.dumps({"status": result["status"], "installation_authorized": False}))
        return 0
    except Exception as error:
        code = str(error) if isinstance(error, (AdmissionError, WindowsReadError, ops.ReleaseError)) else "HOTFIX0045_WINDOWS_ADMISSION_FAILED"
        print(code if re.fullmatch(r"[A-Z0-9_]+", code) else "HOTFIX0045_WINDOWS_ADMISSION_FAILED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
