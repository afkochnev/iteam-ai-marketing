"""Prepared real-PG/RBAC preservation tests; controlled reader replay is NOT real CMS proof."""

import copy
import hashlib
import json
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.api.dependencies import get_db_session, get_read_snapshot_session
from app.core.config import settings
from app.core.security import encode_access_token
from app.main import app
from app.models.user import User, UserRole
from app.models.website_maintenance import WebsiteObservation
from app.schemas.website_audit import WebsiteAuditQuery
from app.schemas.website_maintenance import WebsiteObservationCapture
from app.services.website_audit_service import WebsiteAuditService
from app.services.website_maintenance_service import WebsiteMaintenanceService, normalized_visible
from app.tests.test_hypothesis_lifecycle import isolated_schema
from app.tests.website_inventory_fixtures import seed_inventory
from app.workers.studio_wordpress_execution import render_article

pytestmark = pytest.mark.integration


async def capture_replay(scope, monkeypatch, *, public_source=True):
    service = WebsiteMaintenanceService(scope.session)
    current = await service.current(scope.user.id, scope.campaign.id, scope.delivery.id)
    rendered = render_article("", current.article)

    async def controlled_reader(*_args, **_kwargs):
        value = {
            "html": rendered.html,
            "text": normalized_visible(rendered.html),
            "title": rendered.title,
            "canonical_url": current.post_url,
            "post_id": current.post_id,
            "auth": "PUBLIC_ANONYMOUS",
            "response_sha256": hashlib.sha256(rendered.html.encode()).hexdigest(),
            "fixture": "CONTROLLED_LOCAL_READER_REPLAY_NOT_REAL_CMS",
            "links": [],
        }
        if public_source:
            value["source"] = "WORDPRESS_PUBLIC_REST_RENDERED"
        return value

    monkeypatch.setattr(
        "app.services.website_maintenance_service.read_public_wordpress_article", controlled_reader
    )
    return await service.capture(
        scope.user.id,
        scope.campaign.id,
        WebsiteObservationCapture(
            command_id=uuid4(),
            placement_id=scope.delivery.id,
            link_limit=0,
            expected_current_version_id=current.version.id,
            expected_current_revision_id=current.revision.id if current.revision else None,
            expected_current_hash=current.version.snapshot_hash,
        ),
    )


@pytest.fixture
async def audit_scope(db_session, monkeypatch):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "deterministic-no-provider")
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as session:
            scope = await seed_inventory(session, factory)
            scope.factory = factory
            scope.outsider = User(
                email=f"outside-audit-{uuid4()}@example.com",
                password_hash="synthetic",
                full_name="Synthetic outsider",
                role=UserRole.ADMIN,
                is_active=True,
            )
            session.add(scope.outsider)
            await session.commit()
            scope.observation = await capture_replay(scope, monkeypatch)
            yield scope


async def fingerprints(session):
    schema = await session.scalar(text("SELECT current_schema()"))
    assert schema.startswith("hypothesis_lifecycle_")
    tables = list(
        await session.scalars(
            text(
                "SELECT tablename FROM pg_catalog.pg_tables "
                "WHERE schemaname=:schema ORDER BY tablename"
            ),
            {"schema": schema},
        )
    )
    values = {}
    for table in tables:
        relation = '"' + schema.replace('"', '""') + '"."' + table.replace('"', '""') + '"'
        rows = list(await session.scalars(text(f"SELECT row_to_json(r)::text FROM {relation} r")))
        values[table] = {
            "rows": len(rows),
            "sha256": hashlib.sha256(
                json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":")).encode()
            ).hexdigest(),
        }
    return values


def deny_network(*_args, **_kwargs):
    raise AssertionError("AUDIT_GET_MUST_NOT_CONTACT_NETWORK")


