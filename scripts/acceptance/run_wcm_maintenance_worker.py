"""Bounded Root-run consumer of ONLY existing revision Worker in a fresh B2 database."""

import argparse
import asyncio
import json
from uuid import UUID

from maintenance_lab_common import guard, synthetic_credentials


async def run(campaign, placement, seconds):
    nonce = guard(credentials=True)  # Before app imports/engine creation.
    username, password = synthetic_credentials(nonce)
    from sqlalchemy import func, select

    from app.core.database import async_session_factory, engine
    from app.integrations.studio_wordpress import WordPressStudioClient
    from app.models.campaign import Campaign
    from app.models.studio_wordpress import (
        StudioWordPressDelivery,
        StudioWordPressRevision,
    )
    from app.services.studio_wordpress import configured_wordpress_target
    from app.workers.studio_wordpress_revision_worker import run_next_wordpress_revision

    import httpx

    phases = 0
    try:
        target = configured_wordpress_target()
        if target is None:
            raise RuntimeError("FIXTURE_TARGET_UNAVAILABLE")
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            adapter = WordPressStudioClient(client, target, username, password)
            await adapter.verify_actor()
            deadline = asyncio.get_running_loop().time() + seconds
            while asyncio.get_running_loop().time() < deadline:
                async with async_session_factory(autoflush=False) as session:
                    if (
                        await session.scalar(select(func.count()).select_from(Campaign))
                        != 1
                    ):
                        raise RuntimeError("EXACT_SINGLE_FIXTURE_CAMPAIGN_REQUIRED")
                    delivery = await session.get(StudioWordPressDelivery, placement)
                    if delivery is None or delivery.campaign_id != campaign:
                        raise RuntimeError("EXACT_FIXTURE_DELIVERY_REQUIRED")
                    if await session.scalar(
                        select(func.count())
                        .select_from(StudioWordPressRevision)
                        .where(StudioWordPressRevision.delivery_id != placement)
                    ):
                        raise RuntimeError("OTHER_REVISION_SCOPE_FORBIDDEN")
                if await run_next_wordpress_revision(async_session_factory, adapter):
                    phases += 1
                    if phases > 12:
                        raise RuntimeError("BOUNDED_WORKER_PHASE_LIMIT")
                else:
                    await asyncio.sleep(0.25)
        return {
            "status": "BOUNDED_EXISTING_WORKER_CLOSED",
            "phases": phases,
            "resources_deleted": 0,
        }
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--campaign", type=UUID, required=True)
    parser.add_argument("--placement", type=UUID, required=True)
    parser.add_argument("--seconds", type=int, default=360)
    arguments = parser.parse_args()
    try:
        if not 30 <= arguments.seconds <= 600:
            raise RuntimeError("BOUNDED_WORKER_DURATION_REQUIRED")
        print(
            json.dumps(
                asyncio.run(
                    run(arguments.campaign, arguments.placement, arguments.seconds)
                )
            )
        )
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "FAIL_RESOURCES_RETAINED",
                    "error_type": type(error).__name__,
                    "raw_errors_or_credentials_printed": False,
                }
            )
        )
        raise SystemExit(1) from None
