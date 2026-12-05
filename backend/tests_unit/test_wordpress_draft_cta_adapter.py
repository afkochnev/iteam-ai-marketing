import json
from dataclasses import replace
from html import escape
from typing import Any

import httpx
import pytest

from app.integrations.studio_wordpress import (
    POST_FIELDS,
    WordPressArticle,
    WordPressError,
    WordPressPost,
    WordPressStudioClient,
    WordPressTarget,
)
from app.schemas.content_asset import ArticleVersionData
from app.workers.studio_wordpress_execution import (
    APPROVED_CTA_MARKDOWN,
    has_approved_cta,
    render_article,
)

TARGET = WordPressTarget("https://wordpress.example.test", 29)
POST_ID = 17553
POST_PATH = f"/wp-json/wp/v2/posts/{POST_ID}"
PREVIOUS = WordPressArticle("approved-article", "Approved title", "<p>Original draft</p>")
REPLACEMENT = replace(PREVIOUS, html='<p><a href="https://example.test/">Approved CTA</a></p>')


def draft(article: WordPressArticle, **changes: object) -> dict[str, Any]:
    return {
        "id": POST_ID,
        "type": "post",
        "status": "draft",
        "slug": article.slug,
        "author": TARGET.author_id,
        "title": {"raw": article.title},
        "content": {"raw": article.html},
        "featured_media": 0,
        **changes,
    }


def assert_existing_draft_request(request: httpx.Request) -> None:
    assert request.url.host == "wordpress.example.test"
    assert request.url.path == POST_PATH
    assert request.url.params["context"] == "edit"
    assert request.url.params["_fields"] == POST_FIELDS


def test_cta_rendering_is_opt_in_and_keeps_other_text_escaped() -> None:
    before = '<script>alert("unsafe")</script> & **Markdown**'
    after = '[Another link](javascript:alert(1)) <a href="https://evil.test">raw</a>'
    article = ArticleVersionData(
        title="Approved title", body=f"{before}\n\n{APPROVED_CTA_MARKDOWN}\r\n{after}"
    )
    legacy = "\n".join(
        f"<p>{escape(line, quote=False)}</p>" for line in article.body.splitlines() if line
    )
    assert has_approved_cta(article)
    assert render_article("article", article).html == legacy
    assert render_article("article", article, link_cta=False).html == legacy
    result = render_article("article", article, link_cta=True)
    assert result == WordPressArticle(
        "article",
        article.title,
        f"<p>{escape(before, quote=False)}</p>\n"
        '<p><a href="https://web.whatsapp.com/send?phone=79091585757">'
        "Записаться на консультацию iTeam и обсудить задачу стратегической или форсайт-сессии"
        "</a></p>\n"
        f"<p>{escape(after, quote=False)}</p>",
    )
    assert result.html.count("<a ") == 1
    assert APPROVED_CTA_MARKDOWN in article.body


@pytest.mark.parametrize(
    "line",
    [
        f" {APPROVED_CTA_MARKDOWN}",
        f"{APPROVED_CTA_MARKDOWN} ",
        f"Prefix {APPROVED_CTA_MARKDOWN}",
        f"{APPROVED_CTA_MARKDOWN} suffix",
        APPROVED_CTA_MARKDOWN.replace("79091585757", "79090000000"),
        APPROVED_CTA_MARKDOWN.replace("https://web.whatsapp.com", "https://evil.test"),
        APPROVED_CTA_MARKDOWN.replace(
            "https://web.whatsapp.com/send?phone=79091585757", "javascript:x"
        ),
        '<a href="https://web.whatsapp.com/send?phone=79091585757">CTA</a>',
    ],
)
def test_only_the_exact_whole_cta_line_becomes_a_link(line: str) -> None:
    # Keep the candidate inside the body so schema boundary trimming cannot
    # turn a whitespace-modified candidate into an exact approved CTA line.
    article = ArticleVersionData(title="Title", body=f"Before\n{line}\nAfter")
    assert not has_approved_cta(article)
    assert render_article("article", article, link_cta=True) == render_article("article", article)
    assert "<a " not in render_article("article", article, link_cta=True).html


async def test_update_changes_only_the_existing_draft_and_reads_back() -> None:
    current = draft(PREVIOUS)
    methods = []

    def wordpress(request: httpx.Request) -> httpx.Response:
        nonlocal current
        assert_existing_draft_request(request)
        methods.append(request.method)
        if request.method == "POST":
            assert json.loads(request.content) == {
                "title": REPLACEMENT.title,
                "content": REPLACEMENT.html,
            }
            current = draft(REPLACEMENT)
        return httpx.Response(200, json=current)

    async with httpx.AsyncClient(transport=httpx.MockTransport(wordpress)) as client:
        adapter = WordPressStudioClient(client, TARGET, "test-editor", "test-password")
        receipt = await adapter.update_draft(PREVIOUS, REPLACEMENT, POST_ID)
        assert receipt == WordPressPost(POST_ID)
        assert adapter.write_attempted
    assert methods == ["GET", "POST", "GET"]
    assert current == draft(REPLACEMENT)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", 17554),
        ("id", True),
        ("type", "page"),
        ("status", "publish"),
        ("slug", "changed-slug"),
        ("author", 30),
        ("title", {"raw": "Manual drift"}),
        ("content", {"raw": "<p>Manual drift</p>"}),
        ("featured_media", 41),
        ("featured_media", False),
    ],
)
async def test_update_rejects_remote_drift_without_writing(field: str, value: object) -> None:
    methods = []

    def wordpress(request: httpx.Request) -> httpx.Response:
        assert_existing_draft_request(request)
        methods.append(request.method)
        assert request.method == "GET"
        return httpx.Response(200, json=draft(PREVIOUS, **{field: value}))

    async with httpx.AsyncClient(transport=httpx.MockTransport(wordpress)) as client:
        adapter = WordPressStudioClient(client, TARGET, "test-editor", "test-password")
        with pytest.raises(WordPressError, match="WORDPRESS_RESPONSE_MISMATCH"):
            await adapter.update_draft(PREVIOUS, REPLACEMENT, POST_ID)
        assert not adapter.write_attempted
    assert methods == ["GET"]


