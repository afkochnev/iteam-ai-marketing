"""Append-only public observations and scoped human revision decisions, not a publisher."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class WebsiteObservation(Base):
    __tablename__ = "website_observations"
    __table_args__ = (UniqueConstraint("campaign_id", "requested_by", "command_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    campaign_id: Mapped[UUID] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    placement_id: Mapped[UUID] = mapped_column(
        ForeignKey("studio_wordpress_deliveries.id", ondelete="RESTRICT")
    )
    command_id: Mapped[UUID]
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    observation_hash: Mapped[str] = mapped_column(String(64))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebsiteRevisionProposal(Base):
    __tablename__ = "website_revision_proposals"
    __table_args__ = (UniqueConstraint("campaign_id", "requested_by", "command_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    campaign_id: Mapped[UUID] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    placement_id: Mapped[UUID] = mapped_column(
        ForeignKey("studio_wordpress_deliveries.id", ondelete="RESTRICT")
    )
    observation_id: Mapped[UUID] = mapped_column(
        ForeignKey("website_observations.id", ondelete="RESTRICT")
    )
    source_content_item_id: Mapped[UUID] = mapped_column(
        ForeignKey("content_items.id", ondelete="RESTRICT")
    )
    current_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("content_asset_versions.id", ondelete="RESTRICT")
    )
    candidate_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("content_asset_versions.id", ondelete="RESTRICT")
    )
    command_id: Mapped[UUID]
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    mode: Mapped[str] = mapped_column(String(12))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    diff: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    proposal_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_revision_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("studio_wordpress_revisions.id", ondelete="RESTRICT"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
