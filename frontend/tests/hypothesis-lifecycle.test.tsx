import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { HypothesisDetail, HypothesisSnapshot, HypothesisVersion } from "@/lib/hypotheses-api";
import { HypothesisLifecyclePanel, HypothesisVersionForm } from "@/components/hypothesis-lifecycle";

const api = vi.hoisted(() => ({
  list: vi.fn(), get: vi.fn(), create: vi.fn(), createVersion: vi.fn(),
  review: vi.fn(), setStatus: vi.fn(), recordDecision: vi.fn(), linkExperiment: vi.fn(),
}));
vi.mock("@/lib/hypotheses-api", () => ({ hypothesesApi: api }));

const campaign = "10000000-0000-4000-8000-000000000001";
const hypothesis = "10000000-0000-4000-8000-000000000002";
const v1id = "10000000-0000-4000-8000-000000000003";
const v2id = "10000000-0000-4000-8000-000000000004";
const analysis = "10000000-0000-4000-8000-000000000005";
const actor = "10000000-0000-4000-8000-000000000006";
const exactExperiment = "10000000-0000-4000-8000-000000000007";
const otherExperiment = "10000000-0000-4000-8000-000000000008";
const runningExperiment = "10000000-0000-4000-8000-000000000009";
const timestamp = "2026-12-02T10:00:00Z";
const labels = {
  audience: "Основная аудитория и сегмент", problem: "Проблема или потребность",
  intervention: "Предложение и проверяемое изменение", causal_mechanism: "Предполагаемый причинный механизм",
  kpi: "Проверяемый KPI", expected_direction: "Ожидаемое направление изменения",
  expected_effect: "Ожидаемый размер эффекта", baseline: "Исходное значение и источник",
  target: "Целевое значение", measurement_window: "Окно измерения и часовой пояс",
  verification_criterion: "Критерий подтверждения",
} as const;
const snapshot: HypothesisSnapshot & Record<string, unknown> = {
  audience: "Руководители небольших компаний", problem: "Решения встреч остаются без исполнителя",
  intervention: "Назначить владельца следующего шага", causal_mechanism: "Явная ответственность уменьшит потери задач",
  kpi: "Доля действий с назначенным владельцем", expected_direction: "Увеличение", expected_effect: "Проверить изменение, эффект неизвестен",
  baseline: "Исходная доля пока неизвестна", target: "80% действий", measurement_window: "14 дней, Europe/Budapest",
  verification_criterion: "Сопоставить доли и ограничения наблюдений", assumptions: ["Учёт действий полон"],
  exclusions: ["Без клиентской атрибуции"], evidence_references: ["source:meeting-1"],
};
const copy = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
function version(id = v1id, number = 1, review: HypothesisVersion["review_status"] = "APPROVED"): HypothesisVersion {
  return { id, hypothesis_id: hypothesis, version_number: number, supersedes_version_id: number === 1 ? null : v1id,
    schema_version: 1, snapshot: copy(snapshot), snapshot_hash: `immutable-hash-${number}`, created_by: actor,
    source: "operator", created_at: timestamp, review_status: review };
}
function detailFixture(): HypothesisDetail {
  const first = version();
  return { id: hypothesis, created_at: timestamp, status: "ACTIVE", revision: 7, latest_draft_version: first,
    approved_version_id: v1id, can_edit: true, can_approve: true, versions: [first],
    events: [{id: "event-original", event_type: "APPROVED", version_id: v1id, actor_id: actor, comment: "Исходное согласование", created_at: timestamp}],
    decisions: [{id: "decision-original", version_id: v1id, result: "INCONCLUSIVE", criterion: "Исходный критерий",
      evidence_summary: "Исходных наблюдений недостаточно", limitations: ["Малая выборка"], experiment_ids: [],
      source_analysis_ids: [analysis], created_by: actor, created_at: timestamp}],
    source_analyses: [{id: analysis, version_id: v1id, status: "DRAFT", summary: "Наблюдения без причинного вывода"}], experiments: [] };
}
let server: HypothesisDetail;
let exists: boolean;
function listResponse() {
  return {items: exists ? [copy(server)] : [], total: exists ? 1 : 0, limit: 50, offset: 0,
    as_of: timestamp, can_edit: server.can_edit, can_approve: server.can_approve};
}
beforeEach(() => {
  Object.values(api).forEach(mock => mock.mockReset());
  server = detailFixture(); exists = true;
  api.list.mockImplementation(async () => listResponse());
  api.get.mockImplementation(async () => copy(server));
  api.create.mockImplementation(async (_campaign, body) => {
    exists = true;
    server = {...server, status: "DRAFT", latest_draft_version: {...version(v1id, 1, "DRAFT"), snapshot: copy(body.snapshot)}};
    server.versions = [server.latest_draft_version!];
    return copy(server);
  });
  api.createVersion.mockImplementation(async (_campaign, _hypothesis, body) => {
    const next = {...version(v2id, 2, "DRAFT"), snapshot: copy(body.snapshot)};
    server = {...server, revision: server.revision + 1, latest_draft_version: next, versions: [...server.versions, next]};
    return copy(server);
  });
  api.review.mockImplementation(async (_campaign, _hypothesis, number, command) => {
    const reviewed = server.versions.map(row => row.version_number === number ? {...row, review_status: command === "approve" ? "APPROVED" as const : command === "submit" ? "SUBMITTED" as const : "REJECTED" as const} : row);
    server = {...server, revision: server.revision + 1, versions: reviewed,
      latest_draft_version: reviewed.find(row => row.id === server.latest_draft_version?.id)!,
      approved_version_id: command === "approve" ? reviewed.find(row => row.version_number === number)!.id : server.approved_version_id};
    return copy(server);
  });
  api.setStatus.mockImplementation(async (_campaign, _hypothesis, _revision, status) => {
    server = {...server, revision: server.revision + 1, status}; return copy(server);
  });
  api.recordDecision.mockImplementation(async () => copy(server));
  api.linkExperiment.mockImplementation(async () => copy(server));
});

