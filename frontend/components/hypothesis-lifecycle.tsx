"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { hypothesesApi, type HypothesisCreateInput, type HypothesisDecisionInput, type HypothesisDecisionResult, type HypothesisDetail, type HypothesisList, type HypothesisSnapshot, type HypothesisStatus, type HypothesisVersion } from "@/lib/hypotheses-api";

export const hypothesisFields = {
  audience: "Основная аудитория и сегмент",
  problem: "Проблема или потребность",
  intervention: "Предложение и проверяемое изменение",
  causal_mechanism: "Предполагаемый причинный механизм",
  kpi: "Проверяемый KPI",
  expected_direction: "Ожидаемое направление изменения",
  expected_effect: "Ожидаемый размер эффекта",
  baseline: "Исходное значение и источник",
  target: "Целевое значение",
  measurement_window: "Окно измерения и часовой пояс",
  verification_criterion: "Критерий подтверждения",
} as const;
const arrayFields = {assumptions: "Допущения", exclusions: "Исключения", evidence_references: "Ссылки на основания"} as const;
const statusNames: Record<HypothesisStatus, string> = {DRAFT: "Черновик", ACTIVE: "Активна", PAUSED: "На паузе", CLOSED: "Закрыта", ARCHIVED: "В архиве"};
const statusActions: Record<HypothesisStatus, string> = {DRAFT: "Черновик", ACTIVE: "Активировать", PAUSED: "Приостановить", CLOSED: "Закрыть", ARCHIVED: "Архивировать"};
const reviewNames = {DRAFT: "Черновик", SUBMITTED: "На согласовании", APPROVED: "Утверждена", REJECTED: "Отклонена"};
const decisionNames: Record<HypothesisDecisionResult, string> = {SUPPORTED: "Поддержана данными", NOT_SUPPORTED: "Не поддержана данными", INCONCLUSIVE: "Недостаточно данных", SUPERSEDED: "Заменена без оценки результата"};
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const lines = (value: string) => value.split("\n").map(row => row.trim()).filter(Boolean);
const when = (value: string) => new Date(value).toLocaleString();
const completeVersion = (version: HypothesisVersion) => Object.keys(hypothesisFields).every(key => typeof version.snapshot[key] === "string" && String(version.snapshot[key]).trim());

function initialSnapshot(snapshot?: HypothesisVersion["snapshot"]): HypothesisSnapshot {
  const text = Object.fromEntries(Object.keys(hypothesisFields).map(key => [key, typeof snapshot?.[key] === "string" ? snapshot[key] : ""])) as Pick<HypothesisSnapshot, keyof typeof hypothesisFields>;
  const lists = Object.fromEntries(Object.keys(arrayFields).map(key => [key, Array.isArray(snapshot?.[key]) ? (snapshot[key] as unknown[]).map(String) : []])) as Pick<HypothesisSnapshot, keyof typeof arrayFields>;
  return {...text, ...lists};
}

