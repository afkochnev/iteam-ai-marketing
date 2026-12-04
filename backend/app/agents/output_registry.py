from typing import Any, cast

from pydantic import BaseModel

from app.models.task import TaskType
from app.schemas.agent_outputs import (
    ArticleWritingResult,
    CampaignPlan,
    KnowledgeResearchResult,
    SocialPostPackResult,
)
from app.schemas.website_content import WebsiteContentPreparationResult


class TaskOutputTypeRegistry:
    def get(self, task_type: TaskType) -> type[BaseModel] | None:
        mapping: dict[TaskType, type[BaseModel]] = {
            TaskType.PREPARE_WEBSITE_CONTENT: WebsiteContentPreparationResult,
            TaskType.CAMPAIGN_PLANNING: CampaignPlan,
            TaskType.KNOWLEDGE_RESEARCH: KnowledgeResearchResult,
            TaskType.WRITE_ARTICLE: ArticleWritingResult,
            TaskType.CREATE_SOCIAL_POSTS: SocialPostPackResult,
        }
        return mapping.get(task_type)

    def normalize(
        self,
        value: Any,
        task_type: TaskType,
        *,
        output_type: type[BaseModel] | None = None,
    ) -> dict[str, Any]:
        """Validate output against the schema selected for this run.

        Task type remains the legacy default, while callers that selected a
        more specific contract during claim (for example a single plan-item
        Social Post) pass that exact schema through explicitly.
        """

        output_type = output_type or self.get(task_type)
        if output_type is None:
            return {"text": str(value)}
        if not isinstance(value, output_type):
            value = output_type.model_validate(value)
        return cast(dict[str, Any], value.model_dump(mode="json"))


output_type_registry = TaskOutputTypeRegistry()