function fillSnapshot(form: HTMLElement) {
  for (const [key, label] of Object.entries(labels)) {
    fireEvent.change(within(form).getByLabelText(label), {target: {value: snapshot[key as keyof typeof labels]}});
  }
  fireEvent.change(within(form).getByLabelText("Допущения — по одной записи на строку"), {target: {value: snapshot.assumptions.join("\n")}});
  fireEvent.change(within(form).getByLabelText("Исключения — по одной записи на строку"), {target: {value: snapshot.exclusions.join("\n")}});
  fireEvent.change(within(form).getByLabelText("Ссылки на основания — по одной записи на строку"), {target: {value: snapshot.evidence_references.join("\n")}});
}
async function openPanel() {
  render(<HypothesisLifecyclePanel campaignId={campaign} />);
  fireEvent.click(await screen.findByRole("button", {name: `Открыть гипотезу ${snapshot.intervention}`}));
  return screen.findByRole("article", {name: "Выбранная гипотеза"});
}
function changeComment(value = "Проверено владельцем") {
  fireEvent.change(screen.getByLabelText("Комментарий к согласованию или состоянию"), {target: {value}});
}
function attestVersion(form: HTMLElement) {
  fireEvent.change(within(form).getByLabelText("Что уточнено в этой версии"), {target: {value: "Уточнено окно наблюдения"}});
  fireEvent.click(within(form).getByRole("checkbox", {name: /Это уточнение той же причинной идеи/}));
}

