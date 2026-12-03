from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.marketing_experiment import (
    ExperimentMetric,
    ExperimentPublicationRole,
    ExperimentStatus,
)


class ExperimentConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hypothesis_version_id: UUID | None = None
    baseline_start: AwareDatetime
    baseline_end: AwareDatetime
    experiment_start: AwareDatetime
    experiment_end: AwareDatetime
    baseline_publication_ids: list[UUID] = Field(min_length=1, max_length=100)
    experiment_publication_ids: list[UUID] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_configuration(self) -> "ExperimentConfiguration":
        if (
            not self.baseline_start
            < self.baseline_end
            <= self.experiment_start
            < self.experiment_end
        ):
            raise ValueError("Периоды должны быть последовательными и не пересекаться.")
        baseline, experiment = self.baseline_publication_ids, self.experiment_publication_ids
        if len(set(baseline + experiment)) != len(baseline) + len(experiment):
            raise ValueError("Публикация может входить только в одну группу, один раз.")
        return self


class ExperimentCreate(ExperimentConfiguration):
    source_optimization_action_id: UUID


class ExperimentPublicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    publication_id: UUID
    content_version_id: UUID
    role: ExperimentPublicationRole


class ExperimentSuccessCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    basis: Literal["ABSOLUTE_DELTA", "PERCENT_DELTA"]
    operator: Literal["GTE", "LTE"]
    threshold: str = Field(min_length=1, max_length=180)

    @field_validator("threshold")
    @classmethod
    def bounded_exact_number(cls, value: str) -> str:
        from app.services.analysis_claims import exact

        if exact(value) is None:
            raise ValueError("Threshold must be a finite decimal within the supported range")
        return value


class ExperimentEvaluationCriteria(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    method: Literal["SINGLE_CHANNEL_FIXED_AGE_MEAN_V1"] = "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1"
    target_age_seconds: int = Field(ge=1, le=2592000, strict=True)
    tolerance_seconds: int = Field(ge=0, le=604800, strict=True)
    min_baseline_publications: int = Field(ge=1, le=100, strict=True)
    min_experiment_publications: int = Field(ge=1, le=100, strict=True)
    success: ExperimentSuccessCriterion


class ExperimentEvaluationPlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    criteria: ExperimentEvaluationCriteria
    comment: str = Field(min_length=1, max_length=2000)

    @field_validator("comment")
    @classmethod
    def nonempty_comment(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A human explanation is required")
        return value


class ExperimentApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_plan_id: UUID
    expected_plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    attests_hypothesis_criterion: Literal[True]


class ExperimentEvaluationPlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    revision: int
    criteria: ExperimentEvaluationCriteria
    plan_snapshot: dict[str, Any]
    plan_hash: str
    comment: str
    created_by: UUID
    created_at: datetime


class ExperimentEvaluationApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    plan_id: UUID
    plan_hash: str
    approved_by: UUID
    approved_at: datetime
    measurement_deadline: datetime
    baseline_evidence: dict[str, Any]


class ExperimentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    campaign_id: UUID
    hypothesis_version_id: UUID | None = None
    source_optimization_action_id: UUID
    proposal_id: UUID
    feedback_analysis_id: UUID
    hypothesis: str
    proposed_change: str
    success_metric: ExperimentMetric
    minimum_observation_requirement: str | None
    baseline_start: datetime
    baseline_end: datetime
    experiment_start: datetime
    experiment_end: datetime
    status: ExperimentStatus
    result_summary: str | None
    limitations: list[str]
    result_data: dict[str, object]
    publications: list[ExperimentPublicationResponse]
    created_by_user_id: UUID
    approved_by_user_id: UUID | None
    approved_at: datetime | None
    cancelled_by_user_id: UUID | None
    cancelled_at: datetime | None
    created_at: datetime
    updated_at: datetime
    evaluation_plans: list[ExperimentEvaluationPlanResponse] = Field(default_factory=list)
    evaluation_approval: ExperimentEvaluationApprovalResponse | None = None
    evaluation_result: dict[str, Any] | None = None
    evaluation_outcome: Literal["MET", "NOT_MET", "INSUFFICIENT_DATA"] | None = None
    evaluation_status: Literal[
        "LEGACY_UNASSESSED", "PLAN_REQUIRED", "PLANNED", "APPROVED", "EVALUATED"
    ] = "LEGACY_UNASSESSED"
