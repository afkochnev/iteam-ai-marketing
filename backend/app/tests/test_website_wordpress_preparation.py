"""Rich preparation must round-trip exactly and never execute model HTML/URLs."""

import json
from html import escape
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.integrations.studio_wordpress import (
    WordPressArticle,
    WordPressError,
    WordPressImage,
    WordPressStudioClient,
    WordPressTarget,
    read_public_wordpress_catalog,
)
from app.models.studio_wordpress import WordPressAction
from app.schemas.content_asset import ArticleVersionData, CreativeMediaObject
from app.schemas.website_metadata import WebsiteMetadata
from app.workers.studio_wordpress_execution import render_article
from app.workers.studio_wordpress_worker import PreparedMedia, Work, _execute_prepared

TARGET = WordPressTarget("https://site.example.test", 29)


def metadata(**updates: Any) -> WebsiteMetadata:
    return WebsiteMetadata.model_validate(
        {
            "seo_title": "Approved SEO",
            "meta_description": "Approved description",
            "excerpt": "Approved excerpt",
            "slug": "approved-article",
            "category_ids": [1],
            "tag_ids": [2],
            "blocks": [
                {"key": "heading", "kind": "heading", "level": 2, "text": "A <heading>"},
                {"key": "body", "kind": "paragraph", "text": "Read our article & learn."},
                {"key": "list", "kind": "list", "items": ["First", "Second"]},
            ],
            "internal_links": [
                {
                    "page_id": 9,
                    "url": TARGET.url + "/existing/",
                    "anchor": "our article",
                    "block_key": "body",
                }
            ],
            "cta": {"text": "Talk to us", "url": TARGET.url + "/contact/"},
            **updates,
        }
    )


def schema() -> dict:
    return {
        "schema": {
            "properties": {
                "excerpt": {},
                "categories": {},
                "tags": {},
                "meta": {"properties": {"_yoast_wpseo_title": {}, "_yoast_wpseo_metadesc": {}}},
            }
        }
    }


def response(article: WordPressArticle) -> dict:
    assert article.website is not None
    return {
        "id": 17,
        "type": "post",
        "status": "draft",
        "slug": article.slug,
        "author": TARGET.author_id,
        "title": {"raw": article.title},
        "content": {"raw": article.html},
        "featured_media": 0,
        "excerpt": {"raw": article.website.excerpt},
        "categories": [1],
        "tags": [2],
        "meta": {
            "_yoast_wpseo_title": article.website.seo_title,
            "_yoast_wpseo_metadesc": article.website.meta_description,
        },
    }


def test_legacy_payload_hash_input_is_unchanged() -> None:
    assert ArticleVersionData(title="Title", body="Body").model_dump() == {
        "title": "Title",
        "body": "Body",
    }


def test_prepared_renderer_escapes_text_and_uses_verified_media_urls() -> None:
    image = str(uuid4())
    article = ArticleVersionData(
        title="Title",
        body="Body",
        website=metadata(
            illustrations=[
                {
                    "asset_version_id": image,
                    "snapshot_hash": "a" * 64,
                    "alt": 'A "picture"',
                    "caption": "<caption>",
                    "placement": "inline",
                    "after_block_key": "body",
                }
            ]
        ),
    )
    draft = render_article("ignored", article)
    assert draft.slug == "approved-article"
    assert "<h2>A &lt;heading&gt;</h2>" in draft.html
    assert f'<a href="{TARGET.url}/existing/">our article</a>' in draft.html
    assert "&amp; learn" in draft.html and "<ul><li>First</li><li>Second</li></ul>" in draft.html
    assert "<img" not in draft.html
    final = render_article("ignored", article, media_urls={image: TARGET.url + "/image.webp"})
    assert 'alt="A &quot;picture&quot;"' in final.html
    assert "<figcaption>&lt;caption&gt;</figcaption>" in final.html


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,test",
        "//elsewhere.test/",
        "https://a:b@site.example.test/",
    ],
)
def test_renderer_refuses_executable_or_credential_urls(url: str) -> None:
    article = ArticleVersionData(
        title="Title", body="Body", website=metadata(cta={"text": "CTA", "url": url})
    )
    with pytest.raises(WordPressError, match="WORDPRESS_URL_MISMATCH"):
        render_article("ignored", article)


