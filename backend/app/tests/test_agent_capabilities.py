"""Capability contracts describe actual SDK boundaries, not configured promises."""

import json
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tool_registry import load_builtin_tools, tool_registry
from app.core.config import settings
from app.models.agent import Agent, AgentStatus, AgentTool
from app.models.agent_run import AgentRunStatus
from app.models.task import TaskType
from app.models.user import UserRole
from app.repositories.agents import AgentRepository
from app.schemas.agent import AgentToolUpdate
from app.seed import seed_agents
from app.services.agent_capabilities import capability_contract, tool_response
from app.services.agent_run_service import AgentRunService
from app.services.agent_service import AgentService
from app.services.feedback_service import FeedbackService
from app.tests.test_agent_runtime import runtime_fixture
from app.tests.test_agents import create_user_and_login
from app.tests.test_performance_analysis import fixture as analyst_fixture
from app.tests.test_performance_analysis import mock_model, result
from app.tests.test_smm_integration import smm_fixture
from app.workers import feedback_worker


async def test_all_six_api_contracts_distinguish_tools_and_workflows(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # API credentials cannot stand in for the executor's independently scoped identity.
    monkeypatch.setattr(settings, "openai_api_key", "not-a-real-key-never-exposed")
    await seed_agents()
    await db_session.bind.dispose()
    await create_user_and_login(client, db_session, UserRole.MANAGER)
    listed = (await client.get("/api/v1/agents")).json()
    expected = {
        "website_content_manager": {
            "website_preparation": [
                "read_content_version",
                "read_website_site_catalog",
                "search_website_pages",
                "read_website_placements",
            ]
        },
        "marketing_analyst": {"performance_analysis": []},
        "marketing_director": {
            "director_chat": [],
            "campaign_strategy": [],
            "publication_plan": [],
        },
        "knowledge_keeper": {"knowledge_research": ["search_knowledge"]},
        "writer": {"article": ["read_knowledge_pack"], "article_revision": ["read_knowledge_pack"]},
        "smm_manager": {
            "social_posts": ["read_content_version"],
            "social_revision": ["read_content_version"],
        },
    }
    assert {row["slug"] for row in listed} == set(expected)
    for row in listed:
        contract = row["capabilities"]
        assert contract["credential_readiness"] == "NOT_OBSERVED"
        assert contract["external_publication"] == "SEPARATE_APPROVAL_AND_EXECUTOR"
        assert contract["tool_approval_enforcement"] == "LEGACY_METADATA"
        assert {w["key"]: w["sdk_tools"] for w in contract["workflows"]} == expected[row["slug"]]
        detail = (await client.get(f"/api/v1/agents/{row['id']}")).json()
        assert detail["capabilities"] == contract
        for tool in detail["tools"]:
            implemented = tool["tool_name"] in {
                "search_knowledge",
                "read_knowledge_pack",
                "read_content_version",
                "read_website_site_catalog",
                "search_website_pages",
                "read_website_placements",
            }
            assert tool["capability"]["implemented"] == implemented
            if not implemented:
                assert tool["capability"]["availability"] == "NOT_IMPLEMENTED"
        assert "not-a-real-key-never-exposed" not in json.dumps(detail)
        if row["slug"] == "website_content_manager":
            assert contract["legacy_manual_sdk_tools"] == []
            assert "bounded_root_cost_consent" in contract["workflows"][0]["requirements"]
        # Existing read access did not become permission to edit or execute.
        assert (
            await client.patch(f"/api/v1/agents/{row['id']}", json={"status": "INACTIVE"})
        ).status_code == 403


@pytest.mark.parametrize("slug", ["website_content_manager", "legacy_custom_wcm"])
def test_wcm_slug_or_role_never_promises_a_legacy_manual_execution_path(slug):
    agent = Agent(
        slug=slug,
        role="website_content_manager",
        status=AgentStatus.ACTIVE,
        tools=[AgentTool(tool_name="read_content_version", is_enabled=True)],
    )
    assert capability_contract(agent).legacy_manual_sdk_tools == []


@pytest.mark.parametrize(
    ("task_type", "social", "chat", "expected"),
    [
        (
            TaskType.MANUAL,
            False,
            False,
            ["search_knowledge", "read_knowledge_pack", "read_content_version"],
        ),
        (TaskType.MANUAL, False, True, []),
        (TaskType.ANALYZE_PERFORMANCE, False, False, []),
        (TaskType.CAMPAIGN_PLANNING, False, False, []),
        (TaskType.KNOWLEDGE_RESEARCH, False, False, ["search_knowledge"]),
        (TaskType.WRITE_ARTICLE, False, False, ["read_knowledge_pack"]),
        (TaskType.CONTENT_REVISION, False, False, ["read_knowledge_pack"]),
        (TaskType.CONTENT_REVISION, True, False, ["read_content_version"]),
        (TaskType.CREATE_SOCIAL_POSTS, False, False, ["read_content_version"]),
    ],
)
def test_actual_registered_tools_only_and_typed_scope(task_type, social, chat, expected):
    load_builtin_tools()
    configured = [
        "search_knowledge",
        "read_knowledge_pack",
        "publish_telegram",
        "read_content_version",
        "save_content",
    ]
    selected = tool_registry.select_names(
        configured, task_type, social_revision=social, director_chat=chat
    )
    assert selected == expected
    assert [tool.name for tool in tool_registry.resolve(selected)] == expected
    assert tool_registry.resolve(["publish_telegram", "save_content"]) == []


async def test_disabled_missing_and_unsupported_configuration_has_no_new_grant(db_session):
    await seed_agents()
    await db_session.bind.dispose()
    writer = await AgentRepository(db_session).get_by_slug("writer", with_tools=True)
    reader = next(tool for tool in writer.tools if tool.tool_name == "read_knowledge_pack")
    await AgentService(db_session).update_tool(
        writer.id, reader.id, AgentToolUpdate(is_enabled=False)
    )
    writer = await AgentRepository(db_session).get_by_slug("writer", with_tools=True)
    contract = capability_contract(writer)
    assert all(
        w.sdk_tools == [] and w.unavailable_tools == ["read_knowledge_pack"]
        for w in contract.workflows
    )
    assert tool_response(writer, reader).capability.availability == "DISABLED"
    unsupported = next(tool for tool in writer.tools if tool.tool_name == "save_content")
    assert unsupported.is_enabled
    assert tool_response(writer, unsupported).capability.availability == "NOT_IMPLEMENTED"
    writer.status = AgentStatus.INACTIVE
    reader.is_enabled = True
    assert capability_contract(writer).availability == "AGENT_INACTIVE"
    assert tool_response(writer, reader).capability.availability == "AGENT_INACTIVE"


async def test_legacy_manual_queue_preserves_registered_subset_not_unsupported_names(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    _, agent, _, task = await runtime_fixture(db_session)
    db_session.add_all(
        [
            AgentTool(agent_id=agent.id, tool_name=name)
            for name in ["search_knowledge", "save_content", "publish_vk"]
        ]
    )
    await db_session.commit()
    run = await AgentRunService(db_session).create_queued_run(task.id)
    assert run.input_data["executable_tools"] == ["search_knowledge"]
    assert await AgentRunService(db_session).claim(run.id) is not None


async def test_smm_run_does_not_inherit_extra_registered_or_publishing_tools(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "openai_default_model", "test-model")
    task, _, version = await smm_fixture(db_session)
    db_session.add_all(
        [
            AgentTool(agent_id=task.assigned_agent_id, tool_name=name)
            for name in ["search_knowledge", "read_knowledge_pack", "publish_vk"]
        ]
    )
    await db_session.commit()
    run = await AgentRunService(db_session).create_queued_run(task.id)
    assert run.input_data["executable_tools"] == ["read_content_version"]
    assert run.input_data["allowed_content_version_ids"] == [str(version.id)]
    claimed = await AgentRunService(db_session).claim(run.id)
    assert claimed is not None
    assert claimed[0].enabled_tool_names == ["read_content_version"]
    assert claimed[2].allowed_content_version_ids == (version.id,)
    await db_session.refresh(run)
    assert run.status is AgentRunStatus.RUNNING


async def test_specialized_analyst_actual_sdk_has_no_configured_tools(db_session, monkeypatch):
    user, campaign, _, _, analyst = await analyst_fixture(db_session)
    db_session.add(AgentTool(agent_id=analyst.id, tool_name="search_knowledge"))
    await db_session.commit()
    analysis = await FeedbackService(db_session).prepare_analysis(
        campaign.id, requested_by_user_id=user.id
    )
    run = await AgentRunService(db_session).create_queued_run(analysis.task_id)
    assert run.input_data["executable_tools"] == []
    calls = []

    async def execute(agent, prompt, **kwargs):
        calls.append(agent)
        assert agent.tools == []
        return SimpleNamespace(final_output=result(analysis))

    mock_model(monkeypatch, execute)
    await feedback_worker._generate(run.id)
    assert len(calls) == 1
    await db_session.refresh(run)
    assert run.status is AgentRunStatus.COMPLETED


def test_contract_does_not_inspect_arbitrary_settings_or_secret_state():
    # Deliberately non-serializable private config must never enter the contract.
    agent = Agent(
        slug="marketing_analyst", status=AgentStatus.ACTIVE, settings={"private": object()}
    )
    agent.tools = []
    payload = capability_contract(agent).model_dump_json()
    assert "private" not in payload
    assert '"credential_readiness":"NOT_OBSERVED"' in payload
