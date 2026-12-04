"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { formatDateTime } from "@/lib/campaigns";
import { INVENTORY_REASONS } from "@/lib/website-inventory";
import { readWebsiteAudit, websiteAuditApi, type AuditCriteria, type AuditEntry, type WebsiteAudit } from "@/lib/website-audit";

type Inputs = { topics: string; age: string };
const empty: Inputs = { topics: "", age: "" };
function criteria(input: Inputs): AuditCriteria | null {
  const topics = input.topics.split(/\r?\n/u).map(value => value.trim()).filter(Boolean);
  if (topics.length > 20 || topics.some(value => value.length > 200 || /[\u0000-\u001f\u007f]/u.test(value))) return null;
  if (input.age !== "" && (!/^[0-9]+$/u.test(input.age) || !Number.isSafeInteger(Number(input.age)) || Number(input.age) < 1 || Number(input.age) > 31536000)) return null;
  return { topics, max_observation_age_seconds: input.age === "" ? null : Number(input.age) };
}
const reasons: Record<string, string> = {
  EXACT_CURRENT_BRIDGE_UNVERIFIED: "Нет подтверждённой текущей связи для аудита текста.",
  MATCHING_CURRENT_OBSERVATION_NOT_OBSERVED: "Подходящее сохранённое наблюдение текущей версии не найдено.",
  OBSERVATION_TIME_INVALID: "Время сохранённого наблюдения не подтверждено.",
  OBSERVATION_TIME_IN_FUTURE: "Время наблюдения находится в будущем.",
  OBSERVATION_PREDATES_CURRENT_RECEIPT: "Наблюдение получено до текущей подтверждённой версии.",
  OBSERVATION_RECEIPT_TIME_MISMATCH: "Время подтверждённой версии не совпадает с источником наблюдения.",
  OBSERVATION_SCOPE_UNVERIFIED: "Область сохранённого наблюдения не подтверждена.",
  OBSERVATION_CONTRACT_INVALID: "Формат сохранённого наблюдения не подтверждён.",
  OBSERVATION_HASH_MISMATCH: "Контрольная сумма наблюдения не совпадает.",
  OBSERVATION_SOURCE_MISMATCH: "Сохранённое наблюдение относится к другому источнику Writer.",
  OBSERVATION_TARGET_UNVERIFIED: "Сайт или автор сохранённого наблюдения не подтверждён.",
  OBSERVATION_REQUEST_UNVERIFIED: "Точная команда исходного наблюдения не подтверждена.",
  OBSERVATION_BODY_UNVERIFIED: "Источник и контрольная сумма сохранённого текста не подтверждены.",
  OBSERVATION_REFERENCES_UNVERIFIED: "Ссылки на исходные квитанции и версию Studio не подтверждены.",
  EMPTY_STORED_PUBLIC_TEXT: "Сохранённый текст пуст; он не участвует в сравнении.",
  DUPLICATE_REMOTE_PAGE_IN_PARTIAL_INPUTS: "Эта же страница уже представлена другой квитанцией в выборке.",
};
const ageLabels = { NOT_ASSESSED: "Порог возраста не задан; оценка возраста не выполнялась.", EXCEEDS_EXPLICIT_MAX_AGE: "Возраст наблюдения превышает заданный порог.", WITHIN_EXPLICIT_MAX_AGE: "Возраст наблюдения находится в заданном пороге." };
const linkLabels = { UNVERIFIED: "Данные о проверке не подтверждены", NOT_OBSERVED: "Доступность не наблюдалась", HTTP_SUCCESS_AS_OBSERVED: "Успешный HTTP-ответ в момент наблюдения", HTTP_NOT_FOUND_AS_OBSERVED: "Ответ 404 в момент наблюдения", REDIRECT_AS_OBSERVED: "Перенаправление в момент наблюдения; переход не выполнялся", HTTP_ERROR_AS_OBSERVED: "Ошибка HTTP в момент наблюдения" };

