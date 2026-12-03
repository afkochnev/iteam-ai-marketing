"use client";

import { useRef, useState } from "react";
import { experimentsApi, type ExperimentEvaluationCriteria, type MarketingExperiment } from "@/lib/api";
import { FriendlyError } from "@/components/friendly-error";

const outcomes = {MET: "Критерий выполнен", NOT_MET: "Критерий не выполнен", INSUFFICIENT_DATA: "Недостаточно данных"};
const reasonLabels: Record<string, string> = {
  NOT_PUBLISHED: "Публикация ещё не опубликована.",
  OUTSIDE_ENROLLMENT_WINDOW: "Публикация вне согласованного включительного окна.",
  SOURCE_CHANGED: "Точная согласованная версия контента изменилась.",
  CHANNEL_MISMATCH: "Наблюдение относится к другому каналу.",
  NO_AGE_MATCH: "Нет снимка в согласованном возрасте, полученного до установленного срока.",
  NULL_VALUE: "Неизмеренная метрика не равна нулю.",
  NUMERIC_RANGE_UNSUPPORTED: "Значение вне поддерживаемого диапазона точного расчёта.",
  MINIMUM_COUNT: "Не достигнут согласованный минимальный объём публикаций.",
  INCOMPLETE_COVERAGE: "Нужна корректная метрика каждой согласованной публикации.",
  ZERO_BASELINE: "Процентная разница при нулевом baseline не определена.",
  INVALID_METRIC_VALUE: "Счётчик метрики не может быть отрицательным.",
  INVALID_SOURCE_PLACEMENT: "Источник размещения не соответствует точной публикации, версии или каналу.",
};
const numericFields = {
  target_age_seconds: ["Возраст публикации при измерении, секунды", 1, 2592000],
  tolerance_seconds: ["Допуск измерения после указанного возраста, секунды", 0, 604800],
  min_baseline_publications: ["Минимум публикаций baseline", 1, 100],
  min_experiment_publications: ["Минимум публикаций experiment", 1, 100],
} as const;
type NumericField = keyof typeof numericFields;
const emptyFields = {target_age_seconds: "", tolerance_seconds: "", min_baseline_publications: "", min_experiment_publications: ""};

