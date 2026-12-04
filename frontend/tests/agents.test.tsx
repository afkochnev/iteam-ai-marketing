import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AgentDetailsPage from "../app/agents/[id]/page";
import AgentsPage from "../app/agents/page";
import type { AgentCapabilities } from "../lib/api";

const { router, list, get, update, updateTool } = vi.hoisted(() => {
  const replace = vi.fn();
  return { replace, router: { replace }, list: vi.fn(), get: vi.fn(), update: vi.fn(), updateTool: vi.fn() };
});
let role: "ADMIN" | "MANAGER" = "ADMIN";

vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useParams: () => ({ id: "agent-1" }),
}));
vi.mock("@/components/auth-provider", () => {
  const users = { ADMIN: { role: "ADMIN" }, MANAGER: { role: "MANAGER" } };
  return { useAuth: () => ({ user: users[role], loading: false }) };
});
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, agentsApi: { list, get, update, updateTool } };
});

const agent = {
  id: "agent-1", name: "Writer", slug: "writer", role: "content_writer",
  description: "Создаёт статьи", model: null, status: "ACTIVE" as const,
  autonomy_level: 2, system_prompt: "Исходный prompt", settings: {},
  created_at: "2026-09-20T00:00:00Z", updated_at: "2026-09-20T00:00:00Z",
  tools: [{ id: "tool-1", tool_name: "save_content", is_enabled: true, requires_approval: false, settings: {} }],
};

function contract(description: string, tools: string[] = []): AgentCapabilities {
  return { version: 1, availability: "CONTEXT_REQUIRED", credential_readiness: "NOT_OBSERVED",
    requirements: ["durable_run_authorization", "executor_model_credentials"],
    workflows: [{ key: "test", task_type: "MANUAL", description, executor: "test", sdk_tools: tools,
      unavailable_tools: [], requirements: ["durable_run_authorization", "executor_model_credentials"], result_effects: ["draft"] }],
    legacy_manual_sdk_tools: [], tool_approval_enforcement: "LEGACY_METADATA", external_publication: "SEPARATE_APPROVAL_AND_EXECUTOR" };
}

