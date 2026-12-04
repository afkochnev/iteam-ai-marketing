"""Read-only stored inventory; these facts confer no CMS execution authority."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.website_content import WebsiteSourceRef


class InventoryCatalogRef(BaseModel):
    snapshot_id: UUID
    snapshot_hash: str
    observed_at: datetime


class InventoryPreparationRef(BaseModel):
    preparation_id: UUID
    preparation_hash: str
    studio_version_id: UUID
    studio_snapshot_hash: str


class InventoryReceiptRef(BaseModel):
    placement_id: UUID
    server_target_id: str | None
    original_version_id: UUID
    current_version_id: UUID
    current_revision_id: UUID | None
    current_confirmed_at: datetime | None


class InventoryLink(BaseModel):
    page_id: int
    url: str | None
    anchor: str
    catalog_state: Literal["IN_STORED_CATALOG", "NOT_IN_BOUNDED_CATALOG"]
    reachability: Literal["NOT_OBSERVED"]
    catalog_ref: InventoryCatalogRef | None


class WebsiteInventoryEntry(BaseModel):
    key: str
    title: str
    post_id: str
    page_type: Literal["posts", "pages"]
    canonical_url: str | None
    mapping_state: Literal["MANAGED_EXACT_BRIDGE", "UNVERIFIED"]
    source_ref: WebsiteSourceRef | None
    preparation_ref: InventoryPreparationRef | None
    receipt_ref: InventoryReceiptRef | None
    catalog_ref: InventoryCatalogRef | None
    observation_age_seconds: int | None
    publication_age_seconds: int | None
    review_status: Literal["REVIEW_REQUIRED", "NOT_OBSERVED"]
    reasons: list[str]
    links: list[InventoryLink]
    can_update: Literal[False]
    can_restore: Literal[False]


class WebsiteInventoryResponse(BaseModel):
    version: Literal[1]
    campaign_id: UUID
    checked_at: datetime
    scope: Literal["STORED_PARTIAL_INVENTORY"]
    complete_inventory: Literal[False]
    limit_per_source: Literal[100]
    receipt_limit_reached: bool
    catalog_limit_reached: bool
    catalog_ref: InventoryCatalogRef | None
    reasons: list[str]
    entries: list[WebsiteInventoryEntry] = Field(max_length=200)
    web_metrics_status: Literal["NOT_IMPLEMENTED"]
    remote_body_status: Literal["NOT_OBSERVED"]
    link_reachability_status: Literal["NOT_OBSERVED"]
    external_reads: Literal[0]
