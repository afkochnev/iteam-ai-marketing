import { request } from "@/lib/api";
import type { WebsiteSourceRef } from "@/lib/website-content";

export interface WebsitePageObservation {
  id: string; campaign_id: string; placement_id: string;
  current_version_id: string; current_revision_id: string | null;
  current_hash: string; source_ref: WebsiteSourceRef;
  observation_hash: string; observed_at: string;
  body: { html: string; text: string; title: string; sha256: string; canonical_url: string; hash_scheme?: string };
  links: Array<{ url: string | null; state: string; reason: string; source_ref: unknown }>;
  source_refs: unknown[];
}
export type WebsiteRevisionStatus = "PROPOSED" | "APPROVED" | "CANCELLED" | "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "UNKNOWN";
export interface WebsiteRevisionProposal {
  id: string; campaign_id: string; placement_id: string; proposal_hash: string;
  mode: "update" | "restore"; status: WebsiteRevisionStatus;
  expected_current_version_id: string; expected_current_revision_id: string | null;
  expected_current_hash: string; candidate_preparation_id: string;
  candidate_preparation_hash: string; candidate_studio_hash: string;
  observation_id: string; observation_hash: string;
  source_ref: WebsiteSourceRef; candidate_source_ref: WebsiteSourceRef;
  snapshot: Record<string, unknown>;
  diff: Array<{ field: string; before: unknown; after: unknown; unified_diff: string }>;
  approved_by: string | null; approved_at: string | null; cancelled_at: string | null;
  execution_revision_id: string | null; created_at: string; expires_at: string;
  execution_status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "UNKNOWN" | null;
  failure_code: string | null; execution_evidence: unknown[];
}
export interface WebsiteMaintenance {
  version: 1; campaign_id: string;
  observations: WebsitePageObservation[]; proposals: WebsiteRevisionProposal[];
  capabilities: { capture: boolean; update: boolean; restore: boolean; live_model: false };
  restore_candidate_preparation_ids?: string[];
}
export interface WebsiteCurrentReceipt {
  placement_id: string; expected_current_version_id: string;
  expected_current_revision_id: string | null; expected_current_hash: string;
}
export interface WebsiteRevisionCreate extends WebsiteCurrentReceipt {
  command_id: string; observation_id: string; mode: "update" | "restore";
  candidate_preparation_id: string; expected_candidate_preparation_hash: string;
  expected_candidate_studio_hash: string;
}
function campaignPath(id: string) { return `/campaigns/${encodeURIComponent(id)}`; }
function proposalPath(id: string) { return `/website-revision-proposals/${encodeURIComponent(id)}`; }
function post(value: unknown): RequestInit { return { method: "POST", body: JSON.stringify(value) }; }

export const websiteMaintenanceApi = {
  list: (campaignId: string, signal?: AbortSignal, placementId?: string) => request<WebsiteMaintenance>(
    `${campaignPath(campaignId)}/website-maintenance${placementId ? `?placement_id=${encodeURIComponent(placementId)}` : ""}`, { signal }
  ),
  capture: (campaignId: string, value: WebsiteCurrentReceipt & { command_id: string; link_limit: number }) =>
    request<WebsitePageObservation>(`${campaignPath(campaignId)}/website-observations/capture`, post(value)),
  create: (campaignId: string, value: WebsiteRevisionCreate) => request<WebsiteRevisionProposal>(
    `${campaignPath(campaignId)}/website-revision-proposals`, post(value)
  ),
  get: (id: string, signal?: AbortSignal) => request<WebsiteRevisionProposal>(proposalPath(id), { signal }),
  approve: (id: string, expectedHash: string, historical: boolean) => request<WebsiteRevisionProposal>(
    `${proposalPath(id)}/approve`, post({ expected_proposal_hash: expectedHash, acknowledges_diff: true,
      acknowledges_historical_source: historical })
  ),
  execute: (id: string, value: Omit<WebsiteCurrentReceipt, "placement_id"> & { command_id: string; expected_proposal_hash: string }) =>
    request<WebsiteRevisionProposal>(`${proposalPath(id)}/execute`, post(value)),
  cancel: (id: string, expectedHash: string) => request<WebsiteRevisionProposal>(
    `${proposalPath(id)}/cancel`, post({ expected_proposal_hash: expectedHash })
  ),
  reconcile: (id: string, expectedHash: string) => request<WebsiteRevisionProposal>(
    `${proposalPath(id)}/reconcile`, post({ expected_proposal_hash: expectedHash })
  ),
};

