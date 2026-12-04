"""Durable budgets cover every WCM request, retry, repair and late response."""

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from agents import OpenAIResponsesModel
from sqlalchemy import func, select

from app.core.config import settings
from app.core.errors import AppError
from app.models.agent import AgentTool
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.task import Task, TaskStatus, TaskType
from app.models.website_content import WebsiteModelRequest
from app.services.agent_run_service import AgentRunService
from app.services.agent_runner_service import (
    AgentRuntimeError,
    _guard_wcm_transport,
    _InstrumentedResponsesModel,
)
from app.tests.test_website_content_manager import wcm_scope as _wcm_scope
from app.tests.website_content_fixtures import authorize, claim, reserve, result_payload


@pytest.fixture(name="wcm_scope")
async def budget_scope(db_session, monkeypatch):
    async for scope in _wcm_scope.__wrapped__(db_session, monkeypatch):
        yield scope


def instrumented(scope):
    loop = asyncio.get_running_loop()
    return _InstrumentedResponsesModel(
        model="test-wcm",
        openai_client=SimpleNamespace(),
        agent_run_id=str(scope.run.id),
        task_id=str(scope.preparation.task_id),
        normal_timeout=10,
        final_timeout=10,
        deadline=loop.time() + 100,
        repair=False,
        session_factory=scope.factory,
        wcm_required=True,
    )


@pytest.mark.parametrize("task_type", [TaskType.MANUAL, TaskType.CONTENT_REVISION])
async def test_any_wcm_role_task_requires_typed_scope_and_cost_consent(wcm_scope, task_type):
    scope = wcm_scope
    task = Task(
        campaign_id=scope.campaign.id,
        assigned_agent_id=scope.wcm.id,
        task_type=task_type,
        title="Cannot evade WCM authority",
        status=TaskStatus.READY,
        input_data={},
        output_data={},
    )
    scope.session.add(task)
    await scope.session.commit()
    with pytest.raises(AppError) as error:
        await AgentRunService(scope.session, scope.factory).create_queued_run(task.id)
    assert error.value.code == "WCM_COST_CONSENT_REQUIRED"
    assert await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == 0


async def test_competing_reservations_cannot_exceed_one_shared_request(wcm_scope):
    scope = wcm_scope
    await authorize(scope, limit=1)
    await claim(scope, scope.factory)

    async def attempt():
        try:
            return await reserve(scope, scope.factory)
        except AppError as error:
            return error.code

    results = await asyncio.wait_for(asyncio.gather(attempt(), attempt()), timeout=20)
    assert sum(isinstance(value, dict) for value in results) == 1
    assert "WCM_MODEL_BUDGET_EXHAUSTED" in results
    await scope.session.refresh(scope.preparation)
    assert (await scope.service.response(scope.preparation)).model_requests_used == 1
    assert await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == 1


async def test_retry_and_repair_share_root_quota_without_refund(wcm_scope):
    scope = wcm_scope
    await authorize(scope)
    await claim(scope, scope.factory)
    await reserve(scope, scope.factory)
    await AgentRunService(scope.session, scope.factory).finish_failure(
        scope.run.id, AgentRuntimeError("TRANSIENT_PROVIDER_ERROR", "Registered failure")
    )
    task = await scope.session.get(Task, scope.preparation.task_id, populate_existing=True)
    task.status = TaskStatus.READY
    await scope.session.commit()
    await claim(scope, scope.factory)
    await reserve(scope, scope.factory)
    with pytest.raises(AppError) as error:
        await reserve(scope, scope.factory)
    assert error.value.code == "WCM_MODEL_BUDGET_EXHAUSTED"
    entries = list(
        await scope.session.scalars(
            select(WebsiteModelRequest).order_by(WebsiteModelRequest.ordinal)
        )
    )
    assert [entry.ordinal for entry in entries] == [1, 2]
    assert len({entry.agent_run_id for entry in entries}) == 2


@pytest.mark.parametrize(
    "change", ["source", "prompt", "model", "tools", "target", "catalog", "actor", "deadline"]
)
async def test_pre_io_rechecks_live_scope_and_never_grants_new_requests(
    wcm_scope, monkeypatch, change
):
    scope = wcm_scope
    consent = await authorize(scope)
    await claim(scope, scope.factory)
    if change == "source":
        scope.item.title = "A newly changed unapproved title"
    elif change == "prompt":
        scope.wcm.system_prompt += " New instructions."
    elif change == "model":
        scope.wcm.model = "different-model"
    elif change == "tools":
        tool = await scope.session.scalar(
            select(AgentTool).where(AgentTool.agent_id == scope.wcm.id)
        )
        tool.is_enabled = False
    elif change == "target":
        monkeypatch.setattr(settings, "studio_wordpress_url", "https://different.example.test")
    elif change == "actor":
        scope.user.is_active = False
    elif change == "catalog":
        await scope.service.store_site_snapshot(
            scope.user, scope.campaign.id, scope.site.snapshot["catalog"]
        )
    else:
        # An authorized deadline is immutable: simulate passage of time, never edit evidence.
        class FutureDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return consent.deadline + timedelta(seconds=1)

        monkeypatch.setattr("app.services.website_budget_service.datetime", FutureDateTime)
    await scope.session.commit()
    with pytest.raises(AppError):
        await reserve(scope, scope.factory)
    assert await scope.session.scalar(select(func.count()).select_from(WebsiteModelRequest)) == 0


