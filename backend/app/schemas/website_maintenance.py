"""Only exact IDs/hashes and explicit decisions are accepted; no caller URL or HTML."""

from typing import Any, Literal
from uuid import UUID

from pydantic import Field, field_validator

from app.schemas.website_metadata import WebsiteFields


class WebsiteCurrentScope(WebsiteFields):
    expected_current_version_id: UUID
    expected_current_revision_id: UUID | None
    expected_current_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WebsiteObservationCapture(WebsiteCurrentScope):
    command_id: UUID
    placement_id: UUID
    link_limit: int = Field(default=0, ge=0, le=10, strict=True)


class WebsiteRevisionProposalCreate(WebsiteCurrentScope):
    command_id: UUID
    placement_id: UUID
    observation_id: UUID
    mode: Literal["update", "restore"]
    candidate_preparation_id: UUID
    expected_candidate_preparation_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_candidate_studio_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WebsiteProposalIdentity(WebsiteFields):
    expected_proposal_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WebsiteRevisionProposalApprove(WebsiteProposalIdentity):
    acknowledges_diff: Literal[True]
    acknowledges_historical_source: bool = False

    @field_validator("acknowledges_diff", "acknowledges_historical_source", mode="before")
    @classmethod
    def explicit_boolean(cls, value: Any) -> Any:
        if type(value) is not bool:
            raise ValueError("An explicit human Boolean decision is required")
        return value


class WebsiteRevisionProposalExecute(WebsiteCurrentScope, WebsiteProposalIdentity):
    command_id: UUID