export const REVISION_STATUS_LABELS: Record<WebsiteRevisionStatus, string> = {
  PROPOSED: "Предложение подготовлено", APPROVED: "Точная версия согласована",
  CANCELLED: "Отменено", QUEUED: "Запись ожидает исполнителя", RUNNING: "Исполнитель выполняет запись",
  SUCCEEDED: "Версия подтверждена исполнителем", FAILED: "Исполнитель сообщил об ошибке",
  UNKNOWN: "Результат записи неизвестен — требуется сверка",
};

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
function string(value: unknown): value is string { return typeof value === "string" && value.length > 0; }
function hash(value: unknown): value is string { return typeof value === "string" && /^[0-9a-f]{64}$/.test(value); }
function nullableString(value: unknown) { return value === null || typeof value === "string"; }
function booleanFields(value: unknown, keys: string[]) {
  return record(value) && keys.every((key) => typeof value[key] === "boolean");
}
function stringFields(value: unknown, keys: string[]) {
  return record(value) && keys.every((key) => typeof value[key] === "string");
}
function source(value: unknown) {
  return record(value) && ["content_item_id", "content_version_id", "approval_id"].every((key) => string(value[key])) &&
    Number.isSafeInteger(value.version_number) && Number(value.version_number) > 0 && hash(value.source_snapshot_hash);
}

/** Fail closed before rendering controls if an older/future API cannot prove this contract. */
export function readWebsiteMaintenance(value: unknown, campaignId: string): WebsiteMaintenance | null {
  if (!record(value) || value.version !== 1 || value.campaign_id !== campaignId || !record(value.capabilities) ||
      value.capabilities.live_model !== false || !booleanFields(value.capabilities, ["capture", "update", "restore"]) ||
      !Array.isArray(value.observations) || value.observations.length > 100 ||
      !Array.isArray(value.proposals) || value.proposals.length > 100) return null;
  if (!value.observations.every((item: unknown) => record(item) && item.campaign_id === campaignId &&
      ["id", "placement_id", "current_version_id"].every((key) => string(item[key])) && nullableString(item.current_revision_id) &&
      hash(item.current_hash) && hash(item.observation_hash) && source(item.source_ref) && string(item.observed_at) &&
      Number.isFinite(Date.parse(item.observed_at)) && record(item.body) &&
      stringFields(item.body, ["html", "text", "title", "canonical_url"]) && hash(item.body.sha256) &&
      Array.isArray(item.source_refs) && Array.isArray(item.links) && item.links.every((link: unknown) => record(link) &&
        nullableString(link.url) && typeof link.state === "string" && typeof link.reason === "string"))) return null;
  if (!value.proposals.every((item: unknown) => record(item) && item.campaign_id === campaignId &&
      ["id", "placement_id", "expected_current_version_id", "candidate_preparation_id", "observation_id"].every((key) => string(item[key])) &&
      nullableString(item.expected_current_revision_id) && ["update", "restore"].includes(String(item.mode)) &&
      Object.hasOwn(REVISION_STATUS_LABELS, String(item.status)) &&
      ["proposal_hash", "expected_current_hash", "candidate_preparation_hash", "candidate_studio_hash", "observation_hash"].every((key) => hash(item[key])) &&
      source(item.source_ref) && source(item.candidate_source_ref) && record(item.snapshot) &&
      ["approved_by", "approved_at", "cancelled_at", "execution_revision_id"].every((key) => nullableString(item[key])) &&
      (item.execution_status === null || ["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "UNKNOWN"].includes(String(item.execution_status))) &&
      nullableString(item.failure_code) && Array.isArray(item.execution_evidence) &&
      ["created_at", "expires_at"].every((key) => string(item[key]) && Number.isFinite(Date.parse(item[key] as string))) &&
      Array.isArray(item.diff) && item.diff.every((change: unknown) => record(change) && string(change.field) && typeof change.unified_diff === "string"))) return null;
  if (value.restore_candidate_preparation_ids !== undefined && (!Array.isArray(value.restore_candidate_preparation_ids) || value.restore_candidate_preparation_ids.length > 100 ||
      !value.restore_candidate_preparation_ids.every(string))) return null;
  return value as unknown as WebsiteMaintenance;
}
