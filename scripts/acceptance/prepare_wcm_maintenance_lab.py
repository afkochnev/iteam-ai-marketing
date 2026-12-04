"""Freeze public B2 source and exact Root-run argument arrays. No Docker/live calls."""

import argparse
import hashlib
import ipaddress
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PG = "sha256:526f86d93c6ea08fd3f1fe5605650cacc781b2c6013169a0ad8f42c7d3d84f32"
REDIS = "sha256:7958cfbb9d152f87dadfbc89f1b0b15938f0b81ff8982feb327476f4911935c3"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prepare(scope_path, target_path, forwarder_path):
    scope = json.loads(scope_path.read_text())
    target = json.loads(target_path.read_text())
    nonce = scope["nonce"]
    if not re.fullmatch("[a-f0-9]{32}", nonce) or target["nonce"] != nonce:
        raise RuntimeError("EXACT_RESERVED_NONCE_REQUIRED")
    lab = scope_path.parent.resolve()
    if (
        lab.parent != ROOT.parent.resolve()
        or lab.name != "wcm-maintenance-lab-20261204-1"
    ):
        raise RuntimeError("EXACT_NEW_SIBLING_LAB_REQUIRED")
    if target["origin"] != "http://127.0.0.1:18148" or target["loopback_port"] != 18148:
        raise RuntimeError("EXACT_PUBLIC_TARGET_REQUIRED")
    if (
        not re.fullmatch("[a-f0-9]{64}", target["network"]["id"])
        or target["network"]["subnet"] != "10.236.0.0/28"
    ):
        raise RuntimeError("EXACT_ROOT_OWNED_NETWORK_REQUIRED")
    if ipaddress.ip_address(target["address"]) not in ipaddress.ip_network(
        target["network"]["subnet"]
    ):
        raise RuntimeError("EXACT_ROOT_OWNED_WP_ADDRESS_REQUIRED")
    if (lab / "source").exists() or (lab / "LAB-PLAN.json").exists():
        raise RuntimeError("EXISTING_FREEZE_PRESERVED")
    names = (
        subprocess.check_output(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT
        )
        .decode()
        .split("\0")
    )
    source = lab / "source"
    source.mkdir()
    entries = []
    for name in sorted(set(filter(None, names))):
        original = ROOT / name
        if (
            original.is_symlink()
            or not original.resolve().is_relative_to(ROOT.resolve())
            or any(part.lower() == "private" for part in Path(name).parts)
        ):
            raise RuntimeError("PUBLIC_REGULAR_SOURCE_ONLY")
        data = original.read_bytes()
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        entries.append({"path": name, "bytes": len(data), "sha256": sha(data)})
    digest = sha(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode())
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    short = nonce[:12]
    pg, redis, api, worker = [
        f"wcm-b2-{role}-{short}" for role in ("pg", "redis", "api", "worker")
    ]
    db = f"wcm_b2_{short}_test"
    password = "disposable-only-" + nonce
    database_url = f"postgresql+asyncpg://wcm_b2:{password}@{pg}:5432/{db}"
    env = {
        "APP_ENV": "test",
        "PYTHONPATH": "/app/backend",
        "RUNTIME_ADMISSION_MODE": "active",
        "ITEAM_WCM_B2_DISPOSABLE": nonce,
        "DATABASE_URL": database_url,
        "TEST_DATABASE_URL": database_url,
        "REDIS_URL": f"redis://{redis}:6379/1",
        "TEST_REDIS_URL": f"redis://{redis}:6379/2",
        "AI_AUTOMATION_ENABLED": "false",
        "OPENAI_API_KEY": "",
        "OPENAI_VECTOR_STORE_ID": "",
        "OPENAI_DEFAULT_MODEL": "deterministic-no-provider",
        "APP_SECRET": "synthetic-app-" + nonce,
        "JWT_SECRET": "synthetic-jwt-" + nonce,
        "STUDIO_WORDPRESS_URL": target["origin"],
        "STUDIO_WORDPRESS_AUTHOR_ID": str(target["author_id"]),
        "STUDIO_WORDPRESS_CREDENTIALS_FILE": "",
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED": "false",
        "STUDIO_WEBSITE_SANDBOX_ENABLED": "false",
        "COOKIE_SECURE": "false",
        "VK_ACCESS_TOKEN": "",
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_PUBLISHING_ENABLED": "false",
        "VK_PUBLISHING_ENABLED": "false",
        "METRICS_SYNC_ENABLED": "false",
        "TELEGRAM_METRICS_ENABLED": "false",
        "VK_METRICS_ENABLED": "false",
        "FRONTEND_URL": "http://localhost:13048",
        "MAINTENANCE_LAB_PASSWORD": "synthetic-browser-only-" + nonce,
        "MAINTENANCE_LAB_FORWARDER_SHA256": sha(forwarder_path.read_bytes()),
    }
    envargs = [
        part for key, value in env.items() for part in ("--env", key + "=" + value)
    ]
    creds_destination = f"/run/iteam/wcm-b2-{nonce}.json"
    creds = [
        "--env",
        "STUDIO_WORDPRESS_CREDENTIALS_FILE=" + creds_destination,
        "--mount",
        f"type=bind,source={target['credentials_path']},target={creds_destination},readonly",
    ]
    fixture = [
        "--mount",
        f"type=bind,source={target_path},target=/fixture/PUBLIC-TARGET.json,readonly",
        "--mount",
        f"type=bind,source={forwarder_path},target=/fixture/loopback-forwarder.py,readonly",
    ]
    label = ["--label", "iteam.wcm-b2.nonce=" + nonce]
    network = ["--network", target["network"]["id"]]
    common = ["docker", "--context", "desktop-linux", "run", "--rm", *network, *label]
    image = "iteam-wcm-b2-test:" + short
    launcher = [
        "python",
        "-B",
        "/app/scripts/acceptance/maintenance_namespace_entrypoint.py",
    ]
    tests = [
        "test_website_inventory_projection",
        "test_website_inventory_service",
        "test_website_inventory_review_regressions",
        "test_website_inventory_postgres",
        "test_website_inventory_seed_guard",
        "test_website_inventory_login_contract",
        "test_website_content_manager",
        "test_website_content_guards",
        "test_website_content_migration",
        "test_studio_wordpress_revision_adapter",
        "test_website_wordpress_preparation",
        "test_website_revision_adapter_rich",
        "test_website_revision_work",
        "test_website_maintenance_readers",
        "test_website_maintenance_service",
        "test_website_maintenance_postgres",
        "test_website_maintenance_lab_guard",
    ]
    commands = {
        "build_test_image": [
            "docker",
            "--context",
            "desktop-linux",
            "build",
            *label,
            "--label",
            "iteam.wcm-b2.source=" + digest,
            "--build-arg",
            "BUILD_SHA=" + head,
            "-f",
            str(source / "scripts/acceptance/Dockerfile.wcm-inventory-test"),
            "-t",
            image,
            str(source),
        ],
        "resolve_test_image": [
            "docker",
            "--context",
            "desktop-linux",
            "image",
            "inspect",
            image,
        ],
        "postgres": [
            "docker",
            "--context",
            "desktop-linux",
            "run",
            "-d",
            "--restart=no",
            "--name",
            pg,
            *network,
            *label,
            "--tmpfs",
            "/var/lib/postgresql/data:rw,nosuid",
            "--env",
            "POSTGRES_USER=wcm_b2",
            "--env",
            "POSTGRES_DB=" + db,
            "--env",
            "POSTGRES_PASSWORD=" + password,
            PG,
        ],
        "redis": [
            "docker",
            "--context",
            "desktop-linux",
            "run",
            "-d",
            "--restart=no",
            "--name",
            redis,
            *network,
            *label,
            REDIS,
            "redis-server",
            "--save",
            "",
            "--appendonly",
            "no",
        ],
        "postgres_ready": [
            "docker",
            "--context",
            "desktop-linux",
            "exec",
            "<POSTGRES_CONTAINER_ID>",
            "pg_isready",
            "-U",
            "wcm_b2",
            "-d",
            db,
        ],
        "migration": [
            *common,
            *envargs,
            "<TEST_IMAGE_ID>",
            "alembic",
            "upgrade",
            "head",
        ],
        "pytest": [
            *common,
            *envargs,
            "--env",
            "DATABASE_URL="
            + database_url.replace(db, f"wcm_b2_{short}_unused_runtime"),
            "<TEST_IMAGE_ID>",
            "python",
            "-m",
            "pytest",
            *[f"app/tests/{name}.py" for name in tests],
            "-q",
        ],
        "seed_browser": [
            *common,
            *envargs,
            *creds,
            *fixture,
            "<TEST_IMAGE_ID>",
            *launcher,
            "seed",
        ],
        "api": [
            "docker",
            "--context",
            "desktop-linux",
            "run",
            "-d",
            "--restart=no",
            "--name",
            api,
            *network,
            *label,
            "--publish",
            "127.0.0.1:18048:8000",
            *envargs,
            *fixture,
            "<TEST_IMAGE_ID>",
            *launcher,
            "api",
        ],
        "worker": [
            "docker",
            "--context",
            "desktop-linux",
            "run",
            "-d",
            "--restart=no",
            "--name",
            worker,
            *network,
            *label,
            *envargs,
            *creds,
            *fixture,
            "<TEST_IMAGE_ID>",
            *launcher,
            "worker",
            "--campaign",
            "<CAMPAIGN_ID>",
            "--placement",
            "<PLACEMENT_ID>",
            "--seconds",
            "360",
        ],
        "post_browser_readonly": [
            *common,
            *envargs,
            "<TEST_IMAGE_ID>",
            "python",
            "-B",
            "/app/scripts/acceptance/seed_wcm_maintenance_browser.py",
            "--verify",
        ],
    }
    descriptor = {"source_head": head, "source_digest": digest, "source_files": entries}
    (lab / "SOURCE-DESCRIPTOR.json").write_text(json.dumps(descriptor, indent=2) + "\n")
    plan = {
        "status": "PREPARED_NOT_EXECUTED",
        **descriptor,
        "nonce": nonce,
        "environment": env,
        "network": target["network"],
        "network_internal": False,
        "network_egress_free": False,
        "root_wp_target_sha256": sha(target_path.read_bytes()),
        "root_forwarder_sha256": sha(forwarder_path.read_bytes()),
        "pinned_images": {"postgres": PG, "redis": REDIS},
        "production_image_used": False,
        "resource_names": {
            "postgres": pg,
            "redis": redis,
            "api": api,
            "worker": worker,
        },
        "commands": commands,
        "rules": [
            "Root rechecks exact network ID/name/wp nonce label and Internal=false before every creation.",
            "Fail if ANY exact app resource name exists. Record IDs; recheck nonce/image/source/mount/network before exec.",
            "No working/private inputs; ONLY newly created synthetic WP credentials mounted seed/worker readonly. API credentials empty.",
            "PG/Redis never publish ports; shared network belongs only to this new nonce fixture. No egress-free claim.",
            "Persist outputs and exit codes for all commands. Test image has pinned dev/pytest deps; production image is not used.",
            "Actual PG tests are not compile-only. This plan has not executed them.",
            "Seeder creates fresh synthetic Writer/preparations via deterministic SDK replay and original publication via existing real Worker.",
            "Worker consumes only existing typed revision code in one synthetic campaign/delivery, bounded360s/12phases.",
            "Browser changes only explicit immutable observations/proposals/approval/cancel and two queued update/restore executions.",
            "Post-UI full table fingerprints: unchanged except website_observations, website_revision_proposals, studio_wordpress_revisions; verify exact new IDs from browser report.",
            "Retain all owned resources on failure/after acceptance. No deletion/prune/old review reuse.",
            "Do not publish this plan/environment/login/private state. Public source descriptor contains only hashes/files.",
        ],
    }
    path = lab / "LAB-PLAN.json"
    path.write_text(json.dumps(plan, indent=2) + "\n")
    return {
        "status": plan["status"],
        "source_head": head,
        "source_digest": digest,
        "files": len(entries),
        "plan_sha256": sha(path.read_bytes()),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--forwarder", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            prepare(
                args.scope.resolve(), args.target.resolve(), args.forwarder.resolve()
            )
        )
    )
