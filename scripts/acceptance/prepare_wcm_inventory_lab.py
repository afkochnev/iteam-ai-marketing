"""Prepare immutable public source + explicit commands. Never invokes Docker or live services."""

import argparse
import hashlib
import ipaddress
import json
import os
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
POSTGRES_IMAGE = (
    "sha256:526f86d93c6ea08fd3f1fe5605650cacc781b2c6013169a0ad8f42c7d3d84f32"
)
REDIS_IMAGE = "sha256:7958cfbb9d152f87dadfbc89f1b0b15938f0b81ff8982feb327476f4911935c3"


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def validated_subnet(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        network = ipaddress.ip_network(value, strict=True)
    except ValueError:
        raise RuntimeError("REVIEWED_PRIVATE_SUBNET_REQUIRED") from None
    if (network.version != 4 or not network.is_private or network.is_loopback
        or network.is_link_local or not 16 <= network.prefixlen <= 28):
        raise RuntimeError("REVIEWED_PRIVATE_SUBNET_REQUIRED")
    return str(network)


def prepare(output: Path, api_port: int, frontend_port: int, network_subnet: str | None = None) -> dict:
    subnet = validated_subnet(network_subnet)
    if output.exists() or output.parent.resolve() != ROOT.parent.resolve():
        raise RuntimeError("NEW_SIBLING_PUBLIC_LAB_DIRECTORY_REQUIRED")
    if api_port == frontend_port or any(
        port < 1024 or port in {3000, 8000} for port in (api_port, frontend_port)
    ):
        raise RuntimeError("SEPARATE_NONWORKING_LOOPBACK_PORTS_REQUIRED")
    files = (
        subprocess.check_output(
            [
                "git",
                "-c",
                f"safe.directory={ROOT.as_posix()}",
                "ls-files",
                "-co",
                "--exclude-standard",
                "-z",
            ],
            cwd=ROOT,
        )
        .decode()
        .split("\0")
    )
    files = sorted(set(name for name in files if name))
    nonce = secrets.token_hex(16)
    short = nonce[:12]
    output.mkdir()
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(output), "/grant", "Aleksandr:(OI)(CI)(M)"],
            check=True,
            capture_output=True,
        )
    source = output / "source"
    source.mkdir()
    entries = []
    for name in files:
        original = ROOT / name
        if (
            original.is_symlink()
            or not original.resolve().is_relative_to(ROOT.resolve())
            or any(
                part.lower() == "private" for part in original.relative_to(ROOT).parts
            )
        ):
            raise RuntimeError("PUBLIC_REGULAR_SOURCE_ONLY")
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        data = original.read_bytes()
        destination.write_bytes(data)
        entries.append({"path": name, "bytes": len(data), "sha256": sha(data)})
    source_digest = sha(
        json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
    )
    head = subprocess.check_output(
        ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "HEAD"],
        cwd=ROOT,
        text=True,
    ).strip()
    label = "iteam.wcm-b.nonce=" + nonce
    pg, redis, network, api = [
        f"wcm-b-{kind}-{short}" for kind in ("pg", "redis", "net", "api")
    ]
    database = f"wcm_b_{short}_test"
    synthetic_password = "disposable-only-" + nonce
    db_url = f"postgresql+asyncpg://wcm_b:{synthetic_password}@{pg}:5432/{database}"
    env = {
        "APP_ENV": "test",
        "PYTHONPATH": "/app/backend",
        "RUNTIME_ADMISSION_MODE": "active",
        "ITEAM_WCM_B_DISPOSABLE": nonce,
        "DATABASE_URL": db_url,
        "TEST_DATABASE_URL": db_url,
        "REDIS_URL": f"redis://{redis}:6379/1",
        "TEST_REDIS_URL": f"redis://{redis}:6379/2",
        "AI_AUTOMATION_ENABLED": "false",
        "APP_SECRET": "synthetic-app-" + nonce,
        "JWT_SECRET": "synthetic-jwt-" + nonce,
        "OPENAI_API_KEY": "",
        "OPENAI_VECTOR_STORE_ID": "",
        "OPENAI_DEFAULT_MODEL": "deterministic-no-provider",
        "STUDIO_WORDPRESS_URL": "https://wcm.example.test",
        "STUDIO_WORDPRESS_AUTHOR_ID": "7",
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED": "false",
        "COOKIE_SECURE": "false",
        "TELEGRAM_PUBLISHING_ENABLED": "false",
        "VK_PUBLISHING_ENABLED": "false",
        "METRICS_SYNC_ENABLED": "false",
        "TELEGRAM_METRICS_ENABLED": "false",
        "VK_METRICS_ENABLED": "false",
        "STUDIO_WEBSITE_SANDBOX_ENABLED": "false",
        "FRONTEND_URL": f"http://localhost:{frontend_port}",
        "INVENTORY_LAB_PASSWORD": "synthetic-browser-only-" + nonce,
    }
    env_args = [
        part for key, value in env.items() for part in ("--env", key + "=" + value)
    ]
    common = ["docker", "run", "--rm", "--network", "<NETWORK_ID>", "--label", label]
    test_image = "iteam-wcm-b-test:" + short
    plan = {
        "status": "PREPARED_NOT_EXECUTED",
        "nonce": nonce,
        "source_head": head,
        "source_digest": source_digest,
        "source_files": entries,
        "test_image": test_image,
        "docker_context": "desktop-linux",
        "pinned_images": {"postgres": POSTGRES_IMAGE, "redis": REDIS_IMAGE},
        "production_image_used": False,
        "resource_names": {
            "postgres": pg,
            "redis": redis,
            "network": network,
            "api": api,
        },
        "required_resource_label": label,
        "environment": env,
        "api_port": api_port,
        "frontend_port": frontend_port,
        "selected_network_subnet": subnet,
        "commands": {
            "build_test_image": [
                "docker",
                "build",
                "--label",
                label,
                "--label",
                "iteam.wcm-b.source=" + source_digest,
                "--build-arg",
                "BUILD_SHA=" + head,
                "-f",
                str(source / "scripts/acceptance/Dockerfile.wcm-inventory-test"),
                "-t",
                test_image,
                str(source),
            ],
            "resolve_test_image": ["docker", "image", "inspect", test_image],
            "resolve_postgres_image": ["docker", "image", "inspect", POSTGRES_IMAGE],
            "resolve_redis_image": ["docker", "image", "inspect", REDIS_IMAGE],
            "create_internal_network": [
                "docker",
                "network",
                "create",
                "--internal",
                "--label",
                label,
                network,
            ],
            "postgres": [
                "docker",
                "run",
                "-d",
                "--name",
                pg,
                "--network",
                "<NETWORK_ID>",
                "--label",
                label,
                "--tmpfs",
                "/var/lib/postgresql/data:rw,nosuid",
                "--env",
                "POSTGRES_USER=wcm_b",
                "--env",
                "POSTGRES_DB=" + database,
                "--env",
                "POSTGRES_PASSWORD=" + synthetic_password,
                POSTGRES_IMAGE,
            ],
            "redis": [
                "docker",
                "run",
                "-d",
                "--name",
                redis,
                "--network",
                "<NETWORK_ID>",
                "--label",
                label,
                REDIS_IMAGE,
                "redis-server",
                "--save",
                "",
                "--appendonly",
                "no",
            ],
            "postgres_ready": [
                "docker",
                "exec",
                "<POSTGRES_CONTAINER_ID>",
                "pg_isready",
                "-U",
                "wcm_b",
                "-d",
                database,
            ],
            "migration": common
            + env_args
            + ["<TEST_IMAGE_ID>", "alembic", "upgrade", "head"],
            "pytest": common
            + env_args
            + [
                "--env",
                "DATABASE_URL="
                + db_url.replace(database, f"wcm_b_{short}_unused_runtime"),
                "<TEST_IMAGE_ID>",
                "python",
                "-m",
                "pytest",
                "app/tests/test_website_inventory_projection.py",
                "app/tests/test_website_inventory_service.py",
                "app/tests/test_website_inventory_review_regressions.py",
                "app/tests/test_website_inventory_postgres.py",
                "app/tests/test_website_inventory_seed_guard.py",
                "app/tests/test_website_inventory_login_contract.py",
                "app/tests/test_website_content_manager.py",
                "app/tests/test_website_content_guards.py",
                "app/tests/test_studio_wordpress_revision_adapter.py",
                "-q",
            ],
            "seed_browser": common
            + env_args
            + [
                "<TEST_IMAGE_ID>",
                "python",
                "/app/scripts/acceptance/seed_wcm_inventory_browser.py",
            ],
            "api": [
                "docker",
                "run",
                "-d",
                "--name",
                api,
                "--network",
                "<NETWORK_ID>",
                "--label",
                label,
                "--publish",
                f"127.0.0.1:{api_port}:8000",
            ]
            + env_args
            + [
                "<TEST_IMAGE_ID>",
                "uvicorn",
                "app.main:app",
                "--host",
                "0.0.0.0",
                "--port",
                "8000",
            ],
            "post_browser_readonly": common
            + env_args
            + [
                "<TEST_IMAGE_ID>",
                "python",
                "/app/scripts/acceptance/seed_wcm_inventory_browser.py",
                "--verify",
            ],
        },
        "execution_rules": [
            "Root executes; preparation did not invoke Docker, API, model or CMS.",
            "Fail if any nonce name already exists. Resolve image IDs before creating containers.",
            "Record exact new network/container IDs and verify nonce labels before every exec.",
            "Use only captured IDs to replace placeholders; verify network.Internal=true and labels.",
            "No working private mounts, Docker socket mounts, named volumes, workers or model/publication credentials.",
            "PG/Redis have no published ports and use only this internal network.",
            "Synthetic seed traverses existing service/Worker gates using a clearly labelled local transport double.",
            "Run new Playwright spec directly, not existing storage-state runner. Compare seed/post-UI business fingerprints.",
            "Retain owned containers/network after acceptance and on failure; no cleanup or deletion is authorized by this plan.",
            "One-shot --rm test containers are allowed only with persisted output and exit status.",
            "Keep operational environment/login values local; do not include LAB-PLAN or login values in public PR/evidence while the lab exists.",
        ],
    }
    if subnet is not None:
        plan["commands"]["create_internal_network"][-1:-1] = ["--subnet", subnet]
        plan["execution_rules"].append("Root must prove this explicit private subnet does not overlap observed networks before creation; preparation makes no overlap claim.")
    for command in plan["commands"].values():
        command[1:1] = ["--context", "desktop-linux"]
    path = output / "LAB-PLAN.json"
    path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "status": plan["status"],
        "lab": str(output),
        "plan_sha256": sha(path.read_bytes()),
        "source_digest": source_digest,
        "nonce": nonce,
        "files": len(entries),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--api-port", type=int, default=18047)
    parser.add_argument("--frontend-port", type=int, default=13047)
    parser.add_argument("--network-subnet", help="Reviewed new private subnet after root overlap check; no automatic retry")
    arguments = parser.parse_args()
    print(
        json.dumps(
            prepare(
                arguments.output.resolve(), arguments.api_port, arguments.frontend_port, arguments.network_subnet
            )
        )
    )
