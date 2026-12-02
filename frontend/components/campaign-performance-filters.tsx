"use client";

import { useEffect, useState } from "react";
import { metricsApi, type CampaignPerformance } from "@/lib/api";

const localInput = (date: Date) => new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

export function CampaignPerformanceFilters({ campaignId, refresh, onChange }: {
  campaignId: string; refresh: number; onChange: (value: CampaignPerformance | null) => void;
}) {
  const [period, setPeriod] = useState(() => {
    const now = new Date();
    return { from: localInput(new Date(now.getTime() - 180 * 86400000)), to: localInput(now), channel: "" };
  });
  const [query, setQuery] = useState<typeof period | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = Number.isFinite(Date.parse(period.from)) && Number.isFinite(Date.parse(period.to)) && Date.parse(period.from) < Date.parse(period.to);
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (!active) return undefined;
      onChange(null); setBusy(true); setError("");
      const now = new Date();
      const from = query ? new Date(query.from) : new Date(now.getTime() - 180 * 86400000);
      const to = query ? new Date(query.to) : now;
      return metricsApi.campaign(campaignId, from.toISOString(), to.toISOString(), query?.channel || undefined);
    })
      .then(value => { if (active && value) onChange(value); })
      .catch(reason => { if (active) setError(reason instanceof Error ? reason.message : "Не удалось загрузить результаты."); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [campaignId, query, refresh, onChange]);
  return <form aria-label="Фильтры результатов" onSubmit={event => { event.preventDefault(); if (valid) setQuery({ ...period }); }}>
    <label>Публикации с (местное время)<input type="datetime-local" required value={period.from} onChange={event => setPeriod({ ...period, from: event.target.value })} /></label>
    <label>Публикации по (местное время)<input type="datetime-local" required value={period.to} onChange={event => setPeriod({ ...period, to: event.target.value })} /></label>
    <label>Канал результатов<select value={period.channel} onChange={event => setPeriod({ ...period, channel: event.target.value })}><option value="">Все каналы</option><option value="VK">VK</option><option value="TELEGRAM">Telegram</option></select></label>
    <button disabled={!valid}>Применить фильтры</button>
    {!valid && <p role="alert">Начало периода должно быть раньше окончания.</p>}
    {busy && <p role="status">Загрузка результатов…</p>}{error && <p role="alert">{error}</p>}
    {!query && <p>Показаны последние 180 суток до текущего момента. Обновление включает новые наблюдения. Применение фильтров фиксирует выбранные границы.</p>}
    <p>Период ограничивает дату публикаций и время наблюдения метрик. KPI рассчитываются за собственные настроенные периоды и каналы.</p>
  </form>;
}
