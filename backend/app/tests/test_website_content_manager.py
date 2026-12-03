"""Deterministic preparation with real PostgreSQL scopes and executable SDK readers."""

import copy
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.errors import AppError
from app.models.agent_run import AgentRun, ToolCall
from app.models.approval import Approval, ApprovalObjectType, ApprovalStatus
from app.models.content import ContentVersion
from app.models.content_asset import ContentAssetApproval, ContentAssetVersion
from app.models.task import Task, TaskStatus, TaskType
from app.models.website_content import (
    WebsiteModelBudget,
    WebsiteModelRequest,
    WebsitePreparation,
    WebsiteSourceBridge,
)
from app.schemas.website_content import (
    WebsiteContentPreparationResult,
    WebsitePreparationApprove,
    WebsitePreparationRebind,
)
from app.schemas.website_metadata import WebsiteMetadata
from app.services.agent_run_service import AgentRunService
from app.services.website_source_service import approved_website_source
from app.tests.test_hypothesis_lifecycle import isolated_schema
from app.tests.website_content_fixtures import (
    authorize,
    claim,
    finish,
    read_four,
    reserve,
    result_payload,
    seed_scope,
)


@pytest.fixture
async def wcm_scope(db_session, monkeypatch):
    monkeypatch.setattr(settings, "studio_wordpress_url", "https://wcm.example.test")
    monkeypatch.setattr(settings, "studio_wordpress_author_id", 7)
    monkeypatch.setattr(settings, "openai_default_model", "test-wcm")
    async with isolated_schema(db_session) as (factory, _engine):
        async with factory() as session:
            scope = await seed_scope(session)
            scope.factory = factory
            yield scope


async def execute(scope, payload=None):
    await authorize(scope)
    await claim(scope, scope.factory)
    await reserve(scope, scope.factory)
    await read_four(scope)
    await reserve(scope, scope.factory)
    return await finish(scope, scope.factory, payload)


async def test_default_blocked_zero_cost_and_model_inheritance(wcm_scope):
    scope = wcm_scope
    response = await scope.service.response(scope.preparation)
    assert response.status == "BLOCKED" and response.model_request_limit == 0
    assert (
        response.model == "test-wcm" and scope.wcm.model is None and scope.wcm.autonomy_level == 2
    )
    assert await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == 0
    assert await scope.session.scalar(select(func.count()).select_from(AgentRun)) == 0
    with pytest.raises(AppError):
        await AgentRunService(scope.session, scope.factory).create_queued_run(response.task_id)
    assert (await scope.service.response(scope.preparation)).model_requests_used == 0


async def test_real_four_readers_exact_bridge_approval_and_preview(wcm_scope):
    scope = wcm_scope
    response = await execute(scope)
    assert response.status == "PREPARED" and response.approved_at is None
    assert response.model_requests_used == 2 and response.tool_calls_used == 4
    calls = list(
        await scope.session.scalars(select(ToolCall).where(ToolCall.agent_run_id == scope.run.id))
    )
    assert {call.tool_name for call in calls} == {
        "read_content_version",
        "read_website_site_catalog",
        "search_website_pages",
        "read_website_placements",
    }
    bridge = await scope.session.get(WebsiteSourceBridge, response.id)
    studio = await scope.session.get(ContentAssetVersion, response.studio_version_id)
    assert bridge.source_content_version_id == scope.version.id
    assert bridge.source_approval_id == scope.approval.id
    assert bridge.studio_snapshot_hash == studio.snapshot_hash == response.studio_snapshot_hash
    assert studio.source_version_id is None  # The two FK families are never confused.
    assert await scope.session.get(ContentAssetApproval, studio.id) is None
    html = await scope.service.preview(response.id, scope.user)
    assert "A verified service" in html and "retained sources</a>" in html
    with pytest.raises(AppError) as error:
        await scope.service.validate_studio_version(studio.id, require_approval=True)
    assert error.value.code == "WCM_PREPARATION_APPROVAL_REQUIRED"
    approved = await scope.service.approve(
        response.id,
        scope.user,
        WebsitePreparationApprove(
            expected_preparation_hash=response.preparation_hash,
            expected_studio_version_id=studio.id,
            expected_studio_hash=studio.snapshot_hash,
        ),
    )
    assert approved.status == "APPROVED" and approved.approved_by == scope.user.id
    assert (
        await scope.service.validate_studio_version(
            studio.id, target_url=scope.site.origin, require_approval=True
        )
    ).id == response.id
    assert scope.version.content == response.source_snapshot["body"]


@pytest.mark.parametrize("kind", ["title", "body", "cta"])
async def test_model_presentation_label_cannot_authorize_substantive_text(wcm_scope, kind):
    scope = wcm_scope
    payload = result_payload(scope)
    article = payload["article_proposal"]
    if kind == "title":
        article["title"] = "A different substantive proposition"
    elif kind == "cta":
        article["website"]["cta"]["text"] = "Buy a service without evidence"
    else:
        article["body"] += " Additional expert claim."
        article["website"]["blocks"][0]["text"] = article["body"]
    response = await execute(scope, payload)
    assert response.status == "SUBSTANTIVE_PROPOSED" and response.studio_version_id is None
    revision = await scope.session.get(Task, response.writer_revision_task_id)
    assert revision.task_type is TaskType.CONTENT_REVISION and revision.status is TaskStatus.BLOCKED
    assert revision.assigned_agent_id == scope.writer.id
    assert revision.error_message == "WCM_WRITER_COST_CONSENT_REQUIRED"
    assert await scope.session.scalar(select(func.count()).select_from(ContentAssetVersion)) == 0
    assert scope.item.current_version_id == scope.version.id


