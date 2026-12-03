import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PerformanceAnalysisDetails } from "@/components/performance-analysis";
import type { FeedbackAnalysis } from "@/lib/api";

const analysis: FeedbackAnalysis = {id: "a", campaign_id: "c", status: "DRAFT", strategy_version: 4, summary: "Evidence", input_snapshot: {publication_metrics_snapshot_ids: ["m"], marketing_feedback_ids: ["f"], data_quality: {published_publication_count: 2, publications_with_metrics: 1, human_feedback_count: 1, raw_metric_coverage: {views: .5, clicks: 0}}}, findings: [], recommendations: [{recommendation: "Human decision"}], interpretations: [{interpretation: "Possible pattern", confidence: "low", limitations: ["No causality"]}], experiment_ideas: [{hypothesis: "Try format", success_metric: "VIEWS"}], limitations: [], task_id: "t", evidence_fingerprint: "0123456789abcdef", trigger_source: "AUTOMATIC", agent_run_id: null, generated_at: null, reviewed_at: null, reviewed_by_user_id: null};

describe("Performance analysis", () => {
  it("separates interpretation and hypotheses, shows frozen coverage and human gate", () => {
    render(<PerformanceAnalysisDetails analysis={analysis} archived={false} retry={vi.fn()} />);
    expect(screen.getByText(/AUTOMATIC/)).toBeInTheDocument();
    expect(screen.getByText(/0123456789ab/)).toBeInTheDocument();
    expect(screen.getByText(/Покрытие: 1 \/ 2/)).toBeInTheDocument();
    expect(screen.getByText(/Интерпретация: Possible pattern/)).toBeInTheDocument();
    expect(screen.getByText(/Гипотеза: Try format/)).toBeInTheDocument();
    expect(screen.getByText(/требует отдельного решения человека/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
  it("retries failed analysis and hides retry when archived", () => {
    const retry = vi.fn();
    const {rerender} = render(<PerformanceAnalysisDetails analysis={{...analysis, status: "FAILED"}} archived={false} retry={retry} />);
    fireEvent.click(screen.getByRole("button", {name: "Повторить анализ"}));
    expect(retry).toHaveBeenCalledOnce();
    rerender(<PerformanceAnalysisDetails analysis={{...analysis, status: "FAILED"}} archived={true} retry={retry} />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
  it("keeps historical null fields readable", () => {
    render(<PerformanceAnalysisDetails analysis={{...analysis, evidence_fingerprint: null, trigger_source: null, interpretations: undefined}} archived={false} retry={vi.fn()} />);
    expect(screen.getByText(/Исторический анализ/)).toBeInTheDocument();
    expect(screen.getByText(/Evidence: не указан/)).toBeInTheDocument();
  });
});

it("reads legacy frozen evidence counters without rewriting snapshots", () => {
 const legacy = {...analysis, input_snapshot:{feedback_ids:["one"],metrics_snapshot_ids:[]}};
 render(<PerformanceAnalysisDetails analysis={legacy} archived={false} retry={vi.fn()} />);
 expect(screen.getByText(/0 метрик \/ 1 отзывов/)).toBeInTheDocument();
 expect(legacy.input_snapshot).toEqual({feedback_ids:["one"],metrics_snapshot_ids:[]});
});
it("never offers failed retry without a durable task", () => {
 render(<PerformanceAnalysisDetails analysis={{...analysis,status:"FAILED",task_id:null}} archived={false} retry={vi.fn()} />);
 expect(screen.queryByRole("button",{name:"Повторить анализ"})).not.toBeInTheDocument();
 expect(screen.getByText(/Исторический анализ. Для актуальных данных/)).toBeInTheDocument();
});
it("canonical empty evidence array takes priority over legacy evidence", () => {
 render(<PerformanceAnalysisDetails analysis={{...analysis,input_snapshot:{marketing_feedback_ids:[],feedback_ids:["one"]}}} archived={false} retry={vi.fn()} />);
 expect(screen.getByText(/0 отзывов/)).toBeInTheDocument();
});

const changed = {...analysis, generated_at: "2026-12-01T12:00:00Z", analysis_context_digest: "frozen-context", freshness: {status: "CONTEXT_CHANGED" as const, reasons: [{code: "KPI_CHANGED", message: "Изменились определения KPI."}], current_context_digest: "current-context", current_evidence_fingerprint: "evidence", checked_at: "2026-12-03T10:00:00Z", reanalysis_allowed: true, cooldown_until: null}};

it("explains stale context and requires confirmation before preparing a separate analysis", async () => {
  const reanalyze = vi.fn().mockResolvedValue(undefined);
  render(<PerformanceAnalysisDetails analysis={changed} archived={false} retry={vi.fn()} reanalyze={reanalyze} />);
  expect(screen.getByText("Контекст изменился")).toBeInTheDocument();
  expect(screen.getByText("Изменились определения KPI.")).toBeInTheDocument();
  expect(screen.getByText(/Context digest: frozen-context/)).toBeInTheDocument();
  expect(reanalyze).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Подготовить повторный анализ"}));
  expect(reanalyze).not.toHaveBeenCalled();
  expect(screen.getByText(/Старый отчёт сохранится/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "Подтвердить подготовку"}));
  await waitFor(() => expect(reanalyze).toHaveBeenCalledExactlyOnceWith({confirm_reanalysis: true, expected_context_digest: "current-context", expected_evidence_fingerprint: "evidence", authorize_model_requests: false}));
  expect(changed.analysis_context_digest).toBe("frozen-context");
});

it("honors cooldown and archive, preserving historical acceptance", () => {
  const accepted = {...changed, status: "ACCEPTED" as const, freshness: {...changed.freshness, reanalysis_allowed: false, cooldown_until: "2026-12-04T10:00:00Z"}};
  const {rerender} = render(<PerformanceAnalysisDetails analysis={accepted} archived={false} retry={vi.fn()} reanalyze={vi.fn()} />);
  expect(screen.getByRole("button", {name: "Подготовить повторный анализ"})).toBeDisabled();
  expect(screen.queryByRole("link", {name: /Создать гипотезу/})).not.toBeInTheDocument();
  expect(accepted.status).toBe("ACCEPTED");
  rerender(<PerformanceAnalysisDetails analysis={accepted} archived={true} retry={vi.fn()} reanalyze={vi.fn()} />);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("shows a concurrent context error and keeps the original report", async () => {
  render(<PerformanceAnalysisDetails analysis={changed} archived={false} retry={vi.fn()} reanalyze={vi.fn().mockRejectedValue(new Error("Контекст изменился повторно. Обновите отчёт."))} />);
  fireEvent.click(screen.getByRole("button", {name: "Подготовить повторный анализ"}));
  fireEvent.click(screen.getByRole("button", {name: "Подтвердить подготовку"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Контекст изменился повторно");
  expect(screen.getByText(/Context digest: frozen-context/)).toBeInTheDocument();
});

it("keeps paid execution opt-in and permits consent on a prepared child with a null budget", async () => {
  const reanalyze = vi.fn().mockResolvedValue(undefined);
  render(<PerformanceAnalysisDetails analysis={{...changed, parent_analysis_id: "old", model_request_limit: null, generated_at: null, freshness: {...changed.freshness, status: "CURRENT", reasons: [], reanalysis_allowed: false, cooldown_until: "2026-12-04T10:00:00Z"}}} archived={false} retry={vi.fn()} reanalyze={reanalyze} />);
  expect(screen.queryByText(/Новый анализ доступен после/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "Рассмотреть запуск модели"}));
  expect(screen.getByRole("checkbox", {name: /Разрешаю до 2 платных/})).not.toBeChecked();
  expect(screen.getByRole("button", {name: "Подтвердить подготовку"})).toBeDisabled();
  expect(reanalyze).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("checkbox", {name: /Разрешаю до 2 платных/}));
  fireEvent.click(screen.getByRole("button", {name: "Подтвердить запуск с расходами"}));
  await waitFor(() => expect(reanalyze).toHaveBeenCalledExactlyOnceWith({confirm_reanalysis: true, expected_context_digest: "current-context", expected_evidence_fingerprint: "evidence", authorize_model_requests: true, max_model_requests: 2}));
});
