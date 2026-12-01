import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { CampaignPerformanceFilters } from "../components/campaign-performance-filters";
import type { CampaignPerformance } from "../lib/api";

const mocks = vi.hoisted(() => ({ campaign: vi.fn(), change: vi.fn() }));
vi.mock("@/lib/api", () => ({ metricsApi: { campaign: mocks.campaign } }));
const value = { total_published: 1 } as CampaignPerformance;
beforeEach(() => { vi.clearAllMocks(); mocks.campaign.mockResolvedValue(value); });
const renderFilters = (refresh = 0) => <CampaignPerformanceFilters campaignId="campaign" refresh={refresh} onChange={mocks.change} />;

it("loads the default period then applies explicit aware dates and channel", async () => {
  render(renderFilters()); await waitFor(() => expect(mocks.change).toHaveBeenLastCalledWith(value));
  fireEvent.change(screen.getByLabelText("Публикации с (местное время)"), { target: { value: "2026-10-01T10:00" } });
  fireEvent.change(screen.getByLabelText("Публикации по (местное время)"), { target: { value: "2026-10-02T18:00" } });
  fireEvent.change(screen.getByLabelText("Канал результатов"), { target: { value: "TELEGRAM" } });
  expect(mocks.campaign).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("Применить фильтры"));
  await waitFor(() => expect(mocks.campaign).toHaveBeenLastCalledWith("campaign", new Date("2026-10-01T10:00").toISOString(), new Date("2026-10-02T18:00").toISOString(), "TELEGRAM"));
});

it("blocks reversed or missing dates", async () => {
  render(renderFilters()); await waitFor(() => expect(mocks.change).toHaveBeenLastCalledWith(value));
  fireEvent.change(screen.getByLabelText("Публикации с (местное время)"), { target: { value: "" } });
  expect(screen.getByText("Применить фильтры")).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("Начало периода");
});

it("keeps seconds in the live default and advances its end after saving new metrics", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  try {
    vi.setSystemTime(new Date("2026-12-01T12:34:30.123Z"));
    const view = render(renderFilters());
    await waitFor(() => expect(mocks.campaign).toHaveBeenCalledTimes(1));
    expect(mocks.campaign.mock.calls[0][2]).toBe("2026-12-01T12:34:30.123Z");
    vi.setSystemTime(new Date("2026-12-01T12:36:45.456Z"));
    view.rerender(renderFilters(1));
    await waitFor(() => expect(mocks.campaign).toHaveBeenCalledTimes(2));
    expect(mocks.campaign.mock.calls[1][2]).toBe("2026-12-01T12:36:45.456Z");
  } finally { vi.useRealTimers(); }
});

it("ignores a stale response after changing filters", async () => {
  let resolve!: (value: CampaignPerformance) => void;
  mocks.campaign.mockImplementationOnce(() => new Promise(r => { resolve = r; }));
  render(renderFilters());
  await waitFor(() => expect(mocks.campaign).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByLabelText("Канал результатов"), { target: { value: "VK" } });
  fireEvent.click(screen.getByText("Применить фильтры"));
  await waitFor(() => expect(mocks.change).toHaveBeenLastCalledWith(value));
  const stale = { total_published: 99 } as CampaignPerformance;
  await act(async () => resolve(stale));
  expect(mocks.change).not.toHaveBeenCalledWith(stale);
});

it("refresh retains the applied channel and surfaces API errors", async () => {
  const view = render(renderFilters());
  await waitFor(() => expect(mocks.change).toHaveBeenLastCalledWith(value));
  fireEvent.change(screen.getByLabelText("Канал результатов"), { target: { value: "VK" } });
  fireEvent.click(screen.getByText("Применить фильтры"));
  await waitFor(() => expect(mocks.campaign).toHaveBeenCalledTimes(2));
  mocks.campaign.mockRejectedValueOnce(new Error("Ошибка API"));
  view.rerender(renderFilters(1));
  expect(await screen.findByRole("alert")).toHaveTextContent("Ошибка API");
  expect(mocks.campaign.mock.calls.at(-1)?.[3]).toBe("VK");
  expect(mocks.change).toHaveBeenLastCalledWith(null);
});
