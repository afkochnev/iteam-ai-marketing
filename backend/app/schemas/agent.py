from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.agent import AgentRole, AgentSlug, AgentStatus


class AgentToolCapability(BaseModel):
    implemented: bool
    availability: Literal[
        "CONTEXT_REQUIRED", "NOT_IMPLEMENTED", "DISABLED", "AGENT_INACTIVE", "NOT_USED_BY_WORKFLOW"
    ]
    description: str | None
    workflow_keys: list[str]
    requirements: list[str]


class AgentWorkflowResponse(BaseModel):
    key: str
    task_type: str
    description: str
    executor: str
    sdk_tools: list[str]
    unavailable_tools: list[str]
    requirements: list[str]
    result_effects: list[str]


class AgentCapabilityContract(BaseModel):
    version: Literal[1] = 1
    availability: Literal["CONTEXT_REQUIRED", "AGENT_INACTIVE"]
    credential_readiness: Literal["NOT_OBSERVED"] = "NOT_OBSERVED"
    requirements: list[str]
    workflows: list[AgentWorkflowResponse]
    legacy_manual_sdk_tools: list[str]
    tool_approval_enforcement: Literal["LEGACY_METADATA"] = "LEGACY_METADATA"
    external_publication: Literal["SEPARATE_APPROVAL_AND_EXECUTOR"] = (
        "SEPARATE_APPROVAL_AND_EXECUTOR"
    )


class AgentToolResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    tool_name: str
    is_enabled: bool
    requires_approval: bool
    settings: dict[str, Any]
    capability: AgentToolCapability | None = None


class AgentListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    slug: AgentSlug
    role: AgentRole
    description: str | None
    model: str | None
    status: AgentStatus
    autonomy_level: int
    capabilities: AgentCapabilityContract | None = None


class AgentResponse(AgentListItem):
    system_prompt: str
    settings: dict[str, Any]
    tools: list[AgentToolResponse]
    created_at: datetime
    updated_at: datetime


class AgentUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=20_000)
    system_prompt: str | None = Field(default=None, max_length=100_000)
    model: str | None = Field(default=None, max_length=255)
    status: AgentStatus | None = None
    autonomy_level: int | None = Field(default=None, ge=0, le=5)

    @field_validator("system_prompt")
    @classmethod
    def validate_prompt(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("System prompt не может быть пустым.")
        return value.strip() if value is not None else None

    @field_validator("model")
    @classmethod
    def normalize_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class AgentToolUpdate(BaseModel):
    is_enabled: bool | None = None
    requires_approval: bool | None = None
