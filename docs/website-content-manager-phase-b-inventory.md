# Website Content Manager B: read-only inventory contract

Status: ACCEPTED_FOR_IMPLEMENTATION (local coordinator review, 2026-12-04). Base: merged Stage A main `de99638731b3c08339f2375eaaee425ce3c07b02`, tree `179fa3204f34000facaed8fbbcce1061e6bce1de`. This first B slice adds a bounded read-only view over stored facts. It requires no migration, model call, external HTTP request, catalog capture, approval, execution intent or update/restore operation.

## Scope and evidence

`GET /campaigns/{campaign_id}/website-inventory` requires existing campaign/workspace read access and returns contract version 1. It reads at most 100 confirmed current local placements plus one most recent stored catalog for the exact configured server target, with no more than 100 catalog entries. These are separate partial sources. `complete_inventory=false` is unconditional; an empty response never claims the site is empty. Source limits and truncation are explicit. The endpoint never crawls links and never accepts a URL or model-supplied mapping.

Local placement identity comes from the existing `WordPressPagePlacementService`: successful publish receipt, post ID, canonical URL, original Studio version, current successful revision and current Studio version of the same scoped article. The inventory reuses this chain rather than introducing another publisher or placement table. Existing WordPress revision/update/restore guards remain unchanged.

The catalog is an immutable `WebsiteSiteSnapshot` already saved by Stage A. Its stored digest, campaign, origin and server-target ID must match. Catalog pages/posts retain snapshot ID/hash, page type/ID, canonical URL, title and observation time. Malformed, wrong-target or corrupt observations are excluded with explicit top-level reasons. A catalog advertises a bounded public index; neither its schema nor its URL establishes CMS write permission.

## Mapping states

- `MANAGED_EXACT_BRIDGE`: current local receipt identifies an exact Studio ARTICLE version in the same campaign/default workspace. Its immutable `WebsiteSourceBridge`, `WebsitePreparation`, prepared result and Studio hashes agree; source core version/approval/hash and site snapshot match the frozen preparation. The response exposes those exact IDs/hashes and their evidence sources. This state describes provenance only; it grants no update authority.
- `UNVERIFIED`: a stored catalog page has no exact confirmed local mapping, or an existing local placement lacks a complete valid bridge. IDs, URL/title similarity, historical Writer approvals, another campaign's bridge and an original version's bridge after a revision must never fill this gap. Such rows remain read-only and show the mapping reason. An unrelated local receipt must not hide an unmanaged catalog row.

Merging a catalog observation into a receipt row requires the same exact target, `posts` type, numeric remote post ID and canonical URL. Any disagreement remains explicit. Legacy pages/posts stay UNVERIFIED until a separate reviewed source-mapping workflow is implemented. No import or inferred bridge is created by GET.

## Freshness and audit

Each row has `review_status=REVIEW_REQUIRED|NOT_OBSERVED`, machine reason codes with readable explanations, exact source refs, and observation/publication ages in seconds when timestamps are valid. Age is a disclosed fact; there is no invented universal expiration policy or claim that old content is incorrect.

For managed rows, deterministic checks compare the saved source with the current core article/version, exact approved subject/hash, prepared Studio hash, active configured target and newest stored catalog. A newer/withdrawn Writer source, source/hash mismatch, site-target change or broken local bridge requires review. The stored mapping and receipt history remain visible. A catalog with a different digest is a different observation; it is not automatically proof of content change.

A valid catalog's `modified_gmt` may produce `REMOTE_MODIFIED_AFTER_RECEIPT` only when it is later than the current successful publish/revision receipt and the catalog observation is not older than that receipt. The reason is a metadata observation requiring review; it does not claim that remote HTML was compared. Remote body/hash/readback freshness remains `NOT_OBSERVED` without a new scoped observation. A missing page in a bounded index is never labelled deleted.

Link findings describe only prepared internal-link references and known catalog membership. `IN_STORED_CATALOG` means the exact ID/URL exists in the identified stored partial snapshot. Absence means `NOT_IN_BOUNDED_CATALOG`, never `BROKEN`. HTTP reachability is always `NOT_OBSERVED` in this slice. No arbitrary URL fetch, SSRF surface, crawl, live WP request, fake status code or inferred traffic is introduced. Formatting/topical/semantic audits beyond stored structural checks remain unavailable.

Web metrics remain `NOT_IMPLEMENTED` pending #116. A page, SEO field, prepared version, confirmed delivery, age or link membership does not establish traffic, conversion, search performance, topical quality or causal effect. No synthetic observations are persisted or presented as production evidence.

## UI and boundaries

Studio displays a separate read-only inventory panel with partial coverage, source limits, mapping label, exact source/Studio/receipt IDs, observation time/age, reasons and link-observation state. Opening or refreshing it issues GET only. Unverified rows have no prepare/update/restore/import controls. Managed rows also have `can_update=false`, `can_restore=false` until the later typed workflow is separately implemented and reviewed. There is no implicit model authorization.

Later B slices require immutable reviewed legacy mapping, version/diff/new approval, exact current revision/prepared hash, separate execution authorization and the existing WordPress worker/reconciliation chain. This contract does not weaken `WEBSITE_CONTENT_REVISION_PHASE_B`, transfer old approvals or add another publisher.

## Acceptance criteria

1. Campaign/workspace RBAC is checked before any data is projected; all database reads are bounded and GET makes no writes, task runs, HTTP/model calls or catalog capture.
2. Exact approved bridge maps; cross-campaign/workspace/target, old-version bridge, missing/invalid preparation/hash/source approval and ID/URL/type disagreement stay UNVERIFIED or require review as defined above. URLs alone never create source identity.
3. Missing/corrupt/wrong-target/partial catalog yields explicit limitations. Truncated results remain partial. No source is silently promoted to complete inventory.
4. Source version/approval/hash drift and metadata timestamp ordering produce reproducible reasons; old or absent observations never produce a false CURRENT state or a fabricated remote-body comparison.
5. Link absence in a partial catalog differs from broken reachability. Missing observations differ from measured zero, and this slice has no numerical web metrics.
6. API/UI preserve exact provenance while exposing no private credentials/configuration, raw model output or unsupported CMS actions. Empty/error/cancellation/campaign-change UI states are tested; the panel invokes only the inventory GET.
7. Pure deterministic projection regressions, scoped service/API tests in an isolated database, frontend tests/types/lint/build and independent review cover the exact branch tree. No working business records or live WordPress/model calls are needed for development validation.
