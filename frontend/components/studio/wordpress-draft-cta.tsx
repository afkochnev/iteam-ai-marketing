"use client";

import { useEffect, useRef, useState } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { formatDateTime } from "@/lib/campaigns";
import {
  studioApi,
  type StudioWordPressDraftCtaConfirmation,
  type StudioWordPressDraftCtaState,
  type StudioWordPressTarget,
} from "@/lib/studio";

const CTA_URL = "https://web.whatsapp.com/send?phone=79091585757";
const REFRESH = "Обновить состояние ссылки CTA";
const STATES = {
  queued: "Исправление CTA в очереди",
  running: "Исправление CTA выполняется",
  unknown: "Результат исправления CTA требует сверки",
  failed: "Исправление CTA остановлено",
  succeeded: "Ссылка CTA подтверждена в WordPress",
};

function newCommandId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

export function StudioWordPressDraftCta({
  campaignId, versionId, target, disabled, onPublicationBlockedChange,
}: {
  campaignId: string;
  versionId: string;
  target: StudioWordPressTarget;
  disabled: boolean;
  onPublicationBlockedChange: (blocked: boolean) => void;
}) {
  const [status, setStatus] = useState<StudioWordPressDraftCtaState>();
  const [loadError, setLoadError] = useState<unknown>();
  const [commandError, setCommandError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const attempt = useRef<StudioWordPressDraftCtaConfirmation | null>(null);
  const inFlight = useRef(false);
  const error = loadError ?? commandError;
  const active = status?.revisions.some((revision) =>
    revision.status === "queued" || revision.status === "running" || revision.status === "unknown",
  );
  const polling = status?.revisions.some((revision) =>
    revision.status === "queued" || revision.status === "running" || revision.reconciliation_pending,
  );
  const confirmed = status?.revisions.some((revision) =>
    revision.id === status.current_revision_id && revision.status === "succeeded",
  );
  const blocked = busy || refreshing || error != null || !status || Boolean(active)
    || Boolean(!confirmed && (status.eligible || status.revisions.length > 0));
  const writesDisabled = disabled || busy || refreshing || error != null;

  useEffect(() => onPublicationBlockedChange(blocked), [blocked, onPublicationBlockedChange]);

  useEffect(() => {
    if (disabled || busy || (!refreshing && (error != null || (status && !polling)))) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void studioApi.wordpressDraftCtaStatus(campaignId, versionId, controller.signal).then(
        (result) => {
          if (controller.signal.aborted) return;
          setStatus(result);
          setLoadError(undefined);
          setCommandError(undefined);
          setRefreshing(false);
        },
        (reason: unknown) => {
          if (controller.signal.aborted) return;
          setLoadError(reason);
          setRefreshing(false);
        },
      );
    }, status && !refreshing ? 1500 : 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [campaignId, versionId, disabled, busy, refreshing, error, status, polling]);

  async function confirm() {
    if (!status?.eligible || status.draft_post_id === null || writesDisabled || active || inFlight.current) return;
    const previous = attempt.current;
    const confirmation: StudioWordPressDraftCtaConfirmation = {
      ...target,
      command_id: previous?.expected_revision_id === status.current_revision_id
        && previous.expected_post_id === status.draft_post_id
        && previous.expected_snapshot_hash === status.snapshot_hash
        ? previous.command_id : newCommandId(),
      expected_revision_id: status.current_revision_id,
      expected_post_id: status.draft_post_id,
      expected_snapshot_hash: status.snapshot_hash,
    };
    attempt.current = confirmation;
    inFlight.current = true;
    setBusy(true);
    try {
      setStatus(await studioApi.confirmWordPressDraftCta(campaignId, versionId, confirmation));
      attempt.current = null;
    } catch (reason) {
      setCommandError(reason);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function reconcile(commandId: string) {
    if (writesDisabled || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try {
      setStatus(await studioApi.reconcileWordPressDraftCta(campaignId, versionId, commandId, target));
    } catch (reason) {
      setCommandError(reason);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  if (status && !status.eligible && status.revisions.length === 0 && error == null) return null;

  return (
    <section className="section-block" aria-label="Ссылка CTA в черновике WordPress">
      <h5>Ссылка CTA в черновике WordPress</h5>
      {!status && error == null && <p role="status">Проверяем ссылку CTA…</p>}
      {status && (
        <>
          {status.draft_post_id !== null && <p>Существующий черновик WordPress №{status.draft_post_id}</p>}
          <p>Адрес согласованной ссылки: <a href={CTA_URL} target="_blank" rel="noopener noreferrer">{CTA_URL}</a></p>
          <p>Изменится только оформление согласованного CTA. Текст и утверждение Studio сохранятся; новая запись WordPress не создаётся.</p>
          {status.eligible && !active && !confirmed && (
            <button type="button" disabled={writesDisabled} onClick={() => void confirm()}>
              Исправить CTA в существующем черновике
            </button>
          )}
          {status.revisions.length > 0 && (
            <ol aria-label="История исправления CTA">
              {status.revisions.map((revision) => (
                <li key={revision.id}>
                  <time dateTime={revision.requested_at}>{formatDateTime(revision.requested_at)}</time>
                  <p role="status">{revision.reconciliation_pending ? "Сверка исправления CTA запрошена" : STATES[revision.status]}</p>
                  {revision.status === "unknown" && (
                    <button type="button" disabled={writesDisabled || revision.reconciliation_pending}
                      onClick={() => void reconcile(revision.id)}>Сверить исправление CTA</button>
                  )}
                  {(revision.failure_code || revision.reconciliation_failure_code) && (
                    <details>
                      <summary>Технические сведения об исправлении CTA</summary>
                      {revision.failure_code && <p><code>{revision.failure_code}</code></p>}
                      {revision.reconciliation_failure_code && <p><code>{revision.reconciliation_failure_code}</code></p>}
                    </details>
                  )}
                </li>
              ))}
            </ol>
          )}
          {confirmed && <p>Перед публикацией проверьте ссылку в предпросмотре существующего черновика.</p>}
        </>
      )}
      {error != null && <FriendlyError error={error} fallback="Не удалось подтвердить состояние ссылки CTA. Обновите состояние перед следующим действием." />}
      <button type="button" className="secondary" disabled={disabled || busy || refreshing}
        aria-busy={refreshing} onClick={() => setRefreshing(true)}>{REFRESH}</button>
    </section>
  );
}