export function HypothesisVersionForm({initial, sourceAnalysisId = "", onSave, onCancel, disabled = false, newVersion = false}: {
  initial?: HypothesisVersion["snapshot"]; sourceAnalysisId?: string; disabled?: boolean; newVersion?: boolean;
  onSave: (value: HypothesisCreateInput & {preserves_causal_identity?: true; change_summary?: string}) => Promise<void>; onCancel: () => void;
}) {
  const [snapshot, setSnapshot] = useState(() => initialSnapshot(initial));
  const [listText, setListText] = useState(() => Object.fromEntries(Object.keys(arrayFields).map(key => [key, initialSnapshot(initial)[key as keyof typeof arrayFields].join("\n")])) as Record<keyof typeof arrayFields, string>);
  const [sourceAnalysis, setSourceAnalysis] = useState(sourceAnalysisId);
  const [preservesIdentity, setPreservesIdentity] = useState(false);
  const [changeSummary, setChangeSummary] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const complete = Object.keys(hypothesisFields).every(key => String(snapshot[key as keyof HypothesisSnapshot]).trim());
  const validSource = !sourceAnalysis.trim() || uuid.test(sourceAnalysis.trim());
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (pending.current || disabled || !complete || !validSource || (newVersion && (!preservesIdentity || !changeSummary.trim()))) return;
    pending.current = true; setBusy(true); setError(null);
    try {
      const lists = Object.fromEntries(Object.entries(listText).map(([key, value]) => [key, lines(value)])) as Pick<HypothesisSnapshot, keyof typeof arrayFields>;
      await onSave({snapshot: {...snapshot, ...lists}, source: "operator", source_analysis_id: sourceAnalysis.trim() || null, ...(newVersion ? {preserves_causal_identity: true as const, change_summary: changeSummary} : {})});
    } catch (reason) {setError(reason);}
    finally {pending.current = false; setBusy(false);}
  }
  return <form onSubmit={submit} aria-label={newVersion ? "Новая версия гипотезы" : "Новая гипотеза"}>
    <p>{newVersion ? "Сохранение создаёт отдельную версию. Предыдущая формулировка, эксперименты и решения сохраняются." : "Для другой аудитории, вмешательства или причинного механизма создайте отдельную гипотезу."}</p>
    <fieldset disabled={disabled || busy}>
      <legend>Проверяемая формулировка</legend>
      {Object.entries(hypothesisFields).map(([key, label]) => <label key={key}>{label}<textarea required maxLength={4000} value={snapshot[key as keyof typeof hypothesisFields]} onChange={event => setSnapshot(value => ({...value, [key]: event.target.value}))} /></label>)}
      {Object.entries(arrayFields).map(([key, label]) => <label key={key}>{label} — по одной записи на строку<textarea value={listText[key as keyof typeof arrayFields]} onChange={event => setListText(value => ({...value, [key]: event.target.value}))} /></label>)}
      <label>Исходный аналитический отчёт (UUID, необязательно)<input value={sourceAnalysis} onChange={event => setSourceAnalysis(event.target.value)} /></label>
      {!validSource && <p role="alert">Укажите полный UUID аналитического отчёта.</p>}
      <p>Привязка отчёта не означает его согласование. Источники и права проверяет сервер.</p>
      {newVersion && <><label>Что уточнено в этой версии<textarea required value={changeSummary} onChange={event => setChangeSummary(event.target.value)} /></label><label><input type="checkbox" checked={preservesIdentity} onChange={event => setPreservesIdentity(event.target.checked)} />Это уточнение той же причинной идеи; основная аудитория, проблема, вмешательство и механизм сохраняются.</label></>}
      <button disabled={!complete || !validSource || (newVersion && (!preservesIdentity || !changeSummary.trim()))}>{newVersion ? "Сохранить новую версию" : "Создать гипотезу"}</button>
      <button type="button" className="secondary" onClick={onCancel}>Отмена</button>
    </fieldset>
    {Boolean(error) && <FriendlyError error={error} />}
  </form>;
}

function VersionSnapshot({version}: {version: HypothesisVersion}) {
  return <div>
    <dl>{Object.entries(hypothesisFields).map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{String(version.snapshot[key] ?? "Не указано в прежней версии")}</dd></div>)}</dl>
    {Object.entries(arrayFields).map(([key, label]) => <div key={key}><strong>{label}</strong><ul>{(Array.isArray(version.snapshot[key]) ? version.snapshot[key] as string[] : []).map((value, index) => <li key={index}>{String(value)}</li>)}</ul></div>)}
    <details><summary>Происхождение версии</summary><p>UUID: {version.id}</p><p>Создана: {when(version.created_at)} · Автор: {version.created_by}</p><p>Источник: {version.source}</p><p>Отпечаток: {version.snapshot_hash}</p>{version.supersedes_version_id && <p>Основа: {version.supersedes_version_id}</p>}</details>
  </div>;
}

