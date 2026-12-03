"""Exact approvals, normalization and unsupported features remain fail closed."""

import copy
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.models.content_asset import ContentAssetKind, ContentAssetVersion
from app.schemas.content_asset import ArticleVersionData
from app.schemas.website_content import (
    WebsiteModelConsent,
    WebsitePreparationApprove,
)
from app.tests.test_website_content_manager import execute
from app.tests.test_website_content_manager import wcm_scope as _wcm_scope
from app.tests.website_content_fixtures import result_payload


@pytest.fixture(name="wcm_scope")
async def guarded_scope(db_session, monkeypatch):
    async for scope in _wcm_scope.__wrapped__(db_session, monkeypatch):
        yield scope


async def test_outer_whitespace_is_normalized_before_result_hash_and_studio_bridge(wcm_scope):
    scope = wcm_scope
    payload = result_payload(scope)
    payload["article_proposal"]["title"] = "  " + payload["article_proposal"]["title"] + "  "
    payload["article_proposal"]["body"] = "\n" + payload["article_proposal"]["body"] + "\n"
    result = await execute(scope, payload)
    studio = await scope.session.get(ContentAssetVersion, result.studio_version_id)
    assert studio.payload == result.result["article_proposal"]
    assert (await scope.service.validate_studio_version(studio.id)).id == result.id


async def test_coherent_heading_and_paragraph_formatting_preserves_source_text(wcm_scope):
    scope = wcm_scope
    payload = result_payload(scope)
    texts = payload["article_proposal"]["body"].split("\n\n")
    blocks = [
        {
            "key": f"part{index}",
            "kind": "heading" if index in {0, 2, 4} else "paragraph",
            "text": text,
            **({"level": 2} if index in {0, 2, 4} else {}),
        }
        for index, text in enumerate(texts)
    ]
    payload["article_proposal"]["website"]["blocks"] = blocks
    payload["article_proposal"]["website"]["internal_links"][0]["block_key"] = "part3"
    result = await execute(scope, payload)
    assert result.status == "PREPARED" and result.writer_revision_task_id is None


async def test_divergent_rendered_body_is_rejected_with_original_response_and_reason(wcm_scope):
    import json
    from types import SimpleNamespace

    from sqlalchemy import func, select

    from app.models.agent_run import AgentRun
    from app.models.task import Task
    from app.tests.test_website_budget import instrumented
    from app.tests.website_content_fixtures import authorize, claim, finish, read_four, reserve

    scope = wcm_scope
    payload = result_payload(scope)
    payload["article_proposal"]["website"]["blocks"][0]["text"] += " An unsupported rendered claim."
    await authorize(scope)
    await claim(scope, scope.factory)
    await reserve(scope, scope.factory)
    await read_four(scope)
    await reserve(scope, scope.factory)
    await instrumented(scope)._wcm_evidence(
        "WCM_MODEL_RESPONSE",
        response=SimpleNamespace(
            output=[
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(payload)}],
                }
            ],
            usage={},
        ),
    )
    await finish(scope, scope.factory, payload)
    run = await scope.session.get(AgentRun, scope.run.id, populate_existing=True)
    assert run.error_code == "WCM_INCONSISTENT_PREPARED_BODY"
    assert "An unsupported rendered claim." in json.dumps(run.output_data)
    assert run.output_data["model_response_attempts"][-1]["error_code"] == run.error_code
    assert await scope.session.scalar(select(func.count()).select_from(ContentAssetVersion)) == 0
    assert await scope.session.scalar(select(func.count()).select_from(Task)) == 2
    await scope.session.refresh(scope.preparation)
    assert scope.preparation.result is None and scope.preparation.writer_revision_task_id is None


@pytest.mark.parametrize("terminal", ["FAILED", "CANCELLED"])
async def test_task_terminal_state_is_truthful_before_a_result_without_new_retry_authority(
    wcm_scope, terminal
):
    from sqlalchemy import func, select

    from app.models.task import Task, TaskStatus
    from app.models.website_content import WebsiteModelRequest
    from app.tests.website_content_fixtures import authorize

    scope = wcm_scope
    await authorize(scope)
    task = await scope.session.get(Task, scope.preparation.task_id)
    task.status = TaskStatus(terminal)
    await scope.session.commit()
    response = await scope.service.response(scope.preparation)
    assert response.status == terminal and response.result is None
    assert response.model_requests_used == 0 and response.model_request_limit == 2
    assert await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == 0
    await scope.session.refresh(scope.preparation)
    assert scope.preparation.status == "READY"  # Projection preserves immutable origin/history.


@pytest.mark.parametrize("field", ["preparation", "version", "studio"])
async def test_approval_is_bound_to_all_three_exact_identities(wcm_scope, field):
    scope = wcm_scope
    result = await execute(scope)
    values = {
        "expected_preparation_hash": result.preparation_hash,
        "expected_studio_version_id": result.studio_version_id,
        "expected_studio_hash": result.studio_snapshot_hash,
    }
    values[
        {
            "preparation": "expected_preparation_hash",
            "version": "expected_studio_version_id",
            "studio": "expected_studio_hash",
        }[field]
    ] = uuid4() if field == "version" else "0" * 64
    with pytest.raises(AppError):
        await scope.service.approve(result.id, scope.user, WebsitePreparationApprove(**values))
    await scope.session.refresh(scope.preparation)
    assert scope.preparation.approved_at is None