function Entry({ entry }: { entry: AuditEntry }) {
  return <article className="card" aria-label={`Аудит материала: ${entry.title ?? "Без заголовка"}`}>
    <h3>{entry.title ?? "Без заголовка"}</h3>
    <p>{entry.mapping_state === "MANAGED_EXACT_BRIDGE" ? "Точная связь с Writer и Studio подтверждена." : "Источник не подтверждён; аудит текста недоступен."}</p>
    {entry.assessment_state === "AS_OBSERVED" && entry.observation_ref ? <>
      <p>Сохранённое наблюдение: {formatDateTime(entry.observation_ref.observed_at)}. Возраст: {entry.observation_age_seconds} с.</p>
      <p>{ageLabels[entry.age_review]} Это возраст наблюдения; фактическое устаревание текста не оценено.</p>
    </> : <p>Подходящее сохранённое наблюдение отсутствует или не подтверждено.</p>}
    {entry.reasons.length > 0 && <ul aria-label="Причины результата аудита">{entry.reasons.map((code, index) => <li key={`${code}:${index}`}>{reasons[code] ?? `Неизвестная причина: ${code}`}</li>)}</ul>}
    {entry.retained_source_review_reasons.length > 0 && <ul aria-label="Причины проверки исходной версии">{entry.retained_source_review_reasons.map((code, index) => <li key={`${code}:${index}`}>{INVENTORY_REASONS[code] ?? code}</li>)}</ul>}
    {entry.links.length > 0 && <details><summary>Сохранённые наблюдения ссылок</summary>
      <p>Текущая доступность ссылок не наблюдалась. Выборка ссылок частичная.</p>
      {entry.stored_link_limit_reached && <p role="note">Достигнут предел сохранённых ссылок.</p>}
      <ul>{entry.links.map((link, index) => <li key={index}><span style={{ overflowWrap: "anywhere" }}>{link.url ?? "Адрес не подтверждён"}</span> · {linkLabels[link.state]}{link.http_status !== null ? ` · HTTP ${link.http_status}` : ""}</li>)}</ul>
    </details>}
    <details><summary>Источники аудита и контрольные суммы</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ source: entry.source_ref, preparation: entry.preparation_ref, receipt: entry.receipt_ref, observation: entry.observation_ref, text_sha256: entry.text_sha256, links: entry.links }, null, 2)}</pre></details>
  </article>;
}

