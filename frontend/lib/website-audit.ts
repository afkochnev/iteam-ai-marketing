import { request } from "@/lib/api";
import type { WebsiteSourceRef } from "@/lib/website-content";
import type { WebsiteInventoryEntry } from "@/lib/website-inventory";

export interface AuditCriteria { topics: string[]; max_observation_age_seconds: number | null }
export interface AuditObservationRef { id: string; observation_hash: string; observed_at: string }
export type AuditAgeReview = "NOT_ASSESSED" | "EXCEEDS_EXPLICIT_MAX_AGE" | "WITHIN_EXPLICIT_MAX_AGE";
export interface AuditLink {
  state: "UNVERIFIED" | "NOT_OBSERVED" | "HTTP_SUCCESS_AS_OBSERVED" | "HTTP_NOT_FOUND_AS_OBSERVED" | "REDIRECT_AS_OBSERVED" | "HTTP_ERROR_AS_OBSERVED";
  reason: string; url: string | null; http_status: number | null;
  source_ref: { site_snapshot_id: string; snapshot_hash: string; page_id: number; page_type: "posts" | "pages" } | null;
  current_reachability: "NOT_OBSERVED";
}
export interface AuditEntry {
  entry_key: string | null; title: string | null; mapping_state: "MANAGED_EXACT_BRIDGE" | "UNVERIFIED";
  assessment_state: "AS_OBSERVED" | "NOT_OBSERVED"; reasons: string[]; retained_source_review_reasons: string[];
  source_ref: WebsiteSourceRef | null; preparation_ref: WebsiteInventoryEntry["preparation_ref"];
  receipt_ref: WebsiteInventoryEntry["receipt_ref"]; observation_ref: AuditObservationRef | null;
  text_sha256: string | null; observation_age_seconds: number | null; age_review: AuditAgeReview;
  links: AuditLink[]; links_complete: false; stored_link_limit_reached: boolean; can_update: false; can_restore: false;
}
interface AuditMatch { entry_keys: string[]; observation_refs: AuditObservationRef[] }
export interface AuditGroup extends AuditMatch { text_sha256: string }
export interface AuditPhraseFinding extends AuditMatch {
  phrase: string; status: "NOT_ASSESSED" | "PHRASE_OBSERVED" | "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS";
}
export interface WebsiteAudit {
  version: 1; campaign_id: string; checked_at: string; scope: "STORED_PARTIAL_AUDIT"; complete_inventory: false;
  limit_per_source: 100; inventory_limit_reached: boolean; observation_limit_reached: boolean; criteria: AuditCriteria;
  entries: AuditEntry[];
  duplicates: { status: "EXACT_TEXT_GROUPS_AS_OBSERVED" | "NOT_ASSESSED"; comparison_scheme: "NFC_WHITESPACE_CASE_SENSITIVE_STORED_PUBLIC_TEXT_V1";
    field: "STORED_PUBLIC_BODY_TEXT"; usable_entries: number; groups: AuditGroup[] };
  topic_coverage: { status: "AS_OBSERVED" | "NOT_ASSESSED"; comparison_scheme: "NFC_CASEFOLD_WHITESPACE_LITERAL_V1";
    field: "STORED_PUBLIC_BODY_TEXT"; topics: AuditPhraseFinding[] };
  semantic_duplicates_status: "NOT_ASSESSED"; semantic_topic_gaps_status: "NOT_ASSESSED";
  semantic_staleness_status: "NOT_ASSESSED"; authenticated_metadata_freshness: "NOT_ASSESSED";
  current_reachability: "NOT_OBSERVED"; web_metrics_status: "NOT_IMPLEMENTED";
  external_reads: 0; model_calls: 0; business_mutations: 0; can_update: false; can_restore: false;
}

export const websiteAuditApi = {
  read: (campaignId: string, criteria: AuditCriteria, signal?: AbortSignal) => {
    const query = new URLSearchParams();
    for (const phrase of criteria.topics) query.append("topic", phrase);
    if (criteria.max_observation_age_seconds !== null) query.set("max_observation_age_seconds", String(criteria.max_observation_age_seconds));
    return request<WebsiteAudit>(`/campaigns/${encodeURIComponent(campaignId)}/website-audit${query.size ? `?${query}` : ""}`, { signal });
  },
};

