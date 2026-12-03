"""Immutable human evaluation plans, execution consent and observed results."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, FetchedValue, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ExperimentEvaluationPlan(Base):
    __tablename__ = "experiment_evaluation_plans"
    __table_args__ = (UniqueConstraint("experiment_id", "revision"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    experiment_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_experiments.id", ondelete="RESTRICT")
    )
    revision: Mapped[int]
    plan_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    plan_hash: Mapped[str] = mapped_column(String(64), server_default=FetchedValue())
    comment: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentEvaluationApproval(Base):
    __tablename__ = "experiment_evaluation_approvals"
    experiment_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_experiments.id", ondelete="RESTRICT"), primary_key=True
    )
    plan_id: Mapped[UUID] = mapped_column(
        ForeignKey("experiment_evaluation_plans.id", ondelete="RESTRICT"), unique=True
    )
    plan_hash: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    measurement_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    baseline_evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ExperimentEvaluationResult(Base):
    __tablename__ = "experiment_evaluation_results"
    experiment_id: Mapped[UUID] = mapped_column(
        ForeignKey("marketing_experiments.id", ondelete="RESTRICT"), primary_key=True
    )
    plan_id: Mapped[UUID] = mapped_column(
        ForeignKey("experiment_evaluation_plans.id", ondelete="RESTRICT"), unique=True
    )
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