export function WebsiteAuditPanel({ campaignId }: { campaignId: string }) {
  const [form, setForm] = useState<{ campaignId: string; input: Inputs }>({ campaignId, input: empty });
  const [result, setResult] = useState<{ campaignId: string; value: WebsiteAudit; input: Inputs }>();
  const [failure, setFailure] = useState<{ campaignId: string; value: unknown }>();
  const [loading, setLoading] = useState(true);
  const request = useRef<AbortController | null>(null);
  const input = form.campaignId === campaignId ? form.input : empty;
  const parsed = criteria(input);
  const load = useCallback(async (query: AuditCriteria, submitted: Inputs) => {
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setLoading(true);
    try {
      const response = await websiteAuditApi.read(campaignId, query, controller.signal);
      if (controller.signal.aborted) return;
      const value = readWebsiteAudit(response, campaignId);
      if (!value) throw new Error("Контракт сохранённого аудита не поддерживается.");
      setResult({ campaignId, value, input: submitted }); setFailure(undefined);
    } catch (value) {
      if (!controller.signal.aborted) { setResult(undefined); setFailure({ campaignId, value }); }
    } finally { if (!controller.signal.aborted) setLoading(false); }
  }, [campaignId]);
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => { if (active) void load({ topics: [], max_observation_age_seconds: null }, empty); });
    return () => { active = false; request.current?.abort(); };
  }, [load]);
  const data = !loading && result?.campaignId === campaignId ? result.value : undefined;
  const error = failure?.campaignId === campaignId ? failure.value : undefined;
  const dirty = result?.campaignId === campaignId && (result.input.topics !== input.topics || result.input.age !== input.age);
  const title = (key: string) => data?.entries.find(row => row.entry_key === key)?.title ?? key;

  return <section className="section-block" style={{ minWidth: 0, overflowWrap: "anywhere" }} aria-label="Аудит сохранённых материалов сайта">
    <header className="section-heading"><div><h2>Проверка сохранённых материалов</h2><p>Показана часть сохранённых наблюдений. Чтение не обращается к сайту и не запускает модель.</p></div></header>
    <p>Сравнивается сохранённый текст тела статьи. Смысловые повторы, полнота тем и фактическое устаревание не оценены. Посещения и конверсии не измерены.</p>
    <form onSubmit={event => { event.preventDefault(); if (parsed && !loading) void load(parsed, { ...input }); }}>
      <fieldset disabled={loading} style={{ minWidth: 0 }}><legend>Явные условия чтения</legend>
        <label>Темы для буквального поиска (одна фраза в строке)<textarea maxLength={4019} rows={3} value={input.topics} onChange={event => setForm({ campaignId, input: { ...input, topics: event.target.value } })} /></label>
        <p>До 20 фраз по 200 символов. Проверяется буквальное вхождение без поиска синонимов и оценки смысла; фраза может встречаться внутри слова.</p>
        <label>Порог возраста наблюдения, секунд (необязательно)<input type="number" min="1" max="31536000" step="1" value={input.age} onChange={event => setForm({ campaignId, input: { ...input, age: event.target.value } })} /></label>
        <p>Пустое поле оставляет возраст без оценки. Старое наблюдение не доказывает, что текст устарел.</p>
        <button type="submit" disabled={!parsed}>Применить условия и перечитать</button>
      </fieldset>
    </form>
    {!parsed && <p role="alert">Укажите до 20 непустых фраз по 200 символов и целый порог от 1 до 31536000 секунд либо оставьте порог пустым.</p>}
    {dirty && !loading && <p role="status">Условия изменены. Примените их для нового чтения.</p>}
    {loading && <p role="status">Читаем сохранённые результаты аудита…</p>}
    {error != null && <FriendlyError error={error} fallback="Не удалось прочитать аудит сайта." />}
    {data && <>
      <p>Прочитано: {formatDateTime(data.checked_at)}. Не более {data.limit_per_source} записей каждого источника. Выборка всегда частичная.</p>
      {(data.inventory_limit_reached || data.observation_limit_reached) && <p role="note">Достигнут предел выборки. Часть сохранённых источников не рассмотрена.</p>}
      <section aria-label="Применённые условия аудита"><h3>Применённые условия</h3>
        {data.criteria.topics.length ? <ul>{data.criteria.topics.map((phrase, index) => <li key={index}>{phrase}</li>)}</ul> : <p>Буквальный поиск тем не задан.</p>}
        <p>{data.criteria.max_observation_age_seconds === null ? "Порог возраста не задан." : `Порог возраста наблюдения: ${data.criteria.max_observation_age_seconds} с.`}</p>
      </section>
      <section aria-label="Точные совпадения сохранённых текстов"><h3>Точные совпадения сохранённых текстов</h3>
        <p>При сравнении объединяются пробелы и нормализуется Unicode; регистр, пунктуация и слова сохраняются.</p>
        {data.duplicates.status === "NOT_ASSESSED" ? <p>Недостаточно подходящих сохранённых текстов для сравнения.</p> : data.duplicates.groups.length === 0 ? <p>В выбранных сохранённых текстах точных совпадений не найдено.</p> : <ul>{data.duplicates.groups.map((group, index) => <li key={index}><strong>Точное совпадение сохранённых текстов</strong><ul>{group.entry_keys.map(key => <li key={key}>{title(key)}</li>)}</ul><details><summary>Источники совпадения</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(group, null, 2)}</pre></details></li>)}</ul>}
      </section>
      <section aria-label="Буквальное покрытие заданных фраз"><h3>Буквальное покрытие заданных фраз</h3>
        {data.topic_coverage.status === "NOT_ASSESSED" && <p>Буквальное покрытие не оценено: нужны явные фразы и подходящие сохранённые тексты.</p>}
        <ul>{data.topic_coverage.topics.map((finding, index) => <li key={index}><strong>{finding.phrase}</strong>: {finding.status === "PHRASE_OBSERVED" ? "фраза встречена в выбранных сохранённых текстах" : finding.status === "NOT_ASSESSED" ? "не оценено" : "фраза не встречена в частичной выборке сохранённых текстов"}{finding.entry_keys.length > 0 && <ul>{finding.entry_keys.map(key => <li key={key}>{title(key)}</li>)}</ul>}</li>)}</ul>
      </section>
      {data.entries.length === 0 && <p>Нет доступных источников для этого чтения. Это не означает, что сайт пуст.</p>}
      {data.entries.map((entry, index) => <Entry key={entry.entry_key ?? index} entry={entry} />)}
    </>}
  </section>;
}
