"use client";

import type { FeedbackAnalysis, ReanalysisRequest } from "@/lib/api";
import Link from "next/link";
import { useState } from "react";
import { formatDateTime } from "@/lib/campaigns";
import { AnalysisClaims } from "@/components/analysis-claims";

const freshnessLabels = {CURRENT: "Актуален", CONTEXT_CHANGED: "Контекст изменился", NEW_EVIDENCE: "Появились новые данные", UNKNOWN: "Актуальность неизвестна"};

export function PerformanceAnalysisDetails({analysis, archived, retry, reanalyze}: {analysis: FeedbackAnalysis; archived: boolean; retry: () => void; reanalyze?: (payload: ReanalysisRequest) => Promise<void>}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [authorizeModel, setAuthorizeModel] = useState(false);
  const freshness = analysis.freshness;
  const current = freshness?.status === "CURRENT";
  const awaitingConsent = Boolean(analysis.parent_analysis_id && analysis.task_id && !analysis.generated_at && (analysis.model_request_limit == null || analysis.model_request_limit === 0));
  async function requestReanalysis() {
    if (!reanalyze || !freshness?.current_context_digest || !freshness.current_evidence_fingerprint || busy) return;
    setBusy(true); setError("");
    try { await reanalyze({confirm_reanalysis: true, expected_context_digest: freshness.current_context_digest, expected_evidence_fingerprint: freshness.current_evidence_fingerprint, authorize_model_requests: authorizeModel, ...(authorizeModel ? {max_model_requests: 2 as const} : {})}); setConfirming(false); setAuthorizeModel(false); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Не удалось подготовить новый анализ."); }
    finally { setBusy(false); }
  }
  const quality = analysis.input_snapshot.data_quality as {published_publication_count?: number; publications_with_metrics?: number; human_feedback_count?: number; raw_metric_coverage?: Record<string, number>} | undefined;
  const metrics = (analysis.input_snapshot.publication_metrics_snapshot_ids ?? analysis.input_snapshot.metrics_snapshot_ids) as string[] | undefined;
  const feedback = (analysis.input_snapshot.marketing_feedback_ids ?? analysis.input_snapshot.feedback_ids) as string[] | undefined;
  return <>
    <div role="status" aria-label="Актуальность отчёта">
      <strong>{freshnessLabels[freshness?.status ?? "UNKNOWN"]}</strong>
      {!freshness && <p>Для исторического отчёта нет сравнимой версии контекста.</p>}
      {freshness?.reasons.map((reason) => <p key={reason.code}>{reason.message}</p>)}
      {freshness && <p>Проверено: {formatDateTime(freshness.checked_at)}</p>}
      <p style={{overflowWrap: "anywhere"}}>Context digest: {analysis.analysis_context_digest ?? "не сохранён"}</p>
      {analysis.parent_analysis_id && <p>Предыдущая интерпретация: <a href={`#analysis-${analysis.parent_analysis_id}`}>{analysis.parent_analysis_id}</a></p>}
      {!current && <p>Сохранённые выводы и прежнее согласование относятся к исходному снимку. Перед применением требуется новая интерпретация.</p>}
      {analysis.parent_analysis_id && <p>Лимит запросов модели: {analysis.model_requests_used ?? 0} / {analysis.model_request_limit ?? 0}. {awaitingConsent ? "Выполнение заблокировано до согласия инициатора на расходы." : ""}</p>}
      {(!current || awaitingConsent) && !archived && reanalyze && freshness?.current_context_digest && <>
        {!awaitingConsent && freshness.cooldown_until && !freshness.reanalysis_allowed && <p>Новый анализ доступен после {formatDateTime(freshness.cooldown_until)}. Обновите отчёты после окончания ожидания.</p>}
        <button className="secondary" disabled={(!freshness.reanalysis_allowed && !awaitingConsent) || busy} onClick={() => setConfirming(true)}>{awaitingConsent ? "Рассмотреть запуск модели" : "Подготовить повторный анализ"}</button>
        {confirming && <div role="group" aria-label="Подтверждение повторного анализа">
          <p>Будет создана отдельная интерпретация текущих данных. Старый отчёт сохранится. Без согласия на расходы задача останется заблокированной. Рекомендации потребуют отдельного решения.</p>
          <label><input type="checkbox" checked={authorizeModel} onChange={(event) => setAuthorizeModel(event.target.checked)} />Разрешаю до 2 платных запросов модели для этого снимка, включая исправление ответа. Повторные попытки используют тот же лимит.</label>
          <button disabled={busy || (awaitingConsent && !authorizeModel)} onClick={() => { void requestReanalysis(); }}>{busy ? "Подготовка…" : authorizeModel ? "Подтвердить запуск с расходами" : "Подтвердить подготовку"}</button>
          <button className="secondary" disabled={busy} onClick={() => { setConfirming(false); setAuthorizeModel(false); }}>Отмена</button>
        </div>}
        {error && <p role="alert">{error}</p>}
      </>}
    </div>
    <AnalysisClaims analysis={analysis} />
    <p>{analysis.trigger_source === "AUTOMATIC" ? "AUTOMATIC · Сформирован автоматически" : analysis.trigger_source === "MANUAL" ? "MANUAL · По запросу" : "Исторический анализ"} · Стратегия v{analysis.strategy_version}</p>
    <p>Evidence: {analysis.evidence_fingerprint?.slice(0, 12) ?? "не указан"} · {metrics?.length ?? 0} метрик / {feedback?.length ?? 0} отзывов</p>
    {quality && <><p>Покрытие: {quality.publications_with_metrics ?? 0} / {quality.published_publication_count ?? 0} публикаций; отзывов: {quality.human_feedback_count ?? 0}</p>{Object.entries(quality.raw_metric_coverage ?? {}).map(([metric, ratio]) => <span key={metric}>{metric}: {Math.round(ratio * 100)}% · </span>)}</>}
    {(analysis.interpretations ?? []).map((item, index) => <p key={index}>Интерпретация: {String(item.interpretation ?? "")} · уверенность: {String(item.confidence ?? "")} · ограничения: {Array.isArray(item.limitations) ? item.limitations.join("; ") : ""}</p>)}
    {analysis.recommendations.map((item, index) => <p key={index}>Рекомендация: {String(item.recommendation ?? "")}</p>)}
    {analysis.experiment_ideas.map((item, index) => <p key={index}>Гипотеза: {String(item.hypothesis ?? "")} · изменение: {String(item.proposed_change ?? "")} · метрика: {String(item.success_metric ?? "")} · минимум наблюдений: {String(item.minimum_observation_requirement ?? "не задан")}</p>)}
    <p>Автоматический анализ требует отдельного решения человека. Рекомендации не принимаются и не применяются автоматически.</p>
    {!archived && current && analysis.status === "ACCEPTED" && analysis.generated_at && <Link href={`/campaigns/${analysis.campaign_id}/hypotheses?source_analysis_id=${encodeURIComponent(analysis.id)}`}>Создать гипотезу на основе отчёта</Link>}
    {analysis.status === "FAILED" && analysis.task_id == null && <p>Исторический анализ. Для актуальных данных сформируйте новый анализ.</p>}
    {analysis.status === "FAILED" && analysis.task_id != null && !archived && <button className="secondary" onClick={retry}>Повторить анализ</button>}
  </>;
}
