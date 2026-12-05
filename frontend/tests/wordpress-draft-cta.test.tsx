import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { StudioWordPressDraftCta } from "@/components/studio/wordpress-draft-cta";
import { StudioWordPress } from "@/components/studio/wordpress";
import { ApiError } from "@/lib/api";
import type { StudioWordPressDraftCtaState } from "@/lib/studio";

const api = vi.hoisted(() => ({
  wordpressStatus: vi.fn(),
  wordpressCommand: vi.fn(),
  wordpressDraftCtaStatus: vi.fn(),
  confirmWordPressDraftCta: vi.fn(),
  reconcileWordPressDraftCta: vi.fn(),
}));
vi.mock("@/lib/studio", () => ({ studioApi: api }));

const target = { target_url: "https://blog.iteam.ru", target_author_id: "27" };
const campaignId = "campaign-115";
const versionId = "0137c45c-5d8e-4d66-9f19-228d05912ef5";
const timestamp = "2026-12-05T16:00:00Z";
const initial: StudioWordPressDraftCtaState = {
  eligible: true,
  current_revision_id: null,
  draft_post_id: 17553,
  snapshot_hash: "3".repeat(64),
  revisions: [],
};

function revision(status: "queued" | "running" | "unknown" | "failed" | "succeeded", id = "cta-command") {
  return {
    id, article_version_id: versionId, version_number: 1, title: "Стратегическая или форсайт-сессия",
    mode: "update" as const, phase: "replace" as const, status, requested_at: timestamp,
    failure_code: null, reconciliation_pending: false, reconciliation_finished_at: null,
    reconciliation_failure_code: null,
  };
}

function stateWithRevision(status: "queued" | "running" | "unknown" | "failed" | "succeeded", id = "cta-command") {
  return {
    ...initial, eligible: false,
    current_revision_id: status === "succeeded" ? id : null,
    revisions: [revision(status, id)],
  };
}

function renderCta(onPublicationBlockedChange = vi.fn()) {
  render(<StudioWordPressDraftCta campaignId={campaignId} versionId={versionId} target={target}
    disabled={false} onPublicationBlockedChange={onPublicationBlockedChange} />);
  return onPublicationBlockedChange;
}

