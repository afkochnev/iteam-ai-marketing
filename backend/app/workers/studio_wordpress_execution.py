from dataclasses import dataclass
from datetime import timedelta
from html import escape
from uuid import UUID

from app.integrations.studio_wordpress import WordPressArticle, WordPressError
from app.schemas.content_asset import ArticleVersionData
from app.schemas.website_metadata import WebsiteMetadata

LEASE_DURATION = timedelta(minutes=2)
OPERATION_TIMEOUT = 60


@dataclass(frozen=True)
class Claim:
    operation_id: UUID
    lease_id: UUID
    reconciliation: bool


def render_article(
    slug: str, article: ArticleVersionData, *, media_urls: dict[str, str] | None = None
) -> WordPressArticle:
    if article.website is not None:
        return WordPressArticle(
            article.website.slug,
            article.title,
            render_prepared_body(article.website, media_urls=media_urls),
            article.website,
        )
    html = "\n".join(
        f"<p>{escape(line, quote=False)}</p>" for line in article.body.splitlines() if line
    )
    return WordPressArticle(slug, article.title, html)


def render_prepared_body(
    metadata: WebsiteMetadata, *, media_urls: dict[str, str] | None = None
) -> str:
    """Render allowlisted structures, never model-provided HTML.

    Missing upload URLs intentionally leave a caption-only draft placeholder.
    Published URLs are supplied exclusively by verified worker media receipts.
    """
    media_urls = media_urls or {}

    def safe_url(value: str) -> str:
        import httpx

        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            raise WordPressError("WORDPRESS_URL_MISMATCH") from None
        if not url.is_absolute_url or url.userinfo or url.scheme not in {"http", "https"}:
            raise WordPressError("WORDPRESS_URL_MISMATCH")
        return escape(value, quote=True)

    def text(value: str, key: str) -> str:
        links = [link for link in metadata.internal_links if link.block_key == key]
        # Locate anchors in the original text so escaped markup cannot be rewritten.
        positions: list[tuple[int, int, str]] = []
        for link in links:
            start = value.find(link.anchor)
            if start < 0:
                continue  # Lists may place this anchor in a different item.
            end = start + len(link.anchor)
            if any(
                start < other_end and end > other_start for other_start, other_end, _ in positions
            ):
                raise WordPressError("WORDPRESS_LINK_ANCHOR_AMBIGUOUS")
            positions.append((start, end, link.url))
        cursor = 0
        parts: list[str] = []
        for start, end, url in sorted(positions):
            parts.extend(
                (
                    escape(value[cursor:start]),
                    f'<a href="{safe_url(url)}">{escape(value[start:end])}</a>',
                )
            )
            cursor = end
        parts.append(escape(value[cursor:]))
        return "".join(parts)

    parts = []
    for block in metadata.blocks:
        if block.kind == "heading":
            parts.append(f"<h{block.level}>{text(block.text, block.key)}</h{block.level}>")
        elif block.kind == "list":
            parts.append(
                "<ul>"
                + "".join(f"<li>{text(item, block.key)}</li>" for item in block.items)
                + "</ul>"
            )
        else:
            parts.append(f"<p>{text(block.text, block.key)}</p>")
        for image in metadata.illustrations:
            if image.placement != "inline" or image.after_block_key != block.key:
                continue
            url = media_urls.get(str(image.asset_version_id))
            image_tag = (
                f'<img src="{safe_url(url)}" alt="{escape(image.alt)}" '
                'style="max-width:100%;height:auto">'
                if url
                else ""
            )
            caption = f"<figcaption>{escape(image.caption)}</figcaption>" if image.caption else ""
            parts.append(f"<figure>{image_tag}{caption}</figure>")
    if metadata.cta:
        cta = metadata.cta
        label = escape(cta.text)
        parts.append(
            f'<p><a href="{safe_url(cta.url)}">{label}</a></p>' if cta.url else f"<p>{label}</p>"
        )
    return "\n".join(parts)