async def test_manually_forged_rich_studio_version_has_no_typed_bridge(wcm_scope):
    scope = wcm_scope
    article = result_payload(scope)["article_proposal"]
    studio = await scope.service.studio._add_version(
        scope.user.id,
        scope.campaign.id,
        ContentAssetKind.ARTICLE,
        ArticleVersionData.model_validate(article),
        asset_id=None,
        expected_current_version_id=None,
        source_version_id=None,
        illustration_version_id=None,
    )
    await scope.session.commit()
    with pytest.raises(AppError):
        await scope.service.studio.approve(scope.user.id, scope.campaign.id, studio.id)
    with pytest.raises(AppError):
        await scope.service.validate_studio_version(studio.id, require_approval=True)


async def test_missing_implemented_site_field_is_explicit_and_blocks_execution(wcm_scope):
    scope = wcm_scope
    # A new preparation must bind the newer captured catalog, never rewrite the old one.
    catalog = copy.deepcopy(scope.site.snapshot["catalog"])
    catalog["capabilities"]["meta_properties"] = []
    site = await scope.service.store_site_snapshot(scope.user, scope.campaign.id, catalog)
    from app.schemas.website_content import WebsitePreparationCreate

    scope.site = site
    scope.preparation = await scope.service.create(
        scope.user,
        scope.campaign.id,
        WebsitePreparationCreate(
            source_content_version_id=scope.version.id,
            site_snapshot_id=site.id,
            command_id=uuid4(),
            brief="Unsupported SEO remains proposal-only.",
        ),
    )
    result = await execute(scope)
    assert result.support["fields"]["seo_title"]["state"] in {"PROPOSAL_ONLY", "UNSUPPORTED"}
    approved = await scope.service.approve(
        result.id,
        scope.user,
        WebsitePreparationApprove(
            expected_preparation_hash=result.preparation_hash,
            expected_studio_version_id=result.studio_version_id,
            expected_studio_hash=result.studio_snapshot_hash,
        ),
    )
    assert approved.status == "APPROVED"
    with pytest.raises(AppError) as error:
        await scope.service.validate_studio_version(result.studio_version_id, require_approval=True)
    assert error.value.code == "WCM_CAPABILITY_PARTIAL"


@pytest.mark.parametrize(
    "change",
    [
        {"max_model_requests": True},
        {"max_model_requests": "2"},
        {"acknowledges_potential_cost": 1},
        {"max_input_tokens": True},
    ],
)
def test_cost_consent_cannot_be_coerced_from_other_json_types(change):
    from datetime import UTC, datetime, timedelta

    values = {
        "expected_input_digest": "a" * 64,
        "expected_model": "test-model",
        "max_model_requests": 2,
        "max_input_tokens": 131072,
        "max_output_tokens": 4000,
        "max_tool_calls": 8,
        "deadline": datetime.now(UTC) + timedelta(hours=1),
        "acknowledges_potential_cost": True,
    }
    with pytest.raises(ValidationError):
        WebsiteModelConsent.model_validate(values | change)


def test_structured_result_whitespace_matches_studio_normalization():
    from app.schemas.website_metadata import WebsiteMetadata

    metadata = WebsiteMetadata(
        seo_title=" SEO ",
        meta_description=" Desc ",
        excerpt=" Excerpt ",
        slug="test",
        category_ids=[1],
        blocks=[{"key": "body", "kind": "paragraph", "text": " Body "}],
    )
    from app.schemas.website_content import WebsitePreparedArticle

    article = WebsitePreparedArticle(title=" Title ", body=" Body ", website=metadata)
    assert article.model_dump(mode="json") == ArticleVersionData.model_validate(
        article.model_dump(mode="json")
    ).model_dump(mode="json")


@pytest.mark.parametrize("origin", ["root", "writer_revision"])
@pytest.mark.parametrize("boundary", ["queue", "claim", "transport"])
async def test_durable_origin_survives_ready_reassignment_type_and_input_mutation(
    wcm_scope, origin, boundary
):
    from sqlalchemy import func, select

    from app.models.agent_run import AgentRun, AgentRunStatus
    from app.models.task import Task, TaskStatus, TaskType
    from app.models.website_content import WebsiteModelRequest
    from app.services.agent_run_service import AgentRunService
    from app.services.agent_runner_service import AgentRuntimeError
    from app.tests.test_website_budget import instrumented

    scope = wcm_scope
    if origin == "writer_revision":
        payload = result_payload(scope)
        payload["article_proposal"]["title"] = "A substantive new proposal"
        response = await execute(scope, payload)
        task_id = response.writer_revision_task_id
    else:
        task_id = scope.preparation.task_id
    task = await scope.session.get(Task, task_id, populate_existing=True)
    task.status, task.task_type, task.assigned_agent_id = (
        TaskStatus.READY,
        TaskType.MANUAL,
        scope.writer.id,
    )
    task.input_data = {}  # Remove every editable provenance/consent marker.
    await scope.session.commit()
    before = await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest))
    if boundary == "queue":
        with pytest.raises(AppError):
            await AgentRunService(scope.session, scope.factory).create_queued_run(task.id)
    else:
        run = AgentRun(
            agent_id=scope.writer.id,
            task_id=task.id,
            campaign_id=scope.campaign.id,
            status=AgentRunStatus.QUEUED if boundary == "claim" else AgentRunStatus.RUNNING,
            input_data={},
            model="test-wcm",
            prompt_snapshot="Unfunded origin",
            prompt_hash="a" * 64,
        )
        scope.session.add(run)
        if boundary == "transport":
            task.status = TaskStatus.IN_PROGRESS
        await scope.session.commit()
        if boundary == "claim":
            assert await AgentRunService(scope.session, scope.factory).claim(run.id) is None
        else:
            scope.run = run
            model = instrumented(scope)
            model._wcm_required = (
                False  # A mutable normal Writer role cannot bypass durable origin.
            )
            with pytest.raises(AgentRuntimeError):
                await model._record_external_request({})
    assert (
        await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == before
    )
