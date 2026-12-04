import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WebsiteInventoryPanel } from "@/components/studio/website-inventory";
import type { WebsiteInventory, WebsiteInventoryEntry } from "@/lib/website-inventory";

const { read } = vi.hoisted(() => ({ read: vi.fn() }));
vi.mock("@/lib/website-inventory", async (original) => ({
  ...await original<typeof import("@/lib/website-inventory")>(), websiteInventoryApi: { read },
}));

function entry(overrides: Partial<WebsiteInventoryEntry> = {}): WebsiteInventoryEntry {
  return {
    key: "legacy:7", title: "Старая статья", post_id: "7", page_type: "posts",
    canonical_url: "https://site.example.test/article", mapping_state: "UNVERIFIED",
    source_ref: null, preparation_ref: null, receipt_ref: null, catalog_ref: null,
    observation_age_seconds: null, publication_age_seconds: null, review_status: "NOT_OBSERVED",
    reasons: ["EXACT_SOURCE_BRIDGE_UNVERIFIED", "REMOTE_BODY_NOT_OBSERVED"],
    links: [], can_update: false, can_restore: false, ...overrides,
  };
}
function inventory(overrides: Partial<WebsiteInventory> = {}): WebsiteInventory {
  return {
    version: 1, campaign_id: "campaign", checked_at: "2026-12-04T12:00:00Z",
    scope: "STORED_PARTIAL_INVENTORY", complete_inventory: false, limit_per_source: 100,
    receipt_limit_reached: false, catalog_limit_reached: false, catalog_ref: null,
    reasons: [], entries: [entry()], web_metrics_status: "NOT_IMPLEMENTED",
    remote_body_status: "NOT_OBSERVED", link_reachability_status: "NOT_OBSERVED", external_reads: 0,
    ...overrides,
  };
}
async function settled() {
  await waitFor(() => expect(screen.getByRole("button", { name: "Обновить инвентаризацию" })).toBeEnabled());
}

describe("Stored website inventory", () => {
  beforeEach(() => { vi.resetAllMocks(); read.mockResolvedValue(inventory()); });

  it("shows unverified legacy evidence and provides only a read refresh action", async () => {
    render(<WebsiteInventoryPanel campaignId="campaign" />); await settled();
    const region = screen.getByRole("region", { name: "Инвентаризация материалов сайта" });
    expect(within(region).getByText("Источник не подтверждён — только чтение")).toBeVisible();
    expect(region).toHaveTextContent("Это не полный обход сайта.");
    expect(region).toHaveTextContent("Посещения, конверсии и маркетинговый эффект не измерены.");
    expect(within(region).getAllByRole("button")).toHaveLength(1);
    expect(read).toHaveBeenCalledWith("campaign", expect.any(AbortSignal));
    expect(within(region).queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("keeps exact managed provenance visible while exposing source drift and unknown links", async () => {
    read.mockResolvedValue(inventory({ entries: [entry({ title: "Связанная статья",
      mapping_state: "MANAGED_EXACT_BRIDGE", review_status: "REVIEW_REQUIRED",
      source_ref: { content_item_id: "item", content_version_id: "writer-v1", version_number: 1,
        approval_id: "approval", source_snapshot_hash: "a".repeat(64) },
      reasons: ["SOURCE_VERSION_CHANGED", "SOURCE_APPROVAL_NOT_CURRENT", "REMOTE_BODY_NOT_OBSERVED"],
      links: [{ page_id: 8, url: null, anchor: "Другая статья", catalog_state: "NOT_IN_BOUNDED_CATALOG",
        reachability: "NOT_OBSERVED", catalog_ref: null }],
    })] }));
    render(<WebsiteInventoryPanel campaignId="campaign" />); await settled();
    const article = screen.getByRole("article", { name: "Материал: Связанная статья" });
    expect(article).toHaveTextContent("Точная связь с Writer и Studio подтверждена");
    expect(article).toHaveTextContent("Текущая версия Writer отличается от версии размещения.");
    expect(article).toHaveTextContent("доступность неизвестна");
    expect(article).not.toHaveTextContent("Ссылка сломана");
    fireEvent.click(within(article).getByText("Точные источники и версии"));
    expect(article).toHaveTextContent("writer-v1");
    expect(within(article).queryByRole("button")).not.toBeInTheDocument();
  });

  it("does not claim an empty catalog proves an empty site and discloses truncation", async () => {
    read.mockResolvedValue(inventory({ entries: [], receipt_limit_reached: true,
      reasons: ["CATALOG_NOT_OBSERVED"] }));
    render(<WebsiteInventoryPanel campaignId="campaign" />); await settled();
    expect(screen.getByText(/Это не означает, что сайт пуст/)).toBeVisible();
    expect(screen.getByRole("note")).toHaveTextContent("только часть сохранённых записей");
    expect(screen.getByRole("list", { name: "Ограничения инвентаризации" })).toHaveTextContent("не найден");
  });

  it("refreshes through the same GET adapter and replaces stale success with a readable failure", async () => {
    render(<WebsiteInventoryPanel campaignId="campaign" />); await settled();
    read.mockRejectedValueOnce(new Error("Ошибка чтения"));
    fireEvent.click(screen.getByRole("button", { name: "Обновить инвентаризацию" })); await settled();
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось прочитать инвентаризацию сайта.");
  });

  it("aborts a previous campaign and never renders its late response", async () => {
    let resolveOld!: (value: WebsiteInventory) => void;
    read.mockImplementationOnce(() => new Promise<WebsiteInventory>((resolve) => { resolveOld = resolve; }));
    const mounted = render(<WebsiteInventoryPanel campaignId="campaign" />);
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    const oldSignal = read.mock.calls[0][1] as AbortSignal;
    read.mockResolvedValueOnce(inventory({ campaign_id: "new", entries: [entry({ title: "Новая кампания" })] }));
    mounted.rerender(<WebsiteInventoryPanel campaignId="new" />); await settled();
    expect(oldSignal.aborted).toBe(true);
    resolveOld(inventory());
    await waitFor(() => expect(screen.getByRole("article", { name: "Материал: Новая кампания" })).toBeVisible());
    expect(screen.queryByRole("article", { name: "Материал: Старая статья" })).not.toBeInTheDocument();
  });

  it("rejects unsupported or wrong-campaign contracts and unsafe URL schemes", async () => {
    read.mockResolvedValueOnce(inventory({ campaign_id: "other" }));
    const mounted = render(<WebsiteInventoryPanel campaignId="campaign" />); await settled();
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    mounted.unmount();
    read.mockResolvedValueOnce(inventory({ entries: [entry({ canonical_url: "javascript:alert(1)" })] }));
    render(<WebsiteInventoryPanel campaignId="campaign" />); await settled();
    expect(screen.getByRole("article")).not.toContainHTML("javascript:");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});
