from dataclasses import dataclass
from datetime import timedelta
from html import escape
from uuid import UUID

from app.integrations.studio_wordpress import WordPressArticle
from app.schemas.content_asset import ArticleVersionData

LEASE_DURATION = timedelta(minutes=2)
OPERATION_TIMEOUT = 60
APPROVED_CTA_MARKDOWN = (
    "[Записаться на консультацию iTeam и обсудить задачу стратегической или форсайт-сессии]"
    "(https://web.whatsapp.com/send?phone=79091585757)"
)


@dataclass(frozen=True)
class Claim:
    operation_id: UUID
    lease_id: UUID
    reconciliation: bool


def has_approved_cta(article: ArticleVersionData) -> bool:
    return APPROVED_CTA_MARKDOWN in article.body.splitlines()


def render_article(
    slug: str, article: ArticleVersionData, link_cta: bool = False
) -> WordPressArticle:
    paragraphs = []
    for line in article.body.splitlines():
        if not line:
            continue
        content = escape(line, quote=False)
        if link_cta and line == APPROVED_CTA_MARKDOWN:
            label, url = line[1:-1].rsplit("](", 1)
            content = f'<a href="{escape(url, quote=True)}">{escape(label, quote=False)}</a>'
        paragraphs.append(f"<p>{content}</p>")
    html = "\n".join(paragraphs)
    return WordPressArticle(slug, article.title, html)