function DecisionForm({detail, version, busy, onSave}: {detail: HypothesisDetail; version: HypothesisVersion; busy: boolean; onSave: (value: HypothesisDecisionInput) => Promise<void>}) {
  const [result, setResult] = useState<HypothesisDecisionResult>("INCONCLUSIVE");
  const criterion = String(version.snapshot.verification_criterion ?? "");
  const [evidence, setEvidence] = useState("");
  const [limitations, setLimitations] = useState("");
  const [experiments, setExperiments] = useState<string[]>([]);
  const [analyses, setAnalyses] = useState<string[]>([]);
  const [error, setError] = useState<unknown>(null);
  const eligible = detail.experiments.filter(row => row.hypothesis_version_id === version.id && row.status === "COMPLETED");
  const analysisSources = [...new Map(detail.source_analyses.filter(row => row.version_id === version.id).map(row => [row.id, row])).values()];
  const validDecision = Boolean(criterion.trim() && evidence.trim()) && (result !== "INCONCLUSIVE" || Boolean(limitations.trim())) && (!["SUPPORTED", "NOT_SUPPORTED"].includes(result) || experiments.length > 0);
  async function submit(event: FormEvent) {
    event.preventDefault(); if (busy || !validDecision) return;
    setError(null);
    try {await onSave({expected_revision: detail.revision, version_id: version.id, result, criterion, evidence_summary: evidence, limitations: lines(limitations), experiment_ids: experiments, source_analysis_ids: analyses}); setEvidence("");}
    catch (reason) {setError(reason);}
  }
  return <form aria-label={`Оценка версии ${version.version_number}`} onSubmit={submit}><h4>Оценить результаты версии {version.version_number}</h4>
    <p>Решение сохраняется отдельно от исходного ожидания и не применяет изменения к кампании.</p>
    <fieldset disabled={busy}>
      <label>Результат проверки<select value={result} onChange={event => setResult(event.target.value as HypothesisDecisionResult)}>{Object.entries(decisionNames).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
      <label>Проверенный критерий<textarea required readOnly value={criterion} /></label>
      <p>Критерий сохранён в этой версии до оценки. Для другого критерия создайте и согласуйте новую версию.</p>
      <label>Основания решения<textarea required value={evidence} onChange={event => setEvidence(event.target.value)} /></label>
      <label>Ограничения решения — по одной записи на строку<textarea value={limitations} onChange={event => setLimitations(event.target.value)} /></label>
      <fieldset><legend>Завершённые эксперименты этой версии</legend>{eligible.length ? eligible.map(row => <label key={row.id}><input type="checkbox" checked={experiments.includes(row.id)} onChange={event => setExperiments(value => event.target.checked ? [...value, row.id] : value.filter(id => id !== row.id))} />{row.id} · {row.result_summary ?? "Итог не описан"}</label>) : <p>Завершённых экспериментов этой версии нет. Не подменяйте отсутствие данных подтверждением.</p>}</fieldset>
      <fieldset><legend>Связанные аналитические отчёты</legend>{analysisSources.map(row => <label key={row.id}><input type="checkbox" checked={analyses.includes(row.id)} onChange={event => setAnalyses(value => event.target.checked ? [...value, row.id] : value.filter(id => id !== row.id))} />{row.id} · {row.status}</label>)}</fieldset>
      <button disabled={!validDecision}>Зафиксировать решение</button>
    </fieldset>{Boolean(error) && <FriendlyError error={error} />}
  </form>;
}

const transitions: Record<HypothesisStatus, HypothesisStatus[]> = {DRAFT: ["CLOSED", "ARCHIVED"], ACTIVE: ["PAUSED", "CLOSED", "ARCHIVED"], PAUSED: ["ACTIVE", "CLOSED", "ARCHIVED"], CLOSED: ["ARCHIVED"], ARCHIVED: []};

function HypothesisWorkspace({campaignId, sourceAnalysisId = ""}: {campaignId: string; sourceAnalysisId?: string}) {
  const [list, setList] = useState<HypothesisList | null>(null);
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<HypothesisDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [create, setCreate] = useState(Boolean(sourceAnalysisId));
  const [versionBase, setVersionBase] = useState<{version: HypothesisVersion; revision: number} | null>(null);
  const [comment, setComment] = useState("");
  const [decisionVersion, setDecisionVersion] = useState<string | null>(null);
  const [experimentId, setExperimentId] = useState("");
  const pending = useRef(false);
  const selection = useRef(0);
  const reload = useCallback(async () => {setList(await hypothesesApi.list(campaignId, offset));}, [campaignId, offset]);
  useEffect(() => {let active = true; void hypothesesApi.list(campaignId, offset).then(value => {if (active) setList(value);}).catch(reason => {if (active) setError(reason);}); return () => {active = false;};}, [campaignId, offset]);
  function changePage(next: number) {selection.current++; setList(null); setDetail(null); setError(null); setVersionBase(null); setDecisionVersion(null); setOffset(next);}
  async function select(id: string) {
    const request = ++selection.current; setDetail(null); setError(null); setVersionBase(null); setDecisionVersion(null); setComment(""); setExperimentId("");
    try {const value = await hypothesesApi.get(campaignId, id); if (request === selection.current) setDetail(value);}
    catch (reason) {if (request === selection.current) setError(reason);}
  }
  async function commit(command: () => Promise<HypothesisDetail>) {
    if (pending.current) throw new Error("Дождитесь завершения текущего действия.");
    pending.current = true; setBusy(true); setError(null);
    try {const value = await command(); setDetail(value); try {await reload();} catch (reason) {setError(reason);} return value;}
    catch (reason) {setError(reason); throw reason;}
    finally {pending.current = false; setBusy(false);}
  }
  const readOnly = !detail?.can_edit || detail.status === "ARCHIVED";
  const canFormulate = !readOnly && detail?.status !== "CLOSED";
  return <section aria-label="Жизненный цикл гипотез"><h2>Маркетинговые гипотезы</h2>
    <p>Каждая версия сохраняет исходное ожидание. Согласование, эксперименты и итоговые решения относятся к точной версии.</p>
    {Boolean(error) && <FriendlyError error={error} />}
    {!list && !error && <p role="status">Загрузка гипотез…</p>}
    {list && <>
      <button disabled={busy || !list.can_edit} onClick={() => {setCreate(true); setVersionBase(null);}}>Новая гипотеза</button>
      <button className="secondary" disabled={busy} onClick={() => void reload().catch(setError)}>Обновить список</button>
      {!list.can_edit && <p>Доступно чтение. Команды lifecycle требуют соответствующих прав в рабочем пространстве.</p>}
      {create && list.can_edit && <HypothesisVersionForm sourceAnalysisId={sourceAnalysisId} disabled={busy} onCancel={() => setCreate(false)} onSave={async value => {await commit(() => hypothesesApi.create(campaignId, value)); setCreate(false);}} />}
      {!list.items.length && <p>Гипотезы ещё не созданы.</p>}
      <ul>{list.items.map(row => <li key={row.id}><button className="secondary" disabled={busy} onClick={() => void select(row.id)}>Открыть гипотезу {String(row.latest_draft_version?.snapshot.intervention ?? row.id)}</button> · {statusNames[row.status] ?? "Историческая запись"}</li>)}</ul>
      {list.total > list.limit && <nav aria-label="Страницы гипотез"><button disabled={busy || offset === 0} onClick={() => changePage(Math.max(0, offset - list.limit))}>Предыдущие</button><span>{offset + 1}–{Math.min(offset + list.limit, list.total)} из {list.total}</span><button disabled={busy || offset + list.limit >= list.total} onClick={() => changePage(offset + list.limit)}>Следующие</button></nav>}
    </>}
    {detail && <article className="card" aria-label="Выбранная гипотеза"><h3>{String(detail.latest_draft_version?.snapshot.intervention ?? "Гипотеза")}</h3>
      <p>Состояние: {statusNames[detail.status]} · Утверждённая версия: {detail.versions.find(row => row.id === detail.approved_version_id)?.version_number ?? "нет"}</p>
      <button className="secondary" disabled={busy} onClick={() => void select(detail.id)}>Обновить историю</button>
      {canFormulate && detail.latest_draft_version && <button disabled={busy} onClick={() => {setVersionBase({version: detail.latest_draft_version!, revision: detail.revision}); setCreate(false);}}>Создать новую версию</button>}
      {versionBase && <HypothesisVersionForm key={`${versionBase.version.id}:${versionBase.revision}`} newVersion initial={versionBase.version.snapshot} disabled={busy || readOnly} onCancel={() => setVersionBase(null)} onSave={async value => {await commit(() => hypothesesApi.createVersion(campaignId, detail.id, {...value, preserves_causal_identity: true, change_summary: value.change_summary!, expected_revision: versionBase.revision, expected_version_id: versionBase.version.id})); setVersionBase(null);}} />}
      {!readOnly && <label>Комментарий к согласованию или состоянию<textarea value={comment} onChange={event => setComment(event.target.value)} /></label>}
      <section aria-label="Версии гипотезы"><h4>Версии</h4>{detail.versions.map(version => <details key={version.id} open={version.id === detail.latest_draft_version?.id}>
        <summary>Версия {version.version_number} · {reviewNames[version.review_status] ?? "Прежняя версия"}{version.id === detail.approved_version_id ? " · Текущая утверждённая" : ""}</summary>
        <VersionSnapshot version={version} />
        {!completeVersion(version) && <p>В прежней версии не заполнена проверяемая формулировка. Создайте полную новую версию перед согласованием или оценкой.</p>}
        {canFormulate && version.review_status === "DRAFT" && <button disabled={busy || !comment.trim() || !completeVersion(version)} onClick={() => void commit(() => hypothesesApi.review(campaignId, detail.id, version.version_number, "submit", detail.revision, comment)).catch(() => {})}>Отправить версию {version.version_number} на согласование</button>}
        {detail.can_approve && canFormulate && version.review_status === "SUBMITTED" && <><button disabled={busy || !comment.trim() || !completeVersion(version)} onClick={() => void commit(() => hypothesesApi.review(campaignId, detail.id, version.version_number, "approve", detail.revision, comment)).catch(() => {})}>Утвердить версию {version.version_number}</button><button className="secondary" disabled={busy || !comment.trim()} onClick={() => void commit(() => hypothesesApi.review(campaignId, detail.id, version.version_number, "reject", detail.revision, comment)).catch(() => {})}>Отклонить версию {version.version_number}</button></>}
        {detail.can_approve && !readOnly && version.review_status === "APPROVED" && <button className="secondary" disabled={busy || !completeVersion(version)} onClick={() => setDecisionVersion(version.id)}>Оценить версию {version.version_number}</button>}
      </details>)}</section>
      {detail.can_edit && detail.status !== "ARCHIVED" && <section aria-label="Состояние гипотезы"><h4>Управление состоянием</h4>{transitions[detail.status].map(status => <button className="secondary" key={status} disabled={busy || !comment.trim() || (status === "ACTIVE" && !detail.approved_version_id)} onClick={() => void commit(() => hypothesesApi.setStatus(campaignId, detail.id, detail.revision, status, comment)).catch(() => {})}>{statusActions[status]}</button>)}</section>}
      <section aria-label="Источники гипотезы"><h4>Аналитические основания</h4>{detail.source_analyses.length ? detail.source_analyses.map(row => <div key={`${row.version_id ?? "legacy"}:${row.id}`}><p><Link href={`/campaigns/${campaignId}/performance#analysis-${row.id}`}>Анализ {row.id}</Link> · Состояние при привязке: {row.status} · {row.summary}{row.version_id && <> · Для версии {detail.versions.find(version => version.id === row.version_id)?.version_number ?? row.version_id}</>}</p>{row.snapshot_hash && <details><summary>Сохранённое основание</summary><p>{row.snapshot_hash}{row.created_at ? ` · ${when(row.created_at)}` : ""}</p></details>}</div>) : <p>Аналитический отчёт не привязан.</p>}</section>
      <section aria-label="Эксперименты гипотезы"><h4>Эксперименты точных версий</h4>{detail.experiments.length ? detail.experiments.map(row => <article key={row.id}><Link href={`/campaigns/${campaignId}/performance#experiment-${row.id}`}>Эксперимент {row.id}</Link><p>Версия: {detail.versions.find(version => version.id === row.hypothesis_version_id)?.version_number ?? row.hypothesis_version_id} · {row.status}</p><p>{row.result_summary ?? "Результат ещё не получен"}</p>{row.limitations.map((value, index) => <p key={index}>{value}</p>)}</article>) : <p>Эксперименты не привязаны. При создании эксперимента выберите точную утверждённую версию; новые версии не перепривязывают старые эксперименты.</p>}</section>
      {!readOnly && detail.status === "ACTIVE" && detail.approved_version_id && <form aria-label="Привязать черновик эксперимента" onSubmit={event => {event.preventDefault(); if (!uuid.test(experimentId.trim()) || !comment.trim() || busy) return; void commit(() => hypothesesApi.linkExperiment(campaignId, detail.id, detail.revision, detail.approved_version_id!, experimentId.trim(), comment)).then(() => setExperimentId("")).catch(() => {});}}><label>UUID существующего черновика эксперимента<input value={experimentId} onChange={event => setExperimentId(event.target.value)} disabled={busy} /></label><p>Только черновик этой кампании. Сервер проверяет, что связь ещё не установлена; публикации и запуск эксперимента не изменяются.</p><button disabled={busy || !uuid.test(experimentId.trim()) || !comment.trim()}>Привязать к утверждённой версии</button></form>}
      {decisionVersion && detail.can_approve && !readOnly && completeVersion(detail.versions.find(row => row.id === decisionVersion)!) && <DecisionForm key={decisionVersion} detail={detail} version={detail.versions.find(row => row.id === decisionVersion)!} busy={busy} onSave={async value => {await commit(() => hypothesesApi.recordDecision(campaignId, detail.id, value)); setDecisionVersion(null);}} />}
      <section aria-label="Решения по гипотезе"><h4>История решений</h4>{detail.decisions.length ? detail.decisions.map(row => <article key={row.id}><p>{decisionNames[row.result]} · Версия {detail.versions.find(version => version.id === row.version_id)?.version_number ?? row.version_id} · {when(row.created_at)}</p><p>Критерий: {row.criterion}</p><p>Основания: {row.evidence_summary}</p>{row.limitations.map((value, index) => <p key={index}>{value}</p>)}<p>Эксперименты: {row.experiment_ids.join(", ") || "не указаны"}; анализы: {row.source_analysis_ids.join(", ") || "не указаны"}</p>{row.experiment_results && Object.keys(row.experiment_results).length > 0 && <details><summary>Результаты экспериментов на момент решения</summary><pre>{JSON.stringify(row.experiment_results, null, 2)}</pre></details>}</article>) : <p>Решения ещё не зафиксированы.</p>}</section>
      <section aria-label="Изменения гипотезы"><h4>История изменений</h4><ol>{detail.events.map(row => <li key={row.id}>{when(row.created_at)} · {row.event_type} · {row.comment || "Без комментария"}{row.version_id ? ` · версия ${detail.versions.find(version => version.id === row.version_id)?.version_number ?? row.version_id}` : ""}</li>)}</ol></section>
    </article>}
  </section>;
}

export function HypothesisLifecyclePanel(props: {campaignId: string; sourceAnalysisId?: string}) {
  return <HypothesisWorkspace key={`${props.campaignId}:${props.sourceAnalysisId ?? ""}`} {...props} />;
}
