import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WebsiteContentManager } from "@/components/studio/website-content-manager";
import { WebsiteMetadataView } from "@/components/studio/website-metadata";
import type { ContentListItem } from "@/lib/api";
import { readWebsiteResult, type WebsiteMetadata, type WebsitePreparation } from "@/lib/website-content";

const { api, sources, run, studioVersion, media } = vi.hoisted(() => ({
  api: { list: vi.fn(), sites: vi.fn(), get: vi.fn(), capture: vi.fn(), create: vi.fn(),
    authorize: vi.fn(), approve: vi.fn(), rebind: vi.fn(), cancel: vi.fn() },
  sources: vi.fn(), run: vi.fn(), studioVersion: vi.fn(), media: vi.fn(),
}));
vi.mock("@/lib/website-content", async (original) => ({
  ...await original<typeof import("@/lib/website-content")>(), websiteContentApi: api,
}));
vi.mock("@/lib/api", async (original) => ({
  ...await original<typeof import("@/lib/api")>(), contentApi: { list: sources }, tasksApi: { run },
}));
vi.mock("@/lib/studio", () => ({ studioApi: { version: studioVersion, media } }));
vi.mock("@/components/studio/version-details", () => ({
  StudioVersionDetails: () => <p>Проверенная версия Studio</p>,
}));

const time = "2026-12-03T10:00:00Z";
const metadata: WebsiteMetadata = {
  version: 1, seo_title: "Точное SEO-название", meta_description: "Описание страницы", excerpt: "Анонс",
  slug: "strategy", category_ids: [4], tag_ids: [7],
  blocks: [{ key: "intro", kind: "paragraph", text: "Исходный текст", level: null, items: [] }],
  illustrations: [], internal_links: [], cta: null,
};
const source = { content_item_id: "article", content_version_id: "writer-v1", version_number: 1,
  approval_id: "source-approval", source_snapshot_hash: "a".repeat(64) };
const siteRef = { server_target_id: "test-site", capability_snapshot_id: "site-snapshot" };

function preparation(overrides: Partial<WebsitePreparation> = {}): WebsitePreparation {
  return { id: "prep-1", task_id: "task-1", root_budget_id: "budget-1", campaign_id: "campaign",
    source_ref: { ...source }, site_ref: { ...siteRef }, input_digest: "b".repeat(64), model: "configured-model",
    status: "BLOCKED", model_request_limit: 0, model_requests_used: 0, tool_calls_used: 0,
    budget_limits: {}, revoked_at: null, source_snapshot: { title: "Исходный заголовок", body: "Исходный текст" },
    authorized_by: null, authorized_at: null, result: null, preparation_hash: null,
    studio_version_id: null, studio_snapshot_hash: null, writer_revision_task_id: null,
    approved_by: null, approved_at: null, support: { seo_title: "PROPOSAL_ONLY" }, created_at: time, ...overrides };
}
function prepared(overrides: Partial<WebsitePreparation> = {}) {
  return preparation({ status: "PREPARED", preparation_hash: "c".repeat(64), studio_version_id: "studio-v1",
    studio_snapshot_hash: "d".repeat(64), result: {
      schema_version: 1, source_ref: { ...source }, site_ref: { ...siteRef }, sufficient: true,
      article_proposal: { title: "Исходный заголовок", body: "Исходный текст", website: metadata },
      placement_proposal: null, source_refs: [],
      content_change: { classification: "PRESENTATION_ONLY", change_summary: [], requires_writer_revision: false },
      gaps: [], warnings: ["Проверьте факты вручную"], limitations: ["Эффект не измерен"],
    }, ...overrides });
}
function article(id = "writer-v1", itemId = "article"): ContentListItem {
  return { id: itemId, campaign_id: "campaign", content_type: "ARTICLE", title: "Статья " + id,
    status: "APPROVED", current_version_id: id, approved_version_id: id,
    current_version_number: id === "writer-v1" ? 1 : 2, created_at: time, updated_at: time };
}
async function mounted(items: WebsitePreparation[] = [preparation()]) {
  api.list.mockResolvedValue(items);
  render(<WebsiteContentManager campaignId="campaign" />);
  await screen.findByRole("region", { name: "Выбранная подготовка сайта" });
  await waitFor(() => expect(screen.getByRole("button", { name: "Обновить состояние подготовки" })).toBeEnabled());
}
function paidCheckbox() { return screen.getByRole("checkbox", { name: "Разрешаю возможные платные запросы в показанных пределах" }); }
function reviewCheckbox() { return screen.getByRole("checkbox", { name: "Проверил текст, факты, SEO, ссылки и иллюстрации этой версии" }); }

