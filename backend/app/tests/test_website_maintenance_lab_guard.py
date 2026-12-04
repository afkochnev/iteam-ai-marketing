"""Pure pre-import refusal of non-owned B2 environments; no app engine or transport."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/acceptance/maintenance_lab_common.py"
# The image keeps scripts beside /app/backend, host source beside backend.
if not SCRIPT.is_file():
    SCRIPT = Path(__file__).resolve().parents[4] / "scripts/acceptance/maintenance_lab_common.py"
spec = importlib.util.spec_from_file_location("maintenance_lab_guard_under_test", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
NONCE = "9" * 32


@pytest.fixture
def environment(monkeypatch):
    monkeypatch.setattr(module.os, "environ", {})
    env = module.os.environ
    env.update(
        APP_ENV="test",
        ITEAM_WCM_B2_DISPOSABLE=NONCE,
        AI_AUTOMATION_ENABLED="false",
        STUDIO_WORDPRESS_URL="http://127.0.0.1:18148",
        STUDIO_WORDPRESS_AUTHOR_ID="2",
        STUDIO_WORDPRESS_CREDENTIALS_FILE="",
    )
    for key in (
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED",
        "TELEGRAM_PUBLISHING_ENABLED",
        "VK_PUBLISHING_ENABLED",
        "METRICS_SYNC_ENABLED",
        "VK_METRICS_ENABLED",
        "TELEGRAM_METRICS_ENABLED",
        "STUDIO_WEBSITE_SANDBOX_ENABLED",
    ):
        env[key] = "false"
    for key in ("DATABASE_URL", "TEST_DATABASE_URL"):
        env[key] = (
            f"postgresql+asyncpg://wcm_b2:disposable-only-{NONCE}@wcm-b2-pg-{NONCE[:12]}:5432/wcm_b2_{NONCE[:12]}_test"
        )
    for key, database in (("REDIS_URL", 1), ("TEST_REDIS_URL", 2)):
        env[key] = f"redis://wcm-b2-redis-{NONCE[:12]}:6379/{database}"
    return env


def test_api_accepts_exact_disposable_scope_but_never_any_credentials_mount(environment):
    assert module.guard() == NONCE
    environment["STUDIO_WORDPRESS_CREDENTIALS_FILE"] = f"/run/iteam/wcm-b2-{NONCE}.json"
    with pytest.raises(RuntimeError, match="WORKER_ONLY"):
        module.guard()
    assert module.guard(credentials=True) == NONCE


@pytest.mark.parametrize(
    "key,value",
    [
        ("ITEAM_WCM_B2_DISPOSABLE", ""),
        ("APP_ENV", "production"),
        ("AI_AUTOMATION_ENABLED", "true"),
        ("OPENAI_API_KEY", "synthetic-reject"),
        ("OPENAI_VECTOR_STORE_ID", "synthetic-reject"),
        ("VK_ACCESS_TOKEN", "synthetic-reject"),
        ("TELEGRAM_BOT_TOKEN", "synthetic-reject"),
        ("STUDIO_WORDPRESS_URL", "http://127.0.0.1:18125"),
        ("STUDIO_WORDPRESS_URL", "https://production.example"),
        ("STUDIO_WORDPRESS_AUTHOR_ID", "-1"),
        ("STUDIO_WORDPRESS_PRODUCTION_ENABLED", "true"),
        ("METRICS_SYNC_ENABLED", "true"),
        ("DATABASE_URL", "postgresql+asyncpg://u:p@working/db"),
        ("REDIS_URL", f"redis://wcm-b2-redis-{NONCE[:12]}:6379/0"),
        (
            "TEST_DATABASE_URL",
            f"postgresql+asyncpg://wcm_b2:disposable-only-{NONCE}@wcm-b2-pg-{NONCE[:12]}:5432/wcm_b2_{NONCE[:12]}_test?host=working",
        ),
    ],
)
def test_wrong_or_ambient_scope_fails_before_any_application_import(environment, key, value):
    environment[key] = value
    with pytest.raises((RuntimeError, ValueError)):
        module.guard()


def test_worker_requires_exact_new_nonce_bound_file_path(environment):
    for value in ("", "/working/private/wordpress.json", "/run/iteam/old-fixture.json"):
        environment["STUDIO_WORDPRESS_CREDENTIALS_FILE"] = value
        with pytest.raises(RuntimeError, match="WORKER_ONLY"):
            module.guard(credentials=True)
