"""Full previous metadata gates and rich readback through the existing adapter."""

import copy
import json
from html import escape

import httpx
import pytest

from app.integrations.studio_wordpress import WordPressError, WordPressStudioClient
from app.schemas.content_asset import ArticleVersionData
from app.tests.test_website_wordpress_preparation import TARGET, metadata, response, schema
from app.workers.studio_wordpress_execution import render_article


def article(text, seo):
    return render_article(
        "",
        ArticleVersionData(
            title="Title",
            body=text,
            website=metadata(
                seo_title=seo,
                blocks=[{"key": "body", "kind": "paragraph", "text": text}],
                internal_links=[],
                cta=None,
            ),
        ),
    )


PREVIOUS, REPLACEMENT = article("First body", "First SEO"), article("Second body", "Second SEO")
URL = TARGET.url + "/approved-article/"


def published(value):
    return response(value) | {"status": "publish", "link": URL}


def public_html(value):
    return (
        f"<html><head><title>{escape(value.website.seo_title)}</title>"
        f'<meta name="description" content="{escape(value.website.meta_description)}">'
        f"</head><body>{value.html}</body></html>"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("excerpt", {"raw": "Outside excerpt"}),
        ("categories", [3]),
        ("tags", [4]),
        ("featured_media", 41),
        (
            "meta",
            {"_yoast_wpseo_title": "Outside SEO", "_yoast_wpseo_metadesc": "Approved description"},
        ),
        (
            "meta",
            {"_yoast_wpseo_title": "First SEO", "_yoast_wpseo_metadesc": "Outside description"},
        ),
    ],
)
async def test_visible_text_match_cannot_overwrite_outside_metadata_change(field, value):
    calls = []

    def handle(request):
        calls.append(request.method)
        assert request.method == "GET" and request.url.path.endswith("/posts/17")
        return httpx.Response(200, json=published(PREVIOUS) | {field: value})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = WordPressStudioClient(client, TARGET, "synthetic", "synthetic")
        with pytest.raises(WordPressError, match="WORDPRESS_(RESPONSE|METADATA)_MISMATCH"):
            await adapter.replace_publication(PREVIOUS, REPLACEMENT, 17, 0, 0, URL)
        assert not adapter.write_attempted and calls == ["GET"]


async def test_rich_update_restore_and_reconciliation_read_full_fields_and_public_page():
    state, writes, reads = copy.deepcopy(published(PREVIOUS)), [], []
    current = PREVIOUS

    def handle(request):
        nonlocal current
        reads.append((request.method, request.url.path))
        if request.method == "OPTIONS":
            return httpx.Response(200, json=schema())
        if request.url.path == "/approved-article/":
            assert request.method == "GET" and "authorization" not in request.headers
            return httpx.Response(200, text=public_html(current))
        assert request.url.path.endswith("/posts/17")
        if request.method == "POST":
            data = json.loads(request.content)
            assert set(data) == {
                "title",
                "content",
                "featured_media",
                "excerpt",
                "categories",
                "tags",
                "meta",
            }
            current = REPLACEMENT if data["content"] == REPLACEMENT.html else PREVIOUS
            state.update(published(current))
            writes.append(data)
        return httpx.Response(200, json=state)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = WordPressStudioClient(client, TARGET, "synthetic", "synthetic")
        assert (await adapter.replace_publication(PREVIOUS, REPLACEMENT, 17, 0, 0, URL)).id == 17
        assert (await adapter.find_replacement(PREVIOUS, REPLACEMENT, 17, 0, 0, URL)).id == 17
        assert (await adapter.replace_publication(REPLACEMENT, PREVIOUS, 17, 0, 0, URL)).id == 17
    assert len(writes) == 2
    assert sum(path == "/approved-article/" for _, path in reads) == 3


async def test_remote_success_with_wrong_public_seo_does_not_confirm_revision():
    state = copy.deepcopy(published(PREVIOUS))

    def handle(request):
        if request.method == "OPTIONS":
            return httpx.Response(200, json=schema())
        if request.url.path == "/approved-article/":
            return httpx.Response(200, text=public_html(PREVIOUS))
        if request.method == "POST":
            state.update(published(REPLACEMENT))
        return httpx.Response(200, json=state)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = WordPressStudioClient(client, TARGET, "synthetic", "synthetic")
        with pytest.raises(WordPressError, match="WORDPRESS_PUBLIC_PAGE_MISMATCH"):
            await adapter.replace_publication(PREVIOUS, REPLACEMENT, 17, 0, 0, URL)
        assert adapter.write_attempted