async def test_draft_writes_only_supported_fields_and_checks_exact_readback() -> None:
    article = render_article(
        "ignored", ArticleVersionData(title="Title", body="Body", website=metadata())
    )
    writes = []

    def transport(request: httpx.Request) -> httpx.Response:
        if request.method == "OPTIONS":
            return httpx.Response(200, json=schema())
        fields = set(request.url.params["_fields"].split(","))
        assert "meta" not in fields
        assert {"meta._yoast_wpseo_title", "meta._yoast_wpseo_metadesc"} <= fields
        payload = json.loads(request.content)
        writes.append(payload)
        assert set(payload) == {
            "slug",
            "title",
            "content",
            "status",
            "excerpt",
            "categories",
            "tags",
            "meta",
        }
        assert payload["meta"] == response(article)["meta"]
        return httpx.Response(200, json=response(article))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        receipt = await WordPressStudioClient(client, TARGET, "editor", "test").create_draft(
            article
        )
        assert receipt.id == 17 and len(writes) == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("meta", {"_yoast_wpseo_title": "Dropped description"}),
        ("excerpt", {"raw": "Changed"}),
        ("categories", [3]),
        ("tags", [True]),
    ],
)
async def test_metadata_not_persisted_is_never_success(field: str, value: Any) -> None:
    article = render_article(
        "ignored", ArticleVersionData(title="Title", body="Body", website=metadata())
    )

    def transport(request: httpx.Request) -> httpx.Response:
        if request.method == "OPTIONS":
            return httpx.Response(200, json=schema())
        return httpx.Response(200, json={**response(article), field: value})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = WordPressStudioClient(client, TARGET, "editor", "test")
        with pytest.raises(WordPressError, match="WORDPRESS_METADATA_MISMATCH"):
            await adapter.create_draft(article)
        assert adapter.write_attempted  # Worker must preserve UNKNOWN, never retry blindly.


