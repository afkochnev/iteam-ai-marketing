"""Durable, scoped WCM preparation, immutable provenance and root request ledger."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class WebsiteSiteSnapshot(Base):
    __tablename__ = "website_site_snapshots"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    campaign_id: Mapped[UUID] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    server_target_id: Mapped[str] = mapped_column(String(200))
    origin: Mapped[str] = mapped_column(String(512))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebsiteModelBudget(Base):
    __tablename__ = "website_model_budgets"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id", ondelete="RESTRICT"), unique=True)
    campaign_id: Mapped[UUID] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="RESTRICT"))
    input_digest: Mapped[str] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(255))
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    model_request_limit: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    model_requests_used: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    tool_calls_used: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    authorized_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebsitePreparation(Base):
    __tablename__ = "website_preparations"
    __table_args__ = (UniqueConstraint("campaign_id", "requested_by", "command_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    campaign_id: Mapped[UUID] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id", ondelete="RESTRICT"), unique=True)
    root_budget_id: Mapped[UUID] = mapped_column(
        ForeignKey("website_model_budgets.id", ondelete="RESTRICT"), unique=True
    )
    source_content_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("content_versions.id", ondelete="RESTRICT")
    )
    source_approval_id: Mapped[UUID] = mapped_column(
        ForeignKey("approvals.id", ondelete="RESTRICT")
    )
    site_snapshot_id: Mapped[UUID] = mapped_column(
        ForeignKey("website_site_snapshots.id", ondelete="RESTRICT")
    )
    parent_preparation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("website_preparations.id", ondelete="RESTRICT")
    )
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    command_id: Mapped[UUID]
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    input_digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    preparation_hash: Mapped[str | None] = mapped_column(String(64))
    studio_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("content_asset_versions.id", ondelete="RESTRICT")
    )
    studio_snapshot_hash: Mapped[str | None] = mapped_column(String(64))
    writer_revision_task_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="RESTRICT")
    )
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebsiteModelRequest(Base):
    __tablename__ = "website_model_requests"
    __table_args__ = (UniqueConstraint("root_budget_id", "ordinal"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    root_budget_id: Mapped[UUID] = mapped_column(
        ForeignKey("website_model_budgets.id", ondelete="RESTRICT")
    )
    agent_run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="RESTRICT"))
    ordinal: Mapped[int]
    input_digest: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(255))
    input_token_bound: Mapped[int]
    max_output_tokens: Mapped[int]
    reserved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class WebsiteSourceBridge(Base):
    __tablename__ = "website_source_bridges"
    preparation_id: Mapped[UUID] = mapped_column(
        ForeignKey("website_preparations.id", ondelete="RESTRICT"), primary_key=True
    )
    source_content_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("content_versions.id", ondelete="RESTRICT")
    )
    source_approval_id: Mapped[UUID] = mapped_column(
        ForeignKey("approvals.id", ondelete="RESTRICT")
    )
    source_snapshot_hash: Mapped[str] = mapped_column(String(64))
    studio_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("content_asset_versions.id", ondelete="RESTRICT"), unique=True
    )
    studio_snapshot_hash: Mapped[str] = mapped_column(String(64))
    preparation_hash: Mapped[str] = mapped_column(String(64))
    agent_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="RESTRICT")
    )
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
