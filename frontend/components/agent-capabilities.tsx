import type { AgentCapabilities, AgentTool } from "@/lib/api";

const requirements: Record<string, string> = {
  active_agent: "Активный агент", authorized_ready_task: "Разрешённая готовая задача",
  durable_run_authorization: "Сохранённое разрешение запуска",
  campaign_not_archived: "Кампания не архивирована",
  executor_runtime_admitted: "Допущенный исполнитель",
  executor_model_credentials: "Доступ к модели у исполнителя",
  active_knowledge_store: "Активная база знаний",
  knowledge_provider_credentials: "Доступ к провайдеру знаний у исполнителя",
  run_context: "Контекст разрешённого запуска",
  ready_knowledge_pack: "Готовый пакет знаний",
  allowed_knowledge_pack_ids: "Пакет в разрешённой области задачи",
  non_archived_article_version: "Неархивированная версия статьи",
  allowed_content_version_ids: "Версия в разрешённой области задачи",
  frozen_analysis_identity: "Связанный неизменяемый снимок анализа",
  human_review_of_recommendations: "Проверка рекомендаций человеком",
  director_chat_context: "Контекст диалога директора",
  configured_chat_prompt: "Настроенный prompt диалога",
  frozen_plan_authorization: "Сохранённое разрешение медиаплана",
  approved_source_version: "Согласованная исходная версия",
  human_plan_approval: "Согласование медиаплана человеком",
  campaign_strategy_context: "Контекст стратегии кампании",
  human_strategy_approval: "Согласование стратегии человеком",
  completed_research: "Завершённое исследование",
  ready_scoped_knowledge_pack: "Готовый пакет знаний в области задачи",
  article_revision_context: "Контекст правки статьи",
  social_revision_context: "Контекст правки поста",
  immutable_base_version: "Зафиксированная исходная версия",
  approved_scoped_article_version: "Согласованная версия статьи в области задачи",
};

export function AgentCapabilitiesView({ contract, compact = false }: { contract?: AgentCapabilities | null; compact?: boolean }) {
  if (!contract || contract.version !== 1) return <p>Доступность функций не подтверждена сервером.</p>;
  return <div>
    <p>{contract.availability === "AGENT_INACTIVE" ? "Исполнение отключено: агент неактивен." : "Функции доступны при выполнении условий задачи."}</p>
    <ul>{contract.workflows.map((workflow) => <li key={workflow.key}>{workflow.description}
      {workflow.unavailable_tools.length > 0 && <p>Запуск заблокирован без инструментов: {workflow.unavailable_tools.join(", ")}.</p>}
      {!compact && <><p>SDK-инструменты: {workflow.sdk_tools.join(", ") || (workflow.unavailable_tools.length > 0 ? "недоступны в текущей конфигурации" : "не используются; работа по снимку контекста")}.</p>
        <p>Условия: {workflow.requirements.map((code) => requirements[code] ?? code).join("; ")}.</p></>}
    </li>)}</ul>
    {!compact && <><p>Это контракт исполнителя. Наличие его учётных данных и heartbeat здесь не проверяется.</p>
      <p>Сохранение результата выполняет сервер после проверки структуры. Публикация требует отдельного согласования и исполнителя.</p>
      {contract.legacy_manual_sdk_tools.length > 0 && <p>Исторические ручные задачи могут использовать зарегистрированный набор: {contract.legacy_manual_sdk_tools.join(", ")}. Для новых запусков сохраняется отдельная область доступа.</p>}
    </>}
  </div>;
}

export function ToolAvailability({ tool }: { tool: AgentTool }) {
  const state = tool.capability?.availability;
  const labels = {
    CONTEXT_REQUIRED: "Реализован; нужен разрешённый контекст задачи",
    NOT_IMPLEMENTED: "Не реализован как SDK-инструмент; настройка не даёт исполнения",
    DISABLED: "Реализован, выключен настройкой",
    AGENT_INACTIVE: "Реализован, агент неактивен",
    NOT_USED_BY_WORKFLOW: "Зарегистрирован, но не используется в основных сценариях этого агента",
  };
  return <div><p>{(state && labels[state]) || "Доступность инструмента не подтверждена сервером."}</p>
    {tool.capability?.requirements.length ? <p>Условия: {tool.capability.requirements.map((code) => requirements[code] ?? code).join("; ")}.</p> : null}
  </div>;
}