async def test_exact_new_writer_version_rebinds_new_hash_without_model_or_old_approval_transfer(
    wcm_scope,
):
    scope = wcm_scope
    payload = result_payload(scope)
    payload["article_proposal"]["body"] += " A new owner-reviewed expert statement."
    payload["article_proposal"]["website"]["blocks"][0]["text"] = payload["article_proposal"][
        "body"
    ]
    old = await execute(scope, payload)
    candidate = payload["article_proposal"]
    new_version = ContentVersion(
        content_item_id=scope.item.id,
        version_number=2,
        content=candidate["body"],
        structured_content=copy.deepcopy(scope.version.structured_content),
        created_by_agent_id=scope.writer.id,
    )
    scope.session.add(new_version)
    await scope.session.flush()
    scope.item.current_version_id = new_version.id
    scope.session.add(
        Approval(
            object_type=ApprovalObjectType.CONTENT_ITEM,
            object_id=scope.item.id,
            subject_version=2,
            status=ApprovalStatus.APPROVED,
            requested_by_agent_id=scope.writer.id,
            reviewed_by_user_id=scope.user.id,
            resolved_at=datetime.now(UTC),
            metadata_={},
            subject_snapshot={
                "content_version_id": str(new_version.id),
                "title": scope.item.title,
                "content_hash": hashlib.sha256(new_version.content.encode()).hexdigest(),
            },
        )
    )
    await scope.session.commit()
    body = WebsitePreparationRebind(
        new_source_content_version_id=new_version.id,
        expected_preparation_hash=old.preparation_hash,
        command_id=uuid4(),
    )
    rebound = await scope.service.rebind(old.id, scope.user, body)
    assert rebound.id != old.id and rebound.source_ref.content_version_id == new_version.id
    assert rebound.preparation_hash != old.preparation_hash and rebound.status == "PREPARED"
    assert rebound.model_request_limit == rebound.model_requests_used == 0
    assert rebound.approved_at is None
    assert (await scope.service.rebind(old.id, scope.user, body)).id == rebound.id
    assert (await scope.service.response(scope.preparation)).status == "SUPERSEDED"
    assert await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == 2


@pytest.mark.parametrize(
    "change", ["missing_title", "wrong_title", "missing_actor", "wrong_hash", "revoked"]
)
async def test_unbound_or_invalid_writer_approval_cannot_enter_new_wcm(wcm_scope, change):
    scope = wcm_scope
    snapshot = dict(scope.approval.subject_snapshot)
    if change == "missing_title":
        snapshot.pop("title")
    elif change == "wrong_title":
        snapshot["title"] = "Unapproved title"
    elif change == "wrong_hash":
        snapshot["content_hash"] = "0" * 64
    elif change == "missing_actor":
        scope.approval.reviewed_by_user_id = None
    else:
        scope.approval.status = ApprovalStatus.REJECTED
    scope.approval.subject_snapshot = snapshot
    await scope.session.commit()
    with pytest.raises(AppError):
        await approved_website_source(scope.session, scope.campaign.id, scope.version.id)


@pytest.mark.parametrize("field", ["category", "tag", "link", "media", "ref"])
async def test_unknown_catalog_inputs_are_rejected(wcm_scope, field):
    scope = wcm_scope
    payload = result_payload(scope)
    website = payload["article_proposal"]["website"]
    if field == "category":
        website["category_ids"] = [999]
    elif field == "tag":
        website["tag_ids"] = [999]
    elif field == "link":
        website["internal_links"][0]["url"] = "http://169.254.169.254/latest/meta-data/"
    elif field == "media":
        website["illustrations"] = [
            {
                "asset_version_id": str(uuid4()),
                "snapshot_hash": "a" * 64,
                "alt": "Unknown image",
                "caption": "",
                "placement": "featured",
            }
        ]
    else:
        payload["source_refs"][0]["source_id"] = "category:999"
    with pytest.raises(AppError):
        scope.service.validate_result(
            scope.preparation, WebsiteContentPreparationResult.model_validate(payload)
        )


@pytest.mark.parametrize(
    "patch",
    [
        {"blocks": []},
        {"category_ids": [True]},
        {"tag_ids": ["2"]},
        {"seo_title": " "},
        {"meta_description": ""},
        {"excerpt": ""},
    ],
)
def test_metadata_cannot_omit_body_or_use_untyped_ids_or_empty_seo(patch):
    base = {
        "seo_title": "Title",
        "meta_description": "Description",
        "excerpt": "Excerpt",
        "slug": "a-service",
        "category_ids": [1],
        "blocks": [{"key": "body", "kind": "paragraph", "text": "Text"}],
    }
    with pytest.raises(ValidationError):
        WebsiteMetadata.model_validate(base | patch)


async def test_database_preparation_budget_and_bridge_are_immutable(wcm_scope):
    scope = wcm_scope
    response = await execute(scope)
    for statement in [
        update(WebsitePreparation).values(input_digest="0" * 64),
        update(WebsitePreparation).values(result={}),
        delete(WebsiteSourceBridge),
        update(WebsiteModelBudget).values(model_requests_used=0),
        update(WebsiteModelBudget).values(model_request_limit=3),
        delete(WebsiteModelRequest),
    ]:
        with pytest.raises(IntegrityError):
            async with scope.session.begin_nested():
                await scope.session.execute(statement)
    assert (
        await scope.service.response(scope.preparation)
    ).preparation_hash == response.preparation_hash
