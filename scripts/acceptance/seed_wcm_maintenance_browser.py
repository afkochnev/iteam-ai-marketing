"""Root-run synthetic sources; REAL owned WordPress through existing services/Worker only."""

import argparse
import asyncio
import copy
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from maintenance_lab_common import guard, synthetic_credentials


async def run(verify=False):
    nonce = guard(credentials=not verify)  # Before application/config/database imports.
    from sqlalchemy import func, select

    from app.core.database import async_session_factory, engine
    from app.models.campaign import Campaign
    from seed_wcm_inventory_browser import fingerprints

    try:
        async with async_session_factory(autoflush=False) as session:
            if verify:
                await session.connection(
                    execution_options={
                        "isolation_level": "REPEATABLE READ",
                        "postgresql_readonly": True,
                    }
                )
                return {
                    "status": "READONLY_OBSERVED",
                    "business_fingerprints": await fingerprints(session),
                }
            if await session.scalar(select(func.count()).select_from(Campaign)):
                raise RuntimeError("FRESH_EMPTY_NONCE_DATABASE_REQUIRED")
            from app.core.config import settings
            from app.core.security import hash_password
            from app.integrations.studio_wordpress import (
                WordPressStudioClient,
                WordPressTarget,
                read_public_wordpress_catalog,
            )
            from app.models.approval import Approval, ApprovalObjectType, ApprovalStatus
            from app.models.content import ContentVersion
            from app.models.studio_wordpress import (
                StudioWordPressDelivery,
                StudioWordPressOperation,
            )
            from app.schemas.website_content import (
                WebsitePreparationApprove,
                WebsitePreparationCreate,
            )
            from app.services.studio_wordpress import (
                StudioWordPressService,
                WordPressConfirmation,
                WordPressPublicationConfirmation,
            )
            from app.tests.test_website_content_manager import execute
            from app.tests.website_content_fixtures import result_payload, seed_scope
            from app.workers.studio_wordpress_worker import run_next_wordpress_operation

            import httpx

            username, password = synthetic_credentials(nonce)
            target_config = json.loads(Path("/fixture/PUBLIC-TARGET.json").read_text())
            if target_config.get("nonce") != nonce:
                raise RuntimeError("EXACT_PUBLIC_TARGET_NONCE_REQUIRED")
            target = WordPressTarget(
                settings.studio_wordpress_url, int(settings.studio_wordpress_author_id)
            )
            if (
                target_config.get("origin") != target.url
                or target_config.get("author_id") != target.author_id
            ):
                raise RuntimeError("EXACT_PUBLIC_TARGET_IDENTITY_REQUIRED")
            login_password = os.environ.get("MAINTENANCE_LAB_PASSWORD", "")
            if len(login_password) < 24:
                raise RuntimeError("SYNTHETIC_BROWSER_PASSWORD_REQUIRED")
            async with httpx.AsyncClient(
                timeout=15, follow_redirects=False, trust_env=False
            ) as client:
                adapter = WordPressStudioClient(client, target, username, password)
                await adapter.verify_actor()
                catalog = await read_public_wordpress_catalog(client, target)
                if (
                    not catalog["categories"]
                    or not catalog["tags"]
                    or not catalog["pages"]
                ):
                    raise RuntimeError(
                        "REAL_FIXTURE_CATEGORY_TAG_INTERNAL_PAGE_REQUIRED"
                    )
                link = next(
                    (
                        row
                        for row in catalog["pages"]
                        if row["url"] == target_config["internal_url"]
                        and row["id"] == target_config["internal_post_id"]
                    ),
                    None,
                )
                category = next(
                    (
                        row
                        for row in catalog["categories"]
                        if row["id"] == target_config["category_id"]
                    ),
                    None,
                )
                tag = next(
                    (
                        row
                        for row in catalog["tags"]
                        if row["id"] == target_config["tag_id"]
                    ),
                    None,
                )
                if link is None or category is None or tag is None:
                    raise RuntimeError("EXACT_OWNED_REAL_CATALOG_FACTS_REQUIRED")
                scope = await seed_scope(session)
                scope.factory = async_session_factory
                scope.user.email = f"wcm-b2-{nonce[:12]}@example.com"
                scope.user.password_hash = hash_password(login_password)
                scope.campaign.name = "Isolated B2 real WordPress acceptance"
                scope.site = await scope.service.store_site_snapshot(
                    scope.user, scope.campaign.id, catalog
                )

                async def prepare(*, updated=False):
                    scope.preparation = await scope.service.create(
                        scope.user,
                        scope.campaign.id,
                        WebsitePreparationCreate(
                            source_content_version_id=scope.version.id,
                            site_snapshot_id=scope.site.id,
                            command_id=uuid4(),
                            brief="Synthetic deterministic SDK-reader replay; zero provider/model calls.",
                        ),
                    )
                    payload = result_payload(scope)
                    website = payload["article_proposal"]["website"]
                    website["category_ids"], website["tag_ids"] = (
                        [category["id"]],
                        [tag["id"]],
                    )
                    website["internal_links"][0].update(
                        page_id=link["id"], url=link["url"]
                    )
                    website["cta"]["url"] = link["url"]
                    payload["source_refs"][0]["source_id"] = (
                        f"category:{category['id']}"
                    )
                    payload["source_refs"][1]["source_id"] = f"tag:{tag['id']}"
                    payload["source_refs"][2]["source_id"] = f"page:{link['id']}"
                    if updated:
                        website.update(
                            seo_title="Updated service evidence",
                            meta_description="A newly reviewed description from retained synthetic evidence.",
                            excerpt="Updated retained evidence with a new human decision.",
                        )
                    prepared = await execute(scope, payload)
                    return await scope.service.approve(
                        prepared.id,
                        scope.user,
                        WebsitePreparationApprove(
                            expected_preparation_hash=prepared.preparation_hash,
                            expected_studio_version_id=prepared.studio_version_id,
                            expected_studio_hash=prepared.studio_snapshot_hash,
                        ),
                    )

                original = await prepare()
                studio = StudioWordPressService(session)
                confirmation = {
                    "target_url": target.url,
                    "target_author_id": str(target.author_id),
                }
                await studio.request_draft(
                    scope.user.id,
                    scope.campaign.id,
                    original.studio_version_id,
                    WordPressConfirmation(**confirmation),
                )
                await session.commit()
                if not await run_next_wordpress_operation(
                    async_session_factory, adapter
                ):
                    raise RuntimeError("EXISTING_DRAFT_WORKER_DID_NOT_CLAIM")
                delivery = await session.scalar(
                    select(StudioWordPressDelivery).where(
                        StudioWordPressDelivery.article_version_id
                        == original.studio_version_id
                    )
                )
                drafts = list(
                    await session.scalars(
                        select(StudioWordPressOperation).where(
                            StudioWordPressOperation.delivery_id == delivery.id
                        )
                    )
                )
                if len(drafts) != 1 or str(drafts[0].status) != "succeeded":
                    raise RuntimeError("REAL_DRAFT_NOT_CONFIRMED")
                await studio.request_publication(
                    scope.user.id,
                    scope.campaign.id,
                    original.studio_version_id,
                    WordPressPublicationConfirmation(**confirmation),
                )
                await session.commit()
                if not await run_next_wordpress_operation(
                    async_session_factory, adapter
                ):
                    raise RuntimeError("EXISTING_PUBLICATION_WORKER_DID_NOT_CLAIM")
                published = await session.scalar(
                    select(StudioWordPressOperation).where(
                        StudioWordPressOperation.delivery_id == delivery.id,
                        StudioWordPressOperation.action == "publish",
                    )
                )
                if (
                    published is None
                    or str(published.status) != "succeeded"
                    or not published.remote_url
                ):
                    raise RuntimeError("REAL_PUBLICATION_NOT_CONFIRMED")
                catalog = await read_public_wordpress_catalog(client, target)
                scope.site = await scope.service.store_site_snapshot(
                    scope.user, scope.campaign.id, catalog
                )
                body = (
                    scope.version.content
                    + '\n\nA reader\'s "quoted" phrase & a measured update — retained evidence.'
                )
                scope.version = ContentVersion(
                    content_item_id=scope.item.id,
                    version_number=2,
                    content=body,
                    structured_content=copy.deepcopy(scope.version.structured_content),
                    created_by_agent_id=scope.writer.id,
                )
                session.add(scope.version)
                await session.flush()
                scope.item.current_version_id = scope.version.id
                session.add(
                    Approval(
                        object_type=ApprovalObjectType.CONTENT_ITEM,
                        object_id=scope.item.id,
                        subject_version=2,
                        status=ApprovalStatus.APPROVED,
                        reviewed_by_user_id=scope.user.id,
                        resolved_at=datetime.now(UTC),
                        metadata_={},
                        subject_snapshot={
                            "content_version_id": str(scope.version.id),
                            "title": scope.item.title,
                            "content_hash": hashlib.sha256(body.encode()).hexdigest(),
                        },
                    )
                )
                await session.commit()
                candidate = await prepare(updated=True)
                await session.commit()
                await session.connection(
                    execution_options={
                        "isolation_level": "REPEATABLE READ",
                        "postgresql_readonly": True,
                    }
                )
                return {
                    "status": "SEEDED_REAL_OWNED_WORDPRESS_VIA_EXISTING_WORKER",
                    "fixture": "SYNTHETIC_SOURCES_AND_DETERMINISTIC_SDK_REPLAY_NO_PROVIDER",
                    "campaign_id": str(scope.campaign.id),
                    "placement_id": str(delivery.id),
                    "email": scope.user.email,
                    "original_preparation_id": str(original.id),
                    "candidate_preparation_id": str(candidate.id),
                    "post_id": published.remote_id,
                    "canonical_url": published.remote_url,
                    "real_model_calls": 0,
                    "business_fingerprints": await fingerprints(session),
                }
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    try:
        print(json.dumps(asyncio.run(run(parser.parse_args().verify))))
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
