import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WebsiteMaintenancePanel, WebsiteObservationDetails } from "@/components/studio/website-maintenance";
import type { WebsitePreparation } from "@/lib/website-content";
import type { WebsiteInventoryEntry } from "@/lib/website-inventory";
import type { WebsiteMaintenance, WebsitePageObservation, WebsiteRevisionProposal } from "@/lib/website-maintenance";

const { api, inventory, preparations, historicalPreparation } = vi.hoisted(() => ({
  api: { list: vi.fn(), capture: vi.fn(), create: vi.fn(), approve: vi.fn(), execute: vi.fn(), cancel: vi.fn(), reconcile: vi.fn() },
  inventory: vi.fn(), preparations: vi.fn(), historicalPreparation: vi.fn(),
}));
vi.mock("@/lib/website-maintenance", async (original) => ({
  ...await original<typeof import("@/lib/website-maintenance")>(), websiteMaintenanceApi: api,
}));
vi.mock("@/lib/website-inventory", async (original) => ({
  ...await original<typeof import("@/lib/website-inventory")>(), websiteInventoryApi: { read: inventory },
}));
vi.mock("@/lib/website-content", async (original) => ({
  ...await original<typeof import("@/lib/website-content")>(), websiteContentApi: { list: preparations, get: historicalPreparation },
}));

const time = "2026-12-04T12:00:00Z";
const source = { content_item_id: "core-item", content_version_id: "core-v1", version_number: 1,
  approval_id: "source-approval", source_snapshot_hash: "f".repeat(64) };
function placement(): WebsiteInventoryEntry {
  return { key: "placement:one", title: "Текущая статья", post_id: "7", page_type: "posts",
    canonical_url: "https://site.example.com/article", mapping_state: "MANAGED_EXACT_BRIDGE", source_ref: source,
    preparation_ref: { preparation_id: "current-prep", preparation_hash: "e".repeat(64),
      studio_version_id: "studio-v1", studio_snapshot_hash: "a".repeat(64) },
    receipt_ref: { placement_id: "placement-one", server_target_id: "target", original_version_id: "studio-v1",
      current_version_id: "studio-v1", current_revision_id: null, current_confirmed_at: time },
    catalog_ref: null, observation_age_seconds: null, publication_age_seconds: null, review_status: "NOT_OBSERVED",
    reasons: [], links: [], can_update: false, can_restore: false };
}
function observation(): WebsitePageObservation {
  return { id: "observation-one", campaign_id: "campaign", placement_id: "placement-one",
    current_version_id: "studio-v1", current_revision_id: null, current_hash: "a".repeat(64), source_ref: source,
    observation_hash: "d".repeat(64), observed_at: time,
    body: { html: "<p>Старый текст</p>", text: "Старый текст", title: "Текущая статья", sha256: "e".repeat(64),
      canonical_url: "https://site.example.com/article" }, links: [], source_refs: [] };
}
function candidate(): WebsitePreparation {
  return { id: "candidate-prep", task_id: "task", root_budget_id: "budget", campaign_id: "campaign",
    source_ref: { ...source, content_version_id: "core-v2", version_number: 2 },
    site_ref: { server_target_id: "target", capability_snapshot_id: "site" }, input_digest: "d".repeat(64),
    model: null, status: "APPROVED", model_request_limit: 0, model_requests_used: 0, tool_calls_used: 0,
    budget_limits: {}, revoked_at: null, authorized_by: null, authorized_at: null, result: null,
    preparation_hash: "b".repeat(64), studio_version_id: "studio-v2", studio_snapshot_hash: "c".repeat(64),
    writer_revision_task_id: null, approved_by: "reviewer", approved_at: time, support: {}, created_at: time };
}
function proposal(overrides: Partial<WebsiteRevisionProposal> = {}): WebsiteRevisionProposal {
  return { id: "proposal-one", campaign_id: "campaign", placement_id: "placement-one", proposal_hash: "c".repeat(64),
    mode: "update", status: "PROPOSED", expected_current_version_id: "studio-v1", expected_current_revision_id: null,
    expected_current_hash: "a".repeat(64), candidate_preparation_id: "candidate-prep", candidate_preparation_hash: "b".repeat(64),
    candidate_studio_hash: "c".repeat(64), observation_id: "observation-one", observation_hash: "d".repeat(64),
    source_ref: source, candidate_source_ref: candidate().source_ref, snapshot: { target_id: "target" },
    diff: [{ field: "body", before: "Старый текст", after: "Новый утверждённый текст", unified_diff: "-Старый текст\n+Новый утверждённый текст" }],
    approved_by: null, approved_at: null, cancelled_at: null, execution_revision_id: null, created_at: time,
    execution_status: null, failure_code: null, execution_evidence: [],
    expires_at: "2100-01-01T00:00:00Z", ...overrides };
}
function maintenance(overrides: Partial<WebsiteMaintenance> = {}): WebsiteMaintenance {
  return { version: 1, campaign_id: "campaign", observations: [observation()], proposals: [proposal()],
    capabilities: { capture: true, update: true, restore: true, live_model: false },
    restore_candidate_preparation_ids: ["candidate-prep"], ...overrides };
}
let state: WebsiteMaintenance;
async function settled() {
  await waitFor(() => expect(screen.getByRole("button", { name: "Обновить состояние версий" })).toBeEnabled());
}
async function mounted() { render(<WebsiteMaintenancePanel campaignId="campaign" />); await settled(); }
function review() { return screen.getByRole("checkbox", { name: "Проверил текст, оформление, ссылки и разницу именно этой версии" }); }

