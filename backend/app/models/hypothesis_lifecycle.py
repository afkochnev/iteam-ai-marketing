"""Append-only lifecycle records alongside the immutable ADR 008 identities."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class HypothesisStatus(StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    CLOSED = "CLOSED"
    ARCHIVED = "ARCHIVED"


class HypothesisReviewStatus(StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class HypothesisDecisionResult(StrEnum):
    SUPPORTED = "SUPPORTED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    SUPERSEDED = "SUPERSEDED"


class HypothesisHead(Base):
    """Mutable UI projection; never an execution subject or a version mutation."""

    __tablename__ = "hypothesis_heads"
    hypothesis_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_hypotheses.id", ondelete="RESTRICT"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int]
    latest_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("hypothesis_versions.id"))
    approved_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("hypothesis_versions.id"))


class HypothesisEvent(Base):
    __tablename__ = "hypothesis_events"
    __table_args__ = (UniqueConstraint("hypothesis_id", "revision"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    hypothesis_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_hypotheses.id", ondelete="RESTRICT")
    )
    version_id: Mapped[UUID | None] = mapped_column(ForeignKey("hypothesis_versions.id"))
    revision: Mapped[int]
    event_type: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    comment: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HypothesisAnalysisSource(Base):
    __tablename__ = "hypothesis_analysis_sources"
    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("hypothesis_versions.id", ondelete="RESTRICT"), primary_key=True
    )
    analysis_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_feedback_analyses.id", ondelete="RESTRICT"), primary_key=True
    )
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=FetchedValue())
    snapshot_hash: Mapped[str] = mapped_column(server_default=FetchedValue())
    linked_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HypothesisExperiment(Base):
    __tablename__ = "hypothesis_experiments"
    __table_args__ = (UniqueConstraint("version_id", "experiment_id"),)
    experiment_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_experiments.id", ondelete="RESTRICT"), primary_key=True
    )
    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("hypothesis_versions.id", ondelete="RESTRICT")
    )
    approval_event_id: Mapped[UUID] = mapped_column(
        ForeignKey("hypothesis_events.id", ondelete="RESTRICT")
    )
    linked_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HypothesisDecision(Base):
    __tablename__ = "hypothesis_decisions"
    __table_args__ = (
        UniqueConstraint("id", "version_id"),
        ForeignKeyConstraint(
            ["version_id", "workspace_id", "campaign_id"],
            [
                "hypothesis_versions.id",
                "hypothesis_versions.workspace_id",
                "hypothesis_versions.campaign_id",
            ],
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    version_id: Mapped[UUID]
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="RESTRICT"))
    campaign_id: Mapped[UUID] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    event_id: Mapped[UUID] = mapped_column(
        ForeignKey("hypothesis_events.id", ondelete="RESTRICT"), unique=True
    )
    result: Mapped[str] = mapped_column(String(16))
    criterion: Mapped[str] = mapped_column(Text)
    evidence_summary: Mapped[str] = mapped_column(Text)
    limitations: Mapped[list[str]] = mapped_column(JSONB)
    experiment_results: Mapped[dict[str, Any]] = mapped_column(JSONB)
    recorded_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HypothesisDecisionExperiment(Base):
    __tablename__ = "hypothesis_decision_experiments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["decision_id", "version_id"],
            ["hypothesis_decisions.id", "hypothesis_decisions.version_id"],
        ),
        ForeignKeyConstraint(
            ["version_id", "experiment_id"],
            ["hypothesis_experiments.version_id", "hypothesis_experiments.experiment_id"],
        ),
    )
    decision_id: Mapped[UUID] = mapped_column(primary_key=True)
    experiment_id: Mapped[UUID] = mapped_column(primary_key=True)
    version_id: Mapped[UUID]


class HypothesisDecisionAnalysis(Base):
    __tablename__ = "hypothesis_decision_analyses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["decision_id", "version_id"],
            ["hypothesis_decisions.id", "hypothesis_decisions.version_id"],
        ),
        ForeignKeyConstraint(
            ["version_id", "analysis_id"],
            ["hypothesis_analysis_sources.version_id", "hypothesis_analysis_sources.analysis_id"],
        ),
    )
    decision_id: Mapped[UUID] = mapped_column(primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(primary_key=True)
    version_id: Mapped[UUID]