describe("hypothesis formulation", () => {
  it("requires each business field and a complete source UUID before submitting", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    render(<HypothesisVersionForm onSave={save} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", {name: "Новая гипотеза"});
    const submit = within(form).getByRole("button", {name: "Создать гипотезу"});
    expect(submit).toBeDisabled();
    fillSnapshot(form);
    for (const [key, label] of Object.entries(labels)) {
      const field = within(form).getByLabelText(label);
      expect(field).toBeRequired();
      fireEvent.change(field, {target: {value: "  "}});
      fireEvent.submit(form);
      expect(submit).toBeDisabled();
      expect(save).not.toHaveBeenCalled();
      fireEvent.change(field, {target: {value: snapshot[key as keyof typeof labels]}});
    }
    fireEvent.change(within(form).getByLabelText(/Исходный аналитический отчёт/), {target: {value: "report-short"}});
    expect(screen.getByRole("alert")).toHaveTextContent("Укажите полный UUID");
    fireEvent.submit(form);
    expect(save).not.toHaveBeenCalled();
    fireEvent.change(within(form).getByLabelText(/Исходный аналитический отчёт/), {target: {value: ` ${analysis} `}});
    fireEvent.submit(form);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith({snapshot, source: "operator", source_analysis_id: analysis});
  });

  it("normalizes newline arrays and keeps an absent source explicitly null", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    render(<HypothesisVersionForm initial={snapshot} onSave={save} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", {name: "Новая гипотеза"});
    fireEvent.change(within(form).getByLabelText("Допущения — по одной записи на строку"), {target: {value: "  Первое  \n\n Второе \n"}});
    fireEvent.change(within(form).getByLabelText("Исключения — по одной записи на строку"), {target: {value: " \n"}});
    fireEvent.change(within(form).getByLabelText("Ссылки на основания — по одной записи на строку"), {target: {value: " source:1 \n source:2 "}});
    fireEvent.submit(form);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith({snapshot: {...snapshot, assumptions: ["Первое", "Второе"], exclusions: [], evidence_references: ["source:1", "source:2"]}, source: "operator", source_analysis_id: null});
    expect(snapshot.assumptions).toEqual(["Учёт действий полон"]);
  });

  it("fences duplicate submissions and preserves the entire draft after a failed create", async () => {
    let reject!: (error: Error) => void;
    const save = vi.fn().mockImplementation(() => new Promise<void>((_resolve, fail) => {reject = fail;}));
    render(<HypothesisVersionForm initial={snapshot} sourceAnalysisId={analysis} onSave={save} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", {name: "Новая гипотеза"});
    fireEvent.submit(form); fireEvent.submit(form);
    expect(save).toHaveBeenCalledTimes(1);
    expect(within(form).getByRole("button", {name: "Создать гипотезу"})).toBeDisabled();
    await act(async () => reject(new ApiError("Сохранение недоступно", 503)));
    expect(await screen.findByRole("alert")).toHaveTextContent("Сохранение недоступно");
    expect(within(form).getByLabelText(labels.intervention)).toHaveValue(snapshot.intervention);
    expect(within(form).getByLabelText(/Исходный аналитический отчёт/)).toHaveValue(analysis);
    expect(within(form).getByLabelText("Допущения — по одной записи на строку")).toHaveValue("Учёт действий полон");
    expect(within(form).getByRole("button", {name: "Создать гипотезу"})).toBeEnabled();
    expect(save).toHaveBeenCalledTimes(1);
  });
});

describe("immutable lifecycle commands", () => {
  it("requires explicit causal identity and change summary, sends the exact base revision and retains history", async () => {
    const original = copy(server);
    await openPanel();
    fireEvent.click(screen.getByRole("button", {name: "Создать новую версию"}));
    const form = screen.getByRole("form", {name: "Новая версия гипотезы"});
    const save = within(form).getByRole("button", {name: "Сохранить новую версию"});
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Что уточнено в этой версии"), {target: {value: "Уточнено окно наблюдения"}});
    fireEvent.submit(form);
    expect(api.createVersion).not.toHaveBeenCalled();
    fireEvent.click(within(form).getByRole("checkbox"));
    fireEvent.change(within(form).getByLabelText("Что уточнено в этой версии"), {target: {value: "   "}});
    fireEvent.submit(form);
    expect(api.createVersion).not.toHaveBeenCalled();
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Что уточнено в этой версии"), {target: {value: "Уточнено окно наблюдения"}});
    fireEvent.change(within(form).getByLabelText(labels.measurement_window), {target: {value: "21 день, Europe/Budapest"}});
    fireEvent.submit(form);
    await waitFor(() => expect(api.createVersion).toHaveBeenCalledTimes(1));
    expect(api.createVersion).toHaveBeenCalledWith(campaign, hypothesis, {
      snapshot: {...snapshot, measurement_window: "21 день, Europe/Budapest"}, source: "operator", source_analysis_id: null,
      preserves_causal_identity: true, change_summary: "Уточнено окно наблюдения", expected_revision: 7, expected_version_id: v1id,
    });
    await waitFor(() => expect(screen.queryByRole("form", {name: "Новая версия гипотезы"})).not.toBeInTheDocument());
    expect(server.versions[0]).toEqual(original.versions[0]);
    expect(server.decisions).toEqual(original.decisions);
    const versions = screen.getByRole("region", {name: "Версии гипотезы"});
    expect(within(versions).getByText(/Версия 1 · Утверждена/)).toBeInTheDocument();
    expect(within(versions).getByText("Версия 2 · Черновик")).toBeInTheDocument();
    expect(within(screen.getByRole("region", {name: "Решения по гипотезе"})).getByText("Основания: Исходных наблюдений недостаточно")).toBeInTheDocument();
  });

  it("keeps a conflicted version draft and its base token without automatically resubmitting", async () => {
    api.createVersion.mockRejectedValue(new ApiError("История изменилась. Обновите её.", 409, "HYPOTHESIS_REVISION_CONFLICT"));
    await openPanel();
    fireEvent.click(screen.getByRole("button", {name: "Создать новую версию"}));
    const form = screen.getByRole("form", {name: "Новая версия гипотезы"});
    attestVersion(form);
    fireEvent.change(within(form).getByLabelText(labels.target), {target: {value: "85% действий"}});
    fireEvent.submit(form);
    await waitFor(() => expect(within(form).getByRole("alert")).toHaveTextContent("История изменилась"));
    expect(within(form).getByLabelText(labels.target)).toHaveValue("85% действий");
    expect(within(form).getByLabelText("Что уточнено в этой версии")).toHaveValue("Уточнено окно наблюдения");
    expect(within(form).getByRole("checkbox")).toBeChecked();
    expect(api.createVersion).toHaveBeenCalledTimes(1);
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(server.revision).toBe(7);
    expect(server.versions).toHaveLength(1);
  });

  it("does not offer lifecycle writes to a reader", async () => {
    server.can_edit = false; server.can_approve = false;
    const view = await openPanel();
    expect(screen.getByRole("button", {name: "Новая гипотеза"})).toBeDisabled();
    expect(within(view).queryByRole("button", {name: "Создать новую версию"})).not.toBeInTheDocument();
    expect(within(view).queryByRole("button", {name: /Утвердить|Оценить|Отправить/})).not.toBeInTheDocument();
    expect(within(view).queryByRole("region", {name: "Состояние гипотезы"})).not.toBeInTheDocument();
    expect(within(view).queryByLabelText("Комментарий к согласованию или состоянию")).not.toBeInTheDocument();
    expect(api.review).not.toHaveBeenCalled();
  });

  it("allows drafting but hides submit-review approval commands from an editor without approval rights", async () => {
    server.can_approve = false;
    server.versions = [version(v1id, 1, "SUBMITTED")]; server.latest_draft_version = server.versions[0];
    await openPanel();
    expect(screen.getByRole("button", {name: "Создать новую версию"})).toBeEnabled();
    expect(screen.queryByRole("button", {name: "Утвердить версию 1"})).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "Отклонить версию 1"})).not.toBeInTheDocument();
    expect(api.review).not.toHaveBeenCalled();
  });

  it("approves only the submitted version with an explicit comment and current revision", async () => {
    const old = copy(server.versions[0]); const decisions = copy(server.decisions);
    const submitted = version(v2id, 2, "SUBMITTED");
    server.versions.push(submitted); server.latest_draft_version = submitted;
    await openPanel();
    const approve = screen.getByRole("button", {name: "Утвердить версию 2"});
    expect(approve).toBeDisabled();
    changeComment("Проверены критерий и источники"); fireEvent.click(approve);
    await waitFor(() => expect(api.review).toHaveBeenCalledWith(campaign, hypothesis, 2, "approve", 7, "Проверены критерий и источники"));
    await waitFor(() => expect(screen.queryByRole("button", {name: "Утвердить версию 2"})).not.toBeInTheDocument());
    expect(server.approved_version_id).toBe(v2id);
    expect(server.versions[0]).toEqual(old); expect(server.decisions).toEqual(decisions);
  });

  it("submits a draft for review without approving it", async () => {
    server.versions = [version(v1id, 1, "DRAFT")]; server.latest_draft_version = server.versions[0]; server.approved_version_id = null;
    await openPanel();
    const submit = screen.getByRole("button", {name: "Отправить версию 1 на согласование"});
    expect(submit).toBeDisabled(); changeComment("Готово к проверке"); fireEvent.click(submit);
    await waitFor(() => expect(api.review).toHaveBeenCalledWith(campaign, hypothesis, 1, "submit", 7, "Готово к проверке"));
    expect(server.approved_version_id).toBeNull();
  });

  it("pauses then archives using returned revisions and preserves past versions and decisions", async () => {
    const original = copy(server);
    await openPanel();
    expect(screen.getByRole("button", {name: "Приостановить"})).toBeDisabled();
    changeComment("Нужны новые данные"); fireEvent.click(screen.getByRole("button", {name: "Приостановить"}));
    await waitFor(() => expect(api.setStatus).toHaveBeenCalledWith(campaign, hypothesis, 7, "PAUSED", "Нужны новые данные"));
    await waitFor(() => expect(screen.getByRole("button", {name: "Активировать"})).toBeEnabled());
    changeComment("Сохранить историю, прекратить работу"); fireEvent.click(screen.getByRole("button", {name: "Архивировать"}));
    await waitFor(() => expect(api.setStatus).toHaveBeenLastCalledWith(campaign, hypothesis, 8, "ARCHIVED", "Сохранить историю, прекратить работу"));
    await waitFor(() => expect(screen.queryByRole("button", {name: "Создать новую версию"})).not.toBeInTheDocument());
    expect(screen.queryByRole("region", {name: "Состояние гипотезы"})).not.toBeInTheDocument();
    expect(server.versions).toEqual(original.versions); expect(server.decisions).toEqual(original.decisions);
    expect(screen.getByText("Основания: Исходных наблюдений недостаточно")).toBeInTheDocument();
  });

  it("does not resubmit a successful create when refreshing the list fails", async () => {
    exists = false;
    api.list.mockResolvedValueOnce(listResponse()).mockRejectedValueOnce(new ApiError("Не удалось обновить список", 503)).mockImplementation(async () => listResponse());
    render(<HypothesisLifecyclePanel campaignId={campaign} sourceAnalysisId={analysis} />);
    const form = await screen.findByRole("form", {name: "Новая гипотеза"});
    fillSnapshot(form); fireEvent.submit(form);
    await waitFor(() => expect(screen.queryByRole("form", {name: "Новая гипотеза"})).not.toBeInTheDocument());
    expect(screen.getByRole("alert")).toHaveTextContent("Не удалось обновить список");
    expect(screen.getByRole("article", {name: "Выбранная гипотеза"})).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name: "Обновить список"}));
    await screen.findByRole("button", {name: `Открыть гипотезу ${snapshot.intervention}`});
    expect(api.create).toHaveBeenCalledTimes(1);
    expect(api.createVersion).not.toHaveBeenCalled();
  });
});

