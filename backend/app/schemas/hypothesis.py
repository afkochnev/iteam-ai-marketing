from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.hypothesis_lifecycle import (
    HypothesisDecisionResult,
    HypothesisReviewStatus,
    HypothesisStatus,
)

NonemptyText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]


class HypothesisSnapshot(BaseModel):
    """The schema-1 ADR 012 formulation, kept compatible with stored snapshots."""

    model_config = ConfigDict(extra="forbid")
    audience: NonemptyText
    problem: NonemptyText
    intervention: NonemptyText
    causal_mechanism: NonemptyText
    kpi: NonemptyText
    expected_direction: NonemptyText
    expected_effect: NonemptyText
    baseline: NonemptyText
    target: NonemptyText
    measurement_window: NonemptyText
    verification_criterion: NonemptyText
    assumptions: list[NonemptyText] = Field(max_length=100)
    exclusions: list[NonemptyText] = Field(max_length=100)
    evidence_references: list[NonemptyText] = Field(max_length=100)


class HypothesisCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: HypothesisSnapshot
    source: NonemptyText = "operator"
    source_analysis_id: UUID | None = None


class HypothesisVersionCreate(HypothesisCreate):
    expected_revision: int = Field(ge=0)
    expected_version_id: UUID
    # Human attestation: a different causal idea must use CreateHypothesis.
    preserves_causal_identity: Literal[True]
    change_summary: NonemptyText


class HypothesisCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    comment: NonemptyText


class HypothesisStatusCommand(HypothesisCommand):
    status: HypothesisStatus


class HypothesisDecisionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    version_id: UUID
    result: HypothesisDecisionResult
    # Exact immutable text, including any whitespace in a legacy formulation.
    criterion: str = Field(min_length=1, max_length=4000)
    evidence_summary: NonemptyText
    limitations: list[NonemptyText] = Field(max_length=100)
    experiment_ids: list[UUID] = Field(default_factory=list, max_length=100)
    source_analysis_ids: list[UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def evidence_is_explicit(self) -> "HypothesisDecisionCreate":
        if not self.criterion.strip():
            raise ValueError("Укажите точный критерий одобренной версии.")
        if len(set(self.experiment_ids)) != len(self.experiment_ids) or len(
            set(self.source_analysis_ids)
        ) != len(self.source_analysis_ids):
            raise ValueError("Повторяющиеся ссылки на evidence недопустимы.")
        if self.result is HypothesisDecisionResult.INCONCLUSIVE and not self.limitations:
            raise ValueError("Укажите причины недостаточности или неактуальности evidence.")
        if (
            self.result
            in {HypothesisDecisionResult.SUPPORTED, HypothesisDecisionResult.NOT_SUPPORTED}
            and not self.experiment_ids
        ):
            raise ValueError("Для вывода требуется завершённый эксперимент точной версии.")
        return self


class HypothesisExperimentLink(HypothesisCommand):
    version_id: UUID
    experiment_id: UUID


class HypothesisVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    hypothesis_id: UUID
    version_number: int
    supersedes_version_id: UUID | None
    schema_version: int
    snapshot: dict[str, Any]
    snapshot_hash: str
    created_by: UUID
    source: str
    created_at: datetime
    review_status: HypothesisReviewStatus = HypothesisReviewStatus.DRAFT


class CampaignHypothesisItem(BaseModel):
    id: UUID
    created_at: datetime
    latest_draft_version: HypothesisVersionResponse | None = Field(
        description="Latest stored draft version, if any."
    )
    status: HypothesisStatus = HypothesisStatus.DRAFT
    revision: int = 0
    approved_version_id: UUID | None = None
    can_edit: bool = False
    can_approve: bool = False


class CampaignHypothesesResponse(BaseModel):
    items: list[CampaignHypothesisItem]
    total: int
    limit: int
    offset: int
    as_of: datetime
    can_edit: bool = False
    can_approve: bool = False


class HypothesisEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    revision: int
    event_type: str
    version_id: UUID | None
    actor_id: UUID
    comment: str
    data: dict[str, Any]
    created_at: datetime


class HypothesisDecisionResponse(BaseModel):
    id: UUID
    version_id: UUID
    workspace_id: UUID
    campaign_id: UUID
    result: HypothesisDecisionResult
    criterion: str
    evidence_summary: str
    limitations: list[str]
    experiment_results: dict[str, Any]
    experiment_ids: list[UUID]
    source_analysis_ids: list[UUID]
    created_by: UUID
    created_at: datetime


class HypothesisSourceAnalysisResponse(BaseModel):
    id: UUID
    version_id: UUID
    status: str
    summary: str
    snapshot_hash: str
    snapshot: dict[str, Any]
    created_at: datetime


class HypothesisExperimentResponse(BaseModel):
    id: UUID
    status: str
    hypothesis_version_id: UUID
    approval_event_id: UUID
    result_summary: str | None
    limitations: list[str]
    result_data: dict[str, Any]


class HypothesisDetail(CampaignHypothesisItem):
    workspace_id: UUID
    campaign_id: UUID
    versions: list[HypothesisVersionResponse]
    events: list[HypothesisEventResponse]
    decisions: list[HypothesisDecisionResponse]
    source_analyses: list[HypothesisSourceAnalysisResponse]
    experiments: list[HypothesisExperimentResponse]
