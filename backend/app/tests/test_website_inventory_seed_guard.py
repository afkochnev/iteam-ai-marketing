"""Pure pre-engine fences for the disposable browser fixture seeder."""

import asyncio
import builtins
import importlib.util
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

NONCE = "0123456789abcdef" * 2
FLAGS = (
    "AI_AUTOMATION_ENABLED",
    "STUDIO_WORDPRESS_PRODUCTION_ENABLED",
    "TELEGRAM_PUBLISHING_ENABLED",
    "VK_PUBLISHING_ENABLED",
    "METRICS_SYNC_ENABLED",
    "TELEGRAM_METRICS_ENABLED",
    "VK_METRICS_ENABLED",
    "STUDIO_WEBSITE_SANDBOX_ENABLED",
)
FORBIDDEN = (
    "OPENAI_API_KEY",
    "OPENAI_VECTOR_STORE_ID",
    "WORKER_ROLE",
    "SCHEDULER_ROLE",
    "STUDIO_WORDPRESS_CREDENTIALS_FILE",
    "STUDIO_WORDPRESS_PRODUCTION_CREDENTIALS_FILE",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_TARGET_CHAT_ID",
    "VK_ACCESS_TOKEN",
    "VK_CREDENTIALS_FILE",
    "VK_METRICS_ACCESS_TOKEN",
    "TELEGRAM_METRICS_API_HASH",
    "TELEGRAM_METRICS_SESSION",
)


def load_guard():
    source = (
        Path(__file__).resolve().parents[3] / "scripts/acceptance/seed_wcm_inventory_browser.py"
    )
    spec = importlib.util.spec_from_file_location("inventory_seed_guard_under_test", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def environment():
    return {
        "APP_ENV": "test",
        "ITEAM_WCM_B_DISPOSABLE": NONCE,
        "DATABASE_URL": (
            f"postgresql+asyncpg://wcm_b:disposable-only-{NONCE}"
            f"@wcm-b-pg-{NONCE[:12]}:5432/wcm_b_{NONCE[:12]}_test"
        ),
        "REDIS_URL": f"redis://wcm-b-redis-{NONCE[:12]}:6379/1",
        "STUDIO_WORDPRESS_URL": "https://wcm.example.test",
        "STUDIO_WORDPRESS_AUTHOR_ID": "7",
        **dict.fromkeys(FLAGS, "false"),
    }


class InventorySeedGuardTests(TestCase):
    def setUp(self):
        self.module = load_guard()

    def assert_rejected(self, changes=None, *, remove=()):
        supplied = environment()
        supplied.update(changes or {})
        for key in remove:
            supplied.pop(key, None)
        with patch.dict(os.environ, supplied, clear=True), self.assertRaises(RuntimeError):
            self.module.guard()

    def test_exact_nonce_owned_plain_database_and_redis_urls_are_accepted(self):
        with patch.dict(os.environ, environment(), clear=True):
            self.assertEqual(self.module.guard(), NONCE)

    def test_database_and_redis_query_or_fragment_overrides_are_rejected(self):
        for key in ("DATABASE_URL", "REDIS_URL"):
            for suffix in ("?host=working-db", "?database=iteam", "#unexpected"):
                self.assert_rejected({key: environment()[key] + suffix})

    def test_wrong_nonce_application_host_database_driver_or_credentials_are_rejected(self):
        base = environment()
        cases = (
            {"APP_ENV": "production"},
            {"ITEAM_WCM_B_DISPOSABLE": "0" * 32},
            {"ITEAM_WCM_B_DISPOSABLE": "not-a-nonce"},
            {"DATABASE_URL": base["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")},
            {"DATABASE_URL": base["DATABASE_URL"].replace("wcm-b-pg-", "other-pg-")},
            {"DATABASE_URL": base["DATABASE_URL"].replace("_test", "_runtime")},
            {"DATABASE_URL": base["DATABASE_URL"].replace(":5432/", ":5433/")},
            {"DATABASE_URL": base["DATABASE_URL"].replace("wcm_b:", "postgres:")},
            {"DATABASE_URL": base["DATABASE_URL"].replace("disposable-only-", "wrong-password-")},
            {"REDIS_URL": base["REDIS_URL"].replace("redis://", "rediss://")},
            {"REDIS_URL": base["REDIS_URL"].replace("wcm-b-redis-", "other-redis-")},
            {"REDIS_URL": base["REDIS_URL"].replace(":6379/", ":6380/")},
            {"REDIS_URL": base["REDIS_URL"].removesuffix("/1") + "/0"},
            {"REDIS_URL": base["REDIS_URL"].replace("redis://", "redis://user:password@")},
            {"STUDIO_WORDPRESS_URL": "https://blog.iteam.ru"},
            {"STUDIO_WORDPRESS_AUTHOR_ID": "8"},
        )
        for changes in cases:
            self.assert_rejected(changes)

    def test_every_automation_or_publication_flag_requires_explicit_false(self):
        for key in FLAGS:
            self.assert_rejected({key: "true"})
            self.assert_rejected(remove=(key,))

    def test_model_publisher_credentials_and_background_roles_are_forbidden(self):
        for key in FORBIDDEN:
            self.assert_rejected({key: "synthetic-forbidden-value"})

    def test_failed_scope_guard_prevents_any_application_engine_import(self):
        imported = []
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name == "app" or name.startswith("app."):
                imported.append(name)
                raise AssertionError("APPLICATION_IMPORT_BEFORE_SCOPE_GUARD")
            return original_import(name, *args, **kwargs)

        invalid = environment()
        invalid["DATABASE_URL"] += "?host=working-db"
        with (
            patch.dict(os.environ, invalid, clear=True),
            patch("builtins.__import__", side_effect=guarded_import),
            self.assertRaises(RuntimeError),
        ):
            asyncio.run(self.module.run(False))
        self.assertEqual(imported, [])
