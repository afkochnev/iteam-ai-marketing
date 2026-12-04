"""Regress the real WP6.9 dotted-caption omission without weakening raw checks."""

from hashlib import sha256

import httpx
import pytest

from app.integrations.studio_wordpress import (
    WordPressError,
    WordPressImage,
    WordPressStudioClient,
    WordPressTarget,
)


@pytest.mark.parametrize("action", ["upload", "find", "verify"])
async def test_media_caption_uses_wordpress_top_level_field(action: str) -> None:
    target = WordPressTarget("https://site.example.test", 2)
    content = b"synthetic-unit-media"
    image = WordPressImage(
        "approved-image", sha256(content).hexdigest(), len(content), "Alt", "Caption"
    )
    metadata_reads = []

    def transport(request: httpx.Request) -> httpx.Response:
        if request.method == "OPTIONS":
            return httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {
                            "alt_text": {},
                            "caption": {},
                            "slug": {},
                            "post": {},
                        }
                    }
                },
            )
        if request.url.path == "/original.webp":
            assert request.method == "GET" and "authorization" not in request.headers
            return httpx.Response(200, content=content)
        record = {
            "id": 31,
            "type": "attachment",
            "slug": image.slug,
            "mime_type": "image/webp",
            "author": 2,
            "post": 5,
            "alt_text": image.alt,
            "source_url": target.url + "/original.webp",
        }
        fields = request.url.params["_fields"].split(",")
        # Observed real controller behavior: caption.raw alone returns no caption.
        if "caption" in fields:
            record["caption"] = {"raw": "Caption", "rendered": "<p>Caption</p>"}
        metadata_reads.append(request.method)
        if request.method == "POST":
            assert b'name="caption"' in request.read()
            return httpx.Response(201, json=record)
        assert request.method == "GET"
        return httpx.Response(200, json=[record] if request.url.path.endswith("/media") else record)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = WordPressStudioClient(client, target, "editor", "test")
        if action == "upload":
            assert await adapter.upload_image(image, 5, content) == 31
        elif action == "find":
            assert await adapter.find_image(image, 5) == 31
        else:
            await adapter.verify_image(image, 5, 31)
    assert metadata_reads == ["POST" if action == "upload" else "GET"]


@pytest.mark.parametrize(
    "caption", [{"rendered": "<p>Caption</p>"}, {"raw": "Changed", "rendered": "<p>Caption</p>"}]
)
async def test_rendered_caption_does_not_replace_exact_raw_evidence(caption: dict) -> None:
    image = WordPressImage("approved-image", "a" * 64, 5, "Alt", "Caption")

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == "/wp-json/wp/v2/media/31"
        return httpx.Response(
            200,
            json={
                "id": 31,
                "type": "attachment",
                "slug": image.slug,
                "mime_type": "image/webp",
                "author": 2,
                "post": 5,
                "alt_text": image.alt,
                "caption": caption,
                "source_url": "https://site.example.test/original.webp",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = WordPressStudioClient(
            client, WordPressTarget("https://site.example.test", 2), "editor", "test"
        )
        with pytest.raises(WordPressError, match="WORDPRESS_RESPONSE_MISMATCH"):
            await adapter.verify_image(image, 5, 31)
