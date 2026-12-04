import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WebsiteAuditPanel } from "@/components/studio/website-audit";
import type { AuditEntry, AuditObservationRef, WebsiteAudit } from "@/lib/website-audit";

const { read } = vi.hoisted(() => ({ read: vi.fn() }));
vi.mock("@/lib/website-audit", async original => ({
  ...await original<typeof import("@/lib/website-audit")>(), websiteAuditApi: { read },
}));
const id = (value: number) => `00000000-0000-4000-8000-${String(value).padStart(12, "0")}`;
const time = "2026-12-04T12:00:00Z";
function entry(name = "Статья A", index = 1): AuditEntry {
  return { entry_key: `placement:${id(index)}`, title: name, mapping_state: "MANAGED_EXACT_BRIDGE", assessment_state: "AS_OBSERVED",
    reasons: [], retained_source_review_reasons: [],
    source_ref: { content_item_id: id(10 + index), content_version_id: id(20 + index), approval_id: id(30 + index), version_number: 1, source_snapshot_hash: "a".repeat(64) },
    preparation_ref: { preparation_id: id(40 + index), preparation_hash: "b".repeat(64), studio_version_id: id(50 + index), studio_snapshot_hash: "c".repeat(64) },
    receipt_ref: { placement_id: id(index), server_target_id: "wp:target", original_version_id: id(50 + index), current_version_id: id(50 + index), current_revision_id: null, current_confirmed_at: time },
    observation_ref: { id: id(60 + index), observation_hash: "d".repeat(64), observed_at: time },
    text_sha256: "e".repeat(64), observation_age_seconds: 3600, age_review: "NOT_ASSESSED",
    links: [], links_complete: false, stored_link_limit_reached: false, can_update: false, can_restore: false };
}
function audit(overrides: Partial<WebsiteAudit> = {}): WebsiteAudit {
  return { version: 1, campaign_id: "campaign", checked_at: time, scope: "STORED_PARTIAL_AUDIT", complete_inventory: false, limit_per_source: 100,
    inventory_limit_reached: false, observation_limit_reached: false, criteria: { topics: [], max_observation_age_seconds: null }, entries: [entry()],
    duplicates: { status: "NOT_ASSESSED", comparison_scheme: "NFC_WHITESPACE_CASE_SENSITIVE_STORED_PUBLIC_TEXT_V1", field: "STORED_PUBLIC_BODY_TEXT", usable_entries: 1, groups: [] },
    topic_coverage: { status: "NOT_ASSESSED", comparison_scheme: "NFC_CASEFOLD_WHITESPACE_LITERAL_V1", field: "STORED_PUBLIC_BODY_TEXT", topics: [] },
    semantic_duplicates_status: "NOT_ASSESSED", semantic_topic_gaps_status: "NOT_ASSESSED", semantic_staleness_status: "NOT_ASSESSED",
    authenticated_metadata_freshness: "NOT_ASSESSED", current_reachability: "NOT_OBSERVED", web_metrics_status: "NOT_IMPLEMENTED", external_reads: 0, model_calls: 0, business_mutations: 0, can_update: false, can_restore: false, ...overrides };
}
async function settled() { await waitFor(() => expect(screen.getByRole("button", { name: "Применить условия и перечитать" })).toBeEnabled()); }
async function mounted() { render(<WebsiteAuditPanel campaignId="campaign" />); await settled(); }
function topicInput() { return screen.getByRole("textbox", { name: "Темы для буквального поиска (одна фраза в строке)" }); }
function ageInput() { return screen.getByRole("spinbutton", { name: "Порог возраста наблюдения, секунд (необязательно)" }); }

