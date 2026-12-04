"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { WebsiteMetadataView } from "@/components/studio/website-metadata";
import { formatDateTime } from "@/lib/campaigns";
import { WEBSITE_PREPARATION_LABELS, websiteContentApi, type WebsitePreparation } from "@/lib/website-content";
import { websiteInventoryApi, type WebsiteInventoryEntry } from "@/lib/website-inventory";
import { REVISION_STATUS_LABELS, readWebsiteMaintenance, websiteMaintenanceApi, type WebsiteCurrentReceipt,
  type WebsiteMaintenance, type WebsitePageObservation, type WebsiteRevisionProposal } from "@/lib/website-maintenance";

function printable(value: unknown) { return value == null ? "Не задано" : typeof value === "string" ? value : JSON.stringify(value, null, 2); }
function isHash(value: unknown): value is string { return typeof value === "string" && /^[0-9a-f]{64}$/.test(value); }
function availablePlacements(entries: WebsiteInventoryEntry[]) {
  return entries.filter((entry) => entry.mapping_state === "MANAGED_EXACT_BRIDGE" && !entry.reasons.includes("TARGET_CHANGED") && entry.receipt_ref && entry.source_ref && entry.preparation_ref && isHash(entry.preparation_ref.studio_snapshot_hash));
}
function article(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  return typeof row.title === "string" && typeof row.body === "string" ? { title: row.title, body: row.body, website: row.website } : null;
}
const fieldLabels: Record<string, string> = {
  title: "Заголовок", body: "Текст статьи", "website.seo_title": "SEO-заголовок",
  "website.meta_description": "Описание для поиска", "website.excerpt": "Анонс",
  "website.slug": "Постоянный адрес", "website.category_ids": "Рубрики", "website.tag_ids": "Метки",
  "website.blocks": "Оформление текста", "website.illustrations": "Иллюстрации, alt и подписи",
  "website.internal_links": "Внутренние ссылки", "website.cta": "Призыв к действию",
};
type Intent = { key: string; id: string } | undefined;
type ReadState = { campaignId: string; maintenance: WebsiteMaintenance; placements: WebsiteInventoryEntry[]; candidates: WebsitePreparation[] };

export function WebsiteObservationDetails({ observation }: { observation: WebsitePageObservation }) {
  return <section aria-label="Сохранённое наблюдение страницы">
    <h3>Наблюдение страницы: {observation.body.title}</h3>
    <p>Получено: {formatDateTime(observation.observed_at)}. Это наблюдение в указанный момент, а не постоянная гарантия актуальности.</p>
    <p style={{ overflowWrap: "anywhere" }}>Адрес источника: {observation.body.canonical_url}</p>
    <details><summary>Прочитанный текст страницы</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{observation.body.text}</pre></details>
    <p>Внешний HTML не исполняется в этом представлении. Изображения и ссылки не загружаются автоматически.</p>
    {observation.links.length > 0 ? <ul aria-label="Наблюдения ссылок">{observation.links.map((link, index) => <li key={index}>
      <span style={{ overflowWrap: "anywhere" }}>{link.url ?? "Адрес не подтверждён"}</span> · {link.state === "NOT_OBSERVED" ? "Доступность не наблюдалась" : `Наблюдение: ${link.state}`}{link.reason ? ` · ${link.reason}` : ""}
    </li>)}</ul> : <p>Отдельные проверки ссылок не сохранены. Отсутствие проверки не означает, что ссылка сломана.</p>}
    <details><summary>Источники и контрольная сумма наблюдения</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ id: observation.id, observation_hash: observation.observation_hash, body_sha256: observation.body.sha256, body_hash_scheme: observation.body.hash_scheme ?? "не указан", source_refs: observation.source_refs }, null, 2)}</pre></details>
  </section>;
}

