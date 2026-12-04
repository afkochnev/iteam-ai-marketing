"""Root-run synthetic seed/read-only verification, limited to a nonce-owned disposable lab."""

import argparse
import asyncio
import hashlib
import json
import os
import re
from urllib.parse import urlsplit


def synthetic_email(nonce: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise RuntimeError("EXACT_SYNTHETIC_NONCE_REQUIRED")
    return f"wcm-b-{nonce[:12]}@example.com"


def guard() -> str:
    nonce = os.environ.get("ITEAM_WCM_B_DISPOSABLE", "")
    if not re.fullmatch(r"[0-9a-f]{32}", nonce) or os.environ.get("APP_ENV") != "test":
        raise RuntimeError("NONCE_OWNED_DISPOSABLE_TEST_LAB_REQUIRED")
    database = urlsplit(os.environ.get("DATABASE_URL", ""))
    redis = urlsplit(os.environ.get("REDIS_URL", ""))
    flags = (
        "AI_AUTOMATION_ENABLED",
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED",
        "TELEGRAM_PUBLISHING_ENABLED",
        "VK_PUBLISHING_ENABLED",
        "METRICS_SYNC_ENABLED",
        "TELEGRAM_METRICS_ENABLED",
        "VK_METRICS_ENABLED",
        "STUDIO_WEBSITE_SANDBOX_ENABLED",
    )
    forbidden = (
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
    if (
        database.scheme != "postgresql+asyncpg"
        or database.query
        or database.fragment
        or redis.scheme != "redis"
        or redis.query
        or redis.fragment
        or database.port != 5432
        or redis.port != 6379
        or database.username != "wcm_b"
        or database.password != "disposable-only-" + nonce
        or redis.username is not None
        or redis.password is not None
        or database.hostname != f"wcm-b-pg-{nonce[:12]}"
        or database.path != f"/wcm_b_{nonce[:12]}_test"
        or redis.hostname != f"wcm-b-redis-{nonce[:12]}"
        or redis.path != "/1"
        or any(os.environ.get(key) for key in forbidden)
        or any(os.environ.get(key) != "false" for key in flags)
        or os.environ.get("STUDIO_WORDPRESS_URL") != "https://wcm.example.test"
        or os.environ.get("STUDIO_WORDPRESS_AUTHOR_ID") != "7"
    ):
        raise RuntimeError("EXACT_ISOLATED_DB_REDIS_AND_FAKE_TARGET_REQUIRED")
    return nonce


def quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


async def fingerprints(session):
    from sqlalchemy import text

    result = {}
    tables = list(
        await session.scalars(
            text(
                "SELECT tablename FROM pg_catalog.pg_tables "
                "WHERE schemaname = :schema ORDER BY tablename"
            ),
            {"schema": "public"},
        )
    )
    for table in tables:
        # Identifiers come only from the scoped catalog and are quoted, never interpolated as SQL.
        relation = quoted_identifier("public") + "." + quoted_identifier(table)
        rows = list(
            await session.scalars(
                text(f"SELECT row_to_json(t)::text FROM {relation} AS t")
            )
        )
        result[table] = {
            "rows": len(rows),
            "sha256": hashlib.sha256(
                json.dumps(
                    sorted(rows), ensure_ascii=False, separators=(",", ":")
                ).encode()
            ).hexdigest(),
        }
    return result


async def run(verify: bool):
    nonce = guard()  # Before importing any application engine/configuration.
    from app.core.database import async_session_factory, engine

    try:
        async with async_session_factory(autoflush=False) as session:
            if verify:
                await session.connection(
                    execution_options={
                        "isolation_level": "REPEATABLE READ",
                        "postgresql_readonly": True,
                    }
                )
                print(
                    json.dumps(
                        {
                            "status": "READONLY_OBSERVED",
                            "business_fingerprints": await fingerprints(session),
                        }
                    )
                )
                return
            password = os.environ.get("INVENTORY_LAB_PASSWORD", "")
            if len(password) < 24:
                raise RuntimeError("SYNTHETIC_LAB_PASSWORD_REQUIRED")
            from app.core.security import hash_password
            from app.tests.website_inventory_fixtures import seed_inventory

            scope = await seed_inventory(session, async_session_factory)
            scope.user.email = synthetic_email(nonce)
            scope.user.password_hash = hash_password(password)
            await session.commit()
            await session.connection(
                execution_options={
                    "isolation_level": "REPEATABLE READ",
                    "postgresql_readonly": True,
                }
            )
            print(
                json.dumps(
                    {
                        "status": "SEEDED_DISPOSABLE_SYNTHETIC_ONLY",
                        "fixture_type": "DETERMINISTIC_LOCAL_TRANSPORT_NOT_REAL_CMS_OR_MODEL",
                        "campaign_id": str(scope.campaign.id),
                        "email": scope.user.email,
                        "real_model_calls": 0,
                        "cms_http_calls": 0,
                        "business_fingerprints": await fingerprints(session),
                    }
                )
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(run(arguments.verify))
