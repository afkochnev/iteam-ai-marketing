import { request } from "@/lib/api";
import type { WebsiteSourceRef } from "@/lib/website-content";

export interface InventoryCatalogRef { snapshot_id: string; snapshot_hash: string; observed_at: string }
export interface WebsiteInventoryEntry {
  key: string; title: string; post_id: string; page_type: "posts" | "pages";
  canonical_url: string | null; mapping_state: "MANAGED_EXACT_BRIDGE" | "UNVERIFIED";
  source_ref: WebsiteSourceRef | null;
  preparation_ref: { preparation_id: string; preparation_hash: string; studio_version_id: string; studio_snapshot_hash: string } | null;
  receipt_ref: { placement_id: string; server_target_id: string | null; original_version_id: string; current_version_id: string; current_revision_id: string | null; current_confirmed_at: string | null } | null;
  catalog_ref: InventoryCatalogRef | null;
  observation_age_seconds: number | null; publication_age_seconds: number | null;
  review_status: "REVIEW_REQUIRED" | "NOT_OBSERVED"; reasons: string[];
  links: Array<{ page_id: number; url: string | null; anchor: string;
    catalog_state: "IN_STORED_CATALOG" | "NOT_IN_BOUNDED_CATALOG";
    reachability: "NOT_OBSERVED"; catalog_ref: InventoryCatalogRef | null }>;
  can_update: false; can_restore: false;
}
export interface WebsiteInventory {
  version: 1; campaign_id: string; checked_at: string; scope: "STORED_PARTIAL_INVENTORY";
  complete_inventory: false; limit_per_source: 100; receipt_limit_reached: boolean;
  catalog_limit_reached: boolean; catalog_ref: InventoryCatalogRef | null;
  reasons: string[]; entries: WebsiteInventoryEntry[]; web_metrics_status: "NOT_IMPLEMENTED";
  remote_body_status: "NOT_OBSERVED"; link_reachability_status: "NOT_OBSERVED"; external_reads: 0;
}

export const websiteInventoryApi = {
  read: (campaignId: string, signal?: AbortSignal) => request<WebsiteInventory>(
    `/campaigns/${encodeURIComponent(campaignId)}/website-inventory`, { signal }
  ),
};

export const INVENTORY_REASONS: Record<string, string> = {
  TARGET_NOT_CONFIGURED: "Разрешённый сайт не настроен.",
  TARGET_CHANGED: "Настроенный сайт изменился; прежнее размещение не даёт разрешения на запись.",
  CATALOG_NOT_OBSERVED: "Сохранённый каталог разрешённого сайта не найден.",
  CATALOG_IDENTITY_UNVERIFIED: "Идентичность или контрольная сумма сохранённого каталога не подтверждена.",
  CATALOG_OBSERVATION_INVALID: "Период или структура сохранённого каталога не подтверждены.",
  CATALOG_ENTRY_UNVERIFIED: "Некоторые записи каталога исключены: их идентичность или URL не подтверждены.",
  EXACT_SOURCE_BRIDGE_UNVERIFIED: "Нет подтверждённой точной связи этой страницы с Writer и подготовленной версией Studio.",
  SOURCE_VERSION_CHANGED: "Текущая версия Writer отличается от версии размещения.",
  SOURCE_APPROVAL_NOT_CURRENT: "Согласование исходной версии больше не действует.",
  SOURCE_CONTENT_CHANGED: "Заголовок или контрольная сумма исходного материала изменились.",
  PREPARATION_NOT_CURRENT: "Подготовка отменена или заменена. Подтверждённая история размещения сохранена; для новой записи нужно отдельное согласование.",
  CATALOG_OBSERVATION_CHANGED: "После подготовки сохранён другой снимок каталога; это не доказывает изменение текста страницы.",
  PAGE_NOT_IN_BOUNDED_CATALOG: "Страница не найдена в ограниченном каталоге; это не означает, что она удалена.",
  CATALOG_TIME_UNKNOWN: "Время наблюдения каталога неизвестно.",
  CATALOG_TIME_IN_FUTURE: "Время наблюдения каталога находится в будущем и требует проверки.",
  CATALOG_PREDATES_RECEIPT: "Каталог получен раньше текущего подтверждённого размещения.",
  REMOTE_MODIFIED_AFTER_RECEIPT: "Метаданные каталога сообщают об изменении после квитанции. Содержимое страницы не сравнивалось.",
  REMOTE_BODY_NOT_OBSERVED: "Текущее содержимое страницы не проверялось.",
  LINK_REACHABILITY_NOT_OBSERVED: "Доступность ссылок по HTTP не проверялась.",
};
