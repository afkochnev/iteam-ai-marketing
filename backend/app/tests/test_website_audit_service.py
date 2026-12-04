"""Read adapter/query contracts with in-memory facts; no database or HTTP network."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.api.dependencies import (
    get_current_snapshot_user,
    get_db_session,
    get_read_snapshot_session,
)
from app.api.website_audit import router
from app.core.errors import AppError, register_error_handlers
from app.schemas.website_audit import WebsiteAuditQuery, WebsiteAuditResponse
from app.services.website_audit_service import WebsiteAuditService
from app.tests.test_website_audit_projection import CAMPAIGN, NOW, ORIGIN, facts, project


class AuditQueryTests(TestCase):
    def test_explicit_query_parses_integer_string_and_rejects_unknown_url_and_bad_criteria(self):
        criteria = WebsiteAuditQuery(topic=["measured service"], max_observation_age_seconds="3600")
        self.assertEqual(criteria.max_observation_age_seconds, 3600)
        for value in (True, False, 1.0, "1.0", "true", "-1", "0", "31536001", " 1"):
            with self.assertRaises(ValidationError):
                WebsiteAuditQuery(max_observation_age_seconds=value)
        for phrases in ([""], ["bad\nphrase"], ["x" * 201], ["ok"] * 21):
            with self.assertRaises(ValidationError):
                WebsiteAuditQuery(topic=phrases)
        with self.assertRaises(ValidationError):
            WebsiteAuditQuery.model_validate({"url": "https://unapproved.example"})


def session():
    return SimpleNamespace(
        scalars=AsyncMock(return_value=[]),
        commit=AsyncMock(side_effect=AssertionError("READ_MUST_NOT_COMMIT")),
        flush=AsyncMock(side_effect=AssertionError("READ_MUST_NOT_FLUSH")),
        add=Mock(side_effect=AssertionError("READ_MUST_NOT_ADD")),
    )


class AuditReadServiceTests(IsolatedAsyncioTestCase):
    async def test_access_denial_precedes_inventory_and_observation_reads(self):
        db = session()
        with (
            patch(
                "app.services.website_audit_service.CampaignStudioService.require_campaign_access",
                new=AsyncMock(side_effect=AppError("FORBIDDEN", "Denied", 403)),
            ),
            patch(
                "app.services.website_audit_service.WebsiteInventoryService.read", new=AsyncMock()
            ) as inventory,
        ):
            with self.assertRaises(AppError):
                await WebsiteAuditService(db).read(uuid4(), UUID(CAMPAIGN), WebsiteAuditQuery())
            inventory.assert_not_called()
            db.scalars.assert_not_called()

    async def test_bounded_ordered_raw_reader_keeps_source_identity_and_never_mutates(self):
        db = session()
        entry, observed = facts("one")
        db.scalars.return_value = [SimpleNamespace(**observed)]
        with (
            patch(
                "app.services.website_audit_service.CampaignStudioService.require_campaign_access",
                new=AsyncMock(),
            ),
            patch(
                "app.services.website_audit_service.WebsiteInventoryService.read",
                new=AsyncMock(
                    return_value={"version": 1, "campaign_id": CAMPAIGN, "entries": [entry]}
                ),
            ),
            patch(
                "app.services.website_audit_service.configured_wordpress_target",
                return_value=SimpleNamespace(url=ORIGIN, author_id=7),
            ),
        ):
            result = await WebsiteAuditService(db).read(
                uuid4(),
                UUID(CAMPAIGN),
                WebsiteAuditQuery(topic=["measured"], max_observation_age_seconds=3600),
                checked_at=NOW,
            )
        self.assertEqual(result["entries"][0]["observation_ref"]["id"], observed["id"])
        self.assertEqual(result["entries"][0]["source_ref"], entry["source_ref"])
        self.assertEqual(result["topic_coverage"]["topics"][0]["status"], "PHRASE_OBSERVED")
        WebsiteAuditResponse.model_validate(result)
        statement = db.scalars.call_args.args[0]
        self.assertEqual(statement._limit_clause.value, 101)
        compiled = str(statement)
        self.assertIn("website_observations.campaign_id =", compiled)
        self.assertIn(
            "website_observations.observed_at DESC, website_observations.id DESC", compiled
        )
        self.assertIn(UUID(CAMPAIGN), statement.compile().params.values())
        for mutation in (db.commit, db.flush, db.add):
            mutation.assert_not_called()

    async def test_101st_valid_row_does_not_backfill_100_invalid_raw_rows(self):
        db = session()
        entry, observed = facts("one")
        db.scalars.return_value = [
            SimpleNamespace(**{**observed, "id": str(uuid4()), "snapshot": {}}) for _ in range(100)
        ] + [SimpleNamespace(**observed)]
        with (
            patch(
                "app.services.website_audit_service.CampaignStudioService.require_campaign_access",
                new=AsyncMock(),
            ),
            patch(
                "app.services.website_audit_service.WebsiteInventoryService.read",
                new=AsyncMock(
                    return_value={"version": 1, "campaign_id": CAMPAIGN, "entries": [entry]}
                ),
            ),
            patch(
                "app.services.website_audit_service.configured_wordpress_target",
                return_value=SimpleNamespace(url=ORIGIN, author_id=7),
            ),
        ):
            result = await WebsiteAuditService(db).read(
                uuid4(), UUID(CAMPAIGN), WebsiteAuditQuery(), checked_at=NOW
            )
        self.assertTrue(result["observation_limit_reached"])
        self.assertEqual(result["entries"][0]["assessment_state"], "NOT_OBSERVED")
        self.assertIsNone(result["entries"][0]["observation_ref"])


class AuditHTTPTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = FastAPI()
        self.app.include_router(router, prefix="/api/v1")
        register_error_handlers(self.app)
        self.user, self.db = SimpleNamespace(id=uuid4()), session()

        async def snapshot():
            yield self.db

        async def user():
            return self.user

        async def forbidden_mutable_session():
            raise AssertionError("AUDIT_MUST_USE_READ_SNAPSHOT_DEPENDENCY")

        self.app.dependency_overrides[get_read_snapshot_session] = snapshot
        self.app.dependency_overrides[get_current_snapshot_user] = user
        self.app.dependency_overrides[get_db_session] = forbidden_mutable_session
        self.client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_get_only_route_parses_explicit_criteria_and_uses_same_read_snapshot(self):
        result = project([], [], topics=["service"], max_observation_age_seconds=3600)
        with patch.object(WebsiteAuditService, "read", new=AsyncMock(return_value=result)) as read:
            response = await self.client.get(
                f"/api/v1/campaigns/{CAMPAIGN}/website-audit",
                params=[("topic", "service"), ("max_observation_age_seconds", "3600")],
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read.call_args.args[:2], (self.user.id, UUID(CAMPAIGN)))
        criteria = read.call_args.args[2]
        self.assertEqual(criteria.topic, ["service"])
        self.assertEqual(criteria.max_observation_age_seconds, 3600)
        self.assertEqual(response.json()["business_mutations"], 0)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            response = await self.client.request(
                method, f"/api/v1/campaigns/{CAMPAIGN}/website-audit"
            )
            self.assertEqual(response.status_code, 405)

    async def test_invalid_or_unknown_query_has_bounded_422_without_entering_service(self):
        path = f"/api/v1/campaigns/{CAMPAIGN}/website-audit"
        with patch.object(WebsiteAuditService, "read", new=AsyncMock()) as read:
            for params in (
                [("url", "https://unapproved.example")],
                [("topic", " ")],
                [("topic", "bad\nphrase")],
                [("topic", "x" * 201)],
                [("topic", "ok")] * 21,
                [("max_observation_age_seconds", "true")],
                [("max_observation_age_seconds", "1.0")],
                [("max_observation_age_seconds", "0")],
            ):
                response = await self.client.get(path, params=params)
                self.assertEqual(response.status_code, 422, params)
                self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")
            read.assert_not_called()

    async def test_auth_failure_and_rbac_denial_are_not_replaced_by_a_successful_empty_audit(self):
        async def anonymous():
            raise AppError("AUTHENTICATION_REQUIRED", "Login required", 401)

        self.app.dependency_overrides[get_current_snapshot_user] = anonymous
        response = await self.client.get(f"/api/v1/campaigns/{CAMPAIGN}/website-audit")
        self.assertEqual(response.status_code, 401)
        self.app.dependency_overrides[get_current_snapshot_user] = lambda: self.user
        with patch(
            "app.services.website_audit_service.CampaignStudioService.require_campaign_access",
            new=AsyncMock(side_effect=AppError("FORBIDDEN", "Denied", 403)),
        ):
            response = await self.client.get(f"/api/v1/campaigns/{CAMPAIGN}/website-audit")
        self.assertEqual(response.status_code, 403)
        self.db.scalars.assert_not_called()
