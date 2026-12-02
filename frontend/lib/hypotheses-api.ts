import { request } from "@/lib/api";

export type HypothesisStatus = "DRAFT" | "ACTIVE" | "PAUSED" | "CLOSED" | "ARCHIVED";
export type HypothesisReviewStatus = "DRAFT" | "SUBMITTED" | "APPROVED" | "REJECTED";
export type HypothesisDecisionResult = "SUPPORTED" | "NOT_SUPPORTED" | "INCONCLUSIVE" | "SUPERSEDED";

export interface HypothesisSnapshot {
  audience: string;
  problem: string;
  intervention: string;
  causal_mechanism: string;
  kpi: string;
  expected_direction: string;
  expected_effect: string;
  baseline: string;
  target: string;
  measurement_window: string;
  verification_criterion: string;
  assumptions: string[];
  exclusions: string[];
  evidence_references: string[];
}

export interface HypothesisVersion {
  id: string;
  hypothesis_id: string;
  version_number: number;
  supersedes_version_id: string | null;
  schema_version: number;
  snapshot: Partial<HypothesisSnapshot> & Record<string, unknown>;
  snapshot_hash: string;
  created_by: string;
  source: string;
  created_at: string;
  review_status: HypothesisReviewStatus;
}

export interface HypothesisListItem {
  id: string;
  created_at: string;
  status: HypothesisStatus;
  revision: number;
  latest_draft_version: HypothesisVersion | null;
  approved_version_id: string | null;
}

export interface HypothesisList {
  items: HypothesisListItem[];
  total: number;
  limit: number;
  offset: number;
  as_of: string;
  can_edit: boolean;
  can_approve: boolean;
}

export interface HypothesisEvent {
  id: string;
  event_type: string;
  version_id: string | null;
  actor_id: string;
  comment: string | null;
  created_at: string;
  data?: Record<string, unknown>;
}

export interface HypothesisDecision {
  id: string;
  version_id: string;
  result: HypothesisDecisionResult;
  criterion: string;
  evidence_summary: string;
  limitations: string[];
  experiment_ids: string[];
  source_analysis_ids: string[];
  experiment_results?: Record<string, unknown>;
  created_by: string;
  created_at: string;
}

export interface HypothesisExperimentReference {
  id: string;
  status: string;
  hypothesis_version_id: string;
  result_summary: string | null;
  limitations: string[];
}

export interface HypothesisDetail extends HypothesisListItem {
  can_edit: boolean;
  can_approve: boolean;
  versions: HypothesisVersion[];
  events: HypothesisEvent[];
  decisions: HypothesisDecision[];
  source_analyses: Array<{id: string; version_id?: string; status: string; summary: string; snapshot_hash?: string; created_at?: string}>;
  experiments: HypothesisExperimentReference[];
}

export interface HypothesisCreateInput {
  snapshot: HypothesisSnapshot;
  source: string;
  source_analysis_id?: string | null;
}
export interface HypothesisVersionInput extends HypothesisCreateInput {
  expected_revision: number;
  expected_version_id: string;
  preserves_causal_identity: true;
  change_summary: string;
}
export interface HypothesisDecisionInput {
  expected_revision: number;
  version_id: string;
  result: HypothesisDecisionResult;
  criterion: string;
  evidence_summary: string;
  limitations: string[];
  experiment_ids: string[];
  source_analysis_ids: string[];
}

const base = (campaignId: string) => `/campaigns/${encodeURIComponent(campaignId)}/hypotheses`;
const subject = (campaignId: string, hypothesisId: string) => `${base(campaignId)}/${encodeURIComponent(hypothesisId)}`;
const json = (body: unknown): RequestInit => ({method: "POST", body: JSON.stringify(body)});

export const hypothesesApi = {
  list: (campaignId: string, offset = 0) => request<HypothesisList>(`${base(campaignId)}?limit=50&offset=${offset}`),
  get: (campaignId: string, hypothesisId: string) => request<HypothesisDetail>(subject(campaignId, hypothesisId)),
  create: (campaignId: string, body: HypothesisCreateInput) => request<HypothesisDetail>(base(campaignId), json(body)),
  createVersion: (campaignId: string, hypothesisId: string, body: HypothesisVersionInput) => request<HypothesisDetail>(`${subject(campaignId, hypothesisId)}/versions`, json(body)),
  review: (campaignId: string, hypothesisId: string, version: number, decision: "submit" | "approve" | "reject", expected_revision: number, comment: string) => request<HypothesisDetail>(`${subject(campaignId, hypothesisId)}/versions/${version}/${decision}`, json({expected_revision, comment})),
  setStatus: (campaignId: string, hypothesisId: string, expected_revision: number, status: HypothesisStatus, comment: string) => request<HypothesisDetail>(`${subject(campaignId, hypothesisId)}/status`, json({expected_revision, status, comment})),
  recordDecision: (campaignId: string, hypothesisId: string, body: HypothesisDecisionInput) => request<HypothesisDetail>(`${subject(campaignId, hypothesisId)}/decisions`, json(body)),
  linkExperiment: (campaignId: string, hypothesisId: string, expected_revision: number, version_id: string, experiment_id: string, comment: string) => request<HypothesisDetail>(`${subject(campaignId, hypothesisId)}/experiments`, json({expected_revision, version_id, experiment_id, comment})),
};
