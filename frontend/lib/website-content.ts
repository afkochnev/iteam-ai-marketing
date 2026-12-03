import { request } from "@/lib/api";

export interface WebsiteBlock {
  key: string;
  kind: "heading" | "paragraph" | "list";
  text: string;
  level: 2 | 3 | 4 | null;
  items: string[];
}

export interface WebsiteMetadata {
  version: 1;
  seo_title: string;
  meta_description: string;
  excerpt: string;
  slug: string;
  category_ids: number[];
  tag_ids: number[];
  blocks: WebsiteBlock[];
  illustrations: Array<{
    asset_version_id: string; snapshot_hash: string; alt: string; caption: string;
    placement: "featured" | "inline"; after_block_key: string | null;
  }>;
  internal_links: Array<{ page_id: number; url: string; anchor: string; block_key: string }>;
  cta: { text: string; url: string | null } | null;
}

export interface WebsiteSourceRef {
  content_item_id: string; content_version_id: string; version_number: number;
  approval_id: string; source_snapshot_hash: string;
}

export interface WebsiteSiteRef {
  server_target_id: string; capability_snapshot_id: string;
}

export interface WebsitePreparationResult {
  schema_version: 1;
  source_ref: WebsiteSourceRef;
  site_ref: WebsiteSiteRef;
  sufficient: boolean;
  article_proposal: { title: string; body: string; website: WebsiteMetadata } | null;
  placement_proposal: {
    server_target_id: string; suggested_at_utc: string | null; display_timezone: string; reason: string;
  } | null;
  source_refs: Array<{
    proposal_path: string; source_version_id: string;
    source_section_key: string | null; source_id: string | null;
  }>;
  content_change: {
    classification: "PRESENTATION_ONLY" | "SUBSTANTIVE_PROPOSED";
    change_summary: string[]; requires_writer_revision: boolean;
  };
  gaps: string[]; warnings: string[]; limitations: string[];
}

export interface WebsitePreparation {
  id: string; task_id: string; root_budget_id: string; campaign_id: string;
  source_ref: WebsiteSourceRef; site_ref: WebsiteSiteRef; input_digest: string;
  model: string | null; status: string; model_request_limit: number;
  model_requests_used: number; tool_calls_used: number;
  budget_limits: Record<string, unknown>; revoked_at: string | null;
  source_snapshot?: { title: string; body: string };
  parent_preparation_id?: string | null;
  authorized_by: string | null; authorized_at: string | null;
  result: Record<string, unknown> | null; preparation_hash: string | null;
  studio_version_id: string | null; studio_snapshot_hash: string | null;
  writer_revision_task_id: string | null; approved_by: string | null;
  approved_at: string | null; support: Record<string, unknown>; created_at: string;
}

export interface WebsiteSiteSnapshot {
  id: string; server_target_id: string; origin: string; snapshot_hash: string;
  snapshot: Record<string, unknown>; created_at: string;
}

export interface WebsiteModelConsent {
  expected_input_digest: string; expected_model: string;
  max_model_requests: 1 | 2; max_input_tokens: number; max_output_tokens: number;
  max_tool_calls: number; deadline: string; acknowledges_potential_cost: true;
}

function campaignPath(id: string) { return `/campaigns/${encodeURIComponent(id)}`; }
function preparationPath(id: string) { return `/website-preparations/${encodeURIComponent(id)}`; }
function post(body?: unknown): RequestInit {
  return body === undefined ? { method: "POST" } : { method: "POST", body: JSON.stringify(body) };
}

export const websiteContentApi = {
  list: (campaignId: string, signal?: AbortSignal) =>
    request<WebsitePreparation[]>(`${campaignPath(campaignId)}/website-preparations`, { signal }),
  get: (id: string, signal?: AbortSignal) => request<WebsitePreparation>(preparationPath(id), { signal }),
  sites: (campaignId: string, signal?: AbortSignal) =>
    request<WebsiteSiteSnapshot[]>(`${campaignPath(campaignId)}/website-site-snapshots`, { signal }),
  capture: (campaignId: string) =>
    request<WebsiteSiteSnapshot>(`${campaignPath(campaignId)}/website-site-snapshots/capture`, post()),
  create: (campaignId: string, input: {
    source_content_version_id: string; expected_source_hash?: string;
    site_snapshot_id: string; brief: string; command_id: string;
  }) => request<WebsitePreparation>(`${campaignPath(campaignId)}/website-preparations`, post(input)),
  authorize: (id: string, input: WebsiteModelConsent) =>
    request<WebsitePreparation>(`${preparationPath(id)}/authorize`, post(input)),
  approve: (id: string, input: {
    expected_preparation_hash: string; expected_studio_version_id: string; expected_studio_hash: string;
  }) => request<WebsitePreparation>(`${preparationPath(id)}/approve`, post(input)),
  rebind: (id: string, input: {
    new_source_content_version_id: string; expected_preparation_hash: string; command_id: string;
  }) => request<WebsitePreparation>(`${preparationPath(id)}/rebind`, post(input)),
  cancel: (id: string) => request<WebsitePreparation>(`${preparationPath(id)}/cancel`, post()),
};

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}
function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}
function positiveIds(value: unknown): value is number[] {
  return Array.isArray(value) && value.every((item) => Number.isSafeInteger(item) && item > 0);
}

