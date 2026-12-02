import { afterEach, describe, expect, it, vi } from "vitest";
import { hypothesesApi, type HypothesisCreateInput, type HypothesisDecisionInput, type HypothesisVersionInput } from "@/lib/hypotheses-api";

const campaign = "campaign/with space";
const hypothesis = "hypothesis/?other";
const base = "/api/v1/campaigns/campaign%2Fwith%20space/hypotheses";
const subject = `${base}/hypothesis%2F%3Fother`;
const create: HypothesisCreateInput = {
  source: "operator", source_analysis_id: "analysis-exact",
  snapshot: {audience: "Audience", problem: "Problem", intervention: "Intervention", causal_mechanism: "Mechanism",
    kpi: "KPI", expected_direction: "up", expected_effect: "unknown", baseline: "unknown", target: "80%",
    measurement_window: "14 days UTC", verification_criterion: "Compare observations", assumptions: ["one"], exclusions: [], evidence_references: ["source:1"]},
};
const version: HypothesisVersionInput = {...create, expected_revision: 17, expected_version_id: "immutable-base", preserves_causal_identity: true, change_summary: "Clarified measurement window"};
const decision: HypothesisDecisionInput = {expected_revision: 19, version_id: "version-exact", result: "INCONCLUSIVE", criterion: "criterion", evidence_summary: "Insufficient data", limitations: ["No baseline"], experiment_ids: ["experiment-exact"], source_analysis_ids: ["analysis-exact"]};
afterEach(() => vi.restoreAllMocks());

describe("hypothesis lifecycle HTTP contract", () => {
  it.each([0, 50])("lists a bounded page at offset %s with cookie authentication and no write body", async offset => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({items: [], offset})));
    await expect(hypothesesApi.list(campaign, offset)).resolves.toEqual({items: [], offset});
    const [url, options] = fetch.mock.calls[0]; const parsed = new URL(String(url));
    expect(parsed.pathname).toBe(base);
    expect(Object.fromEntries(parsed.searchParams)).toEqual({limit: "50", offset: String(offset)});
    expect(options).toEqual(expect.objectContaining({credentials: "include"}));
    expect(options?.body).toBeUndefined();
    expect(new Headers(options?.headers).has("Content-Type")).toBe(false);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("loads one exact encoded hypothesis without a mutation", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({id: hypothesis, revision: 17})));
    await expect(hypothesesApi.get(campaign, hypothesis)).resolves.toEqual({id: hypothesis, revision: 17});
    expect(new URL(String(fetch.mock.calls[0][0])).pathname).toBe(subject);
    expect(fetch.mock.calls[0][1]?.body).toBeUndefined();
  });

  it.each([
    ["create", base, create, () => hypothesesApi.create(campaign, create)],
    ["immutable version", `${subject}/versions`, version, () => hypothesesApi.createVersion(campaign, hypothesis, version)],
    ["pause", `${subject}/status`, {expected_revision: 18, status: "PAUSED", comment: "Waiting for data"}, () => hypothesesApi.setStatus(campaign, hypothesis, 18, "PAUSED", "Waiting for data")],
    ["decision", `${subject}/decisions`, decision, () => hypothesesApi.recordDecision(campaign, hypothesis, decision)],
    ["bind existing experiment", `${subject}/experiments`, {expected_revision: 23, version_id: "version-exact", experiment_id: "experiment-draft", comment: "Pin the approved formulation"}, () => hypothesesApi.linkExperiment(campaign, hypothesis, 23, "version-exact", "experiment-draft", "Pin the approved formulation")],
  ] as const)("sends the exact %s command once through the normal request wrapper", async (_name, path, body, invoke) => {
    const returned = {id: hypothesis, revision: 20};
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(returned)));
    await expect(invoke()).resolves.toEqual(returned);
    const [url, options] = fetch.mock.calls[0];
    expect(new URL(String(url)).pathname).toBe(path);
    expect(options).toEqual(expect.objectContaining({method: "POST", credentials: "include"}));
    expect(new Headers(options?.headers).get("Content-Type")).toBe("application/json");
    expect(JSON.parse(String(options?.body))).toEqual(body);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it.each(["submit", "approve", "reject"] as const)("binds %s to the exact numbered version and expected revision", async command => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}"));
    await hypothesesApi.review(campaign, hypothesis, 4, command, 21, "Exact decision reason");
    expect(new URL(String(fetch.mock.calls[0][0])).pathname).toBe(`${subject}/versions/4/${command}`);
    expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toEqual({expected_revision: 21, comment: "Exact decision reason"});
    expect(fetch.mock.calls[0][1]?.method).toBe("POST");
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("preserves a 409 conflict and performs no hidden fetch or mutation retry", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({error: {code: "HYPOTHESIS_REVISION_CONFLICT", message: "Refresh history"}}), {status: 409}));
    await expect(hypothesesApi.createVersion(campaign, hypothesis, version)).rejects.toMatchObject({status: 409, code: "HYPOTHESIS_REVISION_CONFLICT", message: "Refresh history"});
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(version.expected_revision).toBe(17);
    expect(version.expected_version_id).toBe("immutable-base");
  });
});
