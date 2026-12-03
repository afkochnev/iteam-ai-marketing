import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AnalysisClaims, AnalysisProseNotice, ModelResponseEvidence } from "@/components/analysis-claims";
import type { AnalysisClaim, ClaimVerification, FeedbackAnalysis } from "@/lib/api";

const base: FeedbackAnalysis = {id: "a", campaign_id: "c", status: "DRAFT", strategy_version: 1, summary: "Unverified prose", input_snapshot: {}, findings: [], recommendations: [], experiment_ideas: [], limitations: [], agent_run_id: "run", task_id: "task", generated_at: "2026-12-03T10:00:00Z", reviewed_at: null, reviewed_by_user_id: null};
const claim: AnalysisClaim = {claim_id: "one", label: "Сумма просмотров", label_status: "UNVERIFIED", assertion_type: "DESCRIPTIVE", calculation_id: "sum-views", status: "VERIFIED", asserted_value: "9007199254740993.125", computed_value: "9007199254740993.125", unit: "просмотров", metric: "VIEWS", source_ids: ["snapshot-source"], method: "SUM", periods: [{start: "2026-12-01T00:00:00Z", end: "2026-12-02T00:00:00Z"}], cohort_scope: "Публикации кампании", reasons: []};
const verified = (claims: AnalysisClaim[]): ClaimVerification => ({version: 1, scope: "STRUCTURED_CALCULATIONS_ONLY", free_prose_status: "UNVERIFIED", verified_count: claims.filter(item => item.status === "VERIFIED").length, rejected_count: claims.filter(item => item.status === "REJECTED").length, insufficient_data_count: claims.filter(item => item.status === "INSUFFICIENT_DATA").length, claims});

describe("Analysis claim verification", () => {
  it("keeps exact decimal strings and separates arithmetic from free prose", () => {
    render(<><AnalysisProseNotice /><AnalysisClaims analysis={{...base, claim_verification: verified([claim])}} /></>);
    expect(screen.getByRole("note")).toHaveTextContent("не проверен автоматически");
    expect(screen.getByText("Расчёт подтверждён")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", {name: "Подпись модели — не проверена"})).toBeInTheDocument();
    expect(screen.getByText("9007199254740993.125")).toBeInTheDocument();
    expect(screen.getByText("9007199254740993.125 просмотров")).toBeInTheDocument();
    expect(screen.getByText("snapshot-source")).toBeInTheDocument();
    expect(screen.getByRole("cell", {name: "Просмотры"})).toBeInTheDocument();
    expect(screen.getByText(/2026-12-01T00:00:00Z/)).toBeInTheDocument();
    expect(screen.getByText("Окна наблюдения (границы включены):")).toBeInTheDocument();
    expect(screen.getByRole("link", {name: "Открыть задачу и журнал исходных ответов"})).toHaveAttribute("href", "/tasks/task");
  });
  it("shows rejected percentages beside the server calculation and reason", () => {
    render(<AnalysisClaims analysis={{...base, claim_verification: verified([{...claim, status: "REJECTED", asserted_value: "50", computed_value: "25", unit: "%", reasons: [{code: "ARITHMETIC_MISMATCH", message: "Процент не совпадает с серверным расчётом."}]}])}} />);
    expect(screen.getByText("Утверждение отклонено")).toBeInTheDocument();
    expect(screen.getByText("50")).toBeInTheDocument();
    expect(screen.getByText("25 %")).toBeInTheDocument();
    expect(screen.getByText("Процент не совпадает с серверным расчётом.")).toBeInTheDocument();
  });
  it("distinguishes missing data and an observed zero without number coercion", () => {
    render(<AnalysisClaims analysis={{...base, claim_verification: verified([{...claim, claim_id: "null", label: "Нет наблюдений", status: "INSUFFICIENT_DATA", asserted_value: null, computed_value: null, reasons: [{code: "NO_OBSERVATIONS", message: "Нет наблюдений для расчёта."}]}, {...claim, claim_id: "zero", label: "Измеренный ноль", asserted_value: "0", computed_value: "0"}])}} />);
    const table = screen.getByRole("table", {name: "Числовые утверждения и проверка"});
    const missing = within(table).getByRole("row", {name: /Нет наблюдений/});
    expect(within(missing).getAllByText("Нет данных")).toHaveLength(2);
    const zero = within(table).getByRole("row", {name: /Измеренный ноль/});
    expect(within(zero).getByText("0 просмотров")).toBeInTheDocument();
    expect(within(zero).queryByText("Нет данных")).not.toBeInTheDocument();
  });
  it("exposes unsupported causal conclusions without calling them proven", () => {
    render(<AnalysisClaims analysis={{...base, claim_verification: verified([{...claim, assertion_type: "CAUSAL", status: "REJECTED", reasons: [{code: "CAUSAL_DESIGN_UNVERIFIED", message: "Дизайн не позволяет установить причинный эффект."}]}])}} />);
    expect(screen.getByText("Причинный эффект")).toBeInTheDocument();
    expect(screen.getByText("Утверждение отклонено")).toBeInTheDocument();
    expect(screen.getByText("Дизайн не позволяет установить причинный эффект.")).toBeInTheDocument();
    expect(screen.queryByText("Расчёт подтверждён")).not.toBeInTheDocument();
  });
  it("does not invent verification for legacy or future versions", () => {
    const {rerender} = render(<AnalysisClaims analysis={{...base, status: "ACCEPTED", claim_verification: null}} />);
    expect(screen.getByText(/нет сохранённой структурированной проверки/)).toBeInTheDocument();
    rerender(<AnalysisClaims analysis={{...base, claim_verification: {...verified([claim]), version: 2} as unknown as ClaimVerification}} />);
    expect(screen.getByText(/Версия проверки не поддерживается/)).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
  it("renders preserved raw evidence as inert text, including rejected responses", () => {
    const events = [{event_type: "MODEL_RESPONSE", receipt_id: "receipt", raw_response: '<img src=x onerror="alert(1)"> {"value":999}'}, {event_type: "RESPONSE_VALIDATION", receipt_id: "receipt", status: "REJECTED", reasons: [{code: "ARITHMETIC_MISMATCH"}]}];
    const {container} = render(<ModelResponseEvidence output={{model_response_attempts: events}} />);
    expect(screen.getByText(/ARITHMETIC_MISMATCH/)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toBe(JSON.stringify(events, null, 2));
    expect(events[0].raw_response).toContain("999");
  });
});