describe("version-specific evidence decisions", () => {
  it("keeps the approved criterion read-only and shows frozen decision results", async () => {
    server.decisions[0].experiment_results = {frozen: {result_summary: "Результат при решении"}};
    const form = await decisionForm();
    expect(within(form).getByLabelText("Проверенный критерий")).toHaveAttribute("readonly");
    expect(within(form).getByLabelText("Проверенный критерий")).toHaveValue(snapshot.verification_criterion);
    expect(screen.getByText(/Результат при решении/)).toBeInTheDocument();
  });

  it("offers decision sources only for the evaluated version", async () => {
    server.source_analyses.push({id: "other-analysis", version_id: v2id, status: "ACCEPTED", summary: "Другая версия"});
    const form = await decisionForm();
    expect(within(form).getAllByRole("checkbox", {name: `${analysis} · DRAFT`})).toHaveLength(1);
    expect(within(form).queryByRole("checkbox", {name: /other-analysis/})).not.toBeInTheDocument();
  });

  it("keeps an incomplete legacy version readable but requires a complete new formulation", async () => {
    server.versions[0].snapshot = {intervention: snapshot.intervention};
    server.latest_draft_version = server.versions[0];
    await openPanel();
    expect(screen.getByRole("button", {name: "Оценить версию 1"})).toBeDisabled();
    expect(screen.getByText(/В прежней версии не заполнена/)).toBeInTheDocument();
    expect(screen.getByRole("button", {name: "Создать новую версию"})).toBeEnabled();
    expect(api.recordDecision).not.toHaveBeenCalled();
  });

  it("permits final evaluation of CLOSED hypotheses without offering new formulations or review", async () => {
    server.status = "CLOSED";
    server.versions.push(version(v2id, 2, "SUBMITTED"));
    await openPanel();
    expect(screen.queryByRole("button", {name: "Создать новую версию"})).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "Утвердить версию 2"})).not.toBeInTheDocument();
    expect(screen.getByRole("button", {name: "Оценить версию 1"})).toBeEnabled();
    expect(screen.getByRole("button", {name: "Архивировать"})).toBeDisabled();
  });

  it("pins an existing experiment to the current approved version with an explicit reason", async () => {
    await openPanel();
    const form = screen.getByRole("form", {name: "Привязать черновик эксперимента"});
    const save = within(form).getByRole("button", {name: "Привязать к утверждённой версии"});
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("UUID существующего черновика эксперимента"), {target: {value: exactExperiment}});
    fireEvent.submit(form); expect(api.linkExperiment).not.toHaveBeenCalled();
    changeComment("Согласована точная формулировка"); fireEvent.submit(form);
    await waitFor(() => expect(api.linkExperiment).toHaveBeenCalledWith(campaign, hypothesis, 7, v1id, exactExperiment, "Согласована точная формулировка"));
    await waitFor(() => expect(within(form).getByLabelText("UUID существующего черновика эксперимента")).toHaveValue(""));
    expect(api.review).not.toHaveBeenCalled();
    expect(api.setStatus).not.toHaveBeenCalled();
  });

  it("preserves an experiment ID after a binding conflict without a retry", async () => {
    api.linkExperiment.mockRejectedValue(new ApiError("Утверждённая версия изменилась", 409));
    await openPanel(); changeComment();
    const form = screen.getByRole("form", {name: "Привязать черновик эксперимента"});
    fireEvent.change(within(form).getByLabelText("UUID существующего черновика эксперимента"), {target: {value: exactExperiment}});
    fireEvent.submit(form);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Утверждённая версия изменилась"));
    expect(within(form).getByLabelText("UUID существующего черновика эксперимента")).toHaveValue(exactExperiment);
    expect(api.linkExperiment).toHaveBeenCalledTimes(1);
  });

  async function decisionForm() {
    await openPanel(); fireEvent.click(screen.getByRole("button", {name: "Оценить версию 1"}));
    return screen.getByRole("form", {name: "Оценка версии 1"});
  }

  it("requires limitations for INCONCLUSIVE and records exact version and source links", async () => {
    const form = await decisionForm();
    const save = within(form).getByRole("button", {name: "Зафиксировать решение"});
    fireEvent.change(within(form).getByLabelText("Основания решения"), {target: {value: "Наблюдений недостаточно для оценки"}});
    expect(save).toBeDisabled(); fireEvent.submit(form); expect(api.recordDecision).not.toHaveBeenCalled();
    fireEvent.change(within(form).getByLabelText("Ограничения решения — по одной записи на строку"), {target: {value: "  Нет исходной доли \n\n Малая выборка "}});
    fireEvent.click(within(form).getByRole("checkbox", {name: `${analysis} · DRAFT`}));
    fireEvent.submit(form);
    await waitFor(() => expect(api.recordDecision).toHaveBeenCalledWith(campaign, hypothesis, {
      expected_revision: 7, version_id: v1id, result: "INCONCLUSIVE", criterion: snapshot.verification_criterion,
      evidence_summary: "Наблюдений недостаточно для оценки", limitations: ["Нет исходной доли", "Малая выборка"], experiment_ids: [], source_analysis_ids: [analysis],
    }));
  });

  it.each(["SUPPORTED", "NOT_SUPPORTED"] as const)("requires a COMPLETED experiment bound to the exact version for %s", async result => {
    server.experiments = [
      {id: exactExperiment, hypothesis_version_id: v1id, status: "COMPLETED", result_summary: "Наблюдённое изменение", limitations: ["Не причинная оценка"]},
      {id: otherExperiment, hypothesis_version_id: v2id, status: "COMPLETED", result_summary: "Другая версия", limitations: []},
      {id: runningExperiment, hypothesis_version_id: v1id, status: "RUNNING", result_summary: null, limitations: []},
    ];
    const form = await decisionForm();
    fireEvent.change(within(form).getByLabelText("Результат проверки"), {target: {value: result}});
    fireEvent.change(within(form).getByLabelText("Основания решения"), {target: {value: "Завершённое наблюдение по критерию"}});
    expect(within(form).queryByRole("checkbox", {name: new RegExp(otherExperiment)})).not.toBeInTheDocument();
    expect(within(form).queryByRole("checkbox", {name: new RegExp(runningExperiment)})).not.toBeInTheDocument();
    expect(within(form).getByRole("button", {name: "Зафиксировать решение"})).toBeDisabled();
    fireEvent.submit(form); expect(api.recordDecision).not.toHaveBeenCalled();
    fireEvent.click(within(form).getByRole("checkbox", {name: new RegExp(exactExperiment)}));
    fireEvent.submit(form);
    await waitFor(() => expect(api.recordDecision).toHaveBeenCalledTimes(1));
    expect(api.recordDecision).toHaveBeenCalledWith(campaign, hypothesis, expect.objectContaining({result, version_id: v1id, expected_revision: 7, experiment_ids: [exactExperiment]}));
    expect(server.experiments[1].hypothesis_version_id).toBe(v2id);
  });

  it("preserves decision evidence after a revision conflict and never retries automatically", async () => {
    api.recordDecision.mockRejectedValue(new ApiError("Решение конфликтует с новой ревизией", 409));
    const form = await decisionForm();
    fireEvent.change(within(form).getByLabelText("Основания решения"), {target: {value: "Сохранить введённые основания"}});
    fireEvent.change(within(form).getByLabelText("Ограничения решения — по одной записи на строку"), {target: {value: "Нет результата"}});
    fireEvent.submit(form);
    await waitFor(() => expect(within(form).getByRole("alert")).toHaveTextContent("Решение конфликтует"));
    expect(within(form).getByLabelText("Основания решения")).toHaveValue("Сохранить введённые основания");
    expect(within(form).getByLabelText("Ограничения решения — по одной записи на строку")).toHaveValue("Нет результата");
    expect(api.recordDecision).toHaveBeenCalledTimes(1);
    expect(server.decisions).toHaveLength(1);
  });
});
