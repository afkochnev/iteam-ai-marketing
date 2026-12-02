"use client";

import { useEffect, useRef, useState } from "react";
import { hypothesesApi, type HypothesisListItem, type HypothesisVersion } from "@/lib/hypotheses-api";

export interface HypothesisBindingChoice {versionId: string | null; pending: boolean; valid: boolean;}

function VersionPicker({campaignId, disabled, onChange}: {campaignId: string; disabled: boolean; onChange: (choice: HypothesisBindingChoice) => void}) {
  const [rows, setRows] = useState<HypothesisListItem[]>([]);
  const [selected, setSelected] = useState("");
  const [version, setVersion] = useState<HypothesisVersion | null>(null);
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const lifetime = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller;
    void Promise.resolve().then(() => hypothesesApi.list(campaignId)).then(result => {
      if (!controller.signal.aborted) {onChange({versionId: null, pending: false, valid: true}); setRows(result.items.filter(row => row.status === "ACTIVE" && row.approved_version_id));}
    }).catch(() => {if (!controller.signal.aborted) {onChange({versionId: null, pending: false, valid: true}); setNotice("Список гипотез недоступен. Сначала откройте и проверьте гипотезу в её разделе.");}})
      .finally(() => {if (!controller.signal.aborted) setLoading(false);});
    return () => {controller.abort();};
  }, [campaignId, onChange]);
  async function choose(value: string) {
    const request = ++generation.current;
    const signal = lifetime.current?.signal;
    setSelected(value); setVersion(null); setNotice("");
    if (!value) {onChange({versionId: null, pending: false, valid: true}); return;}
    onChange({versionId: null, pending: true, valid: false});
    const root = rows.find(row => row.approved_version_id === value);
    if (!root) {onChange({versionId: null, pending: false, valid: false}); return;}
    try {
      const current = await hypothesesApi.get(campaignId, root.id);
      if (signal?.aborted || request !== generation.current) return;
      const exact = current.versions.find(row => row.id === value && row.review_status === "APPROVED");
      if (current.status !== "ACTIVE" || current.approved_version_id !== value || !exact) throw new Error("Утверждённая версия изменилась.");
      setVersion(exact); onChange({versionId: exact.id, pending: false, valid: true});
    } catch {
      if (!signal?.aborted && request === generation.current) {setNotice("Выбранная версия недоступна или её согласование изменилось. Обновите список перед созданием эксперимента."); onChange({versionId: null, pending: false, valid: false});}
    }
  }
  return <section aria-label="Связь эксперимента с гипотезой">
    <label>Утверждённая версия гипотезы<select disabled={disabled || loading} value={selected} onChange={event => void choose(event.target.value)}>
      <option value="">Без связи V2 — прежний формат эксперимента</option>
      {rows.map(row => <option key={row.id} value={row.approved_version_id!}>{String(row.latest_draft_version?.snapshot.intervention ?? row.id)}</option>)}
    </select></label>
    {version && <p>Будет зафиксирована версия {version.version_number}: {String(version.snapshot.intervention ?? version.id)}. Последующие версии не изменят эту связь.</p>}
    {notice && <p>{notice}</p>}
    {!loading && !rows.length && !notice && <p>Нет активных гипотез с утверждённой версией. Подготовьте и согласуйте гипотезу отдельно.</p>}
  </section>;
}

export function HypothesisVersionPicker(props: {campaignId: string; disabled: boolean; onChange: (choice: HypothesisBindingChoice) => void}) {
  return <VersionPicker key={props.campaignId} {...props} />;
}
