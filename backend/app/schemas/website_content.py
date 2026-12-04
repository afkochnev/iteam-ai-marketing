"""Typed preparation data only; no model-supplied execution authority."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from app.schemas.website_metadata import WebsiteFields, WebsiteMetadata


class WebsitePreparedArticle(WebsiteFields):
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=100000)
    website: WebsiteMetadata


class WebsiteSourceRef(WebsiteFields):
    content_item_id: UUID
    content_version_id: UUID
    version_number: int = Field(gt=0)
    approval_id: UUID
    source_snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WebsiteSiteRef(WebsiteFields):
    server_target_id: str = Field(min_length=1, max_length=200)
    capability_snapshot_id: UUID


class WebsitePlacementProposal(WebsiteFields):
    server_target_id: str = Field(min_length=1, max_length=200)
    suggested_at_utc: AwareDatetime | None = None
    display_timezone: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=2000)


class WebsiteEvidenceRef(WebsiteFields):
    proposal_path: str = Field(min_length=1, max_length=300)
    source_version_id: UUID
    source_section_key: str | None = Field(default=None, max_length=100)
    source_id: str | None = Field(default=None, max_length=300)


class WebsiteContentChange(WebsiteFields):
    classification: Literal["PRESENTATION_ONLY", "SUBSTANTIVE_PROPOSED"]
    change_summary: list[str] = Field(default_factory=list, max_length=50)
    requires_writer_revision: bool


class WebsiteContentPreparationResult(WebsiteFields):
    schema_version: Literal[1] = 1
    source_ref: WebsiteSourceRef
    site_ref: WebsiteSiteRef
    sufficient: bool
    article_proposal: WebsitePreparedArticle | None
    placement_proposal: WebsitePlacementProposal | None = None
    source_refs: list[WebsiteEvidenceRef] = Field(default_factory=list, max_length=200)
    content_change: WebsiteContentChange
    gaps: list[str] = Field(default_factory=list, max_length=50)
    warnings: list[str] = Field(default_factory=list, max_length=50)
    limitations: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def sufficiency(self) -> "WebsiteContentPreparationResult":
        if self.sufficient != (self.article_proposal is not None):
            raise ValueError("Sufficiency must agree with the presence of a proposal")
        if not self.sufficient and (not self.gaps or self.placement_proposal is not None):
            raise ValueError("Insufficient output requires gaps and no placement proposal")
        return self


class WebsitePreparationCreate(WebsiteFields):
    source_content_version_id: UUID
    expected_source_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    site_snapshot_id: UUID
    brief: str = Field(min_length=1, max_length=5000)
    command_id: UUID


class WebsiteModelConsent(WebsiteFields):
    expected_input_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_model: str = Field(min_length=1, max_length=255)
    max_model_requests: Literal[1, 2]
    max_input_tokens: int = Field(gt=0, le=131072, strict=True)
    max_output_tokens: int = Field(gt=0, le=16384, strict=True)
    max_tool_calls: int = Field(ge=4, le=16, strict=True)
    deadline: AwareDatetime
    acknowledges_potential_cost: Literal[True]

    @field_validator("max_model_requests", "acknowledges_potential_cost", mode="before")
    @classmethod
    def strict_consent(cls, value: Any, info: Any) -> Any:
        expected = bool if info.field_name == "acknowledges_potential_cost" else int
        if type(value) is not expected:
            raise ValueError("Explicit typed consent is required")
        return value


class WebsitePreparationApprove(WebsiteFields):
    expected_preparation_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_studio_version_id: UUID
    expected_studio_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WebsitePreparationRebind(WebsiteFields):
    new_source_content_version_id: UUID
    expected_preparation_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    command_id: UUID


class WebsitePreparationResponse(WebsiteFields):
    id: UUID
    task_id: UUID
    root_budget_id: UUID
    campaign_id: UUID
    source_ref: WebsiteSourceRef
    site_ref: WebsiteSiteRef
    input_digest: str
    source_snapshot: dict[str, Any]
    parent_preparation_id: UUID | None
    model: str | None
    status: str
    model_request_limit: int
    model_requests_used: int
    tool_calls_used: int
    authorized_by: UUID | None
    authorized_at: datetime | None
    budget_limits: dict[str, Any]
    revoked_at: datetime | None
    result: dict[str, Any] | None
    preparation_hash: str | None
    studio_version_id: UUID | None
    studio_snapshot_hash: str | None
    writer_revision_task_id: UUID | None
    approved_by: UUID | None
    approved_at: datetime | None
    support: dict[str, Any]
    created_at: datetime