function record(value: unknown): value is Record<string, unknown> { return value !== null && typeof value === "object" && !Array.isArray(value); }
function text(value: unknown): value is string { return typeof value === "string"; }
function nullableText(value: unknown) { return value === null || text(value); }
function hash(value: unknown) { return text(value) && /^[0-9a-f]{64}$/.test(value); }
function id(value: unknown) { return text(value) && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value); }
function date(value: unknown) { return text(value) && Number.isFinite(Date.parse(value)); }
function integer(value: unknown, min: number, max: number) { return Number.isSafeInteger(value) && Number(value) >= min && Number(value) <= max; }
function strings(value: unknown, limit: number) { return Array.isArray(value) && value.length <= limit && value.every(text); }
function observation(value: unknown) { return record(value) && id(value.id) && hash(value.observation_hash) && date(value.observed_at); }
function source(value: unknown) { return record(value) && ["content_item_id", "content_version_id", "approval_id"].every(key => id(value[key])) && integer(value.version_number, 1, Number.MAX_SAFE_INTEGER) && hash(value.source_snapshot_hash); }
function safeAddress(value: unknown) {
  if (value === null) return true;
  if (!text(value) || value.length > 2048 || /[\u0000-\u0020\u007f\\]/u.test(value) || /^[a-z][a-z0-9+.-]*:\/\/[^/?#]*@/iu.test(value)) return false;
  try { const url = new URL(value); return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password && !url.hash; }
  catch { return false; }
}
function entry(value: unknown) {
  if (!record(value) || !nullableText(value.entry_key) || !nullableText(value.title) || !["MANAGED_EXACT_BRIDGE", "UNVERIFIED"].includes(String(value.mapping_state)) ||
    !["AS_OBSERVED", "NOT_OBSERVED"].includes(String(value.assessment_state)) || !strings(value.reasons, 100) || !strings(value.retained_source_review_reasons, 100) ||
    value.can_update !== false || value.can_restore !== false || value.links_complete !== false || typeof value.stored_link_limit_reached !== "boolean" ||
    !["NOT_ASSESSED", "EXCEEDS_EXPLICIT_MAX_AGE", "WITHIN_EXPLICIT_MAX_AGE"].includes(String(value.age_review))) return false;
  if (value.source_ref !== null && !source(value.source_ref)) return false;
  if (value.preparation_ref !== null && (!record(value.preparation_ref) || !id(value.preparation_ref.preparation_id) || !id(value.preparation_ref.studio_version_id) || !hash(value.preparation_ref.preparation_hash) || !hash(value.preparation_ref.studio_snapshot_hash))) return false;
  if (value.receipt_ref !== null && (!record(value.receipt_ref) || !["placement_id", "original_version_id", "current_version_id"].every(key => id(value.receipt_ref && (value.receipt_ref as Record<string, unknown>)[key])) ||
    !nullableText(value.receipt_ref.server_target_id) || !(value.receipt_ref.current_revision_id === null || id(value.receipt_ref.current_revision_id)) || !(value.receipt_ref.current_confirmed_at === null || date(value.receipt_ref.current_confirmed_at)))) return false;
  if (value.assessment_state === "AS_OBSERVED") {
    if (!text(value.entry_key) || value.mapping_state !== "MANAGED_EXACT_BRIDGE" || !source(value.source_ref) || value.preparation_ref === null || value.receipt_ref === null || !observation(value.observation_ref) || !hash(value.text_sha256) || !integer(value.observation_age_seconds, 0, Number.MAX_SAFE_INTEGER)) return false;
  } else if (value.observation_ref !== null || value.text_sha256 !== null || value.observation_age_seconds !== null || value.age_review !== "NOT_ASSESSED") return false;
  return Array.isArray(value.links) && value.links.length <= 50 && value.links.every(link => record(link) && safeAddress(link.url) && text(link.reason) &&
    ["UNVERIFIED", "NOT_OBSERVED", "HTTP_SUCCESS_AS_OBSERVED", "HTTP_NOT_FOUND_AS_OBSERVED", "REDIRECT_AS_OBSERVED", "HTTP_ERROR_AS_OBSERVED"].includes(String(link.state)) &&
    (link.http_status === null || integer(link.http_status, 100, 599)) && link.current_reachability === "NOT_OBSERVED" &&
    (link.source_ref === null || record(link.source_ref) && id(link.source_ref.site_snapshot_id) && hash(link.source_ref.snapshot_hash) && integer(link.source_ref.page_id, 1, Number.MAX_SAFE_INTEGER) && ["posts", "pages"].includes(String(link.source_ref.page_type))));
}

/** Fail closed before showing audit findings if their source-bound read contract is unsupported. */
export function readWebsiteAudit(value: unknown, campaignId: string): WebsiteAudit | null {
  if (!record(value) || value.version !== 1 || value.campaign_id !== campaignId || !date(value.checked_at) || value.scope !== "STORED_PARTIAL_AUDIT" || value.complete_inventory !== false || value.limit_per_source !== 100 ||
    typeof value.inventory_limit_reached !== "boolean" || typeof value.observation_limit_reached !== "boolean" || value.can_update !== false || value.can_restore !== false ||
    value.external_reads !== 0 || value.model_calls !== 0 || value.business_mutations !== 0 || value.current_reachability !== "NOT_OBSERVED" || value.web_metrics_status !== "NOT_IMPLEMENTED" ||
    !["semantic_duplicates_status", "semantic_topic_gaps_status", "semantic_staleness_status", "authenticated_metadata_freshness"].every(key => value[key] === "NOT_ASSESSED") ||
    !record(value.criteria) || !Array.isArray(value.criteria.topics) || value.criteria.topics.length > 20 || !value.criteria.topics.every(phrase => text(phrase) && phrase.trim().length > 0 && phrase.length <= 200 && !/[\u0000-\u001f\u007f]/u.test(phrase)) ||
    !(value.criteria.max_observation_age_seconds === null || integer(value.criteria.max_observation_age_seconds, 1, 31536000)) || !Array.isArray(value.entries) || value.entries.length > 100 || !value.entries.every(entry)) return null;
  if (!record(value.duplicates) || !["EXACT_TEXT_GROUPS_AS_OBSERVED", "NOT_ASSESSED"].includes(String(value.duplicates.status)) || value.duplicates.comparison_scheme !== "NFC_WHITESPACE_CASE_SENSITIVE_STORED_PUBLIC_TEXT_V1" || value.duplicates.field !== "STORED_PUBLIC_BODY_TEXT" || !integer(value.duplicates.usable_entries, 0, 100) || !Array.isArray(value.duplicates.groups) || value.duplicates.groups.length > 50 ||
    !record(value.topic_coverage) || !["AS_OBSERVED", "NOT_ASSESSED"].includes(String(value.topic_coverage.status)) || value.topic_coverage.comparison_scheme !== "NFC_CASEFOLD_WHITESPACE_LITERAL_V1" || value.topic_coverage.field !== "STORED_PUBLIC_BODY_TEXT" || !Array.isArray(value.topic_coverage.topics) || value.topic_coverage.topics.length !== value.criteria.topics.length) return null;
  const rows = new Map((value.entries as AuditEntry[]).filter(row => row.entry_key !== null).map(row => [row.entry_key, row]));
  if (rows.size !== (value.entries as AuditEntry[]).filter(row => row.entry_key !== null).length) return null;
  const usable = (value.entries as AuditEntry[]).filter(row => row.assessment_state === "AS_OBSERVED" && !row.reasons.includes("EMPTY_STORED_PUBLIC_TEXT")).length;
  const maximum = value.criteria.max_observation_age_seconds;
  if (value.duplicates.usable_entries !== usable || value.duplicates.status !== (usable >= 2 ? "EXACT_TEXT_GROUPS_AS_OBSERVED" : "NOT_ASSESSED") ||
    value.topic_coverage.status !== (value.criteria.topics.length && usable ? "AS_OBSERVED" : "NOT_ASSESSED") ||
    (value.entries as AuditEntry[]).some(row => row.assessment_state === "AS_OBSERVED" && (maximum === null ? row.age_review !== "NOT_ASSESSED" : row.age_review === "NOT_ASSESSED"))) return null;
  function match(item: Record<string, unknown>) {
    if (!strings(item.entry_keys, 100) || new Set(item.entry_keys as string[]).size !== (item.entry_keys as string[]).length || !Array.isArray(item.observation_refs) || item.observation_refs.length !== (item.entry_keys as string[]).length || !item.observation_refs.every(observation)) return false;
    return (item.entry_keys as string[]).every((key, index) => {
      const row = rows.get(key), ref = (item.observation_refs as AuditObservationRef[])[index];
      return row?.assessment_state === "AS_OBSERVED" && row.observation_ref?.id === ref.id && row.observation_ref.observation_hash === ref.observation_hash && row.observation_ref.observed_at === ref.observed_at;
    });
  }
  if (!value.duplicates.groups.every(group => record(group) && hash(group.text_sha256) && match(group) && (group.entry_keys as string[]).length >= 2 &&
    new Set(group.entry_keys as string[]).size === (group.entry_keys as string[]).length && (group.entry_keys as string[]).every(key => rows.get(key)?.text_sha256 === group.text_sha256))) return null;
  const phrases = value.criteria.topics;
  if (!value.topic_coverage.topics.every((finding, index) => record(finding) && finding.phrase === phrases[index] &&
    ["NOT_ASSESSED", "PHRASE_OBSERVED", "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS"].includes(String(finding.status)) && match(finding) &&
    (finding.status === "NOT_ASSESSED") === (usable === 0) &&
    (finding.status === "PHRASE_OBSERVED" ? (finding.entry_keys as string[]).length > 0 : (finding.entry_keys as string[]).length === 0))) return null;
  return value as unknown as WebsiteAudit;
}
