"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { formatDateTime } from "@/lib/campaigns";
import { safeWebsiteUrl } from "@/lib/website-content";
import { INVENTORY_REASONS, websiteInventoryApi, type WebsiteInventory } from "@/lib/website-inventory";

function reason(code: string) { return INVENTORY_REASONS[code] ?? `Неизвестная причина: ${code}`; }
function age(seconds: number | null) { return seconds === null ? "не наблюдался" : `${seconds} с`; }

export function WebsiteInventoryPanel({ campaignId }: { campaignId: string }) {
  const [result, setResult] = useState<{ campaignId: string; value: WebsiteInventory }>();
  const [failure, setFailure] = useState<{ campaignId: string; value: unknown }>();
  const [loading, setLoading] = useState(true);
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setLoading(true);
    try {
      const value = await websiteInventoryApi.read(campaignId, controller.signal);
      if (controller.signal.aborted) return;
      if (value.version !== 1 || value.campaign_id !== campaignId || value.complete_inventory !== false ||
          value.scope !== "STORED_PARTIAL_INVENTORY" || !Array.isArray(value.entries)) {
        throw new Error("Контракт инвентаризации не поддерживается. Обновите страницу.");
      }
      setResult({ campaignId, value }); setFailure(undefined);
    } catch (value) {
      if (!controller.signal.aborted) { setFailure({ campaignId, value }); setResult(undefined); }
    } finally { if (!controller.signal.aborted) setLoading(false); }
  }, [campaignId]);
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => { if (active) void refresh(); });
    return () => { active = false; request.current?.abort(); };
  }, [refresh]);
  const data = result?.campaignId === campaignId ? result.value : undefined;
  const error = failure?.campaignId === campaignId ? failure.value : undefined;

  return <section className="section-block" aria-label="Инвентаризация материалов сайта">
    <header className="section-heading"><div><h2>Материалы сайта: инвентаризация</h2>
      <p>Частичная инвентаризация по сохранённым квитанциям и каталогу. Это не полный обход сайта.</p></div>
      <button type="button" className="secondary" disabled={loading} onClick={() => { void refresh(); }}>Обновить инвентаризацию</button>
    </header>
    <p>Чтение не запускает модель и не меняет страницы. Обновление и восстановление здесь пока недоступны. Посещения, конверсии и маркетинговый эффект не измерены.</p>
    {loading && <p role="status">Читаем сохранённые сведения сайта…</p>}
    {error != null && <FriendlyError error={error} fallback="Не удалось прочитать инвентаризацию сайта." />}
    {data && <>
      <p>Проверено: {formatDateTime(data.checked_at)}. Не более {data.limit_per_source} записей каждого источника.</p>
      {(data.receipt_limit_reached || data.catalog_limit_reached) && <p role="note">Достигнут предел выборки. Показана только часть сохранённых записей.</p>}
      <p>Тело страниц и доступность ссылок: не наблюдались. Веб-метрики: не реализованы.</p>
      {data.reasons.length > 0 && <ul aria-label="Ограничения инвентаризации">{data.reasons.map((code) => <li key={code}>{reason(code)}</li>)}</ul>}
      {data.entries.length === 0 && <p>Нет доступных сохранённых сведений о материалах. Это не означает, что сайт пуст.</p>}
      {data.entries.map((entry) => {
        const url = safeWebsiteUrl(entry.canonical_url);
        return <article className="card" key={entry.key} aria-label={`Материал: ${entry.title}`}>
          <h3>{entry.title}</h3>
          <p><strong>{entry.mapping_state === "MANAGED_EXACT_BRIDGE" ? "Точная связь с Writer и Studio подтверждена" : "Источник не подтверждён — только чтение"}</strong></p>
          <p>{entry.page_type === "posts" ? "Запись" : "Страница"} · WordPress ID: {entry.post_id}</p>
          {url && <p><a href={url} target="_blank" rel="noreferrer">{url}</a></p>}
          <p>Возраст наблюдения: {age(entry.observation_age_seconds)}. Возраст публикации: {age(entry.publication_age_seconds)}.</p>
          <p>{entry.review_status === "REVIEW_REQUIRED" ? "Требуется проверка человеком." : "Актуальность содержимого не наблюдалась."}</p>
          <ul aria-label="Причины состояния">{entry.reasons.map((code) => <li key={code}>{reason(code)}</li>)}</ul>
          {entry.links.length > 0 && <div><h4>Ссылки из подготовленной версии</h4>
            <ul>{entry.links.map((link, index) => <li key={index}>{link.anchor} · {link.catalog_state === "IN_STORED_CATALOG" ? "Есть в указанном сохранённом каталоге" : "Нет в частичном каталоге — доступность неизвестна"}. HTTP-доступность не наблюдалась.</li>)}</ul>
          </div>}
          <details><summary>Точные источники и версии</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ source: entry.source_ref, preparation: entry.preparation_ref, receipt: entry.receipt_ref, catalog: entry.catalog_ref }, null, 2)}</pre></details>
        </article>;
      })}
    </>}
  </section>;
}
