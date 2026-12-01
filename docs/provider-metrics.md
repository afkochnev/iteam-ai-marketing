# Read-only provider metrics

Provider reads run in `metrics_worker` on `provider_metrics`. The publication scheduler enqueues `sync_recent_publication_metrics` only when `METRICS_SYNC_ENABLED=true`. Set the same master flag on the scheduler and the metrics worker. It gates automatic scans while manual sync requests can still enqueue individual reads to `provider_metrics`. Enable either or both channel read providers independently on the worker.

Experiment advancement uses `marketing_experiments` and a separate worker without provider or AI credentials. Existing discovery, cooldown, frozen evidence and human review gates are unchanged. Existing Redis messages on `metrics` remain available for diagnostics. Start the new workers with their explicit queues and verify the old queue's counts before and after the first scheduled scan.

Telegram uses Telethon 1.45.0 with a pre-authorized **user** StringSession. Supply API ID/hash/session/peer and the exact marked numeric chat id. No interactive login, bot session, session file, message send, or view increment is performed. Peer is resolved and its marked id must match the configured chat id. `get_messages` first reads the exact Publication.external_id and supplies any counters actually present on that message; `messages.getMessagesViews` with `increment=false` is best-effort enrichment. A supergroup/message may have no view counter or reject the views method: available reactions/replies/forwards are preserved, unavailable fields stay NULL. If the provider returns no concrete metric at all, no snapshot is created and evidence identity stays unchanged. This is not channel-level impressions or subscriber analytics.

VK uses a separate `VK_METRICS_ACCESS_TOKEN` and negative `VK_METRICS_OWNER_ID`. Preflight this credential for `wall.getById` before enabling; no fallback to the community publishing token exists. Exact owner/post identity is checked. Only returned views/likes/comments/reposts counts are mapped.

Compose clears all metrics configuration from backend, AI and publication workers/schedulers. Only metrics_worker inherits read credentials; it clears OpenAI and both publication write credentials. Startup capability validation enforces these boundaries even outside Compose. Enabling read providers requires the complete corresponding config. Defaults are disabled. Do not commit/export sessions or tokens; provision credentials locally via the operations secret mechanism. SDK/provider failures persist only application-authored safe codes/messages, never provider bodies/session/token text.

Snapshots remain append-only. Identical observations reuse the latest snapshot for the same publication, source, provider and external placement. A new placement attribution or changed counters produce a new snapshot. Manual entries and snapshots recorded before revision 0033 retain a null placement reference. A sync that encounters a confirmed owner for the same remote object on another publication or content version rejects the new reading. Existing observations remain available. Missing values are NULL, explicit observed zero stays zero. Each publication has its own queue job, so a read failure does not stop other recent jobs. Only PUBLISHED recent rows with external_id and an enabled read provider are queued.

No schema migration or production acceptance is part of PR35. All provider calls are mocked in tests; use naturally existing evidence for later controlled live acceptance.

References: [Telegram getMessagesViews](https://core.telegram.org/method/messages.getMessagesViews), [Telethon StringSession](https://docs.telethon.dev/en/stable/concepts/sessions.html), [VK official wall API schema](https://github.com/VKCOM/vk-api-schema/blob/master/wall/methods.json).

Provider metrics are target-bound. A successful publication persists the exact external target (`provider_target_id`): Telegram uses the numeric chat id returned by Bot API; VK uses the exact negative wall owner id. Automatic/provider sync runs only when this durable target matches the configured metrics target. Telegram accepts leading ASCII zeroes in stored numeric chat IDs. For example, `-000987` matches `-987`. This also applies to manual confirmations and preserves their original placement evidence. Legacy PUBLISHED rows without a target, and rows bound to another target, are never inferred or synced automatically. This prevents historical test-channel message/post ids from being reinterpreted inside a production peer or wall.

## WordPress page identity

The campaign Results tab reads `GET /campaigns/{campaign_id}/performance/wordpress`
as a campaign member. A confirmed publication supplies the WordPress site, post
ID and canonical page URL. The site and post ID together identify the external
page. The Studio placement ID and the original publish attempt's recorded
finish time also stay stable through updates and restores.

The exact article version shown is the original version until an update or
restore is confirmed. Pending and uncertain operations leave the previously
confirmed version visible. The identity comes from saved receipts and remains
available when the test WordPress configuration changes.

WordPress analytics has status `not_configured`. This read uses the existing
publication history, so it contacts no provider and emits no metric snapshots.
The section lists current page identities independently of the date and channel
filters used for social results.
