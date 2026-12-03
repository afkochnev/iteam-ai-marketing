"use client";

import Link from "next/link";
import type { AnalysisClaim, FeedbackAnalysis } from "@/lib/api";

const statusLabels = {
  VERIFIED: "Расчёт подтверждён",
  REJECTED: "Утверждение отклонено",
  INSUFFICIENT_DATA: "Недостаточно данных",
};
const typeLabels = {DESCRIPTIVE: "Описательное", CORRELATION: "Корреляция", CAUSAL: "Причинный эффект"};
const metricLabels: Record<string, string> = {VIEWS: "Просмотры", IMPRESSIONS: "Показы", REACTIONS: "Реакции", LIKES: "Лайки", COMMENTS: "Комментарии", SHARES: "Репосты", CLICKS: "Клики", SUBSCRIBERS: "Подписчики", CTR: "CTR"};
const unitLabels: Record<string, string> = {COUNT: "", PERCENT: "%", RATIO: "доля", BOOLEAN: "", COMPARISON: "", COUNT_PER_PUBLICATION: "на публикацию"};
const scopeLabels: Record<string, string> = {EXACT_FROZEN_OBSERVATIONS: "Точные замороженные наблюдения", COMPLETE_KPI_PERIOD: "Полный период KPI", DESCRIPTIVE_COMPARISON_NOT_CAUSAL: "Описательное сравнение групп снимков; причинный эффект не установлен", DESCRIPTIVE_FROZEN_SNAPSHOT_COHORT_ARITHMETIC_NOT_PERIOD_EFFECT: "Арифметика замороженных групп снимков; эффект периода и сопоставимость условий не установлены", DESCRIPTIVE_LINKED_PUBLICATION_GROUP: "Наблюдения по связанным публикациям"};
const valueText = (value: string | null) => value == null ? "Нет данных" : value;
const unitText = (unit: string | null) => unit == null ? "" : unitLabels[unit] ?? unit;
const periodLabel = (period: Record<string, unknown>, index: number) => period.comparison_role === "BASELINE" ? "Базовый период" : period.comparison_role === "CURRENT" ? "Текущий период" : String(period.role ?? `Окно ${index + 1}`);

export function AnalysisProseNotice() {
  return <p role="note">Свободный текст отчёта, включая резюме, рекомендации и подписи, не проверен автоматически. Он требует проверки человеком.</p>;
}

export function ModelResponseEvidence({output}: {output: Record<string, unknown> | null | undefined}) {
  const attempts = output?.model_response_attempts;
  if (!Array.isArray(attempts) || attempts.length === 0) return null;
  return <details className="disclosure">
    <summary>Исходные ответы модели и причины проверки</summary>
    <p>Сохранённые ответы могут содержать отклонённые утверждения. Причины указаны в событиях проверки.</p>
    <pre style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: "40rem", overflowY: "auto"}}>{JSON.stringify(attempts, null, 2)}</pre>
  </details>;
}

function ClaimDetails({claim}: {claim: AnalysisClaim}) {
  return <details>
    <summary>Источники и метод расчёта</summary>
    <p>Метрика: {claim.metric ?? "не задана"} · Метод: {claim.method ?? "не задан"}</p>
    <p style={{overflowWrap: "anywhere"}}>Расчёт: <code>{claim.calculation_id}</code></p>
    <ul>{claim.source_ids.map((id) => <li key={id}><code style={{overflowWrap: "anywhere"}}>{id}</code></li>)}</ul>
    {claim.periods.length > 0 && <><p>Окна наблюдения (границы включены):</p>{claim.periods.map((period, index) => <p key={index}>{periodLabel(period, index)}: {String(period.start ?? "не задано")} — {String(period.end ?? "не задано")}{period.channel ? ` · ${String(period.channel)}` : ""}</p>)}</>}
    {claim.cohort_scope != null && <p>Область сравнения: {typeof claim.cohort_scope === "string" ? scopeLabels[claim.cohort_scope] ?? claim.cohort_scope : JSON.stringify(claim.cohort_scope)}</p>}
  </details>;
}

export function AnalysisClaims({analysis}: {analysis: FeedbackAnalysis}) {
  const verification = analysis.claim_verification;
  const supported = verification?.version === 1 && verification.scope === "STRUCTURED_CALCULATIONS_ONLY";
  return <section aria-label="Проверка утверждений">
    <h4>Проверка утверждений</h4>
    {!verification ? <p>{analysis.generated_at ? "Для этого отчёта нет сохранённой структурированной проверки чисел." : "Результат проверки чисел появится после завершения анализа."}</p> : !supported ? <p>Версия проверки не поддерживается. Утверждения требуют проверки человеком.</p> : <>
      <p>Сверяются указанные числа, замороженные source IDs и серверные расчёты. Подтверждение арифметики не доказывает причинный эффект или истинность свободного текста.</p>
      <p>Расчётов подтверждено: {verification.verified_count} · отклонено: {verification.rejected_count} · недостаточно данных: {verification.insufficient_data_count}</p>
      {verification.claims.length === 0 ? <p>Структурированные числовые утверждения не представлены.</p> : <div style={{overflowX: "auto"}}><table aria-label="Числовые утверждения и проверка">
        <thead><tr><th>Подпись модели — не проверена</th><th>Показатель сервера</th><th>Тип</th><th>Заявлено</th><th>Серверный результат</th><th>Проверка</th></tr></thead>
        <tbody>{verification.claims.map((claim) => <tr key={claim.claim_id}>
          <td>{claim.label}</td><td>{claim.metric ? metricLabels[claim.metric.toUpperCase()] ?? claim.metric : "Не задан"}</td><td>{typeLabels[claim.assertion_type]}</td>
          <td>{valueText(claim.asserted_value)}</td><td>{valueText(claim.computed_value)}{claim.computed_value != null && unitText(claim.unit) ? ` ${unitText(claim.unit)}` : ""}</td>
          <td><strong>{statusLabels[claim.status]}</strong>{claim.reasons.map((reason) => <p key={reason.code}>{reason.message}</p>)}<ClaimDetails claim={claim} /></td>
        </tr>)}</tbody>
      </table></div>}
    </>}
    {analysis.task_id && analysis.agent_run_id && <Link href={`/tasks/${analysis.task_id}`}>Открыть задачу и журнал исходных ответов</Link>}
  </section>;
}
