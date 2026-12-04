from dataclasses import dataclass
from typing import Any

from app.models.task import TaskType


@dataclass(frozen=True)
class ToolCapability:
    description: str
    requirements: tuple[str, ...]


@dataclass(frozen=True)
class WorkflowCapability:
    key: str
    task_type: TaskType
    description: str
    executor: str
    sdk_tools: tuple[str, ...]
    requirements: tuple[str, ...]
    result_effects: tuple[str, ...]


# These are executor contracts, not tools granted by a role or by this API.
# Output persistence/approval handlers are deliberately not FunctionTools.
WORKFLOWS: dict[str, tuple[WorkflowCapability, ...]] = {
    "website_content_manager": (
        WorkflowCapability(
            "website_preparation",
            TaskType.PREPARE_WEBSITE_CONTENT,
            "Prepare an exact approved Writer article for human website review",
            "agent_worker",
            (
                "read_content_version",
                "read_website_site_catalog",
                "search_website_pages",
                "read_website_placements",
            ),
            (
                "exact_approved_writer_source",
                "frozen_site_catalog",
                "bounded_root_cost_consent",
                "separate_studio_and_execution_approvals",
            ),
            ("unapproved_website_preparation",),
        ),
    ),
    "marketing_analyst": (
        WorkflowCapability(
            "performance_analysis",
            TaskType.ANALYZE_PERFORMANCE,
            "Анализ замороженных метрик и обратной связи",
            "feedback_worker",
            (),
            ("frozen_analysis_identity", "human_review_of_recommendations"),
            ("draft_analysis",),
        ),
    ),
    "marketing_director": (
        WorkflowCapability(
            "director_chat",
            TaskType.MANUAL,
            "Обсуждение кампании",
            "agent_worker",
            (),
            ("director_chat_context", "configured_chat_prompt"),
            ("structured_chat_reply",),
        ),
        WorkflowCapability(
            "campaign_strategy",
            TaskType.CAMPAIGN_PLANNING,
            "Подготовка стратегии кампании",
            "agent_worker",
            (),
            ("campaign_strategy_context", "human_strategy_approval"),
            ("draft_campaign_strategy",),
        ),
        WorkflowCapability(
            "publication_plan",
            TaskType.MANUAL,
            "Подготовка медиаплана по согласованному материалу",
            "publication_plan_worker",
            (),
            ("frozen_plan_authorization", "approved_source_version", "human_plan_approval"),
            ("draft_publication_plan",),
        ),
    ),
    "knowledge_keeper": (
        WorkflowCapability(
            "knowledge_research",
            TaskType.KNOWLEDGE_RESEARCH,
            "Поиск знаний с источниками",
            "agent_worker",
            ("search_knowledge",),
            ("active_knowledge_store",),
            ("knowledge_pack",),
        ),
    ),
    "writer": (
        WorkflowCapability(
            "article",
            TaskType.WRITE_ARTICLE,
            "Подготовка статьи",
            "agent_worker",
            ("read_knowledge_pack",),
            ("completed_research", "ready_scoped_knowledge_pack"),
            ("content_draft",),
        ),
        WorkflowCapability(
            "article_revision",
            TaskType.CONTENT_REVISION,
            "Правка статьи",
            "agent_worker",
            ("read_knowledge_pack",),
            ("article_revision_context", "immutable_base_version"),
            ("content_revision",),
        ),
    ),
    "smm_manager": (
        WorkflowCapability(
            "social_posts",
            TaskType.CREATE_SOCIAL_POSTS,
            "Подготовка постов без публикации",
            "agent_worker_or_admitted_smm_executor",
            ("read_content_version",),
            ("approved_scoped_article_version",),
            ("social_content_draft",),
        ),
        WorkflowCapability(
            "social_revision",
            TaskType.CONTENT_REVISION,
            "Правка постов без публикации",
            "agent_worker_or_admitted_smm_executor",
            ("read_content_version",),
            ("social_revision_context", "immutable_base_version"),
            ("social_content_revision",),
        ),
    ),
}

# Public requirements describe checks; they never inspect or disclose a credential.
EXECUTION_REQUIREMENTS = (
    "active_agent",
    "authorized_ready_task",
    "durable_run_authorization",
    "campaign_not_archived",
    "executor_runtime_admitted",
    "executor_model_credentials",
)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Any] = {}
        self._capabilities: dict[str, ToolCapability] = {}

    def register(self, name: str, tool: Any, *, capability: ToolCapability) -> None:
        self._tools[name] = tool
        self._capabilities[name] = capability

    def capability(self, name: str) -> ToolCapability | None:
        return self._capabilities.get(name)

    def select_names(
        self,
        enabled_names: list[str],
        task_type: TaskType,
        *,
        social_revision: bool = False,
        director_chat: bool = False,
    ) -> list[str]:
        """Only narrow the frozen/configured grant; never manufacture a tool.

        Keep legacy MANUAL grants compatible. Typed snapshot-only executors do
        not accept SDK tools, irrespective of configuration or future registry additions.
        """
        if director_chat or task_type in {
            TaskType.ANALYZE_PERFORMANCE,
            TaskType.CAMPAIGN_PLANNING,
        }:
            return []
        if task_type is TaskType.CREATE_SOCIAL_POSTS or social_revision:
            enabled_names = [name for name in enabled_names if name == "read_content_version"]
        elif task_type is not TaskType.MANUAL:
            allowed = {
                name
                for slug, specs in WORKFLOWS.items()
                if not (task_type is TaskType.CONTENT_REVISION and slug == "smm_manager")
                for spec in specs
                if spec.task_type is task_type
                for name in spec.sdk_tools
            }
            enabled_names = [name for name in enabled_names if name in allowed]
        return [name for name in enabled_names if name in self._tools]

    def resolve(self, enabled_names: list[str]) -> list[Any]:
        return [self._tools[name] for name in enabled_names if name in self._tools]

    def missing(self, enabled_names: list[str]) -> list[str]:
        return [name for name in enabled_names if name not in self._tools]


tool_registry = ToolRegistry()


def load_builtin_tools() -> None:
    # Lazy import also makes API contracts independent of route import order.
    from app.agents import content_tools, knowledge_tools, social_tools, website_tools  # noqa: F401
