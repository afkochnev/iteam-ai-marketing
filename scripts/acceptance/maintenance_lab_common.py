"""Fail-closed synthetic B2 scope. Standard-library imports only until guard succeeds."""

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def guard(*, credentials=False):
    nonce = os.environ.get("ITEAM_WCM_B2_DISPOSABLE", "")
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise RuntimeError("EXACT_B2_NONCE_REQUIRED")
    short = nonce[:12]
    if (
        os.environ.get("APP_ENV") != "test"
        or os.environ.get("AI_AUTOMATION_ENABLED") != "false"
    ):
        raise RuntimeError("DISPOSABLE_AUTOMATION_OFF_REQUIRED")
    for key in (
        "OPENAI_API_KEY",
        "OPENAI_VECTOR_STORE_ID",
        "VK_ACCESS_TOKEN",
        "TELEGRAM_BOT_TOKEN",
    ):
        if os.environ.get(key):
            raise RuntimeError("NO_REAL_PROVIDER_OR_SOCIAL_CREDENTIALS")
    for key in (
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED",
        "TELEGRAM_PUBLISHING_ENABLED",
        "VK_PUBLISHING_ENABLED",
        "METRICS_SYNC_ENABLED",
        "VK_METRICS_ENABLED",
        "TELEGRAM_METRICS_ENABLED",
        "STUDIO_WEBSITE_SANDBOX_ENABLED",
    ):
        if os.environ.get(key) != "false":
            raise RuntimeError("NO_OTHER_EXECUTION_AUTHORITIES")
    for key in ("DATABASE_URL", "TEST_DATABASE_URL"):
        url = urlsplit(os.environ.get(key, ""))
        if (
            url.scheme != "postgresql+asyncpg"
            or url.hostname != f"wcm-b2-pg-{short}"
            or url.port != 5432
            or url.username != "wcm_b2"
            or url.password != "disposable-only-" + nonce
            or url.path != f"/wcm_b2_{short}_test"
            or url.query
            or url.fragment
        ):
            raise RuntimeError("EXACT_NONCE_OWNED_DATABASE_REQUIRED")
    for key, database in (("REDIS_URL", "1"), ("TEST_REDIS_URL", "2")):
        url = urlsplit(os.environ.get(key, ""))
        if (
            url.scheme != "redis"
            or url.hostname != f"wcm-b2-redis-{short}"
            or url.port != 6379
            or url.path != "/" + database
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise RuntimeError("EXACT_NONCE_OWNED_REDIS_REQUIRED")
    if os.environ.get("STUDIO_WORDPRESS_URL") != "http://127.0.0.1:18148":
        raise RuntimeError("EXACT_LOOPBACK_WORDPRESS_REQUIRED")
    author = os.environ.get("STUDIO_WORDPRESS_AUTHOR_ID", "")
    if not author.isdigit() or not 0 < int(author) < 2**31:
        raise RuntimeError("EXACT_FIXTURE_AUTHOR_REQUIRED")
    filename = os.environ.get("STUDIO_WORDPRESS_CREDENTIALS_FILE", "")
    expected = f"/run/iteam/wcm-b2-{nonce}.json"
    if credentials and filename != expected or not credentials and filename:
        raise RuntimeError("WORKER_ONLY_EXACT_NEW_CREDENTIALS_MOUNT_REQUIRED")
    return nonce


def synthetic_credentials(nonce):
    path = Path(f"/run/iteam/wcm-b2-{nonce}.json")
    if path.stat().st_size > 8192:
        raise RuntimeError("BOUNDED_SYNTHETIC_CREDENTIAL_FILE_REQUIRED")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        value.get("nonce") != nonce
        or not isinstance(value.get("username"), str)
        or not value["username"]
        or ":" in value["username"]
        or not isinstance(value.get("application_password"), str)
        or not value["application_password"]
    ):
        raise RuntimeError("NEW_NONCE_BOUND_SYNTHETIC_CREDENTIALS_REQUIRED")
    return value["username"], value["application_password"]
