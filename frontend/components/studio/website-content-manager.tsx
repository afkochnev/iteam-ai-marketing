"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { StudioVersionDetails } from "@/components/studio/version-details";
import { WebsiteMetadataView } from "@/components/studio/website-metadata";
import { ApiError, contentApi, tasksApi, type ContentListItem } from "@/lib/api";
import { formatDateTime } from "@/lib/campaigns";
import { studioApi, type StudioVersion } from "@/lib/studio";
import { readWebsiteResult, websiteContentApi, WEBSITE_PREPARATION_LABELS,
  type WebsitePreparation, type WebsiteSiteSnapshot } from "@/lib/website-content";

function deadlineValue() {
  const date = new Date(Date.now() + 30 * 60_000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}
function hash(value: string | null | undefined): value is string { return !!value && /^[0-9a-f]{64}$/.test(value); }
function placementTime(value: string, zone: string) {
  try { return new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: zone }).format(new Date(value)) + " · " + zone; }
  catch { return "Часовой пояс предложения не поддерживается"; }
}
function identity(value: WebsitePreparation) {
  return [value.id, value.input_digest, value.preparation_hash, value.studio_version_id, value.studio_snapshot_hash].join(":");
}

export function WebsiteContentManager({ campaignId }: { campaignId: string }) {
  const [preparations, setPreparations] = useState<WebsitePreparation[]>([]);
  const [sites, setSites] = useState<WebsiteSiteSnapshot[]>([]);
  const [articles, setArticles] = useState<ContentListItem[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [siteId, setSiteId] = useState("");
  const [brief, setBrief] = useState("");
  const [newSource, setNewSource] = useState<{ preparationId: string; versionId: string }>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState("");
  const [requests, setRequests] = useState<1 | 2>(2);
  const [inputTokens, setInputTokens] = useState(131072);
  const [outputTokens, setOutputTokens] = useState(4096);
  const [toolCalls, setToolCalls] = useState(8);
  const [deadline, setDeadline] = useState(deadlineValue);
  const [consentKey, setConsentKey] = useState<string>();
  const [reviewKey, setReviewKey] = useState<string>();
  const [version, setVersion] = useState<{ key: string; value: StudioVersion }>();
  const actionLock = useRef(false);
  const createCommand = useRef<{ key: string; id: string } | undefined>(undefined);
  const rebindCommand = useRef<{ key: string; id: string } | undefined>(undefined);
  const refreshRequest = useRef<AbortController | null>(null);
  const versionRequest = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    refreshRequest.current?.abort();
    const controller = new AbortController();
    refreshRequest.current = controller;
    try {
      const [listed, catalog, sources] = await Promise.all([
        websiteContentApi.list(campaignId, controller.signal),
        websiteContentApi.sites(campaignId, controller.signal),
        contentApi.list({ campaign_id: campaignId, content_type: "ARTICLE", status: "APPROVED" }),
      ]);
      if (controller.signal.aborted) return;
      setPreparations(listed); setSites(catalog);
      setArticles(sources.filter((item) => item.content_type === "ARTICLE" && item.status === "APPROVED" &&
        item.current_version_id && item.approved_version_id === item.current_version_id));
      setSelectedId((id) => listed.some((item) => item.id === id) ? id : listed[0]?.id ?? "");
      setError(null);
    } catch (reason) { if (!controller.signal.aborted) setError(reason); }
    finally { if (!controller.signal.aborted) setLoading(false); }
  }, [campaignId]);
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => { if (active) void refresh(); });
    return () => { active = false; refreshRequest.current?.abort(); versionRequest.current?.abort(); };
  }, [refresh]);

  const preparation = preparations.find((item) => item.id === selectedId);
  const eligibleSources = preparation ? articles.filter((item) => item.id === preparation.source_ref.content_item_id &&
    item.current_version_id !== preparation.source_ref.content_version_id) : [];
  const newSourceId = newSource?.preparationId === preparation?.id &&
    eligibleSources.some((item) => item.current_version_id === newSource?.versionId) ? newSource!.versionId : "";
  const result = preparation ? readWebsiteResult(preparation) : null;
  const selectedKey = preparation ? identity(preparation) : "";
  const selectedVersion = version?.key === selectedKey ? version.value : undefined;
  const activeSiteId = siteId || sites[0]?.id || "";
  const activeSourceId = sourceId || articles[0]?.current_version_id || "";
  const site = sites.find((item) => item.id === activeSiteId);
  const limitsValid = Number.isSafeInteger(inputTokens) && inputTokens > 0 && inputTokens <= 131072 &&
    Number.isSafeInteger(outputTokens) && outputTokens > 0 && outputTokens <= 16384 &&
    Number.isSafeInteger(toolCalls) && toolCalls >= 4 && toolCalls <= 16 &&
    Number.isFinite(Date.parse(deadline));
  const scopeKey = preparation ? JSON.stringify([preparation.id, preparation.input_digest, preparation.model,
    requests, inputTokens, outputTokens, toolCalls, deadline]) : "";
  const canAuthorize = preparation?.status === "BLOCKED" && preparation.authorized_at === null &&
    preparation.revoked_at === null && preparation.model_request_limit === 0 && !!preparation.model;
  const canRun = preparation?.status === "READY" && !!preparation.authorized_at && preparation.revoked_at === null &&
    preparation.model_requests_used < preparation.model_request_limit;
  const canApprove = preparation?.status === "PREPARED" && result?.sufficient &&
    result.content_change.classification === "PRESENTATION_ONLY" && !result.content_change.requires_writer_revision &&
    typeof preparation.source_snapshot?.body === "string" && typeof preparation.source_snapshot?.title === "string" &&
    !!preparation.studio_version_id && hash(preparation.preparation_hash) && hash(preparation.studio_snapshot_hash);
  const locked = loading || busy;

  function upsert(updated: WebsitePreparation) {
    setPreparations((items) => [updated, ...items.filter((item) => item.id !== updated.id)]);
    setSelectedId(updated.id);
  }
  async function act(work: () => Promise<void>) {
    if (actionLock.current || loading) return;
    actionLock.current = true; setBusy(true); setError(null); setNotice("");
    try { await work(); }
    catch (reason) { setError(reason); setConsentKey(undefined); setReviewKey(undefined); }
    finally { actionLock.current = false; setBusy(false); }
  }
  function command(ref: typeof createCommand, key: string) {
    if (ref.current?.key !== key) ref.current = { key, id: crypto.randomUUID() };
    return ref.current.id;
  }
  function create(event: FormEvent) {
    event.preventDefault();
    if (!activeSourceId || !activeSiteId || !brief.trim()) return;
    void act(async () => {
      upsert(await websiteContentApi.create(campaignId, {
        source_content_version_id: activeSourceId, site_snapshot_id: activeSiteId, brief: brief.trim(),
        command_id: command(createCommand, JSON.stringify([activeSourceId, activeSiteId, brief.trim()])),
      }));
      setNotice("Подготовка создана. Платные запросы пока не разрешены.");
    });
  }
  function authorize() {
    if (!preparation || !canAuthorize || !limitsValid || consentKey !== scopeKey || !preparation.model) return;
    void act(async () => {
      upsert(await websiteContentApi.authorize(preparation.id, {
        expected_input_digest: preparation.input_digest, expected_model: preparation.model!,
        max_model_requests: requests, max_input_tokens: inputTokens, max_output_tokens: outputTokens,
        max_tool_calls: toolCalls, deadline: new Date(deadline).toISOString(), acknowledges_potential_cost: true,
      }));
      setConsentKey(undefined); setNotice("Разрешение расходов сохранено. Запуск задачи выполняется отдельной командой.");
    });
  }
  function run() {
    if (!preparation || !canRun) return;
    void act(async () => {
      await tasksApi.run(preparation.task_id);
      upsert(await websiteContentApi.get(preparation.id));
      setNotice("Запрошен запуск существующей задачи в пределах её общего бюджета.");
    });
  }
  function approve() {
    if (!preparation || !canApprove || reviewKey !== selectedKey) return;
    void act(async () => {
      upsert(await websiteContentApi.approve(preparation.id, {
        expected_preparation_hash: preparation.preparation_hash!,
        expected_studio_version_id: preparation.studio_version_id!, expected_studio_hash: preparation.studio_snapshot_hash!,
      }));
      setReviewKey(undefined); setNotice("Точная подготовленная версия согласована. Размещение в WordPress требует отдельной команды.");
    });
  }
  function rebind() {
    if (!preparation || preparation.status !== "SUBSTANTIVE_PROPOSED" || !hash(preparation.preparation_hash) ||
        !newSourceId || !eligibleSources.some((item) => item.current_version_id === newSourceId)) return;
    void act(async () => {
      upsert(await websiteContentApi.rebind(preparation.id, {
        new_source_content_version_id: newSourceId, expected_preparation_hash: preparation.preparation_hash!,
        command_id: command(rebindCommand, JSON.stringify([preparation.id, preparation.preparation_hash, newSourceId])),
      }));
      setNotice("Создана отдельная подготовка на новой согласованной версии Writer. Для модели нужно новое разрешение расходов.");
    });
  }
  function openStudioVersion() {
    if (!preparation?.studio_version_id || !hash(preparation.studio_snapshot_hash)) return;
    void act(async () => {
      const controller = new AbortController();
      versionRequest.current = controller;
      const loaded = await studioApi.version(campaignId, preparation.studio_version_id!, controller.signal);
      if (controller.signal.aborted) return;
      if (loaded.id !== preparation.studio_version_id || loaded.snapshot_hash !== preparation.studio_snapshot_hash || loaded.kind !== "ARTICLE") {
        throw new ApiError("Точная подготовленная версия не совпадает.", 409, "WCM_STUDIO_VERSION_CHANGED");
      }
      setVersion({ key: selectedKey, value: loaded });
    });
  }

  return <section className="section-block" aria-labelledby="wcm-heading">
    <header className="section-heading">
      <div><h2 id="wcm-heading">Менеджер контента сайта</h2><p>Подготовка утверждённой статьи Writer для сайта: SEO, оформление, ссылки и предложения размещения.</p></div>
      <button type="button" className="secondary" disabled={locked} onClick={() => { setLoading(true); void refresh(); }}>Обновить состояние подготовки</button>
    </header>
    <p>Публикация, согласование текста и разрешение расходов — отдельные решения. Веб-метрики пока недоступны; посещения и маркетинговый эффект здесь не оцениваются.</p>
    {loading && <p role="status">Загружаем подготовку сайта…</p>}
    {error != null && <FriendlyError error={error} fallback="Не удалось выполнить подготовку статьи для сайта." />}
    {notice && <p className="notice" role="status">{notice}</p>}
    <details><summary>Новая подготовка статьи</summary>
      <form className="card studio-editor" onSubmit={create}><fieldset disabled={locked}><legend>Источник и сайт</legend>
        <label>Утверждённая статья Writer<select value={activeSourceId} onChange={(event) => setSourceId(event.target.value)} required>
          <option value="">Выберите статью</option>{articles.map((item) => <option key={item.id} value={item.current_version_id!}>{item.title} · v{item.current_version_number}</option>)}
        </select></label>
        {articles.length === 0 && <p>Нет доступных текущих утверждённых статей. Подготовьте и согласуйте статью Writer.</p>}
        <label>Снимок каталога сайта<select value={activeSiteId} onChange={(event) => setSiteId(event.target.value)} required>
          <option value="">Выберите снимок</option>{sites.map((item) => <option key={item.id} value={item.id}>{item.origin} · {formatDateTime(item.created_at)}</option>)}
        </select></label>
        <button type="button" className="secondary" onClick={() => void act(async () => {
          const captured = await websiteContentApi.capture(campaignId);
          setSites((items) => [captured, ...items.filter((item) => item.id !== captured.id)]); setSiteId(captured.id);
          setNotice("Каталог разрешённого сайта сохранён. Модель не запускалась.");
        })}>Получить каталог разрешённого сайта</button>
        {site && <details><summary>Источник каталога и поддержка полей</summary><p>{site.origin}</p>
          <p style={{ overflowWrap: "anywhere" }}><code>{site.snapshot_hash}</code></p><pre>{JSON.stringify(site.snapshot, null, 2)}</pre></details>}
        <label>Задача подготовки<textarea required maxLength={5000} rows={3} value={brief} onChange={(event) => setBrief(event.target.value)} /></label>
        <p>Создание сохраняет задачу в состоянии BLOCKED с лимитом запросов 0.</p>
        <button type="submit" disabled={!activeSourceId || !activeSiteId || !brief.trim()}>Создать подготовку без запуска модели</button>
      </fieldset></form>
    </details>
    <h3>История подготовки</h3>
    {!loading && preparations.length === 0 && <p>Подготовок пока нет.</p>}
    <ul className="studio-choice-list">{preparations.map((item) => <li key={item.id}>
      <button type="button" className="secondary" disabled={locked} aria-pressed={selectedId === item.id} onClick={() => setSelectedId(item.id)}>
        {WEBSITE_PREPARATION_LABELS[item.status] ?? "Неизвестное состояние"} · Writer v{item.source_ref.version_number} · {formatDateTime(item.created_at)}
      </button></li>)}</ul>
    {preparation && <section className="card" aria-label="Выбранная подготовка сайта">
      <h3>{WEBSITE_PREPARATION_LABELS[preparation.status] ?? "Неизвестное состояние подготовки"}</h3>
      <p><Link href={`/tasks/${encodeURIComponent(preparation.task_id)}`}>Открыть задачу подготовки</Link></p>
      {preparation.parent_preparation_id && <p>Предыдущая подготовка: <code>{preparation.parent_preparation_id}</code>. Её история и согласования сохранены отдельно.</p>}
      <dl className="studio-metadata">
        <dt>Исходная версия Writer</dt><dd><Link href={`/content/${encodeURIComponent(preparation.source_ref.content_item_id)}`}>Версия {preparation.source_ref.version_number}</Link> · <code>{preparation.source_ref.content_version_id}</code></dd>
        <dt>Точное согласование источника</dt><dd><code>{preparation.source_ref.approval_id}</code></dd>
        <dt>Сайт</dt><dd>{preparation.site_ref.server_target_id}</dd><dt>Модель</dt><dd>{preparation.model ?? "Общая модель не настроена — запуск заблокирован"}</dd>
        <dt>Запросы модели</dt><dd>{preparation.model_requests_used} из {preparation.model_request_limit} зарезервировано</dd>
        <dt>Вызовы инструментов</dt><dd>{preparation.tool_calls_used}</dd>
      </dl>
      <details><summary>Замороженный контекст и разрешение расходов</summary>
        <p>Подготовка: <code>{preparation.id}</code></p><p>Корневой бюджет: <code>{preparation.root_budget_id}</code></p>
        <p style={{ overflowWrap: "anywhere" }}>Хеш источника: <code>{preparation.source_ref.source_snapshot_hash}</code></p>
        <p style={{ overflowWrap: "anywhere" }}>Context digest: <code>{preparation.input_digest}</code></p>
        {preparation.authorized_at && <p>Расходы разрешены {formatDateTime(preparation.authorized_at)}.</p>}
        {preparation.revoked_at && <p>Разрешение отозвано {formatDateTime(preparation.revoked_at)}.</p>}
        <pre>{JSON.stringify(preparation.budget_limits, null, 2)}</pre>
      </details>
      {canAuthorize && <fieldset disabled={locked}><legend>Явное разрешение ограниченных расходов</legend>
        <p>Разрешение относится к показанным источнику, сайту, модели и context digest. Цена в валюте не рассчитывается: предел задают число запросов и токены. Повтор и исправление ответа используют тот же бюджет.</p>
        <label>Максимум запросов модели<select value={requests} onChange={(event) => setRequests(Number(event.target.value) as 1 | 2)}><option value={1}>1</option><option value={2}>2</option></select></label>
        <label>Входные токены на запрос, консервативная граница<input type="number" min={1} max={131072} value={inputTokens} onChange={(event) => setInputTokens(Number(event.target.value))} /></label>
        <label>Выходные токены на запрос<input type="number" min={1} max={16384} value={outputTokens} onChange={(event) => setOutputTokens(Number(event.target.value))} /></label>
        <label>Всего вызовов инструментов<input type="number" min={4} max={16} value={toolCalls} onChange={(event) => setToolCalls(Number(event.target.value))} /></label>
        <label>Разрешение действует до (местное время)<input type="datetime-local" value={deadline} onChange={(event) => setDeadline(event.target.value)} /></label>
        <p>Часовой пояс: {Intl.DateTimeFormat().resolvedOptions().timeZone}.</p>
        <label><input type="checkbox" checked={consentKey === scopeKey} onChange={(event) => setConsentKey(event.target.checked ? scopeKey : undefined)} />Разрешаю возможные платные запросы в показанных пределах</label>
        <button type="button" disabled={!limitsValid || consentKey !== scopeKey} onClick={authorize}>Сохранить разрешение расходов</button>
      </fieldset>}
      <div className="actions">
        {canRun && <button type="button" disabled={locked} onClick={run}>Запустить подготовку в пределах бюджета</button>}
        <button type="button" className="secondary" disabled={locked} onClick={() => void act(async () => upsert(await websiteContentApi.get(preparation.id)))}>Проверить существующую задачу</button>
        {["BLOCKED", "READY", "RUNNING"].includes(preparation.status) && <button type="button" className="secondary" disabled={locked} onClick={() => void act(async () => {
          upsert(await websiteContentApi.cancel(preparation.id)); setNotice("Подготовка отменена. Её история и расходы сохранены.");
        })}>Отменить подготовку</button>}
      </div>
      {preparation.result && !result && <p role="alert">Контракт результата или его источник не совпадает с текущей подготовкой. Согласование недоступно; исходный результат сохранён.</p>}
      {result && <>
        {(["gaps", "warnings", "limitations"] as const).map((key) => result[key].length > 0 && <div key={key}>
          <h4>{{ gaps: "Недостающие данные", warnings: "Предупреждения", limitations: "Ограничения" }[key]}</h4>
          <ul>{result[key].map((text, index) => <li key={index}>{text}</li>)}</ul></div>)}
        {result.article_proposal && <>
          <h4>Исходный и предложенный текст</h4><p>Сравните факты, смысл заголовка и CTA. Метка модели не доказывает сохранение смысла.</p>
          <div className="studio-grid">
            <details className="card"><summary>Утверждённый источник Writer</summary>{preparation.source_snapshot ?
              <><h5>{preparation.source_snapshot.title}</h5><pre className="studio-article-text">{preparation.source_snapshot.body}</pre></> :
              <p>Точный текст источника недоступен. Откройте его версию перед рассмотрением.</p>}</details>
            <details className="card"><summary>Предлагаемая статья</summary><h5>{result.article_proposal.title}</h5><pre className="studio-article-text">{result.article_proposal.body}</pre></details>
          </div>
          <WebsiteMetadataView campaignId={campaignId} metadata={result.article_proposal.website} title={result.article_proposal.title} body={result.article_proposal.body}
            catalog={sites.find((item) => item.id === preparation.site_ref.capability_snapshot_id)?.snapshot.catalog} />
        </>}
        {result.placement_proposal && <div><h4>Предложение размещения</h4><p>{result.placement_proposal.reason}</p>
          <p>{result.placement_proposal.suggested_at_utc ? placementTime(result.placement_proposal.suggested_at_utc, result.placement_proposal.display_timezone) : "Дата и время не предложены."}</p>
          <p>Предложение не создаёт расписание. Его нужно отдельно подтвердить в WordPress.</p></div>}
        {result.content_change.change_summary.length > 0 && <ul>{result.content_change.change_summary.map((text, index) => <li key={index}>{text}</li>)}</ul>}
        {preparation.status === "SUBSTANTIVE_PROPOSED" && <fieldset disabled={locked}><legend>Содержательные изменения: решение Writer</legend>
          <p>Эта подготовка не допускается к размещению. Изменения должны войти в новую точную версию Writer и получить новое согласование; после этого создаётся отдельная подготовка.</p>
          {preparation.writer_revision_task_id && <p><Link href={`/tasks/${encodeURIComponent(preparation.writer_revision_task_id)}`}>Открыть задачу доработки Writer</Link></p>}
          <label>Новая утверждённая версия Writer<select value={newSourceId} onChange={(event) => setNewSource({ preparationId: preparation.id, versionId: event.target.value })}><option value="">Выберите новую версию</option>
            {eligibleSources.map((item) => <option key={item.id} value={item.current_version_id!}>{item.title} · v{item.current_version_number}</option>)}</select></label>
          <button type="button" disabled={!newSourceId || !hash(preparation.preparation_hash)} onClick={rebind}>Создать подготовку на новом согласованном источнике</button>
        </fieldset>}
      </>}
      <details><summary>Поддержка полей и исходный результат</summary><pre>{JSON.stringify({ support: preparation.support, result: preparation.result }, null, 2)}</pre></details>
      {canApprove && <fieldset disabled={locked}><legend>Согласование точной подготовленной версии</legend>
        <p style={{ overflowWrap: "anywhere" }}>Хеш подготовки: <code>{preparation.preparation_hash}</code></p><p>Версия Studio: <code>{preparation.studio_version_id}</code></p>
        <label><input type="checkbox" checked={reviewKey === selectedKey} onChange={(event) => setReviewKey(event.target.checked ? selectedKey : undefined)} />Проверил текст, факты, SEO, ссылки и иллюстрации этой версии</label>
        <button type="button" disabled={reviewKey !== selectedKey} onClick={approve}>Согласовать точную подготовку</button>
      </fieldset>}
      {preparation.approved_at && <p>Подготовка согласована {formatDateTime(preparation.approved_at)}. Подтверждённый статус публикации указан в WordPress отдельно.</p>}
      {preparation.studio_version_id && hash(preparation.studio_snapshot_hash) && <button type="button" className="secondary" disabled={locked} onClick={openStudioVersion}>Открыть точную версию Studio и размещение</button>}
      {selectedVersion && <StudioVersionDetails key={selectedVersion.id} campaignId={campaignId} version={selectedVersion} busy={busy} allowWebsiteDownload />}
    </section>}
  </section>;
}