describe("Agents UI", () => {
  beforeEach(() => { vi.clearAllMocks(); role = "ADMIN"; list.mockResolvedValue([agent]); get.mockResolvedValue(agent); });

  it("loads and renders agents", async () => {
    render(<AgentsPage />);
    expect(await screen.findByText("Писатель")).toBeInTheDocument();
    expect(screen.getByText("Модель по умолчанию")).toBeInTheDocument();
  });

  it("shows API errors", async () => {
    list.mockRejectedValue(new Error("Не удалось загрузить агентов."));
    render(<AgentsPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось загрузить агентов.");
  });

  it("shows edit controls to Admin and saves changes", async () => {
    update.mockResolvedValue({ ...agent, description: "Новое описание", system_prompt: "Новый prompt" });
    render(<AgentDetailsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Редактировать" }));
    fireEvent.change(screen.getByLabelText("Описание"), { target: { value: "Новое описание" } });
    fireEvent.change(screen.getByLabelText("System prompt"), { target: { value: "Новый prompt" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("agent-1", expect.objectContaining({ description: "Новое описание", system_prompt: "Новый prompt" })));
    expect(await screen.findByText("Изменения сохранены.")).toBeInTheDocument();
  });

  it("hides edit controls from Manager", async () => {
    role = "MANAGER";
    render(<AgentDetailsPage />);
    await screen.findByText("Исходный prompt");
    expect(screen.queryByRole("button", { name: "Редактировать" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Включён")).toBeDisabled();
  });

  it("updates a tool permission", async () => {
    updateTool.mockResolvedValue({ ...agent.tools[0], is_enabled: false });
    render(<AgentDetailsPage />);
    const checkbox = await screen.findByLabelText("Включён");
    fireEvent.click(checkbox);
    await waitFor(() => expect(updateTool).toHaveBeenCalledWith("agent-1", "tool-1", { is_enabled: false }));
  });

  it("renders the server contract for all six cards without inferring tools from role", async () => {
    const cases = [
      ["marketing_analyst", "Анализ по замороженному снимку"],
      ["marketing_director", "План с отдельным согласованием"],
      ["knowledge_keeper", "Поиск с источниками"],
      ["writer", "Статья по разрешённому пакету"],
      ["smm_manager", "Адаптация согласованной версии"],
      ["website_content_manager", "Подготовка сайта с отдельным разрешением расходов"],
    ];
    list.mockResolvedValue(cases.map(([slug, description]) => ({ ...agent, id: slug, slug, capabilities: contract(description) })));
    render(<AgentsPage />);
    for (const [, description] of cases) expect(await screen.findByText(description)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Менеджер контента сайта" })).toBeInTheDocument();
    expect(screen.queryByText(/Готов к исполнению/)).not.toBeInTheDocument();
  });

  it("shows old-backend availability as unknown even when a tool is enabled", async () => {
    render(<AgentDetailsPage />);
    expect(await screen.findByText("Доступность функций не подтверждена сервером.")).toBeInTheDocument();
    expect(screen.getByText("Доступность инструмента не подтверждена сервером.")).toBeInTheDocument();
    expect(screen.getByLabelText("Включён")).toBeChecked();
  });

  it("does not turn unsupported configuration or the approval checkbox into executable capabilities", async () => {
    get.mockResolvedValue({ ...agent, capabilities: contract("Подготовка статьи", ["read_knowledge_pack"]), tools: [{
      ...agent.tools[0], capability: { implemented: false, availability: "NOT_IMPLEMENTED", description: null, workflow_keys: [], requirements: [] },
    }] });
    render(<AgentDetailsPage />);
    expect(await screen.findByText("Не реализован как SDK-инструмент; настройка не даёт исполнения")).toBeInTheDocument();
    expect(screen.getByText(/Флаг согласования — историческая настройка/)).toBeInTheDocument();
    expect(screen.getByText(/Наличие его учётных данных и heartbeat здесь не проверяется/)).toBeInTheDocument();
    expect(screen.getByText(/Публикация требует отдельного согласования и исполнителя/)).toBeInTheDocument();
  });

  it("shows scoped SMM reading separately from snapshot-only analyst execution", async () => {
    get.mockResolvedValue({ ...agent, slug: "smm_manager", capabilities: contract("Пост без публикации", ["read_content_version"]), tools: [{
      ...agent.tools[0], tool_name: "read_content_version", capability: { implemented: true, availability: "CONTEXT_REQUIRED", description: "Read source", workflow_keys: ["social_posts"], requirements: ["allowed_content_version_ids"] },
    }] });
    const view = render(<AgentDetailsPage />);
    expect(await screen.findByText(/Версия в разрешённой области задачи/)).toBeInTheDocument();
    expect(screen.getByText(/Реализован; нужен разрешённый контекст задачи/)).toBeInTheDocument();
    view.unmount();
    get.mockResolvedValue({ ...agent, slug: "marketing_analyst", tools: [], capabilities: contract("Замороженный анализ") });
    render(<AgentDetailsPage />);
    expect(await screen.findByText(/SDK-инструменты: не используются; работа по снимку контекста/)).toBeInTheDocument();
    expect(screen.queryByText("read_content_version")).not.toBeInTheDocument();
  });

  it("refreshes the contract after disabling a required tool", async () => {
    const enabled = { ...agent, capabilities: contract("Статья", ["read_knowledge_pack"]) };
    const disabled = { ...enabled, capabilities: { ...enabled.capabilities, workflows: [{ ...enabled.capabilities.workflows[0], sdk_tools: [], unavailable_tools: ["read_knowledge_pack"] }] }, tools: [{ ...agent.tools[0], is_enabled: false }] };
    get.mockResolvedValueOnce(enabled).mockResolvedValueOnce(disabled);
    updateTool.mockResolvedValue(disabled.tools[0]);
    render(<AgentDetailsPage />);
    fireEvent.click(await screen.findByLabelText("Включён"));
    expect(await screen.findByText(/Запуск заблокирован без инструментов: read_knowledge_pack/)).toBeInTheDocument();
    expect(screen.getByText(/SDK-инструменты: недоступны в текущей конфигурации/)).toBeInTheDocument();
    expect(screen.queryByText(/SDK-инструменты: не используются; работа по снимку контекста/)).not.toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("invalidates capabilities when a saved tool change cannot be refreshed", async () => {
    get.mockResolvedValueOnce({ ...agent, capabilities: contract("Статья", ["read_knowledge_pack"]) }).mockRejectedValueOnce(new Error("Refresh unavailable"));
    updateTool.mockResolvedValue({ ...agent.tools[0], is_enabled: false });
    render(<AgentDetailsPage />);
    fireEvent.click(await screen.findByLabelText("Включён"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Refresh unavailable");
    expect(screen.getByText("Настройка сохранена.")).toBeInTheDocument();
    expect(screen.getByText("Доступность функций не подтверждена сервером.")).toBeInTheDocument();
    expect(screen.queryByText(/SDK-инструменты: read_knowledge_pack/)).not.toBeInTheDocument();
    expect(screen.getByLabelText("Включён")).not.toBeChecked();
    expect(updateTool).toHaveBeenCalledTimes(1);
  });
});
