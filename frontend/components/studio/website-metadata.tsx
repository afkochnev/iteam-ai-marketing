"use client";

import { Fragment, useEffect, useState, type ReactNode } from "react";
import { FriendlyError } from "@/components/friendly-error";
import { studioApi } from "@/lib/studio";
import { isWebsiteMetadata, safeWebsiteUrl, type WebsiteMetadata } from "@/lib/website-content";

function LinkedText({ text, blockKey, links }: {
  text: string; blockKey: string; links: WebsiteMetadata["internal_links"];
}) {
  const relevant = links.filter((link) => link.block_key === blockKey && link.anchor && safeWebsiteUrl(link.url));
  const parts: ReactNode[] = [];
  let cursor = 0;
  while (cursor < text.length) {
    const next = relevant.map((link) => ({ link, index: text.indexOf(link.anchor, cursor) }))
      .filter((entry) => entry.index >= 0).sort((a, b) => a.index - b.index)[0];
    if (!next) { parts.push(text.slice(cursor)); break; }
    parts.push(text.slice(cursor, next.index));
    parts.push(<a key={next.index} href={safeWebsiteUrl(next.link.url)} target="_blank" rel="noopener noreferrer">{next.link.anchor}</a>);
    cursor = next.index + next.link.anchor.length;
  }
  return <>{parts}</>;
}

function WebsiteIllustration({ campaignId, media }: {
  campaignId: string; media: WebsiteMetadata["illustrations"][number];
}) {
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<{ url: string } | { error: unknown }>();
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let url: string | undefined;
    void studioApi.media(campaignId, media.asset_version_id, "website", controller.signal).then((blob) => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setPreview({ url });
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setPreview({ error });
    });
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [open, campaignId, media.asset_version_id]);
  return <figure className="card">
    <p>{media.placement === "featured" ? "Главная иллюстрация" : "Иллюстрация в статье"}{media.after_block_key && ` · после блока ${media.after_block_key}`}</p>
    {media.placement === "featured" && <p>Положение главной иллюстрации на опубликованной странице определяет тема сайта.</p>}
    <p>Alt: {media.alt}</p>{media.caption && <figcaption>{media.caption}</figcaption>}
    <details><summary>Версия и хеш иллюстрации</summary><p><code>{media.asset_version_id}</code></p><p style={{ overflowWrap: "anywhere" }}><code>{media.snapshot_hash}</code></p></details>
    {!open && <button type="button" className="secondary" onClick={() => setOpen(true)}>Загрузить предпросмотр иллюстрации</button>}
    {open && !preview && <p role="status">Загружаем иллюстрацию…</p>}
    {preview && "error" in preview && <FriendlyError error={preview.error} fallback="Не удалось загрузить утверждённую иллюстрацию." />}
    {preview && "url" in preview && <>
      {/* Private media is fetched through the authenticated Studio API. */}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={preview.url} alt={media.alt} style={{ maxWidth: "100%", height: "auto" }} />
    </>}
  </figure>;
}

export function WebsiteMetadataView({ metadata, title, body, campaignId, catalog }: {
  metadata: unknown; title: string; body: string; campaignId: string; catalog?: unknown;
}) {
  if (!isWebsiteMetadata(metadata)) return <p>Формат метаданных сайта пока не поддерживается. Проверьте исходные данные версии.</p>;
  const ctaUrl = safeWebsiteUrl(metadata.cta?.url);
  function taxonomy(ids: number[], kind: "categories" | "tags") {
    const raw = catalog && typeof catalog === "object" ? (catalog as Record<string, unknown>)[kind] : undefined;
    const rows = Array.isArray(raw) ? raw : [];
    return ids.map((id) => {
      const found = rows.find((row: unknown) => row && typeof row === "object" && (row as Record<string, unknown>).id === id);
      const name = found && typeof found.name === "string" ? found.name : null;
      return name ? `${name} (ID ${id})` : `ID ${id} (название недоступно)`;
    }).join(", ") || "Не выбраны";
  }
  return <section className="section-block" aria-label="Подготовка статьи для сайта">
    <h4>SEO и оформление сайта</h4>
    <p>Эти поля описывают подготовленную версию. Фактическое сохранение и публикация подтверждаются отдельно WordPress worker.</p>
    <dl className="studio-metadata">
      <dt>SEO title</dt><dd>{metadata.seo_title || "Не указан"}</dd>
      <dt>Meta description</dt><dd>{metadata.meta_description || "Не указана"}</dd>
      <dt>Анонс</dt><dd>{metadata.excerpt || "Не указан"}</dd>
      <dt>Предложенный URL slug</dt><dd>{metadata.slug}</dd>
      <dt>Рубрики</dt><dd>{taxonomy(metadata.category_ids, "categories")}</dd>
      <dt>Теги</dt><dd>{taxonomy(metadata.tag_ids, "tags")}</dd>
    </dl>
    {metadata.illustrations.filter((media) => media.placement === "featured").map((media, index) => <WebsiteIllustration key={`${campaignId}:${media.asset_version_id}:${media.snapshot_hash}:featured:${index}`} campaignId={campaignId} media={media} />)}
    <details>
      <summary>Предпросмотр оформления</summary>
      <article className="card studio-article-text">
        <h4>{title}</h4>
        {metadata.blocks.length === 0 ? <p>{body}</p> : metadata.blocks.map((block) => {
          const content = <LinkedText text={block.text} blockKey={block.key} links={metadata.internal_links} />;
          const rendered = block.kind === "heading" ? (block.level === 2 ? <h2>{content}</h2> : block.level === 3 ? <h3>{content}</h3> : <h4>{content}</h4>) :
            block.kind === "list" ? <ul>{block.items.map((item, index) => <li key={index}><LinkedText text={item} blockKey={block.key} links={metadata.internal_links} /></li>)}</ul> : <p>{content}</p>;
          return <Fragment key={block.key}>{rendered}{metadata.illustrations.filter((media) => media.placement === "inline" && media.after_block_key === block.key)
            .map((media, index) => <WebsiteIllustration key={`${campaignId}:${media.asset_version_id}:${media.snapshot_hash}:inline:${index}`} campaignId={campaignId} media={media} />)}</Fragment>;
        })}
        {metadata.cta && <p>{ctaUrl ? <a href={ctaUrl} target="_blank" rel="noopener noreferrer">{metadata.cta.text}</a> : metadata.cta.text}</p>}
      </article>
    </details>
    <h5>Внутренние ссылки</h5>
    {metadata.internal_links.length === 0 ? <p>Ссылки не предложены.</p> : <ul>{metadata.internal_links.map((link, index) => {
      const url = safeWebsiteUrl(link.url);
      return <li key={index}>{url ? <a href={url} target="_blank" rel="noopener noreferrer">{link.anchor}</a> : <span>{link.anchor} · адрес недоступен для открытия</span>} · страница {link.page_id}, блок {link.block_key}</li>;
    })}</ul>}
  </section>;
}
