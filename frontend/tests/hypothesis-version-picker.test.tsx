import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { HypothesisVersionPicker, type HypothesisBindingChoice } from "@/components/hypothesis-version-picker";
import type { HypothesisDetail, HypothesisListItem } from "@/lib/hypotheses-api";

const api = vi.hoisted(() => ({list: vi.fn(), get: vi.fn()}));
vi.mock("@/lib/hypotheses-api", () => ({hypothesesApi: api}));
const row = {id: "h", status: "ACTIVE", approved_version_id: "v1", latest_draft_version: {snapshot: {intervention: "Новая вводная"}}} as HypothesisListItem;
const detail = {id: "h", status: "ACTIVE", approved_version_id: "v1", versions: [{id: "v1", version_number: 1, review_status: "APPROVED", snapshot: {intervention: "Утверждённая вводная"}}]} as HypothesisDetail;

function Host({campaignId = "c"}: {campaignId?: string}) {
  const [choice, setChoice] = useState<HypothesisBindingChoice>({versionId: null, pending: false, valid: true});
  return <><HypothesisVersionPicker campaignId={campaignId} disabled={false} onChange={setChoice} /><output aria-label="Выбранная версия">{choice.versionId ?? "legacy"}</output><button disabled={choice.pending || !choice.valid}>Создать эксперимент</button></>;
}
beforeEach(() => {vi.clearAllMocks(); api.list.mockResolvedValue({items: [row]}); api.get.mockResolvedValue(detail);});

describe("exact approved hypothesis version selection", () => {
  it("offers only active roots with approved heads", async () => {
    api.list.mockResolvedValue({items: [row, {...row, id: "paused", status: "PAUSED"}, {...row, id: "draft", status: "DRAFT", approved_version_id: null}]});
    render(<Host />);
    expect(await screen.findByRole("option", {name: "Новая вводная"})).toHaveValue("v1");
    expect(screen.getAllByRole("option")).toHaveLength(2);
    expect(screen.getByLabelText("Выбранная версия")).toHaveTextContent("legacy");
    expect(api.get).not.toHaveBeenCalled();
  });
  it("blocks creation during resolution and returns the exact approved version", async () => {
    let resolve!: (value: HypothesisDetail) => void;
    api.get.mockReturnValue(new Promise(value => {resolve = value;}));
    render(<Host />); await screen.findByRole("option", {name: "Новая вводная"});
    fireEvent.change(screen.getByLabelText("Утверждённая версия гипотезы"), {target: {value: "v1"}});
    expect(screen.getByRole("button", {name: "Создать эксперимент"})).toBeDisabled();
    await act(async () => resolve(detail));
    expect(screen.getByLabelText("Выбранная версия")).toHaveTextContent("v1");
    expect(screen.getByText(/Будет зафиксирована версия 1: Утверждённая вводная/)).toBeInTheDocument();
    expect(screen.getByRole("button", {name: "Создать эксперимент"})).toBeEnabled();
    expect(api.get).toHaveBeenCalledWith("c", "h");
  });
  it("does not silently use a different approved head or fall back to legacy", async () => {
    api.get.mockResolvedValue({...detail, approved_version_id: "v2"});
    render(<Host />); await screen.findByRole("option", {name: "Новая вводная"});
    fireEvent.change(screen.getByLabelText("Утверждённая версия гипотезы"), {target: {value: "v1"}});
    await screen.findByText(/Выбранная версия недоступна/);
    expect(screen.getByRole("button", {name: "Создать эксперимент"})).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Утверждённая версия гипотезы"), {target: {value: ""}});
    expect(screen.getByRole("button", {name: "Создать эксперимент"})).toBeEnabled();
  });
  it("does not grant a binding to a paused root", async () => {
    api.get.mockResolvedValue({...detail, status: "PAUSED"});
    render(<Host />); await screen.findByRole("option", {name: "Новая вводная"});
    fireEvent.change(screen.getByLabelText("Утверждённая версия гипотезы"), {target: {value: "v1"}});
    await screen.findByText(/Выбранная версия недоступна/);
    expect(screen.getByRole("button", {name: "Создать эксперимент"})).toBeDisabled();
  });
  it("discards a late detail response after the operator clears the selection", async () => {
    let resolve!: (value: HypothesisDetail) => void;
    api.get.mockReturnValue(new Promise(value => {resolve = value;}));
    render(<Host />); await screen.findByRole("option", {name: "Новая вводная"});
    const select = screen.getByLabelText("Утверждённая версия гипотезы");
    fireEvent.change(select, {target: {value: "v1"}}); fireEvent.change(select, {target: {value: ""}});
    await act(async () => resolve(detail));
    expect(screen.getByLabelText("Выбранная версия")).toHaveTextContent("legacy");
    expect(screen.queryByText(/Будет зафиксирована версия/)).not.toBeInTheDocument();
  });
  it("retains the explicit legacy path when optional V2 discovery is unavailable", async () => {
    api.list.mockRejectedValue(new Error("unavailable"));
    render(<Host />); await screen.findByText(/Список гипотез недоступен/);
    expect(screen.getByRole("button", {name: "Создать эксперимент"})).toBeEnabled();
    expect(screen.getByLabelText("Выбранная версия")).toHaveTextContent("legacy");
  });
  it("clears the previous campaign binding before accepting another campaign", async () => {
    const view = render(<Host />); await screen.findByRole("option", {name: "Новая вводная"});
    fireEvent.change(screen.getByLabelText("Утверждённая версия гипотезы"), {target: {value: "v1"}});
    await waitFor(() => expect(screen.getByLabelText("Выбранная версия")).toHaveTextContent("v1"));
    api.list.mockResolvedValue({items: []});
    view.rerender(<Host campaignId="other" />);
    await screen.findByText(/Нет активных гипотез/);
    expect(screen.getByLabelText("Выбранная версия")).toHaveTextContent("legacy");
    expect(api.list).toHaveBeenLastCalledWith("other");
  });
});
