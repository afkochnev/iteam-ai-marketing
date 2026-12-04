"""Server-selected exact core source identity. Readers and model echoes cannot approve it."""

import hashlib
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.agent import Agent
from app.models.approval import Approval, ApprovalObjectType, ApprovalStatus
from app.models.content import ContentItem, ContentStatus, ContentType, ContentVersion
from app.services.analysis_freshness import sha256


def visible_text(text: str) -> str:
    return " ".join(text.split())


async def approved_website_source(
    session: AsyncSession, campaign_id: UUID, version_id: UUID
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(ContentVersion, ContentItem, Agent.slug)
            .join(ContentItem, ContentItem.id == ContentVersion.content_item_id)
            .join(Agent, Agent.id == ContentItem.author_agent_id)
            .where(
                ContentVersion.id == version_id,
                ContentItem.campaign_id == campaign_id,
                ContentItem.content_type == ContentType.ARTICLE,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise AppError(
            "WCM_SOURCE_NOT_FOUND", "Exact Writer article is not available in this campaign.", 404
        )
    version, item, author_slug = row
    if (
        item.status is not ContentStatus.APPROVED
        or item.current_version_id != version.id
        or author_slug != "writer"
    ):
        raise AppError(
            "WCM_SOURCE_NOT_CURRENT", "Use the exact current approved Writer version.", 409
        )
    approval = await session.scalar(
        select(Approval)
        .where(
            Approval.object_type == ApprovalObjectType.CONTENT_ITEM,
            Approval.object_id == item.id,
            Approval.subject_version == version.version_number,
            Approval.status == ApprovalStatus.APPROVED,
            Approval.subject_snapshot["content_version_id"].astext == str(version.id),
        )
        .order_by(Approval.resolved_at.desc().nullslast(), Approval.id)
        .limit(1)
    )
    content_hash = hashlib.sha256(version.content.encode("utf-8")).hexdigest()
    if (
        approval is None
        or approval.subject_snapshot.get("content_hash") != content_hash
        or approval.reviewed_by_user_id is None
        or approval.resolved_at is None
        or approval.subject_snapshot.get("title") != item.title
    ):
        raise AppError(
            "WCM_SOURCE_APPROVAL_REQUIRED",
            "The source needs an exact valid content approval/hash.",
            409,
        )
    facts = {
        "content_item_id": str(item.id),
        "content_version_id": str(version.id),
        "version_number": version.version_number,
        "title": item.title,
        "body": version.content,
        "structured_content": version.structured_content,
        "content_sha256": content_hash,
        "approval_id": str(approval.id),
        "approval_snapshot": approval.subject_snapshot,
        "approved_by": str(approval.reviewed_by_user_id),
        "approved_at": approval.resolved_at.isoformat() if approval.resolved_at else None,
    }
    source_hash = sha256(facts)
    return {
        **facts,
        "source_ref": {
            key: facts[key]
            for key in ("content_item_id", "content_version_id", "version_number", "approval_id")
        }
        | {"source_snapshot_hash": source_hash},
    }