describe("Stored website audit", () => {
  beforeEach(() => { vi.resetAllMocks(); read.mockResolvedValue(audit()); });

  it("opens using a read without implicit topics, age threshold or mutation controls", async () => {
    await mounted();
    expect(read).toHaveBeenCalledWith("campaign", { topics: [], max_observation_age_seconds: null }, expect.any(AbortSignal));
    const region = screen.getByRole("region", { name: "Аудит сохранённых материалов сайта" });
    expect(within(region).getAllByRole("button")).toHaveLength(1);
    expect(within(region).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(region).toHaveTextContent("Выборка всегда частичная.");
    expect(region).toHaveTextContent("Смысловые повторы, полнота тем и фактическое устаревание не оценены.");
    expect(region).toHaveTextContent("Порог возраста не задан.");
  });

  it("keeps edited criteria unapplied until an explicit read and shows server-applied criteria", async () => {
    await mounted();
    fireEvent.change(topicInput(), { target: { value: "measured service\nSEO" } });
    fireEvent.change(ageInput(), { target: { value: "3600" } });
    expect(read).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Условия изменены. Примените их для нового чтения.")).toBeVisible();
    expect(screen.getByRole("region", { name: "Применённые условия аудита" })).toHaveTextContent("Буквальный поиск тем не задан.");
    read.mockResolvedValueOnce(audit({ criteria: { topics: ["measured service", "SEO"], max_observation_age_seconds: 3600 }, entries: [{ ...entry(), age_review: "WITHIN_EXPLICIT_MAX_AGE" }],
      topic_coverage: { ...audit().topic_coverage, status: "AS_OBSERVED", topics: ["measured service", "SEO"].map(phrase => ({ phrase, status: "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS", entry_keys: [], observation_refs: [] })) } }));
    fireEvent.click(screen.getByRole("button", { name: "Применить условия и перечитать" })); await settled();
    expect(read).toHaveBeenLastCalledWith("campaign", { topics: ["measured service", "SEO"], max_observation_age_seconds: 3600 }, expect.any(AbortSignal));
    expect(screen.getByRole("region", { name: "Применённые условия аудита" })).toHaveTextContent("Порог возраста наблюдения: 3600 с.");
    expect(screen.queryByText("Условия изменены. Примените их для нового чтения.")).not.toBeInTheDocument();
  });

  it("blocks invalid phrase counts, phrase sizes and noninteger ages before another request", async () => {
    await mounted();
    for (const value of ["x".repeat(201), Array(21).fill("topic").join("\n")]) {
      fireEvent.change(topicInput(), { target: { value } });
      expect(screen.getByRole("button", { name: "Применить условия и перечитать" })).toBeDisabled();
    }
    fireEvent.change(topicInput(), { target: { value: "valid" } });
    for (const value of ["0", "1.5", "31536001"]) {
      fireEvent.change(ageInput(), { target: { value } });
      expect(screen.getByRole("button", { name: "Применить условия и перечитать" })).toBeDisabled();
    }
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("renders literal phrase findings without turning partial absence into a site topic gap", async () => {
    const row = entry();
    read.mockResolvedValue(audit({ criteria: { topics: ["measured", "unobserved"], max_observation_age_seconds: null },
      topic_coverage: { ...audit().topic_coverage, status: "AS_OBSERVED", topics: [
        { phrase: "measured", status: "PHRASE_OBSERVED", entry_keys: [row.entry_key!], observation_refs: [row.observation_ref!] },
        { phrase: "unobserved", status: "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS", entry_keys: [], observation_refs: [] }] } }));
    await mounted();
    const region = screen.getByRole("region", { name: "Буквальное покрытие заданных фраз" });
    expect(region).toHaveTextContent("фраза встречена в выбранных сохранённых текстах");
    expect(region).toHaveTextContent("фраза не встречена в частичной выборке сохранённых текстов");
    expect(region).toHaveTextContent("Статья A");
  });

  it("keeps exact duplicate membership and observation provenance visible", async () => {
    const rows = [entry(), entry("Статья B", 2)];
    read.mockResolvedValue(audit({ entries: rows, duplicates: { ...audit().duplicates, status: "EXACT_TEXT_GROUPS_AS_OBSERVED", usable_entries: 2,
      groups: [{ text_sha256: "e".repeat(64), entry_keys: rows.map(row => row.entry_key!), observation_refs: rows.map(row => row.observation_ref!) }] } }));
    await mounted();
    const region = screen.getByRole("region", { name: "Точные совпадения сохранённых текстов" });
    expect(region).toHaveTextContent("Статья A"); expect(region).toHaveTextContent("Статья B");
    fireEvent.click(within(region).getByText("Источники совпадения"));
    const provenance = JSON.parse(within(region).getByText((_, element) => element?.tagName === "PRE") .textContent!);
    expect(provenance.observation_refs.map((ref: AuditObservationRef) => ref.id)).toEqual(rows.map(row => row.observation_ref!.id));
  });

  it("shows server age review without recomputing it from floored display seconds", async () => {
    read.mockResolvedValue(audit({ criteria: { topics: [], max_observation_age_seconds: 3600 }, entries: [{ ...entry(), age_review: "EXCEEDS_EXPLICIT_MAX_AGE", observation_age_seconds: 3600 }] }));
    await mounted();
    const article = screen.getByRole("article", { name: "Аудит материала: Статья A" });
    expect(article).toHaveTextContent("Возраст: 3600 с.");
    expect(article).toHaveTextContent("Возраст наблюдения превышает заданный порог.");
    expect(article).toHaveTextContent("фактическое устаревание текста не оценено");
  });

  it("keeps legacy and empty sources unknown and discloses bounded inputs", async () => {
    read.mockResolvedValueOnce(audit({ entries: [], inventory_limit_reached: true, observation_limit_reached: true, duplicates: { ...audit().duplicates, usable_entries: 0 } }));
    const first = render(<WebsiteAuditPanel campaignId="campaign" />); await settled();
    expect(screen.getByRole("note")).toHaveTextContent("Часть сохранённых источников не рассмотрена.");
    expect(screen.getByText(/Это не означает, что сайт пуст/)).toBeVisible();
    first.unmount();
    read.mockResolvedValueOnce(audit({ entries: [{ ...entry(), mapping_state: "UNVERIFIED", assessment_state: "NOT_OBSERVED", source_ref: null, preparation_ref: null, receipt_ref: null, observation_ref: null, text_sha256: null, observation_age_seconds: null }], duplicates: { ...audit().duplicates, usable_entries: 0 } }));
    await mounted();
    expect(screen.getByRole("article")).toHaveTextContent("Источник не подтверждён; аудит текста недоступен.");
  });

  it.each(["campaign", "write", "group"])("fails closed for malformed %s contract", async kind => {
    const value = audit();
    if (kind === "campaign") value.campaign_id = "other";
    if (kind === "write") (value as unknown as Record<string, unknown>).business_mutations = 1;
    if (kind === "group") value.duplicates.groups = [{ text_sha256: "e".repeat(64), entry_keys: ["missing", "missing-2"], observation_refs: [entry().observation_ref!, entry().observation_ref!] }];
    read.mockResolvedValueOnce(value); await mounted();
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось прочитать аудит сайта.");
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
  });

  it("clears old results after a failed explicit read", async () => {
    await mounted(); read.mockRejectedValueOnce(new Error("synthetic failure"));
    fireEvent.click(screen.getByRole("button", { name: "Применить условия и перечитать" })); await settled();
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось прочитать аудит сайта.");
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
  });

  it("aborts an old campaign response and resets its criteria before the new campaign read", async () => {
    let resolveOld!: (value: WebsiteAudit) => void;
    read.mockImplementationOnce(() => new Promise<WebsiteAudit>(resolve => { resolveOld = resolve; }));
    const component = render(<WebsiteAuditPanel campaignId="campaign" />);
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    const signal = read.mock.calls[0][2] as AbortSignal;
    read.mockResolvedValueOnce(audit({ campaign_id: "new", entries: [entry("Новая кампания")] }));
    component.rerender(<WebsiteAuditPanel campaignId="new" />); await settled();
    expect(signal.aborted).toBe(true);
    expect(read).toHaveBeenLastCalledWith("new", { topics: [], max_observation_age_seconds: null }, expect.any(AbortSignal));
    await act(async () => resolveOld(audit()));
    expect(screen.getByRole("article")).toHaveTextContent("Новая кампания");
    expect(screen.queryByText("Статья A")).not.toBeInTheDocument();
  });

  it("escapes remote strings and presents URLs as text without loading HTML or images", async () => {
    const value = audit({ entries: [{ ...entry('<img src="https://external.example/a">'), links: [{ state: "HTTP_NOT_FOUND_AS_OBSERVED", reason: "NOT_FOUND", url: "https://site.example.com/missing/", http_status: 404,
      source_ref: { site_snapshot_id: id(90), snapshot_hash: "f".repeat(64), page_id: 7, page_type: "posts" }, current_reachability: "NOT_OBSERVED" }] }] });
    read.mockResolvedValue(value); await mounted();
    fireEvent.click(screen.getByText("Сохранённые наблюдения ссылок"));
    const region = screen.getByRole("region", { name: "Аудит сохранённых материалов сайта" });
    expect(region.querySelector("img,script,iframe")).toBeNull();
    expect(within(region).queryByRole("link")).not.toBeInTheDocument();
    expect(region).toHaveTextContent("Ответ 404 в момент наблюдения");
    expect(region).toHaveTextContent("Текущая доступность ссылок не наблюдалась.");
  });
});
