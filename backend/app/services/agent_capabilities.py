"""Public contracts from the runtime registry, never a credential/readiness probe.

The API and executors have distinct credentials. This projection grants no
task, data or publication authority and never inspects process secrets.
"""

from app.agents.tool_registry import (
    EXECUTION_REQUIREMENTS,
    WORKFLOWS,
    load_builtin_tools,
    tool_registry,
)
from app.models.agent import Agent, AgentStatus, AgentTool
from app.models.task import TaskType
from app.schemas.agent import (
    AgentCapabilityContract,
    AgentListItem,
    AgentResponse,
    AgentToolCapability,
    AgentToolResponse,
    AgentWorkflowResponse,
)


def tool_response(agent: Agent, tool: AgentTool) -> AgentToolResponse:
    load_builtin_tools()
    definition = tool_registry.capability(tool.tool_name)
    workflows = [
        spec.key for spec in WORKFLOWS.get(agent.slug, ()) if tool.tool_name in spec.sdk_tools
    ]
    if definition is None:
        availability = "NOT_IMPLEMENTED"
    elif not tool.is_enabled:
        availability = "DISABLED"
    elif agent.status is not AgentStatus.ACTIVE:
        availability = "AGENT_INACTIVE"
    elif not workflows:
        availability = "NOT_USED_BY_WORKFLOW"
    else:
        availability = "CONTEXT_REQUIRED"
    return AgentToolResponse.model_validate(tool).model_copy(
        update={
            "capability": AgentToolCapability(
                implemented=definition is not None,
                availability=availability,
                description=definition.description if definition else None,
                workflow_keys=workflows,
                requirements=list(definition.requirements) if definition else [],
            ),
        }
    )


def capability_contract(agent: Agent) -> AgentCapabilityContract:
    load_builtin_tools()
    enabled = [tool.tool_name for tool in agent.tools if tool.is_enabled]
    workflows = []
    for spec in WORKFLOWS.get(agent.slug, ()):
        available = [
            name for name in spec.sdk_tools if name in enabled and tool_registry.capability(name)
        ]
        workflows.append(
            AgentWorkflowResponse(
                key=spec.key,
                task_type=spec.task_type.value,
                description=spec.description,
                executor=spec.executor,
                sdk_tools=available,
                unavailable_tools=[name for name in spec.sdk_tools if name not in available],
                requirements=[*EXECUTION_REQUIREMENTS, *spec.requirements],
                result_effects=list(spec.result_effects),
            )
        )
    return AgentCapabilityContract(
        availability="CONTEXT_REQUIRED" if agent.status is AgentStatus.ACTIVE else "AGENT_INACTIVE",
        requirements=list(EXECUTION_REQUIREMENTS),
        workflows=workflows,
        # Unstructured historical MANUAL tasks retain their registered subset.
        # Director chat and typed analyst/planner paths always have tools=[].
        legacy_manual_sdk_tools=[]
        if agent.slug == "website_content_manager" or agent.role == "website_content_manager"
        else tool_registry.select_names(enabled, TaskType.MANUAL),
    )


def list_response(agent: Agent) -> AgentListItem:
    return AgentListItem.model_validate(agent).model_copy(
        update={"capabilities": capability_contract(agent)}
    )


def detail_response(agent: Agent) -> AgentResponse:
    return AgentResponse.model_validate(agent).model_copy(
        update={
            "capabilities": capability_contract(agent),
            "tools": [tool_response(agent, tool) for tool in agent.tools],
        }
    )