export function ExperimentEvaluation({experiment, archived, onChanged}: {experiment: MarketingExperiment; archived: boolean; onChanged: () => Promise<void>}) {
  const plans = experiment.evaluation_plans ?? [];
  const plan = plans.reduce<(typeof plans)[number] | undefined>((latest, item) => !latest || item.revision > latest.revision ? item : latest, undefined);
  const result = experiment.evaluation_result;
  const approval = experiment.evaluation_approval;
  const subject = plan?.plan_snapshot.hypothesis_subject;
  const hypothesisCriterion = subject && typeof subject === "object" && "verification_criterion" in subject && typeof subject.verification_criterion === "string" ? subject.verification_criterion : null;
  const [values, setValues] = useState(emptyFields);
  const [basis, setBasis] = useState<ExperimentEvaluationCriteria["success"]["basis"]>("ABSOLUTE_DELTA");
  const [operator, setOperator] = useState<"GTE" | "LTE">("GTE");
  const [threshold, setThreshold] = useState("");
  const [comment, setComment] = useState("");
  const planKey = plan ? `${plan.id}:${plan.plan_hash}` : null;
  const [attestedPlan, setAttestedPlan] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const pending = useRef(false);
  const draft = experiment.status === "DRAFT";
  const supported = plan?.criteria.version === 1 && plan.criteria.method === "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1";
  const supportedResult = supported && result?.version === 1 && result.method === "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1" && result.causal_effect_status === "NOT_ESTABLISHED" && Object.hasOwn(outcomes, result.outcome) && result.plan_id === plan?.id && result.plan_hash === plan.plan_hash;
  const validNumbers = (Object.entries(numericFields) as Array<[NumericField, (typeof numericFields)[NumericField]]>).every(([key, [, min, max]]) => /^\d+$/.test(values[key]) && Number.isSafeInteger(Number(values[key])) && Number(values[key]) >= min && Number(values[key]) <= max);
  const validThreshold = threshold.length <= 180 && /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/.test(threshold);
  async function mutate(operation: () => Promise<unknown>) {
    if (pending.current || archived || !draft) return;
    pending.current = true; setBusy(true); setError(null);
    try {await operation(); setAttestedPlan(null); setEditing(false); await onChanged();}
    catch (reason) {setError(reason);}
    finally {pending.current = false; setBusy(false);}
  }
  function save() {
    if (!validNumbers || !validThreshold || !comment.trim()) return;
    const criteria: ExperimentEvaluationCriteria = {
      version: 1, method: "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1",
      target_age_seconds: Number(values.target_age_seconds), tolerance_seconds: Number(values.tolerance_seconds),
      min_baseline_publications: Number(values.min_baseline_publications), min_experiment_publications: Number(values.min_experiment_publications),
      success: {basis, operator, threshold},
    };
    void mutate(() => experimentsApi.plan(experiment.id, plan?.revision ?? 0, criteria, comment.trim()));
  }
  return <section aria-label="Формальная оценка эксперимента">
    <h5>Критерии и результат оценки</h5>
    <p>Метод: среднее значение метрики на публикацию в одном канале, измеренное при одинаковом возрасте публикаций. Нужны полное покрытие обеих групп и согласованный минимальный объём.</p>
    <p>Сравнение описательное. Выполнение критерия не доказывает причинный эффект или статистическую значимость. Заданный минимум — требование владельца к объёму, а не расчёт статистической мощности.</p>
    {experiment.status === "COMPLETED" && <p><strong>Техническое наблюдение завершено.</strong> Маркетинговый результат оценивается отдельно.</p>}
    {!plan && <p>{draft ? "Перед согласованием задайте формальные критерии оценки." : "Прежний эксперимент: формальные критерии не были согласованы; результат не переоценён автоматически."}</p>}
    {plan && <div>
      <p>Версия критериев: {plan.revision} · ID: {plan.id}</p>
      <p>Хеш плана: <code>{plan.plan_hash}</code></p>
      {hypothesisCriterion && <p>Критерий согласованной версии гипотезы: {hypothesisCriterion}</p>}
      {supported ? <>
        <p>Возраст измерения: {plan.criteria.target_age_seconds} с · допуск: {plan.criteria.tolerance_seconds} с.</p>
        <p>Минимум публикаций: baseline {plan.criteria.min_baseline_publications}, experiment {plan.criteria.min_experiment_publications}. Покрытие: 100% каждой группы.</p>
        <p>Критерий: {plan.criteria.success.basis === "PERCENT_DELTA" ? "Процентная разница средних" : "Абсолютная разница средних"} {plan.criteria.success.operator === "GTE" ? "≥" : "≤"} {plan.criteria.success.threshold}{plan.criteria.success.basis === "PERCENT_DELTA" ? "%" : ""}.</p>
      </> : <p role="alert">Версия метода не поддерживается этим интерфейсом. Согласование недоступно.</p>}
      <details><summary>Замороженный план и история версий</summary><pre>{JSON.stringify(plans, null, 2)}</pre></details>
    </div>}
    {approval && <div><p>Критерии зафиксированы при согласовании: {new Date(approval.approved_at).toLocaleString()} · пользователь {approval.approved_by}.</p><p>Завершение измерения после: {new Date(approval.measurement_deadline).toLocaleString()}.</p><p>После согласования критерии и baseline не изменяются.</p><details><summary>Зафиксированные данные baseline</summary><pre>{JSON.stringify(approval.baseline_evidence, null, 2)}</pre></details></div>}
    {result && !supportedResult && <div><p role="alert">Контракт результата не поддерживается или не соответствует замороженному плану. Автоматическая интерпретация недоступна.</p><details><summary>Исходный результат без интерпретации</summary><pre>{JSON.stringify(result, null, 2)}</pre></details></div>}
    {result && supportedResult ? <div aria-label="Результат формальной оценки">
      <p><strong>{outcomes[result.outcome]}</strong></p>
      <table><thead><tr><th>Группа</th><th>Измерено / включено</th><th>Среднее на публикацию</th></tr></thead><tbody>{(["BASELINE", "EXPERIMENT"] as const).map(role => <tr key={role}><th>{role === "BASELINE" ? "Baseline" : "Experiment"}</th><td>{result.groups[role].measured_count} / {result.groups[role].eligible_count}</td><td>{result.groups[role].mean ?? "Нет данных"}</td></tr>)}</tbody></table>
      <p>Абсолютная разница: {result.absolute_delta ?? "Нет данных"} · процентная разница: {result.percent_delta === null ? "Не определена" : `${result.percent_delta}%`}.</p>
      {result.outcome === "INSUFFICIENT_DATA" && <p>Средние и разницы относятся только к доступным измерениям и не используются для вывода об успехе.</p>}
      <p>Причинный эффект не установлен.</p>
      {result.reasons.length > 0 && <ul aria-label="Причины результата">{result.reasons.map((reason, index) => <li key={index}>{reasonLabels[reason.code] ?? reason.message} <code>{reason.code}</code>{reason.publication_id && <> · публикация {reason.publication_id}</>}</li>)}</ul>}
      <details><summary>Источники и воспроизводимый расчёт</summary><p>Данные: <code>{result.input_digest}</code> · результат: <code>{result.result_digest}</code></p><pre>{JSON.stringify(result, null, 2)}</pre></details>
    </div> : !result && plan && <p>Формальный результат ещё не рассчитан.</p>}
    {draft && (!plan || editing) && <fieldset disabled={busy || archived} aria-label="Новая версия критериев">
      <legend>{plan ? "Новая версия критериев до согласования" : "Критерии оценки"}</legend>
      <p>Baseline должен завершить измерение до согласования. Согласуйте план до начала experiment. Окна должны иметь равную длительность, не пересекаться; публикации — один канал.</p>
      {(Object.entries(numericFields) as Array<[NumericField, (typeof numericFields)[NumericField]]>).map(([key, [label, min, max]]) => <label key={key}>{label}<input type="number" required min={min} max={max} step="1" value={values[key]} onChange={event => setValues(current => ({...current, [key]: event.target.value}))} /></label>)}
      <label>Основа критерия<select value={basis} onChange={event => setBasis(event.target.value as typeof basis)}><option value="ABSOLUTE_DELTA">Абсолютная разница средних</option><option value="PERCENT_DELTA">Процентная разница средних</option></select></label>
      <label>Условие<select value={operator} onChange={event => setOperator(event.target.value as typeof operator)}><option value="GTE">Не меньше (≥)</option><option value="LTE">Не больше (≤)</option></select></label>
      <label>Порог результата<input type="text" inputMode="decimal" required maxLength={180} value={threshold} onChange={event => setThreshold(event.target.value)} /></label>
      <p>Процентная разница при нулевом baseline не определена. Отсутствующая метрика не равна нулю.</p>
      <label>Обоснование критериев<textarea required maxLength={2000} value={comment} onChange={event => setComment(event.target.value)} /></label>
      <button disabled={busy || archived || !validNumbers || !validThreshold || !comment.trim()} onClick={save}>Сохранить версию критериев</button>
    </fieldset>}
    {draft && plan && !editing && <button className="secondary" disabled={busy || archived} onClick={() => setEditing(true)}>Подготовить новую версию критериев</button>}
    {draft && <div>
      <label><input type="checkbox" disabled={busy || archived || !supported || editing} checked={Boolean(plan && attestedPlan === planKey)} onChange={event => setAttestedPlan(event.target.checked ? planKey : null)} />Подтверждаю соответствие выбранных критериев цели эксперимента и согласованной версии гипотезы, если она привязана. Фиксирую план и baseline.</label>
      <button disabled={busy || archived || !supported || editing || attestedPlan !== planKey} onClick={() => {if (plan && supported && attestedPlan === planKey) void mutate(() => experimentsApi.approve(experiment.id, {expected_plan_id: plan.id, expected_plan_hash: plan.plan_hash, attests_hypothesis_criterion: true}));}}>Утвердить эксперимент</button>
    </div>}
    {Boolean(error) && <FriendlyError error={error} />}
  </section>;
}