describe("Scoped website maintenance", () => {
  beforeEach(() => {
    vi.resetAllMocks(); state = maintenance();
    api.list.mockImplementation(async () => state);
    inventory.mockResolvedValue({ campaign_id: "campaign", entries: [placement()] });
    preparations.mockResolvedValue([candidate()]);
    api.capture.mockResolvedValue(observation()); api.create.mockResolvedValue(proposal());
  });

  it("opens using reads only and never automatically captures, approves or executes", async () => {
    await mounted();
    for (const mutation of [api.capture, api.create, api.approve, api.execute, api.cancel, api.reconcile]) expect(mutation).not.toHaveBeenCalled();
    expect(api.list).toHaveBeenCalledWith("campaign", expect.any(AbortSignal), "placement-one");
    expect(screen.getByText(/Модель не запускается/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Согласовать эту версию" })).toBeDisabled();
    expect(review()).not.toBeChecked();
    expect(screen.queryByRole("button", { name: "Запросить обновление WordPress" })).not.toBeInTheDocument();
  });

  it("captures only the selected exact receipt and rejects an unbounded link count", async () => {
    await mounted();
    const limit = screen.getByRole("spinbutton", { name: "Максимум отдельных проверок ссылок (0–10)" });
    fireEvent.change(limit, { target: { value: "11" } });
    expect(screen.getByRole("button", { name: "Прочитать текущую страницу" })).toBeDisabled();
    fireEvent.change(limit, { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" })); await settled();
    expect(api.capture).toHaveBeenCalledWith("campaign", expect.objectContaining({ command_id: expect.any(String),
      placement_id: "placement-one", expected_current_version_id: "studio-v1", expected_current_revision_id: null,
      expected_current_hash: "a".repeat(64), link_limit: 0 }));
    expect(api.create).not.toHaveBeenCalled(); expect(api.execute).not.toHaveBeenCalled();
  });

  it("does not offer arbitrary URLs or capture for unverified legacy rows", async () => {
    inventory.mockResolvedValue({ campaign_id: "campaign", entries: [{ ...placement(), mapping_state: "UNVERIFIED", source_ref: null, preparation_ref: null }] });
    await mounted();
    expect(screen.getByRole("button", { name: "Прочитать текущую страницу" })).toBeDisabled();
    expect(screen.getByText(/Нет доступных страниц с точной связью/)).toBeVisible();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("fails closed for malformed history instead of rendering approval or execution controls", async () => {
    api.list.mockResolvedValue({ ...maintenance(), proposals: [{ ...proposal(), diff: null }] });
    await mounted();
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось выполнить действие с версией сайта.");
    expect(screen.queryByRole("button", { name: "Прочитать текущую страницу" })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(api.approve).not.toHaveBeenCalled(); expect(api.execute).not.toHaveBeenCalled();
  });

  it("creates a proposal from exact approved preparation and observation without authorizing a write", async () => {
    await mounted();
    fireEvent.click(screen.getByRole("button", { name: "Подготовить предложение с разницей" })); await settled();
    expect(api.create).toHaveBeenCalledWith("campaign", expect.objectContaining({ command_id: expect.any(String),
      placement_id: "placement-one", observation_id: "observation-one", mode: "update",
      expected_current_version_id: "studio-v1", expected_current_revision_id: null, expected_current_hash: "a".repeat(64),
      candidate_preparation_id: "candidate-prep", expected_candidate_preparation_hash: "b".repeat(64),
      expected_candidate_studio_hash: "c".repeat(64) }));
    expect(api.approve).not.toHaveBeenCalled(); expect(api.execute).not.toHaveBeenCalled();
  });

  it("requires fresh diff review and keeps exact approval separate from execution", async () => {
    api.approve.mockImplementation(async () => {
      state = maintenance({ proposals: [proposal({ status: "APPROVED", approved_by: "reviewer", approved_at: time })] });
      return state.proposals[0];
    });
    await mounted(); fireEvent.click(review());
    fireEvent.click(screen.getByRole("button", { name: "Согласовать эту версию" })); await settled();
    expect(api.approve).toHaveBeenCalledWith("proposal-one", "c".repeat(64), false);
    expect(api.execute).not.toHaveBeenCalled();
    expect(screen.getByText("Точная версия согласована. Запись в WordPress ещё не запрошена.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Запросить обновление WordPress" })); await settled();
    expect(api.execute).toHaveBeenCalledWith("proposal-one", expect.objectContaining({ command_id: expect.any(String),
      expected_proposal_hash: "c".repeat(64), expected_current_version_id: "studio-v1",
      expected_current_revision_id: null, expected_current_hash: "a".repeat(64) }));
  });

  it("requires an additional exact historical-source acknowledgement for restore", async () => {
    state = maintenance({ proposals: [proposal({ mode: "restore" })] });
    api.approve.mockResolvedValue(state.proposals[0]);
    await mounted(); fireEvent.click(review());
    const approve = screen.getByRole("button", { name: "Согласовать эту версию" });
    expect(approve).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: "Подтверждаю восстановление этой исторической версии; текущая версия Writer может отличаться" }));
    fireEvent.click(approve); await settled();
    expect(api.approve).toHaveBeenCalledWith("proposal-one", "c".repeat(64), true);
    expect(api.execute).not.toHaveBeenCalled();
  });

  it("offers a cancelled historical preparation only when the server confirms its published history", async () => {
    preparations.mockResolvedValue([{ ...candidate(), status: "CANCELLED" }]);
    await mounted();
    expect(screen.getByRole("button", { name: "Подготовить предложение с разницей" })).toBeDisabled();
    fireEvent.change(screen.getByRole("combobox", { name: "Операция" }), { target: { value: "restore" } });
    expect(screen.getByRole("combobox", { name: "Историческая опубликованная версия" })).toHaveTextContent("Отменена");
    fireEvent.click(screen.getByRole("button", { name: "Подготовить предложение с разницей" })); await settled();
    expect(api.create).toHaveBeenCalledWith("campaign", expect.objectContaining({ mode: "restore", candidate_preparation_id: "candidate-prep" }));
    expect(api.approve).not.toHaveBeenCalled(); expect(api.execute).not.toHaveBeenCalled();
    state = maintenance({ restore_candidate_preparation_ids: [] });
    fireEvent.click(screen.getByRole("button", { name: "Обновить состояние версий" })); await settled();
    expect(screen.getByRole("button", { name: "Подготовить предложение с разницей" })).toBeDisabled();
  });

  it("drops an attestation when the proposal hash changes and blocks expired or stale execution", async () => {
    await mounted(); fireEvent.click(review()); expect(review()).toBeChecked();
    state = maintenance({ proposals: [proposal({ proposal_hash: "9".repeat(64) })] });
    fireEvent.click(screen.getByRole("button", { name: "Обновить состояние версий" })); await settled();
    expect(review()).not.toBeChecked();
    state = maintenance({ proposals: [proposal({ status: "APPROVED", approved_by: "reviewer", approved_at: time,
      expected_current_hash: "8".repeat(64), expires_at: "2000-01-01T00:00:00Z" })] });
    fireEvent.click(screen.getByRole("button", { name: "Обновить состояние версий" })); await settled();
    expect(screen.getByRole("button", { name: "Запросить обновление WordPress" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Текущее размещение изменилось");
    expect(api.execute).not.toHaveBeenCalled();
  });

  it("retries capture with the same command identity and prevents duplicate in-flight submissions", async () => {
    api.capture.mockRejectedValueOnce(new Error("Неизвестный результат запроса"));
    await mounted();
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" })); await settled();
    const first = api.capture.mock.calls[0][1].command_id;
    let resolveCapture!: (value: WebsitePageObservation) => void;
    api.capture.mockImplementationOnce(() => new Promise<WebsitePageObservation>((resolve) => { resolveCapture = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" }));
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" }));
    expect(api.capture).toHaveBeenCalledTimes(2);
    expect(api.capture.mock.calls[1][1].command_id).toBe(first);
    await act(async () => resolveCapture(observation())); await settled();
  });

  it("creates a fresh observation command after a confirmed capture of the same scope", async () => {
    api.capture.mockImplementation(async () => {
      const observed = { ...observation(), id: `observation-${api.capture.mock.calls.length}`,
        observed_at: `2026-12-04T12:0${api.capture.mock.calls.length}:00Z` };
      state = maintenance({ observations: [observed, ...state.observations] });
      return observed;
    });
    await mounted();
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" })); await settled();
    const first = api.capture.mock.calls[0][1].command_id;
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" })); await settled();
    expect(api.capture).toHaveBeenCalledTimes(2);
    expect(api.capture.mock.calls[1][1].command_id).not.toBe(first);
    expect(state.observations[0].id).toBe("observation-2");
    expect(state.observations[0].observed_at).not.toBe(state.observations[1].observed_at);
  });

  it("can revoke an unknown outcome without hiding its independent execution evidence", async () => {
    state = maintenance({ proposals: [proposal({ status: "UNKNOWN", execution_revision_id: "revision-one", execution_status: "UNKNOWN" })] });
    api.cancel.mockImplementation(async () => {
      state = maintenance({ proposals: [{ ...state.proposals[0], cancelled_at: time }] });
      return state.proposals[0];
    });
    await mounted();
    fireEvent.click(screen.getByRole("button", { name: "Отменить предложение и отозвать запись" })); await settled();
    expect(api.cancel).toHaveBeenCalledWith("proposal-one", "c".repeat(64));
    expect(api.execute).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Отменить предложение и отозвать запись" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Сверить результат с WordPress" })).toBeVisible();
    expect(screen.getByText(/Состояние исполнителя WordPress: Результат записи неизвестен/)).toBeVisible();
  });

  it("loads only scoped historical preparation IDs missing from the bounded recent list", async () => {
    preparations.mockResolvedValue([]);
    historicalPreparation.mockResolvedValue({ ...candidate(), status: "SUPERSEDED" });
    await mounted();
    expect(historicalPreparation).toHaveBeenCalledWith("candidate-prep", expect.any(AbortSignal));
    fireEvent.change(screen.getByRole("combobox", { name: "Операция" }), { target: { value: "restore" } });
    expect(screen.getByRole("button", { name: "Подготовить предложение с разницей" })).toBeEnabled();
  });

  it("unknown execution offers explicit reconciliation without a replay or new execution command", async () => {
    state = maintenance({ proposals: [proposal({ status: "UNKNOWN", execution_revision_id: "revision-one", execution_status: "UNKNOWN", cancelled_at: time })] });
    api.reconcile.mockResolvedValue(state.proposals[0]);
    await mounted();
    expect(api.reconcile).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Сверить результат с WordPress" })); await settled();
    expect(api.reconcile).toHaveBeenCalledWith("proposal-one", "c".repeat(64));
    expect(api.execute).not.toHaveBeenCalled();
    expect(screen.getByText(/Состояние исполнителя WordPress: Результат записи неизвестен/)).toBeVisible();
    expect(screen.getByText(/Это не отменяет уже выполненную внешнюю запись/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Запросить обновление WordPress" })).not.toBeInTheDocument();
  });

  it("does not refresh old campaign data when an in-flight action finishes after unmount", async () => {
    let resolveCapture!: (value: WebsitePageObservation) => void;
    api.capture.mockImplementationOnce(() => new Promise<WebsitePageObservation>((resolve) => { resolveCapture = resolve; }));
    const mounted = render(<WebsiteMaintenancePanel campaignId="campaign" />); await settled();
    fireEvent.click(screen.getByRole("button", { name: "Прочитать текущую страницу" }));
    mounted.unmount();
    await act(async () => resolveCapture(observation()));
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(inventory).toHaveBeenCalledTimes(1);
  });

  it("renders remote HTML as text without executing scripts or loading media", () => {
    const observed = observation();
    observed.body.html = '<script>alert(1)</script><img src="https://external.example/a">';
    observed.body.text = '<img src="https://external.example/a">';
    render(<WebsiteObservationDetails observation={observed} />);
    fireEvent.click(screen.getByText("Прочитанный текст страницы"));
    const region = screen.getByRole("region", { name: "Сохранённое наблюдение страницы" });
    expect(region.querySelector("img,script,iframe")).toBeNull();
    expect(within(region).getByText('<img src="https://external.example/a">')).toBeVisible();
  });
});