@pytest.mark.parametrize("method", ["update_draft", "find_draft_update"])
async def test_draft_update_rejects_a_different_slug_before_any_request(method: str) -> None:
    def wordpress(request: httpx.Request) -> httpx.Response:
        pytest.fail("A slug mismatch must not send a request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(wordpress)) as client:
        adapter = WordPressStudioClient(client, TARGET, "test-editor", "test-password")
        with pytest.raises(WordPressError, match="WORDPRESS_APPROVED_VERSION_MISMATCH"):
            await getattr(adapter, method)(
                PREVIOUS, replace(REPLACEMENT, slug="different-slug"), POST_ID
            )
        assert not adapter.write_attempted


async def test_reconciliation_only_reads_and_distinguishes_previous_replacement_and_drift() -> None:
    current = draft(PREVIOUS)
    methods = []

    def wordpress(request: httpx.Request) -> httpx.Response:
        assert_existing_draft_request(request)
        methods.append(request.method)
        assert request.method == "GET"
        return httpx.Response(200, json=current)

    async with httpx.AsyncClient(transport=httpx.MockTransport(wordpress)) as client:
        adapter = WordPressStudioClient(client, TARGET, "test-editor", "test-password")
        assert await adapter.find_draft_update(PREVIOUS, REPLACEMENT, POST_ID) is None
        current = draft(REPLACEMENT)
        assert await adapter.find_draft_update(PREVIOUS, REPLACEMENT, POST_ID) == WordPressPost(
            POST_ID
        )
        current = draft(REPLACEMENT, status="publish")
        with pytest.raises(WordPressError, match="WORDPRESS_RESPONSE_MISMATCH"):
            await adapter.find_draft_update(PREVIOUS, REPLACEMENT, POST_ID)
        assert not adapter.write_attempted
    assert methods == ["GET", "GET", "GET"]


async def test_a_timeout_after_remote_success_never_causes_a_second_write() -> None:
    current = draft(PREVIOUS)
    methods = []

    def wordpress(request: httpx.Request) -> httpx.Response:
        nonlocal current
        assert_existing_draft_request(request)
        methods.append(request.method)
        if request.method == "POST":
            assert set(json.loads(request.content)) == {"title", "content"}
            current = draft(REPLACEMENT)
            raise httpx.ReadTimeout("Simulated lost response", request=request)
        return httpx.Response(200, json=current)

    async with httpx.AsyncClient(transport=httpx.MockTransport(wordpress)) as client:
        adapter = WordPressStudioClient(client, TARGET, "test-editor", "test-password")
        with pytest.raises(WordPressError, match="WORDPRESS_CONNECTION_ERROR"):
            await adapter.update_draft(PREVIOUS, REPLACEMENT, POST_ID)
        assert adapter.write_attempted
        adapter.write_attempted = False
        assert await adapter.find_draft_update(PREVIOUS, REPLACEMENT, POST_ID) == WordPressPost(
            POST_ID
        )
        assert await adapter.update_draft(PREVIOUS, REPLACEMENT, POST_ID) == WordPressPost(POST_ID)
        assert not adapter.write_attempted
    assert methods == ["GET", "POST", "GET", "GET"]


@pytest.mark.parametrize("phase", ["response", "readback"])
async def test_update_verifies_both_the_write_response_and_separate_readback(phase: str) -> None:
    methods = []

    def wordpress(request: httpx.Request) -> httpx.Response:
        assert_existing_draft_request(request)
        methods.append(request.method)
        if len(methods) == 1:
            return httpx.Response(200, json=draft(PREVIOUS))
        if request.method == "POST":
            result = draft(REPLACEMENT)
            if phase == "response":
                result["content"] = {"raw": "<p>Filtered content</p>"}
            return httpx.Response(200, json=result)
        return httpx.Response(200, json=draft(REPLACEMENT, status="publish"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(wordpress)) as client:
        adapter = WordPressStudioClient(client, TARGET, "test-editor", "test-password")
        with pytest.raises(WordPressError, match="WORDPRESS_RESPONSE_MISMATCH"):
            await adapter.update_draft(PREVIOUS, REPLACEMENT, POST_ID)
        assert adapter.write_attempted
    assert methods == (["GET", "POST"] if phase == "response" else ["GET", "POST", "GET"])