@pytest.mark.parametrize(
    "properties", [{}, {"excerpt": {}, "categories": {}, "tags": {}, "meta": {"properties": {}}}]
)
async def test_unsupported_schema_stops_before_write(properties: dict) -> None:
    article = render_article(
        "ignored", ArticleVersionData(title="Title", body="Body", website=metadata())
    )

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.method == "OPTIONS"
        return httpx.Response(200, json={"schema": {"properties": properties}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = WordPressStudioClient(client, TARGET, "editor", "test")
        with pytest.raises(WordPressError, match="WORDPRESS_METADATA_UNSUPPORTED"):
            await adapter.create_draft(article)
        assert not adapter.write_attempted


async def test_catalog_is_bounded_public_read_and_does_not_claim_write_support() -> None:
    requests = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert "authorization" not in request.headers
        assert request.method in {"GET", "OPTIONS"} and request.url.host == "site.example.test"
        return httpx.Response(200, json=schema() if request.method == "OPTIONS" else [])

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        result = await read_public_wordpress_catalog(client, TARGET, limit=3)
    assert len(requests) == 7
    assert result["capabilities"]["write_verification"] == "UNVERIFIED"
    assert result["capabilities"]["verified_fields"] == []


async def test_partial_media_reconciliation_never_repeats_a_write() -> None:
    class Adapter:
        async def read_draft(self, article, post_id):
            assert post_id == 17

        async def find_image(self, image, post_id):
            return 31 if image.slug == "one" else None

        async def verified_image_url(self, image, post_id, media_id):
            return TARGET.url + "/one.webp"

        async def upload_image(self, *args):
            pytest.fail("Reconciliation must never upload a missing attachment")

    article = ArticleVersionData(title="Title", body="Body", website=metadata())
    media = CreativeMediaObject(
        sha256="a" * 64, width=2, height=2, mime_type="image/webp", size_bytes=5
    )
    jobs = tuple(
        PreparedMedia(
            str(uuid4()),
            "b" * 64,
            WordPressImage(slug, "a" * 64, 5, "alt", "caption"),
            media,
            False,
        )
        for slug in ("one", "two")
    )
    work = Work(
        WordPressAction.IMAGE, render_article("ignored", article), None, None, 17, 0, jobs, article
    )
    assert await _execute_prepared(Adapter(), work, reconciliation=True) is None


async def test_publish_checks_every_media_receipt_before_any_write() -> None:
    class Adapter:
        async def verified_image_url(self, image, post_id, media_id):
            return TARGET.url + "/changed.webp"

        async def read_draft(self, *args):
            pytest.fail("Changed verified media URL must stop before draft/read or publication")

        async def publish(self, *args):
            pytest.fail("Changed media must never publish")

    article = ArticleVersionData(title="Title", body="Body", website=metadata())
    media = CreativeMediaObject(
        sha256="a" * 64, width=2, height=2, mime_type="image/webp", size_bytes=5
    )
    job = PreparedMedia(
        str(uuid4()), "b" * 64, WordPressImage("one", "a" * 64, 5, "alt", "caption"), media, True
    )
    receipt = {
        "asset_version_id": job.version_id,
        "snapshot_hash": job.snapshot_hash,
        "media_id": 31,
        "source_url": TARGET.url + "/original.webp",
    }
    work = Work(
        WordPressAction.PUBLISH,
        render_article("ignored", article),
        None,
        None,
        17,
        0,
        (job,),
        article,
        (receipt,),
    )
    with pytest.raises(WordPressError, match="WORDPRESS_REMOTE_MEDIA_MISMATCH"):
        await _execute_prepared(Adapter(), work, reconciliation=False)


@pytest.mark.parametrize("defect", [None, "seo", "hidden_body", "link", "image"])
async def test_public_page_is_read_without_auth_and_verified_after_publish(
    defect: str | None,
) -> None:
    image = str(uuid4())
    details = metadata(
        illustrations=[
            {
                "asset_version_id": image,
                "snapshot_hash": "a" * 64,
                "alt": "Approved image",
                "caption": "Approved caption",
                "placement": "inline",
                "after_block_key": "body",
            }
        ]
    )
    article = render_article(
        "ignored",
        ArticleVersionData(title="Title", body="Body", website=details),
        media_urls={image: TARGET.url + "/image.webp"},
    )
    page_url = TARGET.url + "/approved-article/"
    public_reads = []

    def transport(request: httpx.Request) -> httpx.Response:
        if request.method == "OPTIONS":
            return httpx.Response(200, json=schema())
        if request.method == "POST":
            return httpx.Response(
                200, json={**response(article), "status": "publish", "link": page_url}
            )
        assert str(request.url) == page_url and "authorization" not in request.headers
        public_reads.append(str(request.url))
        title = "Wrong SEO" if defect == "seo" else details.seo_title
        body = article.html
        if defect == "hidden_body":
            body = f"<script>{body}</script>"
        elif defect == "link":
            body = body.replace(
                'href="' + TARGET.url + '/existing/"', 'href="' + TARGET.url + '/other/"'
            )
        elif defect == "image":
            body = body.replace("/image.webp", "/changed.webp")
        html = (
            f"<html><head><title>{escape(title)}</title>"
            f'<meta name="description" content="{escape(details.meta_description)}">'
            f"</head><body>{body}</body></html>"
        )
        return httpx.Response(200, text=html)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = WordPressStudioClient(client, TARGET, "editor", "test")
        if defect:
            with pytest.raises(WordPressError, match="WORDPRESS_PUBLIC_PAGE_MISMATCH"):
                await adapter.publish(article, 17, 0)
        else:
            assert (await adapter.publish(article, 17, 0)).url == page_url
        assert adapter.write_attempted and public_reads == [page_url]


async def test_last_write_fence_refuses_revoked_preparation_after_schema_read() -> None:
    article = render_article(
        "ignored", ArticleVersionData(title="Title", body="Body", website=metadata())
    )
    requests = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request.method)
        assert request.method == "OPTIONS"
        return httpx.Response(200, json=schema())

    async def revoked() -> None:
        assert requests == ["OPTIONS"]
        raise WordPressError("WCM_PREPARATION_APPROVAL_REQUIRED")

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = WordPressStudioClient(client, TARGET, "editor", "test")
        adapter.before_write = revoked
        with pytest.raises(WordPressError, match="WCM_PREPARATION_APPROVAL_REQUIRED"):
            await adapter.create_draft(article)
        assert not adapter.write_attempted and requests == ["OPTIONS"]