describe("Website Content Manager Stage A", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.list.mockResolvedValue([]);
    api.sites.mockResolvedValue([{ id: "site-snapshot", server_target_id: "test-site",
      origin: "https://site.test", snapshot_hash: "e".repeat(64), snapshot: {}, created_at: time }]);
    sources.mockResolvedValue([article()]);
    api.get.mockResolvedValue(preparation());
    media.mockResolvedValue(new Blob(["website variant"], { type: "image/png" }));
    class PreviewURL extends URL {
      static createObjectURL = vi.fn(() => "blob:website-preview");
      static revokeObjectURL = vi.fn();
    }
    vi.stubGlobal("URL", PreviewURL);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("only reads on opening Studio; no paid or publication action is implicit", async () => {
    await mounted();
    expect(paidCheckbox()).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Сохранить разрешение расходов" })).toBeDisabled();
    for (const action of [api.capture, api.create, api.authorize, api.approve, api.rebind, run]) expect(action).not.toHaveBeenCalled();
    expect(screen.getByText(/Веб-метрики пока недоступны/)).toBeInTheDocument();
  });

  it("creates a BLOCKED intent without granting model authority and keeps the command id on retry", async () => {
    api.create.mockRejectedValueOnce(new Error("network")).mockResolvedValue(preparation());
    render(<WebsiteContentManager campaignId="campaign" />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Обновить состояние подготовки" })).toBeEnabled());
    fireEvent.click(screen.getByText("Новая подготовка статьи"));
    fireEvent.change(screen.getByLabelText("Задача подготовки"), { target: { value: "Проверьте оформление" } });
    const create = screen.getByRole("button", { name: "Создать подготовку без запуска модели" });
    fireEvent.click(create);
    await waitFor(() => expect(create).toBeEnabled());
    fireEvent.click(create);
    await screen.findByText("Подготовка создана. Платные запросы пока не разрешены.");
    expect(api.create).toHaveBeenCalledTimes(2);
    expect(api.create.mock.calls[0][1].command_id).toEqual(api.create.mock.calls[1][1].command_id);
    expect(api.create).toHaveBeenLastCalledWith("campaign", expect.objectContaining({
      source_content_version_id: "writer-v1", site_snapshot_id: "site-snapshot", brief: "Проверьте оформление",
    }));
    expect(api.authorize).not.toHaveBeenCalled(); expect(run).not.toHaveBeenCalled();
    expect(paidCheckbox()).not.toBeChecked();
  });

  it("invalidates paid consent when token bounds change and runs only on a separate command", async () => {
    const ready = preparation({ status: "READY", authorized_at: time, authorized_by: "owner", model_request_limit: 2 });
    api.authorize.mockResolvedValue(ready); api.get.mockResolvedValue({ ...ready, status: "RUNNING" }); run.mockResolvedValue({});
    await mounted();
    fireEvent.click(paidCheckbox());
    fireEvent.change(screen.getByLabelText("Выходные токены на запрос"), { target: { value: "2048" } });
    expect(paidCheckbox()).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Сохранить разрешение расходов" })).toBeDisabled();
    fireEvent.click(paidCheckbox());
    fireEvent.click(screen.getByRole("button", { name: "Сохранить разрешение расходов" }));
    const launch = await screen.findByRole("button", { name: "Запустить подготовку в пределах бюджета" });
    expect(api.authorize).toHaveBeenCalledWith("prep-1", expect.objectContaining({
      expected_input_digest: "b".repeat(64), expected_model: "configured-model", max_model_requests: 2,
      max_output_tokens: 2048, acknowledges_potential_cost: true,
    }));
    expect(run).not.toHaveBeenCalled();
    fireEvent.click(launch);
    await waitFor(() => expect(run).toHaveBeenCalledWith("task-1"));
  });

  it("does not carry paid consent into another intent with the same digest", async () => {
    await mounted([preparation(), preparation({ id: "prep-2", task_id: "task-2" })]);
    fireEvent.click(paidCheckbox());
    fireEvent.click(screen.getAllByRole("button", { name: /Ожидает разрешения расходов · Writer/ })[1]);
    expect(paidCheckbox()).not.toBeChecked();
    expect(api.authorize).not.toHaveBeenCalled();
  });

  it("binds human review to exact preparation and Studio identities, preserves source comparison", async () => {
    const current = prepared(); api.approve.mockResolvedValue({ ...current, status: "APPROVED", approved_at: time });
    await mounted([current]);
    expect(screen.getByText("Утверждённый источник Writer")).toBeInTheDocument();
    expect(screen.getByText("Точное SEO-название")).toBeInTheDocument();
    expect(reviewCheckbox()).not.toBeChecked();
    const approve = screen.getByRole("button", { name: "Согласовать точную подготовку" });
    expect(approve).toBeDisabled();
    fireEvent.click(reviewCheckbox()); fireEvent.click(approve);
    await waitFor(() => expect(api.approve).toHaveBeenCalledWith("prep-1", {
      expected_preparation_hash: "c".repeat(64), expected_studio_version_id: "studio-v1", expected_studio_hash: "d".repeat(64),
    }));
    expect(run).not.toHaveBeenCalled();
  });

  it("requires new human review for a new id even when all hashes are identical", async () => {
    await mounted([prepared(), prepared({ id: "prep-2", studio_version_id: "studio-v2" })]);
    fireEvent.click(reviewCheckbox());
    fireEvent.click(screen.getAllByRole("button", { name: /Подготовлена для рассмотрения · Writer/ })[1]);
    expect(reviewCheckbox()).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Согласовать точную подготовку" })).toBeDisabled();
  });

  it.each(["schema", "source", "metadata"] as const)("fails closed for unsupported %s while retaining raw evidence", async (kind) => {
    const value = prepared(); const raw = structuredClone(value.result!);
    if (kind === "schema") raw.schema_version = 2;
    if (kind === "source") (raw.source_ref as Record<string, unknown>).approval_id = "other-approval";
    if (kind === "metadata") ((raw.article_proposal as Record<string, unknown>).website as Record<string, unknown>).version = 2;
    await mounted([{ ...value, result: raw }]);
    expect(screen.getByRole("alert")).toHaveTextContent("Контракт результата");
    expect(screen.queryByRole("button", { name: "Согласовать точную подготовку" })).not.toBeInTheDocument();
    expect(screen.getByText("Поддержка полей и исходный результат")).toBeInTheDocument();
    expect(api.approve).not.toHaveBeenCalled();
  });

  it("blocks approval when the exact frozen source text is missing", async () => {
    await mounted([prepared({ source_snapshot: undefined })]);
    expect(screen.queryByRole("button", { name: "Согласовать точную подготовку" })).not.toBeInTheDocument();
    expect(screen.getByText(/Точный текст источника недоступен/)).toBeInTheDocument();
  });

  it("hands substantive edits to a new approved Writer version without approving or paying automatically", async () => {
    sources.mockResolvedValue([article("writer-v2"), article("foreign-version", "foreign-article")]);
    const value = prepared({ status: "SUBSTANTIVE_PROPOSED", writer_revision_task_id: "writer-task" });
    (value.result!.content_change as Record<string, unknown>).classification = "SUBSTANTIVE_PROPOSED";
    (value.result!.content_change as Record<string, unknown>).requires_writer_revision = true;
    const rebound = prepared({ id: "prep-2", parent_preparation_id: "prep-1",
      source_ref: { ...source, content_version_id: "writer-v2", version_number: 2 } });
    rebound.result!.source_ref = { ...rebound.source_ref };
    api.rebind.mockResolvedValue(rebound);
    await mounted([value]);
    expect(screen.getByRole("link", { name: "Открыть задачу доработки Writer" })).toHaveAttribute("href", "/tasks/writer-task");
    expect(screen.queryByRole("button", { name: "Согласовать точную подготовку" })).not.toBeInTheDocument();
    expect(within(screen.getByLabelText("Новая утверждённая версия Writer")).queryByRole("option", { name: /foreign-version/ })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Новая утверждённая версия Writer"), { target: { value: "writer-v2" } });
    fireEvent.click(screen.getByRole("button", { name: "Создать подготовку на новом согласованном источнике" }));
    await waitFor(() => expect(api.rebind).toHaveBeenCalledWith("prep-1", expect.objectContaining({
      new_source_content_version_id: "writer-v2", expected_preparation_hash: "c".repeat(64),
    })));
    expect(api.authorize).not.toHaveBeenCalled(); expect(api.approve).not.toHaveBeenCalled(); expect(run).not.toHaveBeenCalled();
    expect(screen.queryByRole("checkbox", { name: "Разрешаю возможные платные запросы в показанных пределах" })).not.toBeInTheDocument();
    expect(reviewCheckbox()).not.toBeChecked();
  });

  it("does not offer paid authority when the inherited project model is absent", async () => {
    await mounted([preparation({ model: null })]);
    expect(screen.getByText(/Общая модель не настроена/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Сохранить разрешение расходов" })).not.toBeInTheDocument();
  });

  it("does not carry a selected Writer revision into a different preparation", async () => {
    sources.mockResolvedValue([article("writer-v2"), article("other-v2", "other-article")]);
    const first = prepared({ status: "SUBSTANTIVE_PROPOSED" });
    const second = prepared({ id: "prep-2", status: "SUBSTANTIVE_PROPOSED", source_ref: {
      ...source, content_item_id: "other-article", content_version_id: "other-v1",
    } });
    second.result!.source_ref = { ...second.source_ref };
    for (const value of [first, second]) {
      (value.result!.content_change as Record<string, unknown>).classification = "SUBSTANTIVE_PROPOSED";
      (value.result!.content_change as Record<string, unknown>).requires_writer_revision = true;
    }
    await mounted([first, second]);
    fireEvent.change(screen.getByLabelText("Новая утверждённая версия Writer"), { target: { value: "writer-v2" } });
    expect(screen.getByRole("button", { name: "Создать подготовку на новом согласованном источнике" })).toBeEnabled();
    fireEvent.click(screen.getAllByRole("button", { name: /Требуется новая версия Writer · Writer/ })[1]);
    expect(screen.getByLabelText("Новая утверждённая версия Writer")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Создать подготовку на новом согласованном источнике" })).toBeDisabled();
    expect(api.rebind).not.toHaveBeenCalled();
  });

  it("shows a failed task after refresh without offering new run or paid authority", async () => {
    const ready = preparation({ status: "READY", authorized_at: time, authorized_by: "owner", model_request_limit: 2 });
    api.get.mockResolvedValue({ ...ready, status: "FAILED" });
    await mounted([ready]);
    fireEvent.click(screen.getByRole("button", { name: "Проверить существующую задачу" }));
    await screen.findByRole("heading", { name: "Подготовка завершилась ошибкой" });
    expect(screen.queryByRole("button", { name: "Запустить подготовку в пределах бюджета" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Сохранить разрешение расходов" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Открыть задачу подготовки" })).toHaveAttribute("href", "/tasks/task-1");
    expect(run).not.toHaveBeenCalled(); expect(api.authorize).not.toHaveBeenCalled();
  });

  it("rejects a Studio read that returns a different immutable version", async () => {
    studioVersion.mockResolvedValue({ id: "other-version", kind: "ARTICLE", snapshot_hash: "d".repeat(64) });
    await mounted([prepared()]);
    fireEvent.click(screen.getByRole("button", { name: "Открыть точную версию Studio и размещение" }));
    await screen.findByRole("alert");
    expect(screen.queryByText("Проверенная версия Studio")).not.toBeInTheDocument();
  });

  it("renders markup as text and never opens executable or credential-bearing URLs", () => {
    const unsafe = { ...metadata, blocks: [{ ...metadata.blocks[0], text: "<script>unsafe()</script>" }],
      internal_links: [{ page_id: 1, url: "javascript:alert(1)", anchor: "опасная ссылка", block_key: "intro" }],
      cta: { text: "CTA", url: "https://user:password@site.test" } };
    const view = render(<WebsiteMetadataView campaignId="campaign" title="Статья" body="Текст" metadata={unsafe} />);
    expect(view.container.querySelector("script")).toBeNull();
    expect(view.container.querySelector('a[href^="javascript:"]')).toBeNull();
    expect(view.container.querySelector('a[href*="password"]')).toBeNull();
    expect(screen.getByText("<script>unsafe()</script>")).toBeInTheDocument();
  });

  it("does not promote a result with another source version number", () => {
    const value = prepared();
    (value.result!.source_ref as Record<string, unknown>).version_number = 22;
    expect(readWebsiteResult(value)).toBeNull();
  });

  it("loads the exact website variant used by the publication worker", async () => {
    render(<WebsiteMetadataView campaignId="campaign" title="Статья" body="Текст" metadata={{ ...metadata, illustrations: [{
      asset_version_id: "visual-version", snapshot_hash: "f".repeat(64), alt: "Иллюстрация", caption: "Подпись",
      placement: "featured", after_block_key: null,
    }] }} />);
    fireEvent.click(screen.getByRole("button", { name: "Загрузить предпросмотр иллюстрации" }));
    expect(await screen.findByRole("img", { name: "Иллюстрация" })).toHaveAttribute("src", "blob:website-preview");
    expect(media).toHaveBeenCalledWith("campaign", "visual-version", "website", expect.any(AbortSignal));
    expect(screen.getByText(/Положение главной иллюстрации/)).toBeInTheDocument();
  });

  it("shows captured taxonomy names and marks unknown IDs explicitly", () => {
    render(<WebsiteMetadataView campaignId="campaign" title="Статья" body="Текст" metadata={metadata}
      catalog={{ categories: [{ id: 4, name: "Управление" }], tags: [] }} />);
    expect(screen.getByText("Управление (ID 4)")).toBeInTheDocument();
    expect(screen.getByText("ID 7 (название недоступно)")).toBeInTheDocument();
  });

  it("clears the previous media preview before a different exact image finishes loading", async () => {
    const first = { asset_version_id: "visual-first", snapshot_hash: "f".repeat(64), alt: "Первое изображение", caption: "",
      placement: "featured" as const, after_block_key: null };
    const second = { ...first, asset_version_id: "visual-second", snapshot_hash: "a".repeat(64), alt: "Второе изображение" };
    let finish!: (blob: Blob) => void;
    media.mockResolvedValueOnce(new Blob(["first"])).mockImplementationOnce(() => new Promise<Blob>((resolve) => { finish = resolve; }));
    vi.mocked(URL.createObjectURL).mockReturnValueOnce("blob:first").mockReturnValueOnce("blob:second");
    const view = render(<WebsiteMetadataView campaignId="campaign" title="Статья" body="Текст" metadata={{ ...metadata, illustrations: [first] }} />);
    fireEvent.click(screen.getByRole("button", { name: "Загрузить предпросмотр иллюстрации" }));
    expect(await screen.findByRole("img", { name: "Первое изображение" })).toHaveAttribute("src", "blob:first");
    view.rerender(<WebsiteMetadataView campaignId="campaign" title="Статья" body="Текст" metadata={{ ...metadata, illustrations: [second] }} />);
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:first");
    fireEvent.click(screen.getByRole("button", { name: "Загрузить предпросмотр иллюстрации" }));
    expect(screen.queryByRole("img", { name: "Второе изображение" })).not.toBeInTheDocument();
    await act(async () => finish(new Blob(["second"])));
    expect(await screen.findByRole("img", { name: "Второе изображение" })).toHaveAttribute("src", "blob:second");
  });

  it("places an inline illustration immediately after its selected block", () => {
    const view = render(<WebsiteMetadataView campaignId="campaign" title="Статья" body="Текст" metadata={{ ...metadata,
      blocks: [{ ...metadata.blocks[0], text: "Первый блок" }, { ...metadata.blocks[0], key: "second", text: "Второй блок" }],
      illustrations: [{ asset_version_id: "visual-version", snapshot_hash: "f".repeat(64), alt: "Alt", caption: "Между блоками",
        placement: "inline", after_block_key: "intro" }],
    }} />);
    const preview = view.container.querySelector("article")!;
    const first = screen.getByText("Первый блок"); const caption = screen.getByText("Между блоками"); const second = screen.getByText("Второй блок");
    expect(preview).toContainElement(caption);
    expect(first.compareDocumentPosition(caption) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(caption.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(media).not.toHaveBeenCalled();
  });

  it("serializes concurrent create clicks before the response arrives", async () => {
    let finish!: (value: WebsitePreparation) => void;
    api.create.mockImplementation(() => new Promise<WebsitePreparation>((resolve) => { finish = resolve; }));
    render(<WebsiteContentManager campaignId="campaign" />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Обновить состояние подготовки" })).toBeEnabled());
    fireEvent.click(screen.getByText("Новая подготовка статьи"));
    fireEvent.change(screen.getByLabelText("Задача подготовки"), { target: { value: "Оформление" } });
    const create = screen.getByRole("button", { name: "Создать подготовку без запуска модели" });
    fireEvent.click(create); fireEvent.click(create);
    expect(api.create).toHaveBeenCalledTimes(1);
    await act(async () => finish(preparation()));
  });
});