async def test_real_audit_snapshot_keeps_all_owned_schema_tables_and_never_uses_network(
    audit_scope, monkeypatch
):
    scope = audit_scope
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny_network)
    async with scope.factory(autoflush=False) as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        assert await session.scalar(text("SHOW transaction_read_only")) == "on"
        assert await session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        before = await fingerprints(session)
        result = await WebsiteAuditService(session).read(
            scope.user.id,
            scope.campaign.id,
            WebsiteAuditQuery(topic=["measured"], max_observation_age_seconds=86400),
        )
        managed = next(row for row in result["entries"] if row["assessment_state"] == "AS_OBSERVED")
        assert managed["observation_ref"]["id"] == str(scope.observation["id"])
        assert managed["source_ref"]["content_version_id"] == str(scope.version.id)
        assert result["topic_coverage"]["topics"][0]["status"] == "PHRASE_OBSERVED"
        assert (
            result["duplicates"]["status"] == "NOT_ASSESSED"
        )  # One page is not duplicate-site proof.
        assert result["complete_inventory"] is False and result["external_reads"] == 0
        assert result["business_mutations"] == 0 and result["model_calls"] == 0
        assert await fingerprints(session) == before
        assert not session.new and not session.dirty


async def test_real_audit_http_auth_scope_validation_share_readonly_snapshot_and_preserve_rows(
    audit_scope, monkeypatch
):
    scope = audit_scope
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny_network)
    async with scope.factory(autoflush=False) as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )

        async def snapshot():
            yield session

        async def mutable_forbidden():
            raise AssertionError("AUDIT_MUST_NOT_USE_MUTABLE_SESSION")

        previous = dict(app.dependency_overrides)
        app.dependency_overrides[get_read_snapshot_session] = snapshot
        app.dependency_overrides[get_db_session] = mutable_forbidden
        before = await fingerprints(session)
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                path = f"/api/v1/campaigns/{scope.campaign.id}/website-audit"
                assert (await client.get(path)).status_code == 401
                client.cookies.set(
                    settings.auth_cookie_name,
                    encode_access_token(scope.user.id, scope.user.auth_version),
                )
                response = await client.get(
                    path, params=[("topic", "measured"), ("max_observation_age_seconds", "86400")]
                )
                assert response.status_code == 200
                assert response.json()["campaign_id"] == str(scope.campaign.id)
                assert response.json()["criteria"]["topics"] == ["measured"]
                for params in (
                    {"url": "http://169.254.169.254/"},
                    {"max_observation_age_seconds": "true"},
                    {"topic": ""},
                ):
                    assert (await client.get(path, params=params)).status_code == 422
                assert (await client.post(path, json={})).status_code == 405
                client.cookies.set(
                    settings.auth_cookie_name,
                    encode_access_token(scope.outsider.id, scope.outsider.auth_version),
                )
                assert (await client.get(path)).status_code == 403
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous)
        assert await fingerprints(session) == before
        assert not session.new and not session.dirty


async def test_unsupported_newest_local_body_stays_unknown_and_cannot_rewrite_or_borrow_history(
    audit_scope, monkeypatch
):
    scope = audit_scope
    original = await scope.session.get(WebsiteObservation, scope.observation["id"])
    retained = copy.deepcopy(original.snapshot)
    unsupported = await capture_replay(scope, monkeypatch, public_source=False)
    async with scope.factory(autoflush=False) as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        before = await fingerprints(session)
        result = await WebsiteAuditService(session).read(
            scope.user.id, scope.campaign.id, WebsiteAuditQuery(topic=["measured"])
        )
        managed = next(row for row in result["entries"] if row["receipt_ref"] is not None)
        assert managed["assessment_state"] == "NOT_OBSERVED"
        assert managed["reasons"] == ["OBSERVATION_BODY_UNVERIFIED"]
        assert managed["observation_ref"] is None
        assert result["topic_coverage"]["topics"][0]["status"] == "NOT_ASSESSED"
        assert await fingerprints(session) == before
        rows = list(
            await session.scalars(
                select(WebsiteObservation).where(
                    WebsiteObservation.campaign_id == scope.campaign.id
                )
            )
        )
        assert len(rows) == 2
        assert next(row for row in rows if row.id == scope.observation["id"]).snapshot == retained
        assert (
            next(row for row in rows if row.id == unsupported["id"]).snapshot["body"]["fixture"]
            == "CONTROLLED_LOCAL_READER_REPLAY_NOT_REAL_CMS"
        )
