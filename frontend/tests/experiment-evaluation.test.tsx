import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ExperimentEvaluation } from "../components/experiment-evaluation";
import type { ExperimentEvaluationPlan, ExperimentEvaluationResult, MarketingExperiment } from "../lib/api";

const calls = vi.hoisted(() => ({plan: vi.fn(), approve: vi.fn()}));
vi.mock("@/lib/api", async original => ({...await original<object>(), experimentsApi: calls}));
const changed = vi.fn(async () => {});
const plan: ExperimentEvaluationPlan = {id: "plan-1", revision: 1, plan_hash: "a".repeat(64), created_by: "owner", created_at: "2026-12-01T00:00:00Z", plan_snapshot: {metric: "VIEWS", source_ids: ["baseline-1"], hypothesis_criterion: "Exact approved version"}, criteria: {version: 1, method: "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1", target_age_seconds: 259200, tolerance_seconds: 3600, min_baseline_publications: 5, min_experiment_publications: 5, success: {basis: "PERCENT_DELTA", operator: "GTE", threshold: "20"}}};
function experiment(overrides: Partial<MarketingExperiment> = {}): MarketingExperiment {return {id: "experiment", status: "DRAFT", evaluation_plans: [], ...overrides} as MarketingExperiment;}
function show(row: MarketingExperiment, archived = false) {return render(<ExperimentEvaluation experiment={row} archived={archived} onChanged={changed} />);}
function configure() {
  for (const [label, value] of [["Возраст публикации при измерении, секунды", "259200"], ["Допуск измерения после указанного возраста, секунды", "0"], ["Минимум публикаций baseline", "5"], ["Минимум публикаций experiment", "6"], ["Порог результата", "9007199254740993.000001"], ["Обоснование критериев", "Owner selected descriptive criterion"]]) fireEvent.change(screen.getByLabelText(label), {target: {value}});
}
beforeEach(() => {vi.clearAllMocks(); calls.plan.mockResolvedValue({}); calls.approve.mockResolvedValue({});});