export function WebsiteProposalDiff({ proposal }: { proposal: WebsiteRevisionProposal }) {
  const before = article(proposal.snapshot.current_payload), after = article(proposal.snapshot.candidate_payload);
  return <section aria-label="Изменения точной версии">
    <h3>{proposal.mode === "restore" ? "Предложение восстановления" : "Предложение обновления"}</h3>
    <p>{REVISION_STATUS_LABELS[proposal.status] ?? "Состояние не поддерживается"}. Срок действия: {formatDateTime(proposal.expires_at)}.</p>
    <p>{proposal.execution_status ? `Состояние исполнителя WordPress: ${REVISION_STATUS_LABELS[proposal.execution_status]}.` : "Запись в WordPress не запрошена."}</p>
    {proposal.cancelled_at && <p>Разрешение отозвано: {formatDateTime(proposal.cancelled_at)}. Это не отменяет уже выполненную внешнюю запись; её результат показан отдельно.</p>}
    {proposal.diff.length === 0 && <p>Изменения для рассмотрения не представлены. Согласование недоступно.</p>}
    {proposal.diff.map((change, index) => <details key={index} open><summary>Поле: {fieldLabels[change.field] ?? change.field}</summary>
      <div className="content-columns"><section><h4>До изменения</h4><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{printable(change.before)}</pre></section>
        <section><h4>Предложенная версия</h4><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{printable(change.after)}</pre></section></div>
      {change.unified_diff && <details><summary>Построчная разница</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{change.unified_diff}</pre></details>}
    </details>)}
    <details><summary>Оформление до и после изменения</summary>
      {before && after ? <div className="content-columns"><section aria-label="Прежнее оформление"><h4>До изменения</h4>
        <WebsiteMetadataView metadata={before.website} title={before.title} body={before.body} campaignId={proposal.campaign_id} /></section>
        <section aria-label="Предложенное оформление"><h4>Предложенная версия</h4>
          <WebsiteMetadataView metadata={after.website} title={after.title} body={after.body} campaignId={proposal.campaign_id} /></section></div>
        : <p>Снимки оформления недоступны. Проверьте точную разницу и источники версии.</p>}
    </details>
    <details><summary>Точная версия, согласование и история</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ id: proposal.id, proposal_hash: proposal.proposal_hash,
      current_version_id: proposal.expected_current_version_id, current_revision_id: proposal.expected_current_revision_id,
      current_hash: proposal.expected_current_hash, source: proposal.source_ref, candidate_source: proposal.candidate_source_ref,
      candidate_preparation_id: proposal.candidate_preparation_id, candidate_preparation_hash: proposal.candidate_preparation_hash,
      candidate_studio_hash: proposal.candidate_studio_hash, observation_id: proposal.observation_id, observation_hash: proposal.observation_hash,
      approved_by: proposal.approved_by, approved_at: proposal.approved_at, cancelled_at: proposal.cancelled_at,
      execution_revision_id: proposal.execution_revision_id, execution_status: proposal.execution_status,
      failure_code: proposal.failure_code, execution_evidence: proposal.execution_evidence, snapshot: proposal.snapshot }, null, 2)}</pre></details>
  </section>;
}

