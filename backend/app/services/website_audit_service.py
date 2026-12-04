"""Read-only adapter over existing inventory and immutable B2 rows, never a capture."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.website_maintenance import WebsiteObservation
from app.schemas.website_audit import WebsiteAuditQuery
from app.services.analysis_freshness import sha256
from app.services.campaign_studio_service import CampaignStudioService
from app.services.studio_wordpress import configured_wordpress_target
from app.services.website_audit_projection import LIMIT, project_website_audit
from app.services.website_inventory_service import WebsiteInventoryService


class WebsiteAuditService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def read(
        self,
        user_id: UUID,
        campaign_id: UUID,
        criteria: WebsiteAuditQuery,
        *,
        checked_at: datetime | None = None,
    ) -> dict[str, Any]:
        await CampaignStudioService(self.session).require_campaign_access(user_id, campaign_id)
        inventory = await WebsiteInventoryService(self.session).read(user_id, campaign_id)
        configured = configured_wordpress_target()
        target = (
            {
                "origin": configured.url,
                "id": "wp:"
                + sha256({"url": configured.url, "author_id": configured.author_id})[:32],
            }
            if configured
            else None
        )
        stored = list(
            await self.session.scalars(
                select(WebsiteObservation)
                .where(WebsiteObservation.campaign_id == campaign_id)
                .order_by(WebsiteObservation.observed_at.desc(), WebsiteObservation.id.desc())
                .limit(LIMIT + 1)
            )
        )
        # Bound raw rows first. Invalid/historical rows never cause an unbounded backfill.
        observations = [
            {
                "id": str(row.id),
                "campaign_id": str(row.campaign_id),
                "placement_id": str(row.placement_id),
                "observed_at": row.observed_at,
                "observation_hash": row.observation_hash,
                "snapshot": row.snapshot,
            }
            for row in stored[:LIMIT]
        ]
        return project_website_audit(
            campaign_id=str(campaign_id),
            target=target,
            inventory=inventory,
            observations=observations,
            now=checked_at if checked_at is not None else datetime.now(UTC),
            topics=criteria.topic,
            max_observation_age_seconds=criteria.max_observation_age_seconds,
            observation_limit_reached=len(stored) > LIMIT,
        )