it("requires explicit owner inputs and sends exact threshold with optimistic revision", async () => {
  show(experiment()); const save = screen.getByRole("button", {name: "Сохранить версию критериев"});
  expect(save).toBeDisabled(); expect(screen.getByLabelText("Порог результата")).toHaveValue("");
  expect(calls.plan).not.toHaveBeenCalled(); configure(); fireEvent.click(save);
  await vi.waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
  expect(calls.plan).toHaveBeenCalledWith("experiment", 0, {version: 1, method: "SINGLE_CHANNEL_FIXED_AGE_MEAN_V1", target_age_seconds: 259200, tolerance_seconds: 0, min_baseline_publications: 5, min_experiment_publications: 6, success: {basis: "ABSOLUTE_DELTA", operator: "GTE", threshold: "9007199254740993.000001"}}, "Owner selected descriptive criterion");
  expect(calls.approve).not.toHaveBeenCalled();
});
it("keeps failed human configuration and rejects a fractional minimum", async () => {
  calls.plan.mockRejectedValue(new Error("Revision changed")); show(experiment()); configure();
  fireEvent.change(screen.getByLabelText("Минимум публикаций baseline"), {target: {value: "1.5"}});
  expect(screen.getByRole("button", {name: "Сохранить версию критериев"})).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Минимум публикаций baseline"), {target: {value: "5"}});
  fireEvent.click(screen.getByRole("button", {name: "Сохранить версию критериев"})); await screen.findByRole("alert");
  expect(screen.getByLabelText("Порог результата")).toHaveValue("9007199254740993.000001"); expect(changed).not.toHaveBeenCalled();
});
it("binds attestation to the displayed plan hash and invalidates it for a new plan", async () => {
  const bound = {...plan, plan_snapshot: {...plan.plan_snapshot, hypothesis_subject: {verification_criterion: "Exact human-approved criterion"}}};
  const view = show(experiment({evaluation_plans: [bound]})); const approve = screen.getByRole("button", {name: "Утвердить эксперимент"});
  expect(screen.getByText("Критерий согласованной версии гипотезы: Exact human-approved criterion")).toBeInTheDocument();
  expect(approve).toBeDisabled(); fireEvent.click(screen.getByRole("checkbox")); expect(approve).toBeEnabled();
  view.rerender(<ExperimentEvaluation experiment={experiment({evaluation_plans: [plan, {...plan, id: "plan-2", revision: 2, plan_hash: "b".repeat(64)}]})} archived={false} onChanged={changed} />);
  expect(approve).toBeDisabled(); fireEvent.click(screen.getByRole("checkbox")); fireEvent.click(approve);
  await vi.waitFor(() => expect(calls.approve).toHaveBeenCalledWith("experiment", {expected_plan_id: "plan-2", expected_plan_hash: "b".repeat(64), attests_hypothesis_criterion: true}));
});
it("keeps completed technical state separate from insufficient data and measured zero", () => {
  const result: ExperimentEvaluationResult = {version: 1, outcome: "INSUFFICIENT_DATA", causal_effect_status: "NOT_ESTABLISHED", method: plan.criteria.method, plan_id: plan.id, plan_hash: plan.plan_hash, evaluated_at: "2026-12-08T00:00:00Z", measurement_deadline: "2026-12-08T00:00:00Z", criterion_value: null, threshold: "20", groups: {BASELINE: {eligible_count: 5, measured_count: 5, mean: "0", observations: []}, EXPERIMENT: {eligible_count: 5, measured_count: 0, mean: null, observations: []}}, absolute_delta: null, percent_delta: null, reasons: [{code: "MISSING_METRIC", message: "Нет метрики в согласованном возрасте", publication_id: "publication-id"}], input_digest: "input-digest", result_digest: "result-digest", source_ids: ["frozen-snapshot"]};
  show(experiment({status: "COMPLETED", evaluation_plans: [plan], evaluation_result: result}));
  expect(screen.getByText("Техническое наблюдение завершено.")).toBeInTheDocument(); expect(screen.getByText("Недостаточно данных")).toBeInTheDocument();
  expect(screen.getByRole("cell", {name: "0"})).toBeInTheDocument(); expect(screen.getByRole("cell", {name: "Нет данных"})).toBeInTheDocument();
  expect(screen.getByText(/процентная разница: Не определена/)).toBeInTheDocument(); expect(screen.getByText("Причинный эффект не установлен.")).toBeInTheDocument();
  expect(screen.getByText(/Средние и разницы относятся только к доступным измерениям/)).toBeInTheDocument();
  expect(screen.getByRole("list", {name: "Причины результата"})).toHaveTextContent("MISSING_METRIC");
  expect(screen.getByText(/frozen-snapshot/)).toBeInTheDocument(); expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
it("requires a fresh attestation for a new plan ID even when criteria hash is identical", () => {
  const view = show(experiment({evaluation_plans: [plan]})); const approve = screen.getByRole("button", {name: "Утвердить эксперимент"});
  fireEvent.click(screen.getByRole("checkbox")); expect(approve).toBeEnabled();
  view.rerender(<ExperimentEvaluation experiment={experiment({evaluation_plans: [plan, {...plan, id: "same-hash-new-plan", revision: 2}]})} archived={false} onChanged={changed} />);
  expect(approve).toBeDisabled(); expect(screen.getByRole("checkbox")).not.toBeChecked(); expect(calls.approve).not.toHaveBeenCalled();
});
it("renders MET as a criterion result without causal inference or automatic apply", () => {
  const result = {version: 1, method: plan.criteria.method, causal_effect_status: "NOT_ESTABLISHED", plan_id: plan.id, plan_hash: plan.plan_hash, outcome: "MET", groups: {BASELINE: {eligible_count: 5, measured_count: 5, mean: "100", observations: []}, EXPERIMENT: {eligible_count: 5, measured_count: 5, mean: "120", observations: []}}, absolute_delta: "20", percent_delta: "20", reasons: [], input_digest: "i", result_digest: "r"} as unknown as ExperimentEvaluationResult;
  show(experiment({status: "COMPLETED", evaluation_plans: [plan], evaluation_result: result}));
  expect(screen.getByText("Критерий выполнен")).toBeInTheDocument(); expect(screen.getByText(/Выполнение критерия не доказывает причинный эффект/)).toBeInTheDocument(); expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
it("keeps legacy result unassessed and approved criteria immutable in UI", () => {
  const view = show(experiment({status: "COMPLETED"})); expect(screen.getByText(/формальные критерии не были согласованы/)).toBeInTheDocument();
  view.rerender(<ExperimentEvaluation experiment={experiment({status: "APPROVED", evaluation_plans: [plan], evaluation_approval: {plan_id: plan.id, plan_hash: plan.plan_hash, approved_at: "2026-12-02T00:00:00Z", approved_by: "owner", measurement_deadline: "2026-12-08T00:00:00Z", baseline_evidence: {snapshot_id: "immutable-baseline"}}})} archived={false} onChanged={changed} />);
  expect(screen.getByText("После согласования критерии и baseline не изменяются.")).toBeInTheDocument(); expect(screen.queryByRole("button")).not.toBeInTheDocument(); expect(screen.getByText(/immutable-baseline/)).toBeInTheDocument();
});
it("disables unknown method approval and archived mutations", () => {
  const future = structuredClone(plan); future.criteria.version = 2 as 1;
  const view = show(experiment({evaluation_plans: [future]})); expect(screen.getByRole("alert")).toHaveTextContent("не поддерживается"); expect(screen.getByRole("button", {name: "Утвердить эксперимент"})).toBeDisabled();
  view.rerender(<ExperimentEvaluation experiment={experiment()} archived={true} onChanged={changed} />); configure(); expect(screen.getByRole("button", {name: "Сохранить версию критериев"})).toBeDisabled(); expect(calls.plan).not.toHaveBeenCalled();
});
it.each([{version: 99}, {version: 1, method: "FUTURE_METHOD"}, {version: 1, method: plan.criteria.method, causal_effect_status: "PROVEN"}, {version: 1, method: plan.criteria.method, causal_effect_status: "NOT_ESTABLISHED", plan_hash: "different"}])("preserves unsupported result as inert evidence without interpreting a verdict: %j", delta => {
  const result = Object.assign({method: plan.criteria.method, causal_effect_status: "NOT_ESTABLISHED", plan_id: plan.id, plan_hash: plan.plan_hash, outcome: "MET"}, delta) as ExperimentEvaluationResult;
  show(experiment({status: "COMPLETED", evaluation_plans: [plan], evaluation_result: result}));
  expect(screen.getByRole("alert")).toHaveTextContent("Автоматическая интерпретация недоступна");
  expect(screen.queryByText("Критерий выполнен")).not.toBeInTheDocument(); expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.getByText("Исходный результат без интерпретации").closest("details")?.querySelector("pre")?.textContent).toBe(JSON.stringify(result, null, 2));
});