describe("existing WordPress draft CTA repair", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.wordpressDraftCtaStatus.mockResolvedValue(initial);
  });

  it("repairs only the displayed existing post with a frozen approved snapshot and never publishes", async () => {
    api.confirmWordPressDraftCta.mockImplementation(async (_campaign, _version, confirmation) =>
      stateWithRevision("succeeded", confirmation.command_id));
    const blocked = renderCta();
    expect(await screen.findByText("Существующий черновик WordPress №17553")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "https://web.whatsapp.com/send?phone=79091585757" }))
      .toHaveAttribute("href", "https://web.whatsapp.com/send?phone=79091585757");
    expect(blocked).toHaveBeenLastCalledWith(true);
    expect(api.confirmWordPressDraftCta).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Исправить CTA в существующем черновике" }));
    expect(await screen.findByText("Ссылка CTA подтверждена в WordPress")).toBeInTheDocument();
    await waitFor(() => expect(blocked).toHaveBeenLastCalledWith(false));
    expect(api.confirmWordPressDraftCta).toHaveBeenCalledTimes(1);
    const [campaign, version, confirmation] = api.confirmWordPressDraftCta.mock.calls[0];
    expect([campaign, version]).toEqual([campaignId, versionId]);
    expect(confirmation).toEqual({
      ...target,
      command_id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/),
      expected_revision_id: null,
      expected_post_id: 17553,
      expected_snapshot_hash: initial.snapshot_hash,
    });
    expect(api.wordpressCommand).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Исправить CTA в существующем черновике" })).toBeNull();
  });

  it("reads status after an ambiguous response and preserves the command id for an explicit retry", async () => {
    api.confirmWordPressDraftCta.mockRejectedValue(new ApiError("Ответ не получен", 503));
    renderCta();
    fireEvent.click(await screen.findByRole("button", { name: "Исправить CTA в существующем черновике" }));
    await waitFor(() => expect(api.confirmWordPressDraftCta).toHaveBeenCalledTimes(1));
    const commandId = api.confirmWordPressDraftCta.mock.calls[0][2].command_id;
    await waitFor(() => expect(screen.getByRole("button", { name: "Обновить состояние ссылки CTA" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Обновить состояние ссылки CTA" }));
    await waitFor(() => expect(api.wordpressDraftCtaStatus).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "Исправить CTA в существующем черновике" })).toBeEnabled());
    expect(api.confirmWordPressDraftCta).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Исправить CTA в существующем черновике" }));
    await waitFor(() => expect(api.confirmWordPressDraftCta).toHaveBeenCalledTimes(2));
    expect(api.confirmWordPressDraftCta.mock.calls[1][2].command_id).toBe(commandId);
    expect(api.wordpressCommand).not.toHaveBeenCalled();
  });

  it("requires explicit reconciliation for UNKNOWN and keeps publication blocked", async () => {
    api.wordpressDraftCtaStatus.mockResolvedValue(stateWithRevision("unknown"));
    api.reconcileWordPressDraftCta.mockResolvedValue(stateWithRevision("succeeded"));
    const blocked = renderCta();
    fireEvent.click(await screen.findByRole("button", { name: "Сверить исправление CTA" }));
    expect(await screen.findByText("Ссылка CTA подтверждена в WordPress")).toBeInTheDocument();
    expect(api.reconcileWordPressDraftCta).toHaveBeenCalledExactlyOnceWith(campaignId, versionId, "cta-command", target);
    expect(api.confirmWordPressDraftCta).not.toHaveBeenCalled();
    expect(api.wordpressCommand).not.toHaveBeenCalled();
    await waitFor(() => expect(blocked).toHaveBeenLastCalledWith(false));
  });

  it("does not unblock an unfixed draft after a failed history entry", async () => {
    api.wordpressDraftCtaStatus.mockResolvedValue(stateWithRevision("failed"));
    const blocked = renderCta();
    expect(await screen.findByText("Исправление CTA остановлено")).toBeInTheDocument();
    expect(blocked).toHaveBeenLastCalledWith(true);
    expect(api.confirmWordPressDraftCta).not.toHaveBeenCalled();
  });

  it("does not block an unrelated draft without the approved CTA", async () => {
    api.wordpressDraftCtaStatus.mockResolvedValue({ ...initial, eligible: false });
    const blocked = renderCta();
    await waitFor(() => expect(blocked).toHaveBeenLastCalledWith(false));
    expect(screen.queryByRole("region", { name: "Ссылка CTA в черновике WordPress" })).toBeNull();
  });

  it("blocks both publish and scheduling until the existing draft repair is confirmed", async () => {
    api.wordpressStatus.mockResolvedValue({
      ...target, target_mode: "production", target_changed: false,
      operations: [{
        action: "draft", status: "succeeded", remote_id: "17553", remote_url: null, failure_code: null,
        reconciliation_pending: false, reconciliation_finished_at: null,
      }],
    });
    api.confirmWordPressDraftCta.mockResolvedValue(stateWithRevision("succeeded"));
    render(<StudioWordPress campaignId={campaignId} versionId={versionId} versionNumber={1} disabled={false} />);
    const publish = await screen.findByRole("button", { name: "Подтвердить публикацию на рабочем сайте WordPress" });
    const schedule = screen.getByRole("button", { name: "Запланировать публикацию на рабочем сайте WordPress" });
    expect(publish).toBeDisabled();
    expect(schedule).toBeDisabled();
    expect(screen.getByLabelText("Дата и время публикации")).toBeDisabled();
    fireEvent.click(await screen.findByRole("button", { name: "Исправить CTA в существующем черновике" }));
    await waitFor(() => expect(publish).toBeEnabled());
    expect(screen.getByLabelText("Дата и время публикации")).toBeEnabled();
    expect(api.wordpressCommand).not.toHaveBeenCalled();
  });
});
