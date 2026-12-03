from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.models.marketing_experiment import ExperimentMetric
from app.models.marketing_feedback import (
    FeedbackAnalysisStatus,
    FeedbackCategory,
)
from app.models.optimization import OptimizationActionType, OptimizationTargetEntityType


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publication_id: UUID | None = None
    content_item_id: UUID | None = None
    content_version_id: UUID | None = None
    category: FeedbackCategory
    rating: int | None = Field(default=None, ge=1, le=5)
    comment: str = Field(min_length=1, max_length=4000)

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str) -> str:
        return value.strip()


class FeedbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    campaign_id: UUID
    publication_id: UUID | None
    content_item_id: UUID | None
    content_version_id: UUID | None
    source_type: str
    category: FeedbackCategory
    rating: int | None
    comment: str | None
    observed_at: datetime | None
    created_by_user_id: UUID | None
    created_at: datetime


class FeedbackAnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    campaign_id: UUID
    status: FeedbackAnalysisStatus
    strategy_version: int
    summary: str
    input_snapshot: dict[str, object]
    findings: list[dict[str, object]]
    recommendations: list[dict[str, object]]
    experiment_ideas: list[dict[str, object]]
    limitations: list[str]
    task_id: UUID | None = None
    evidence_fingerprint: str | None = None
    analysis_context_digest: str | None = None
    analysis_context_version: int | None = None
    input_snapshot_digest: str | None = None
    parent_analysis_id: UUID | None = None
    requested_by_user_id: UUID | None = None
    model_requests_authorized_by_user_id: UUID | None = None
    model_requests_authorized_at: datetime | None = None
    model_request_limit: int | None = None
    model_requests_used: int = 0
    freshness: dict[str, object] | None = None
    claim_verification: dict[str, object] | None = None
    trigger_source: str | None = None
    interpretations: list[dict[str, object]] = Field(default_factory=list)
    agent_run_id: UUID | None
    generated_at: datetime | None
    reviewed_by_user_id: UUID | None
    reviewed_at: datetime | None


class AnalysisReanalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_reanalysis: Literal[True]
    expected_context_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_evidence_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    authorize_model_requests: bool = False
    max_model_requests: Literal[2] | None = None

    @model_validator(mode="after")
    def require_explicit_budget(self) -> "AnalysisReanalysisRequest":
        if self.authorize_model_requests != (self.max_model_requests == 2):
            raise ValueError("Explicit paid consent requires max_model_requests=2")
        return self


class FeedbackEvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["publication", "content_version", "metrics_snapshot", "marketing_feedback"]
    id: UUID


class FeedbackFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=80)
    observation: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[FeedbackEvidenceRef] = Field(max_length=8)
    confidence: str = Field(min_length=1, max_length=40)


class OptimizationExperimentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hypothesis: str = Field(min_length=1, max_length=1000)
    proposed_change: str = Field(min_length=1, max_length=1000)
    success_metric: ExperimentMetric
    minimum_observation_requirement: str | None = Field(default=None, max_length=1000)


class OptimizationActionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: OptimizationActionType
    target_entity_type: OptimizationTargetEntityType
    target_entity_id: UUID
    target_version_id: UUID | None
    reason: str = Field(min_length=1, max_length=2000)
    expected_effect: str = Field(min_length=1, max_length=1000)
    priority: str = Field(min_length=1, max_length=40)
    evidence_refs: list[FeedbackEvidenceRef] = Field(max_length=8)
    experiment_spec: OptimizationExperimentSpec | None = None

    @model_validator(mode="after")
    def validate_experiment_spec(self, info: ValidationInfo) -> "OptimizationActionDraft":
        if self.type is OptimizationActionType.EXPERIMENT:
            if self.experiment_spec is None and not (info.context or {}).get("legacy_experiment"):
                raise PydanticCustomError(
                    "experiment_spec_invalid", "EXPERIMENT requires experiment_spec"
                )
        elif self.experiment_spec is not None:
            raise PydanticCustomError(
                "experiment_spec_invalid", "Only EXPERIMENT may include experiment_spec"
            )
        return self


class FeedbackRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposed_action: OptimizationActionDraft

    category: str = Field(min_length=1, max_length=80)
    recommendation: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[FeedbackEvidenceRef] = Field(max_length=8)
    expected_effect: str = Field(min_length=1, max_length=1000)
    priority: str = Field(min_length=1, max_length=40)


class FeedbackExperiment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hypothesis: str = Field(min_length=1, max_length=1000)
    proposed_change: str = Field(min_length=1, max_length=1000)
    success_metric: str = Field(min_length=1, max_length=500)
    minimum_observation_requirement: str | None = Field(default=None, max_length=1000)


class FeedbackInterpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interpretation: str = Field(min_length=1, max_length=2000)
    supporting_findings: list[int] = Field(min_length=1, max_length=12)
    confidence: str = Field(min_length=1, max_length=40)
    limitations: list[str] = Field(max_length=20)


class FeedbackNumericClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    label: str = Field(default="", max_length=240)
    calculation_id: str = Field(min_length=1, max_length=200)
    asserted_value: str | None = Field(max_length=180)
    source_ids: list[str] = Field(min_length=1, max_length=300)
    assertion_type: Literal["DESCRIPTIVE", "CORRELATION", "CAUSAL"]


class FeedbackAnalystResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=4000)
    findings: list[FeedbackFinding] = Field(max_length=12)
    interpretations: list[FeedbackInterpretation] = Field(default_factory=list, max_length=12)
    numeric_claims: list[FeedbackNumericClaim] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_interpretations(self) -> "FeedbackAnalystResult":
        if len({item.claim_id for item in self.numeric_claims}) != len(self.numeric_claims):
            raise PydanticCustomError("claim_id_duplicate", "numeric claim IDs must be unique")
        for item in self.interpretations:
            if any(index < 0 or index >= len(self.findings) for index in item.supporting_findings):
                raise PydanticCustomError(
                    "interpretation_index_invalid",
                    "supporting_findings must contain valid zero-based finding positions",
                )
        return self

    recommendations: list[FeedbackRecommendation] = Field(max_length=12)
    experiment_ideas: list[FeedbackExperiment] = Field(max_length=8)
    limitations: list[str] = Field(max_length=20)
