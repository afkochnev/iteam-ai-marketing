import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import {
  CampaignNavigation,
  canonicalCampaignHref,
  LegacyCampaignRedirect,
} from "@/components/campaign-navigation";
import { OptimizationDashboardBlock } from "@/components/optimization-dashboard";
import { OptimizationProvenanceView } from "@/components/optimization-provenance";

const mock = vi.hoisted(() => ({
  replace: vi.fn(),
  dashboard: vi.fn(),
  provenance: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c" }),
  usePathname: () => "/campaigns/c/performance",
  useRouter: () => ({ replace: mock.replace }),
}));
vi.mock("@/lib/optimization-workspace", async (original) => ({
  ...await original<object>(),
  optimizationWorkspaceApi: { dashboard: mock.dashboard, provenance: mock.provenance },
}));

beforeEach(() => {
  vi.clearAllMocks();
  window.location.hash = "";
});

it.each([
  ["#feedback", "/performance"],
  ["#strategy", "/strategy"],
  ["#campaign-change", "/strategy#campaign-change"],
  ["#publication-plan", "/plan"],
  ["#publication-plan-p", "/plan#publication-plan-p"],
  ["#plan-item-i", "/plan#plan-item-i"],
  ["#experiment-e", "/performance#experiment-e"],
])("preserves legacy campaign link %s", (hash, target) => {
  expect(canonicalCampaignHref("c", hash)).toBe(`/campaigns/c${target}`);
});

it.each([
  ["#publications", "/publications?campaign_id=c"],
  ["#publication-p", "/publications?campaign_id=c#publication-p"],
  ["#delivery-publication-p", "/publications?campaign_id=c#publication-p"],
])("moves legacy publication link %s to the canonical publication workspace", (hash, target) => {
  expect(canonicalCampaignHref("c", hash)).toBe(target);
});

it("replaces old hash on overview without changing stored artifacts", () => {
  window.location.hash = "#feedback";
  render(<LegacyCampaignRedirect />);
  expect(mock.replace).toHaveBeenCalledWith("/campaigns/c/performance");
});

it("links to the content studio, omits duplicate publications, and highlights results", () => {
  render(<CampaignNavigation id="c" />);
  expect(screen.getAllByRole("link")).toHaveLength(10);
  expect(screen.getByRole("link", { name: "Гипотезы" })).toHaveAttribute("href", "/campaigns/c/hypotheses");
  expect(screen.getByRole("link", { name: "Студия контента" })).toHaveAttribute("href", "/campaigns/c/studio");
  expect(screen.queryByRole("link", { name: "Публикации" })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Результаты" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: "Директор" })).toHaveAttribute("href", "/campaigns/c/director");
});

it("dashboard empty state requires one business read", async () => {
  mock.dashboard.mockResolvedValue({ counts: {}, items: [] });
  render(<OptimizationDashboardBlock />);
  await screen.findByText("Новых результатов и решений по оптимизации пока нет.");
  expect(mock.dashboard).toHaveBeenCalledOnce();
  expect(screen.getByRole("heading", { name: "Результаты и оптимизация" })).toBeInTheDocument();
});

it.each([
  "campaigns_with_new_results",
  "analyses_waiting_review",
  "actions_waiting_decision",
  "actions_waiting_apply",
  "experiments_running",
])("dashboard links %s to exact performance anchor", async (category) => {
  mock.dashboard.mockResolvedValue({
    counts: { [category]: 1 },
    items: [{
      campaign_id: "c",
      campaign_name: "Business campaign",
      category,
      count: 1,
      href: "/campaigns/c/performance#specific",
      latest_at: null,
    }],
  });
  render(<OptimizationDashboardBlock />);
  const links = await screen.findAllByRole("link");
  expect(links.every((link) => link.getAttribute("href") === "/campaigns/c/performance#specific")).toBe(true);
  expect(mock.dashboard).toHaveBeenCalledOnce();
});

it("provenance opens in one click with exact links, null and zero preserved", async () => {
  mock.provenance.mockResolvedValue({
    campaign: { id: "c" },
    analysis: {
      id: "a",
      status: "ACCEPTED",
      strategy_version: 2,
      evidence_fingerprint: "abc",
      data_quality: null,
    },
    source_recommendation: { text: "Change based on observed metrics" },
    action: { reason: "Exact evidence", expected_effect: "Clarity", status: "APPLIED" },
    resolved_evidence: [{
      id: "m",
      type: "metrics_snapshot",
      title: "Measured metrics",
      details: { views: 0, clicks: null },
    }],
    downstream_artifacts: [{
      id: "p",
      type: "PUBLICATION_PLAN",
      title: "New draft plan",
      status: "DRAFT",
      href: "/campaigns/c/plan#publication-plan-p",
      details: {},
    }],
    content_versions: [],
    publications: [],
    limitations: ["Not yet published"],
  });
  render(<OptimizationProvenanceView actionId="action" />);
  fireEvent.click(screen.getByRole("button", { name: "Почему предложено?" }));
  await screen.findByText("Measured metrics");
  expect(screen.getByRole("link", { name: "New draft plan" })).toHaveAttribute("href", "/campaigns/c/plan#publication-plan-p");
  expect(screen.getByText("0")).toBeInTheDocument();
  expect(screen.getByText("Нет данных")).toBeInTheDocument();
  expect(screen.getAllByText("Ещё не создано")).toHaveLength(2);
  expect(mock.provenance).toHaveBeenCalledWith("action");
  fireEvent.click(screen.getByRole("button", { name: "Закрыть цепочку" }));
  await waitFor(() => expect(screen.queryByText("Measured metrics")).not.toBeInTheDocument());
});
