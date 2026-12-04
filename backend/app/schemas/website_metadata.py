"""Shared, strict Website/WordPress metadata without execution authority."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator


class WebsiteFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("*")
    @classmethod
    def no_null_character(cls, value: Any) -> Any:
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Text must not contain a null character")
        return value


class WebsiteBlock(WebsiteFields):
    key: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    kind: Literal["heading", "paragraph", "list"]
    text: str = Field(default="", max_length=100000)
    level: Literal[2, 3, 4] | None = None
    items: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def consistent_block(self) -> "WebsiteBlock":
        if self.kind == "list":
            if (
                self.text
                or self.level is not None
                or not self.items
                or any(not item.strip() for item in self.items)
            ):
                raise ValueError("A list needs nonempty items and no heading level/text")
        elif (
            not self.text.strip()
            or self.items
            or ((self.kind == "heading") != (self.level is not None))
        ):
            raise ValueError("A paragraph/heading needs text and the matching level")
        if len(self.text) + sum(len(item) for item in self.items) > 100000:
            raise ValueError("Block text exceeds the supported size")
        return self


class WebsiteMedia(WebsiteFields):
    asset_version_id: UUID
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    alt: str = Field(min_length=1, max_length=300)
    caption: str = Field(default="", max_length=1000)
    placement: Literal["featured", "inline"]
    after_block_key: str | None = Field(default=None, max_length=80)


class WebsiteInternalLink(WebsiteFields):
    page_id: int = Field(gt=0, strict=True)
    url: str = Field(min_length=1, max_length=2048)
    anchor: str = Field(min_length=1, max_length=300)
    block_key: str = Field(min_length=1, max_length=80)


class WebsiteCTA(WebsiteFields):
    text: str = Field(min_length=1, max_length=1000)
    url: str | None = Field(default=None, max_length=2048)


class WebsiteMetadata(WebsiteFields):
    version: Literal[1] = 1
    seo_title: str = Field(min_length=1, max_length=120)
    meta_description: str = Field(min_length=1, max_length=320)
    excerpt: str = Field(min_length=1, max_length=1000)
    slug: str = Field(min_length=1, max_length=200, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    category_ids: list[StrictInt] = Field(default_factory=list, max_length=50)
    tag_ids: list[StrictInt] = Field(default_factory=list, max_length=50)
    blocks: list[WebsiteBlock] = Field(min_length=1, max_length=100)
    illustrations: list[WebsiteMedia] = Field(default_factory=list, max_length=10)
    internal_links: list[WebsiteInternalLink] = Field(default_factory=list, max_length=50)
    cta: WebsiteCTA | None = None

    @field_validator("seo_title", "meta_description")
    @classmethod
    def plain_seo(cls, value: str) -> str:
        if "%%" in value:
            raise ValueError("SEO templates require unsupported expansion; use plain text")
        return value

    @model_validator(mode="after")
    def unique_keys(self) -> "WebsiteMetadata":
        if len({block.key for block in self.blocks}) != len(self.blocks):
            raise ValueError("Block keys must be unique")
        if (
            sum(len(block.text) + sum(len(item) for item in block.items) for block in self.blocks)
            > 100000
        ):
            raise ValueError("The complete visible body exceeds the supported size")
        if len({media.asset_version_id for media in self.illustrations}) != len(self.illustrations):
            raise ValueError("Illustration asset versions must be unique")
        if any(
            media.placement == "featured" and media.after_block_key is not None
            for media in self.illustrations
        ):
            raise ValueError("A featured image has no inline block position")
        for values in (self.category_ids, self.tag_ids):
            if len(set(values)) != len(values) or any(
                isinstance(v, bool) or not 0 < v <= 2**63 - 1 for v in values
            ):
                raise ValueError("Taxonomy IDs must be unique positive integers")
        return self