export function WebsiteMaintenancePanel({ campaignId }: { campaignId: string }) {
  const [readState, setReadState] = useState<ReadState>();
  const [failure, setFailure] = useState<{ campaignId: string; value: unknown }>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [placementId, setPlacementId] = useState("");
  const [observationId, setObservationId] = useState("");
  const [candidateId, setCandidateId] = useState("");
  const [proposalId, setProposalId] = useState("");
  const [mode, setMode] = useState<"update" | "restore">("update");
  const [linkLimit, setLinkLimit] = useState("0");
  const [reviewKey, setReviewKey] = useState("");
  const [historicalKey, setHistoricalKey] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const request = useRef<AbortController | null>(null);
  const lifecycle = useRef({ campaignId, active: true });
  const lock = useRef(false);
  const captureIntent = useRef<Intent>(undefined), proposalIntent = useRef<Intent>(undefined), executionIntent = useRef<Intent>(undefined);
  const active = useCallback(() => lifecycle.current.active && lifecycle.current.campaignId === campaignId, [campaignId]);
  const refresh = useCallback(async () => {
    if (!active()) return;
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setLoading(true);
    try {
      const [inventory, candidates] = await Promise.all([
        websiteInventoryApi.read(campaignId, controller.signal),
        websiteContentApi.list(campaignId, controller.signal),
      ]);
      if (controller.signal.aborted || !active()) return;
      const eligible = availablePlacements(inventory.entries);
      const selected = eligible.find((row) => row.receipt_ref!.placement_id === placementId) ?? eligible[0];
      const maintenance = await websiteMaintenanceApi.list(campaignId, controller.signal, selected?.receipt_ref?.placement_id);
      if (controller.signal.aborted || !active()) return;
      const supported = readWebsiteMaintenance(maintenance, campaignId);
      if (!supported || inventory.campaign_id !== campaignId) {
        throw new Error("Контракт обновления сайта не поддерживается. Действия недоступны.");
      }
      const known = new Set(candidates.map((row) => row.id));
      const missing = [...new Set(supported.restore_candidate_preparation_ids ?? [])].filter((id) => !known.has(id)).slice(0, 100);
      const historical = await Promise.all(missing.map((id) => websiteContentApi.get(id, controller.signal)));
      if (controller.signal.aborted || !active()) return;
      if ([...candidates, ...historical].some((row) => row.campaign_id !== campaignId)) throw new Error("Источник версии относится к другой кампании. Действия недоступны.");
      setReadState({ campaignId, maintenance: supported, placements: inventory.entries, candidates: [...candidates, ...historical] });
      setNow(Date.now());
      setFailure(undefined);
    } catch (value) { if (!controller.signal.aborted && active()) { setReadState(undefined); setFailure({ campaignId, value }); } }
    finally { if (!controller.signal.aborted && active()) setLoading(false); }
  }, [campaignId, active, placementId]);
  useEffect(() => {
    lifecycle.current = { campaignId, active: true };
    let mounted = true;
    void Promise.resolve().then(() => { if (mounted) void refresh(); });
    return () => { mounted = false; lifecycle.current.active = false; request.current?.abort(); };
  }, [refresh, campaignId]);
  const data = readState?.campaignId === campaignId ? readState : undefined;
  const error = failure?.campaignId === campaignId ? failure.value : undefined;
  const placements = data ? availablePlacements(data.placements) : [];
  const placement = placements.find((entry) => entry.receipt_ref!.placement_id === placementId) ?? placements[0];
  const current: WebsiteCurrentReceipt | undefined = placement?.receipt_ref && placement.preparation_ref ? {
    placement_id: placement.receipt_ref.placement_id, expected_current_version_id: placement.receipt_ref.current_version_id,
    expected_current_revision_id: placement.receipt_ref.current_revision_id,
    expected_current_hash: placement.preparation_ref.studio_snapshot_hash,
  } : undefined;
  const observations = data?.maintenance.observations.filter((row) => row.placement_id === current?.placement_id && row.current_version_id === current.expected_current_version_id && row.current_revision_id === current.expected_current_revision_id && row.current_hash === current.expected_current_hash) ?? [];
  const observation = observations.find((row) => row.id === observationId) ?? observations[0];
  const candidates = data?.candidates.filter((row) => (mode === "restore" ? data.maintenance.restore_candidate_preparation_ids?.includes(row.id) : row.status === "APPROVED") && isHash(row.preparation_hash) && isHash(row.studio_snapshot_hash) &&
    row.source_ref.content_item_id === placement?.source_ref?.content_item_id && row.studio_version_id !== current?.expected_current_version_id) ?? [];
  const candidate = candidates.find((row) => row.id === candidateId) ?? candidates[0];
  const proposals = data?.maintenance.proposals.filter((row) => row.placement_id === current?.placement_id) ?? [];
  const proposal = proposals.find((row) => row.id === proposalId) ?? proposals[0];
  const selectedKey = proposal ? `${proposal.id}:${proposal.proposal_hash}:${proposal.mode}` : "";
  const sameCurrent = !!proposal && !!current && proposal.expected_current_version_id === current.expected_current_version_id && proposal.expected_current_revision_id === current.expected_current_revision_id && proposal.expected_current_hash === current.expected_current_hash;
  const notExpired = !!proposal && Number.isFinite(Date.parse(proposal.expires_at)) && Date.parse(proposal.expires_at) > now;
  const expiresAt = proposal?.expires_at;
  useEffect(() => {
    if (!expiresAt || !Number.isFinite(Date.parse(expiresAt)) || Date.parse(expiresAt) <= now) return;
    const timer = setTimeout(() => setNow(Date.now()), Math.min(2147483647, Math.max(1, Date.parse(expiresAt) - now + 1)));
    return () => clearTimeout(timer);
  }, [expiresAt, now]);
  const locked = loading || busy;
  const canApprove = !!proposal && proposal.status === "PROPOSED" && proposal.diff.length > 0 && isHash(proposal.proposal_hash) && sameCurrent && notExpired;
  const canExecute = !!proposal && proposal.status === "APPROVED" && !!proposal.approved_at && !!proposal.approved_by && sameCurrent && notExpired;
  const validLinkLimit = /^(?:[0-9]|10)$/.test(linkLimit);

  function command(ref: typeof captureIntent, key: string) {
    if (ref.current?.key !== key) ref.current = { key, id: crypto.randomUUID() };
    return ref.current.id;
  }
  async function act(work: () => Promise<void>) {
    if (lock.current || loading || !active()) return;
    lock.current = true; setBusy(true); setNotice(""); setFailure(undefined);
    try { await work(); if (active()) { setReviewKey(""); setHistoricalKey(""); } }
    catch (value) { if (active()) { setFailure({ campaignId, value }); setReviewKey(""); setHistoricalKey(""); } }
    finally { lock.current = false; if (active()) setBusy(false); }
  }
  function capture() {
    if (!current || !validLinkLimit || !data?.maintenance.capabilities.capture) return;
    void act(async () => {
      const value = { ...current, link_limit: Number(linkLimit) };
      const observed = await websiteMaintenanceApi.capture(campaignId, { ...value, command_id: command(captureIntent, JSON.stringify(value)) });
      if (!active()) return;
      captureIntent.current = undefined;
      setObservationId(observed.id); await refresh();
      setNotice("Наблюдение сохранено. Предложение и запись в WordPress не создавались.");
    });
  }
  function create() {
    if (!current || !observation || !candidate || !isHash(candidate.preparation_hash) || !isHash(candidate.studio_snapshot_hash) || !data?.maintenance.capabilities[mode]) return;
    void act(async () => {
      const value = { ...current, observation_id: observation.id, mode, candidate_preparation_id: candidate.id,
        expected_candidate_preparation_hash: candidate.preparation_hash!, expected_candidate_studio_hash: candidate.studio_snapshot_hash! };
      const created = await websiteMaintenanceApi.create(campaignId, { ...value, command_id: command(proposalIntent, JSON.stringify(value)) });
      if (!active()) return;
      setProposalId(created.id); await refresh(); setNotice("Предложение с точной разницей сохранено. Для записи нужны новое согласование и отдельная команда.");
    });
  }
  function approve() {
    if (!proposal || !canApprove || reviewKey !== selectedKey || (proposal.mode === "restore" && historicalKey !== selectedKey)) return;
    void act(async () => {
      if (Date.parse(proposal.expires_at) <= Date.now()) throw new Error("Срок предложения истёк. Обновите состояние версий.");
      await websiteMaintenanceApi.approve(proposal.id, proposal.proposal_hash, proposal.mode === "restore");
      if (!active()) return;
      await refresh(); setNotice("Точная версия согласована. Запись в WordPress ещё не запрошена.");
    });
  }
  function execute() {
    if (!proposal || !current || !canExecute) return;
    void act(async () => {
      if (Date.parse(proposal.expires_at) <= Date.now()) throw new Error("Срок предложения истёк. Обновите состояние версий.");
      const value = { expected_proposal_hash: proposal.proposal_hash,
        expected_current_version_id: current.expected_current_version_id,
        expected_current_revision_id: current.expected_current_revision_id,
        expected_current_hash: current.expected_current_hash };
      await websiteMaintenanceApi.execute(proposal.id, { ...value, command_id: command(executionIntent, JSON.stringify([proposal.id, value])) });
      if (!active()) return;
      await refresh(); setNotice("Запрос передан существующему исполнителю WordPress. Подтверждение результата проверяется отдельно.");
    });
  }

  return <section className="section-block" aria-label="Обновление и восстановление страниц сайта">
    <header className="section-heading"><div><h2>Обновление страниц сайта</h2><p>Наблюдение → предложение с разницей → новое согласование → отдельная команда исполнителю.</p></div>
      <button type="button" className="secondary" disabled={locked} onClick={() => { void refresh(); }}>Обновить состояние версий</button></header>
    <p>Открытие раздела читает сохранённую историю. Модель не запускается. Неуправляемые страницы сначала требуют подтверждённой связи с источником; URL не даёт разрешения на запись.</p>
    <p>История ограничена последними 100 наблюдениями и предложениями выбранной страницы. Прежние записи сохраняются; выборка не объявляется полной.</p>
    {loading && <p role="status">Читаем историю версий сайта…</p>}
    {error != null && <FriendlyError error={error} fallback="Не удалось выполнить действие с версией сайта." />}
    {notice && <p role="status">{notice}</p>}
    {data && <>
      {!placements.length && <p>Нет доступных страниц с точной связью Writer и Studio. Чтение произвольного адреса и изменение неуправляемой страницы недоступны.</p>}
      <fieldset disabled={locked || !placements.length}><legend>Точное текущее размещение</legend>
        <label>Страница<select value={current?.placement_id ?? ""} onChange={(event) => { setPlacementId(event.target.value); setReviewKey(""); setHistoricalKey(""); }}>
          {placements.map((row) => <option key={row.receipt_ref!.placement_id} value={row.receipt_ref!.placement_id}>{row.title} · WordPress {row.post_id}</option>)}
        </select></label>
        <label>Максимум отдельных проверок ссылок (0–10)<input type="number" min="0" max="10" step="1" value={linkLimit} onChange={(event) => setLinkLimit(event.target.value)} /></label>
        <p>По явной команде сервер прочитает только эту страницу разрешённого сайта. Отдельные проверки ограничены выбранным числом ссылок из подтверждённого каталога. Непроверенные ссылки останутся неизвестными.</p>
        <button type="button" disabled={!current || !validLinkLimit || !data.maintenance.capabilities.capture} onClick={capture}>Прочитать текущую страницу</button>
      </fieldset>
      {observations.length > 0 && <label>Сохранённое наблюдение<select value={observation?.id ?? ""} disabled={locked} onChange={(event) => setObservationId(event.target.value)}>
        {observations.map((row) => <option key={row.id} value={row.id}>{formatDateTime(row.observed_at)} · {row.id.slice(0, 8)}</option>)}
      </select></label>}
      {observation && <WebsiteObservationDetails observation={observation} />}
      <fieldset disabled={locked || !current}><legend>Предложение версии</legend>
        <label>Операция<select value={mode} onChange={(event) => { setMode(event.target.value as "update" | "restore"); setReviewKey(""); setHistoricalKey(""); }}><option value="update">Обновление</option><option value="restore">Восстановление исторической версии</option></select></label>
        <label>{mode === "restore" ? "Историческая опубликованная версия" : "Согласованная подготовленная версия"}<select value={candidate?.id ?? ""} onChange={(event) => setCandidateId(event.target.value)}>
          {candidates.map((row) => <option key={row.id} value={row.id}>Writer v{row.source_ref.version_number} · {WEBSITE_PREPARATION_LABELS[row.status] ?? row.status} · {row.id.slice(0, 8)}</option>)}
        </select></label>
        {!candidates.length && <p>Нет подходящей согласованной версии. Подготовьте версию через Writer и Studio; прежнее согласование не переносится на другой текст.</p>}
        {mode === "restore" && <p>Сервер разрешает только точную ранее опубликованную версию этой страницы. Для восстановления требуется новое отдельное согласование.</p>}
        <button type="button" disabled={!observation || !candidate || !data.maintenance.capabilities[mode]} onClick={create}>Подготовить предложение с разницей</button>
      </fieldset>
      {proposals.length > 0 && <label>История предложений<select value={proposal?.id ?? ""} disabled={locked} onChange={(event) => { setProposalId(event.target.value); setReviewKey(""); setHistoricalKey(""); }}>
        {proposals.map((row) => <option key={row.id} value={row.id}>{row.mode === "restore" ? "Восстановление" : "Обновление"} · {REVISION_STATUS_LABELS[row.status] ?? row.status} · {formatDateTime(row.created_at)}</option>)}
      </select></label>}
      {proposal && <article className="card" aria-label="Выбранное предложение версии">
        <WebsiteProposalDiff proposal={proposal} />
        {!sameCurrent && <p role="alert">Текущее размещение изменилось. Для записи нужно новое предложение с актуальной разницей.</p>}
        {!notExpired && <p>Срок предложения истёк. Старое согласование не разрешает новую запись.</p>}
        {proposal.status === "PROPOSED" && <fieldset disabled={locked || !canApprove}><legend>Новое согласование точной версии</legend>
          <label><input type="checkbox" checked={reviewKey === selectedKey && !!selectedKey} onChange={(event) => setReviewKey(event.target.checked ? selectedKey : "")} />Проверил текст, оформление, ссылки и разницу именно этой версии</label>
          {proposal.mode === "restore" && <label><input type="checkbox" checked={historicalKey === selectedKey && !!selectedKey} onChange={(event) => setHistoricalKey(event.target.checked ? selectedKey : "")} />Подтверждаю восстановление этой исторической версии; текущая версия Writer может отличаться</label>}
          <button type="button" disabled={reviewKey !== selectedKey || (proposal.mode === "restore" && historicalKey !== selectedKey)} onClick={approve}>Согласовать эту версию</button>
        </fieldset>}
        {proposal.status === "APPROVED" && <div><p>Согласование сохранено. Следующая команда отдельно запросит запись существующим исполнителем WordPress.</p>
          <button type="button" disabled={locked || !canExecute} onClick={execute}>{proposal.mode === "restore" ? "Запросить восстановление WordPress" : "Запросить обновление WordPress"}</button></div>}
        {!proposal.cancelled_at && ["PROPOSED", "APPROVED", "QUEUED", "RUNNING", "UNKNOWN"].includes(proposal.status) && <button type="button" className="secondary" disabled={locked} onClick={() => void act(async () => {
          await websiteMaintenanceApi.cancel(proposal.id, proposal.proposal_hash); if (!active()) return; await refresh(); setNotice("Согласование отозвано. История и уже полученные квитанции сохранены.");
        })}>Отменить предложение и отозвать запись</button>}
        {proposal.status === "UNKNOWN" && <div><p>Результат неизвестен. Сверка читает состояние и не повторяет запись автоматически.</p>
          <button type="button" className="secondary" disabled={locked} onClick={() => void act(async () => {
            await websiteMaintenanceApi.reconcile(proposal.id, proposal.proposal_hash); if (!active()) return; await refresh(); setNotice("Запрошена сверка существующей операции.");
          })}>Сверить результат с WordPress</button></div>}
      </article>}
    </>}
  </section>;
}
