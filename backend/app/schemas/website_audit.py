"""Read-only bounded audit query/response. Findings never authorize a CMS operation."""

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.website_content import WebsiteSourceRef
from app.schemas.website_inventory import InventoryPreparationRef, InventoryReceiptRef
from app.services.website_audit_projection import normalized_text

Topic = Annotated[str, Field(min_length=1, max_length=200)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
AgeReview = Literal["NOT_ASSESSED", "EXCEEDS_EXPLICIT_MAX_AGE", "WITHIN_EXPLICIT_MAX_AGE"]


class WebsiteAuditQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: list[Topic] = Field(default_factory=list, max_length=20)
    max_observation_age_seconds: int | None = Field(default=None, ge=1, le=365 * 86400)

    @field_validator("max_observation_age_seconds", mode="before")
    @classmethod
    def integer_age_only(cls, value: object) -> object:
        if value is not None and (
            type(value) is not int
            and (not isinstance(value, str) or re.fullmatch(r"[0-9]+", value) is None)
        ):
            raise ValueError("An explicit integer age in seconds is required.")
        return value

    @field_validator("topic")
    @classmethod
    def bounded_literal_phrases(cls, values: list[str]) -> list[str]:
        if any(
            not normalized_text(value) or any(ord(char) < 32 or ord(char) == 127 for char in value)
            for value in values
        ):
            raise ValueError("Explicit nonempty literal phrases without controls are required.")
        return values


class AuditObservationRef(BaseModel):
    id: UUID
    observation_hash: Digest
    observed_at: datetime


class AuditLinkSource(BaseModel):
    site_snapshot_id: UUID
    snapshot_hash: Digest
    page_id: int = Field(gt=0)
    page_type: Literal["posts", "pages"]


class AuditLink(BaseModel):
    state: Literal[
        "UNVERIFIED",
        "NOT_OBSERVED",
        "HTTP_SUCCESS_AS_OBSERVED",
        "HTTP_NOT_FOUND_AS_OBSERVED",
        "REDIRECT_AS_OBSERVED",
        "HTTP_ERROR_AS_OBSERVED",
    ]
    reason: str
    url: str | None
    http_status: int | None = Field(default=None, ge=100, le=599)
    source_ref: AuditLinkSource | None
    current_reachability: Literal["NOT_OBSERVED"]


class AuditEntry(BaseModel):
    entry_key: str | None
    title: str | None
    mapping_state: Literal["MANAGED_EXACT_BRIDGE", "UNVERIFIED"]
    assessment_state: Literal["AS_OBSERVED", "NOT_OBSERVED"]
    reasons: list[str]
    retained_source_review_reasons: list[str]
    source_ref: WebsiteSourceRef | None
    preparation_ref: InventoryPreparationRef | None
    receipt_ref: InventoryReceiptRef | None
    observation_ref: AuditObservationRef | None
    text_sha256: Digest | None
    observation_age_seconds: int | None = Field(ge=0)
    age_review: AgeReview
    links: list[AuditLink] = Field(max_length=50)
    links_complete: Literal[False]
    stored_link_limit_reached: bool
    can_update: Literal[False]
    can_restore: Literal[False]


class AuditExactGroup(BaseModel):
    text_sha256: Digest
    entry_keys: list[str] = Field(max_length=100)
    observation_refs: list[AuditObservationRef] = Field(max_length=100)


class AuditDuplicates(BaseModel):
    status: Literal["EXACT_TEXT_GROUPS_AS_OBSERVED", "NOT_ASSESSED"]
    comparison_scheme: Literal["NFC_WHITESPACE_CASE_SENSITIVE_STORED_PUBLIC_TEXT_V1"]
    field: Literal["STORED_PUBLIC_BODY_TEXT"]
    usable_entries: int = Field(ge=0, le=100)
    groups: list[AuditExactGroup] = Field(max_length=50)


class AuditPhraseFinding(BaseModel):
    phrase: Topic
    status: Literal["NOT_ASSESSED", "PHRASE_OBSERVED", "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS"]
    entry_keys: list[str] = Field(max_length=100)
    observation_refs: list[AuditObservationRef] = Field(max_length=100)


class AuditTopicCoverage(BaseModel):
    status: Literal["AS_OBSERVED", "NOT_ASSESSED"]
    comparison_scheme: Literal["NFC_CASEFOLD_WHITESPACE_LITERAL_V1"]
    field: Literal["STORED_PUBLIC_BODY_TEXT"]
    topics: list[AuditPhraseFinding] = Field(max_length=20)


class AuditCriteria(BaseModel):
    topics: list[Topic] = Field(max_length=20)
    max_observation_age_seconds: int | None = Field(ge=1, le=365 * 86400)


class WebsiteAuditResponse(BaseModel):
    version: Literal[1]
    campaign_id: UUID
    checked_at: datetime
    scope: Literal["STORED_PARTIAL_AUDIT"]
    complete_inventory: Literal[False]
    limit_per_source: Literal[100]
    inventory_limit_reached: bool
    observation_limit_reached: bool
    criteria: AuditCriteria
    entries: list[AuditEntry] = Field(max_length=100)
    duplicates: AuditDuplicates
    topic_coverage: AuditTopicCoverage
    semantic_duplicates_status: Literal["NOT_ASSESSED"]
    semantic_topic_gaps_status: Literal["NOT_ASSESSED"]
    semantic_staleness_status: Literal["NOT_ASSESSED"]
    authenticated_metadata_freshness: Literal["NOT_ASSESSED"]
    current_reachability: Literal["NOT_OBSERVED"]
    web_metrics_status: Literal["NOT_IMPLEMENTED"]
    external_reads: Literal[0]
    model_calls: Literal[0]
    business_mutations: Literal[0]
    can_update: Literal[False]
    can_restore: Literal[False]