export function isWebsiteMetadata(value: unknown): value is WebsiteMetadata {
  if (!record(value) || value.version !== 1 ||
      !["seo_title", "meta_description", "excerpt", "slug"].every((key) => typeof value[key] === "string") ||
      !positiveIds(value.category_ids) || !positiveIds(value.tag_ids)) return false;
  if (!Array.isArray(value.blocks) || !value.blocks.every((block: unknown) =>
    record(block) && typeof block.key === "string" && typeof block.text === "string" &&
    ["heading", "paragraph", "list"].includes(String(block.kind)) &&
    (block.level === null || [2, 3, 4].includes(Number(block.level))) && strings(block.items))) return false;
  if (!Array.isArray(value.internal_links) || !value.internal_links.every((link: unknown) =>
    record(link) && Number.isSafeInteger(link.page_id) &&
    ["url", "anchor", "block_key"].every((key) => typeof link[key] === "string"))) return false;
  if (!Array.isArray(value.illustrations) || !value.illustrations.every((media: unknown) =>
    record(media) && ["asset_version_id", "snapshot_hash", "alt", "caption"].every((key) => typeof media[key] === "string") &&
    ["featured", "inline"].includes(String(media.placement)) &&
    (media.after_block_key === null || typeof media.after_block_key === "string"))) return false;
  return value.cta === null || (record(value.cta) && typeof value.cta.text === "string" &&
    (value.cta.url === null || typeof value.cta.url === "string"));
}

export function readWebsiteResult(preparation: WebsitePreparation): WebsitePreparationResult | null {
  const value = preparation.result;
  if (!record(value) || value.schema_version !== 1 || typeof value.sufficient !== "boolean" ||
      !record(value.source_ref) || value.source_ref.content_version_id !== preparation.source_ref.content_version_id ||
      value.source_ref.content_item_id !== preparation.source_ref.content_item_id ||
      value.source_ref.version_number !== preparation.source_ref.version_number ||
      value.source_ref.source_snapshot_hash !== preparation.source_ref.source_snapshot_hash ||
      value.source_ref.approval_id !== preparation.source_ref.approval_id ||
      !record(value.site_ref) || value.site_ref.server_target_id !== preparation.site_ref.server_target_id ||
      value.site_ref.capability_snapshot_id !== preparation.site_ref.capability_snapshot_id ||
      !record(value.content_change) ||
      !["PRESENTATION_ONLY", "SUBSTANTIVE_PROPOSED"].includes(String(value.content_change.classification)) ||
      typeof value.content_change.requires_writer_revision !== "boolean" ||
      !strings(value.content_change.change_summary) ||
      !["gaps", "warnings", "limitations"].every((key) => strings(value[key])) ||
      !Array.isArray(value.source_refs) || !value.source_refs.every((ref: unknown) =>
        record(ref) && typeof ref.proposal_path === "string" && typeof ref.source_version_id === "string")) return null;
  const article = value.article_proposal;
  if (value.sufficient ? !record(article) || typeof article.title !== "string" ||
      typeof article.body !== "string" || !isWebsiteMetadata(article.website) :
      article !== null || (value.gaps as string[]).length === 0) return null;
  if (value.placement_proposal !== null &&
      (!record(value.placement_proposal) || value.placement_proposal.server_target_id !== preparation.site_ref.server_target_id ||
      typeof value.placement_proposal.display_timezone !== "string" ||
      typeof value.placement_proposal.reason !== "string" ||
      (value.placement_proposal.suggested_at_utc !== null &&
      (typeof value.placement_proposal.suggested_at_utc !== "string" ||
       !Number.isFinite(Date.parse(value.placement_proposal.suggested_at_utc)))))) return null;
  return value as unknown as WebsitePreparationResult;
}

export function safeWebsiteUrl(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : undefined;
  } catch { return undefined; }
}

export const WEBSITE_PREPARATION_LABELS: Record<string, string> = {
  BLOCKED: "Ожидает разрешения расходов", READY: "Готова к запуску", RUNNING: "В работе",
  PREPARED: "Подготовлена для рассмотрения", SUBSTANTIVE_PROPOSED: "Требуется новая версия Writer",
  INSUFFICIENT_SOURCE: "Недостаточно исходных данных", APPROVED: "Подготовка согласована",
  CANCELLED: "Отменена", SUPERSEDED: "Заменена новой подготовкой",
  FAILED: "Подготовка завершилась ошибкой",
};
