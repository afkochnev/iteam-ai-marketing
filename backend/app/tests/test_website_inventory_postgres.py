"""Real PostgreSQL read-only/RBAC acceptance in disposable schemas; no remote transport."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.api.dependencies import get_db_session, get_read_snapshot_session
from app.core.config import settings
from app.core.security import encode_access_token
from app.main import app
from app.models.agent_run import AgentRun
from app.models.studio_wordpress import StudioWordPressOperation, StudioWordPressRevision
from app.models.task import Task
from app.models.user import User, UserRole
from app.models.website_content import WebsitePreparation, WebsiteSiteSnapshot
from app.services.website_inventory_service import WebsiteInventoryService
from app.tests.test_hypothesis_lifecycle import isolated_schema
from app.tests.website_inventory_fixtures import seed_inventory

pytestmark = pytest.mark.integration


@pytest.fixture
async def inventory_scope(db_session, monkeypatch):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "deterministic-no-provider")
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as session:
            scope = await seed_inventory(session, factory)
            scope.outsider = User(
                email="outside-inventory@example.test",
                password_hash="synthetic",
                full_name="Synthetic outsider",
                role=UserRole.ADMIN,
                is_active=True,
            )
            session.add(scope.outsider)
            await session.commit()
            yield scope


async def counts(session):
    return {
        model.__tablename__: await session.scalar(select(func.count()).select_from(model))
        for model in (
            Task,
            AgentRun,
            WebsitePreparation,
            WebsiteSiteSnapshot,
            StudioWordPressOperation,
            StudioWordPressRevision,
        )
    }


async def test_real_readonly_snapshot_keeps_exact_bridge_legacy_and_all_business_counts(
    inventory_scope,
):
    scope = inventory_scope
    async with scope.factory(autoflush=False) as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        assert await session.scalar(text("SHOW transaction_read_only")) == "on"
        before = await counts(session)
        result = await WebsiteInventoryService(session).read(scope.user.id, scope.campaign.id)
        managed = next(row for row in result["entries"] if row["receipt_ref"] is not None)
        legacy = next(row for row in result["entries"] if row["receipt_ref"] is None)
        assert managed["mapping_state"] == "MANAGED_EXACT_BRIDGE"
        assert managed["source_ref"]["content_version_id"] == str(scope.version.id)
        assert managed["preparation_ref"]["studio_version_id"] == str(
            scope.inventory_preparation.studio_version_id
        )
        assert legacy["mapping_state"] == "UNVERIFIED" and legacy["source_ref"] is None
        assert managed["links"][0]["catalog_state"] == "IN_STORED_CATALOG"
        assert managed["links"][0]["reachability"] == "NOT_OBSERVED"
        assert not result["complete_inventory"] and result["external_reads"] == 0
        assert all(not row["can_update"] and not row["can_restore"] for row in result["entries"])
        assert await counts(session) == before
        assert not session.new and not session.dirty


async def test_inventory_http_auth_and_workspace_scope_use_same_readonly_snapshot(inventory_scope):
    scope = inventory_scope
    async with scope.factory(autoflush=False) as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )

        async def override():
            yield session

        previous = dict(app.dependency_overrides)
        app.dependency_overrides[get_db_session] = override
        app.dependency_overrides[get_read_snapshot_session] = override
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                path = f"/api/v1/campaigns/{scope.campaign.id}/website-inventory"
                assert (await client.get(path)).status_code == 401
                client.cookies.set(
                    settings.auth_cookie_name,
                    encode_access_token(scope.user.id, scope.user.auth_version),
                )
                response = await client.get(path)
                assert response.status_code == 200
                assert response.json()["campaign_id"] == str(scope.campaign.id)
                assert response.json()["complete_inventory"] is False
                client.cookies.set(
                    settings.auth_cookie_name,
                    encode_access_token(scope.outsider.id, scope.outsider.auth_version),
                )
                assert (await client.get(path)).status_code == 403
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous)