async def test_cancel_retains_late_raw_response_without_result_or_budget_reset(wcm_scope):
    scope = wcm_scope
    await authorize(scope)
    await claim(scope, scope.factory)
    model = instrumented(scope)
    await model._record_external_request({})
    await scope.service.cancel(scope.preparation.id, scope.user)
    await model._wcm_evidence(
        "WCM_MODEL_RESPONSE",
        response=SimpleNamespace(
            output=[{"type": "message", "content": [{"type": "output_text", "text": "{bad JSON"}]}],
            usage={"input_tokens": 9, "output_tokens": 4},
            headers={"Authorization": "secret-never-evidence"},
        ),
    )
    from app.services.agent_runner_service import RuntimeResult

    await AgentRunService(scope.session, scope.factory).finish_success(
        scope.run.id,
        RuntimeResult(
            output_data=result_payload(scope),
            request_count=1,
            input_tokens=9,
            output_tokens=4,
            total_tokens=13,
            trace_id=None,
        ),
    )
    run = await scope.session.get(AgentRun, scope.run.id, populate_existing=True)
    assert run.status is AgentRunStatus.CANCELLED
    receipt = run.output_data["model_response_attempts"][-1]
    assert receipt["raw_response"][0]["content"][0]["text"] == "{bad JSON"
    assert "secret-never-evidence" not in json.dumps(run.output_data)
    await scope.session.refresh(scope.preparation)
    assert scope.preparation.result is None
    assert (await scope.service.response(scope.preparation)).model_requests_used == 1
    with pytest.raises(AppError):
        await reserve(scope, scope.factory)


@pytest.mark.parametrize(
    "kind", ["oversized_input", "missing_output", "oversized_output", "model", "replay", "cancel"]
)
async def test_actual_wire_payload_and_each_transport_attempt_are_bounded(wcm_scope, kind):
    scope = wcm_scope
    await authorize(scope)
    await claim(scope, scope.factory)
    limits = await reserve(scope, scope.factory)
    state = {"model": SimpleNamespace(_wcm_limits=limits), "sent_ordinals": set()}
    payload = {"model": "test-wcm", "max_output_tokens": 4096, "input": "Frozen source"}
    if kind == "oversized_input":
        payload["input"] = "x" * 131073
    elif kind == "missing_output":
        payload.pop("max_output_tokens")
    elif kind == "oversized_output":
        payload["max_output_tokens"] = 4097
    elif kind == "model":
        payload["model"] = "unapproved-model"
    elif kind == "cancel":
        await scope.service.cancel(scope.preparation.id, scope.user)
    request = httpx.Request("POST", "https://provider.invalid/v1/responses", json=payload)
    if kind == "replay":
        await _guard_wcm_transport(request, state, scope.context, "test-wcm")
    with pytest.raises(AgentRuntimeError) as error:
        await _guard_wcm_transport(request, state, scope.context, "test-wcm")
    assert (await scope.service.response(scope.preparation)).model_requests_used == 1
    run = await scope.session.get(AgentRun, scope.run.id, populate_existing=True)
    event = run.output_data["model_response_attempts"][-1]
    assert event["event_type"] == "WCM_TRANSPORT_REJECTED"
    assert event["error_code"] == error.value.code
    assert event["root_budget_id"] == str(scope.preparation.root_budget_id)
    assert event["request_number"] == 1 and event["wire_bytes"] == len(request.content)
    assert set(event) == {
        "event_type",
        "error_code",
        "root_budget_id",
        "request_number",
        "wire_bytes",
        "recorded_at",
    }


async def test_original_invalid_model_output_is_journaled_before_sdk_schema_validation(
    wcm_scope, monkeypatch
):
    scope = wcm_scope
    await authorize(scope)
    await claim(scope, scope.factory)
    response = SimpleNamespace(
        output=[SimpleNamespace(type="message", text="{not valid JSON")], usage={}
    )
    seen = []

    async def fake_provider(self, *args, **kwargs):
        seen.append(kwargs["model_settings"].max_tokens)
        return response

    monkeypatch.setattr(OpenAIResponsesModel, "get_response", fake_provider)
    model = instrumented(scope)
    assert await model.get_response(input="frozen") is response
    run = await scope.session.get(AgentRun, scope.run.id, populate_existing=True)
    assert "{not valid JSON" in json.dumps(run.output_data)
    assert seen == [4096]
    assert (await scope.service.response(scope.preparation)).model_requests_used == 1


async def test_concurrent_http_hooks_cannot_share_one_request_ordinal(wcm_scope):
    scope = wcm_scope
    await authorize(scope)
    await claim(scope, scope.factory)
    limits = await reserve(scope, scope.factory)
    state = {"model": SimpleNamespace(_wcm_limits=limits), "sent_ordinals": set()}
    request = httpx.Request(
        "POST",
        "https://provider.invalid/v1/responses",
        json={"model": "test-wcm", "max_output_tokens": 4096, "input": "Frozen"},
    )

    async def attempt():
        try:
            await _guard_wcm_transport(request, state, scope.context, "test-wcm")
            return "AUTHORIZED"
        except AgentRuntimeError as error:
            return error.code

    results = await asyncio.wait_for(asyncio.gather(attempt(), attempt()), timeout=20)
    assert sorted(results) == ["AUTHORIZED", "WCM_TRANSPORT_REPLAY_BLOCKED"]
    assert (await scope.service.response(scope.preparation)).model_requests_used == 1
    run = await scope.session.get(AgentRun, scope.run.id, populate_existing=True)
    rejected = [
        event
        for event in run.output_data["model_response_attempts"]
        if event["event_type"] == "WCM_TRANSPORT_REJECTED"
    ]
    assert len(rejected) == 1 and rejected[0]["error_code"] == "WCM_TRANSPORT_REPLAY_BLOCKED"
