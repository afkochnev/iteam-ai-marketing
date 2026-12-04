from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from typing import Any, Self

import httpx

from app.schemas.website_metadata import WebsiteMetadata

# An approved article may contain 100,000 characters. WordPress can escape each
# non-BMP character as 12 bytes, and a slug lookup can return up to two posts.
MAX_RESPONSE_BYTES = 3_000_000
POST_FIELDS = "id,type,status,slug,author,title.raw,content.raw,featured_media,link"
IMAGE_FIELDS = "id,type,slug,mime_type,author,post,alt_text,source_url"
PREPARED_POST_FIELDS = (
    POST_FIELDS + ",excerpt.raw,categories,tags,meta._yoast_wpseo_title,meta._yoast_wpseo_metadesc"
)
# WordPress 6.9 media controllers omit caption for the dotted-only selector.
# Read the bounded caption object; still compare its exact edit-context raw value.
PREPARED_IMAGE_FIELDS = IMAGE_FIELDS + ",caption"
WEBSITE_META_FIELDS = ("_yoast_wpseo_title", "_yoast_wpseo_metadesc")
WEBSITE_WORKER_FIELDS = (
    "title",
    "content",
    "slug",
    "excerpt",
    "categories",
    "tags",
    "featured_media",
    "meta._yoast_wpseo_title",
    "meta._yoast_wpseo_metadesc",
    "alt_text",
    "caption",
)


class WordPressError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class WordPressTarget:
    url: str
    author_id: int

    @classmethod
    def from_config(
        cls, url: str | None, author_id: int | None, *, require_https: bool = False
    ) -> Self | None:
        if not url or type(author_id) is not int or not 0 < author_id <= 2**63 - 1:
            return None
        try:
            parsed = httpx.URL(url)
        except httpx.InvalidURL:
            return None
        if not parsed.host or parsed.userinfo or parsed.query or parsed.fragment:
            return None
        if parsed.scheme != "https" and not (
            not require_https
            and parsed.scheme == "http"
            and parsed.host in {"localhost", "127.0.0.1", "::1"}
        ):
            return None
        normalized = str(parsed).rstrip("/")
        return cls(normalized, author_id) if len(normalized) <= 512 else None

    def contains_url(self, url: object) -> bool:
        if not isinstance(url, str) or len(url) > 2048:
            return False
        try:
            candidate = httpx.URL(url)
        except httpx.InvalidURL:
            return False
        target = httpx.URL(self.url)
        target_path = target.path.rstrip("/")
        return (
            candidate.is_absolute_url
            and not candidate.userinfo
            and (candidate.scheme, candidate.host, candidate.port)
            == (target.scheme, target.host, target.port)
            and (not target_path or candidate.path.startswith(f"{target_path}/"))
        )


@dataclass(frozen=True)
class WordPressArticle:
    slug: str
    title: str
    html: str
    website: WebsiteMetadata | None = None


@dataclass(frozen=True)
class WordPressImage:
    slug: str
    sha256: str
    size: int
    alt: str
    caption: str | None = None


@dataclass(frozen=True)
class WordPressPost:
    id: int
    url: str | None = None
    media_receipts: list[dict[str, Any]] | None = None


def _post_fields(article: WordPressArticle) -> str:
    return PREPARED_POST_FIELDS if article.website is not None else POST_FIELDS


def _image_fields(image: WordPressImage) -> str:
    return PREPARED_IMAGE_FIELDS if image.caption is not None else IMAGE_FIELDS


def _raw(field: object) -> object:
    return field.get("raw") if isinstance(field, dict) else None


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
    return value


class WordPressStudioClient:
    """Calls only the configured WordPress REST API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        target: WordPressTarget,
        username: str,
        application_password: str,
    ) -> None:
        self.client = client
        self.target = target
        self.auth = httpx.BasicAuth(username, application_password)
        self.write_attempted = False
        self.before_write: Callable[[], Awaitable[None]] | None = None

    async def verify_actor(self) -> None:
        result = await self._request("GET", "/users/me", fields="id")
        if not isinstance(result, dict) or _positive_id(result.get("id")) != self.target.author_id:
            raise WordPressError("WORDPRESS_ACTOR_MISMATCH")

    async def create_draft(self, article: WordPressArticle) -> WordPressPost:
        await self._verify_website_schema(article)
        result = await self._request(
            "POST",
            "/posts",
            fields=_post_fields(article),
            json={
                "slug": article.slug,
                "title": article.title,
                "content": article.html,
                "status": "draft",
                **self._website_payload(article),
            },
        )
        return self._post(result, article, "draft", media_id=0)

    async def find_draft(self, article: WordPressArticle) -> WordPressPost | None:
        candidate = await self._find_one(
            "/posts", article.slug, "draft,publish", _post_fields(article)
        )
        if candidate is None:
            return None
        return self._post(candidate, article, "draft", media_id=0)

    async def read_draft(self, article: WordPressArticle, post_id: int) -> None:
        result = await self._request("GET", f"/posts/{post_id}", fields=_post_fields(article))
        self._post(result, article, "draft", id=post_id, media_id=0)

    async def upload_image(self, image: WordPressImage, post_id: int, content: bytes) -> int:
        if len(content) != image.size or sha256(content).hexdigest() != image.sha256:
            raise WordPressError("WORDPRESS_LOCAL_MEDIA_MISMATCH")
        if image.caption is not None:
            options = await self._request("OPTIONS", "/media", fields="schema")
            schema = options.get("schema", {}) if isinstance(options, dict) else {}
            properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
            if not isinstance(properties, dict) or any(
                not isinstance(properties.get(key), dict) or properties[key].get("readonly") is True
                for key in ("alt_text", "caption", "slug", "post")
            ):
                raise WordPressError("WORDPRESS_METADATA_UNSUPPORTED")
        result = await self._request(
            "POST",
            "/media",
            fields=_image_fields(image),
            data={
                "slug": image.slug,
                "post": str(post_id),
                "alt_text": image.alt,
                **({"caption": image.caption} if image.caption is not None else {}),
            },
            files={"file": (f"{image.slug}.webp", content, "image/webp")},
        )
        return await self._image(result, image, post_id)

    async def find_image(self, image: WordPressImage, post_id: int) -> int | None:
        candidate = await self._find_one("/media", image.slug, "inherit", _image_fields(image))
        if candidate is None:
            return None
        return await self._image(candidate, image, post_id)

    async def verify_image(self, image: WordPressImage, post_id: int, media_id: int) -> None:
        result = await self._request("GET", f"/media/{media_id}", fields=_image_fields(image))
        if await self._image(result, image, post_id) != media_id:
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")

    async def verified_image_url(self, image: WordPressImage, post_id: int, media_id: int) -> str:
        result = await self._request("GET", f"/media/{media_id}", fields=_image_fields(image))
        if await self._image(result, image, post_id) != media_id:
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
        url = result["source_url"]
        if not isinstance(url, str):
            raise WordPressError("WORDPRESS_URL_MISMATCH")
        return url

    async def publish(
        self, article: WordPressArticle, post_id: int, media_id: int
    ) -> WordPressPost:
        await self._verify_website_schema(article)
        result = await self._request(
            "POST",
            f"/posts/{post_id}",
            fields=_post_fields(article),
            json={
                "status": "publish",
                "slug": article.slug,
                "title": article.title,
                "content": article.html,
                "featured_media": media_id,
                **self._website_payload(article),
            },
        )
        receipt = self._post(result, article, "publish", id=post_id, media_id=media_id)
        await self.verify_public_page(article, receipt)
        return receipt

    async def find_publication(
        self,
        article: WordPressArticle,
        post_id: int,
        media_id: int,
        *,
        draft_article: WordPressArticle | None = None,
    ) -> WordPressPost | None:
        result = await self._request("GET", f"/posts/{post_id}", fields=_post_fields(article))
        if isinstance(result, dict) and result.get("status") == "draft":
            self._post(result, draft_article or article, "draft", id=post_id, media_id=0)
            return None
        receipt = self._post(result, article, "publish", id=post_id, media_id=media_id)
        await self.verify_public_page(article, receipt)
        return receipt

    async def verify_public_page(self, article: WordPressArticle, receipt: WordPressPost) -> None:
        if article.website is None:
            return
        if receipt.url is None or not self.target.contains_url(receipt.url):
            raise WordPressError("WORDPRESS_URL_MISMATCH")
        raw = await self._body("GET", receipt.url, MAX_RESPONSE_BYTES, auth=None)
        page = _VerifiedPage()
        page.feed(raw.decode("utf-8", errors="replace"))
        expected = _VerifiedPage()
        expected.feed(article.html)
        website = article.website

        def normalize(value: str) -> str:
            return " ".join(value.split())

        if normalize("".join(page.title)) != normalize(website.seo_title) or page.descriptions != [
            website.meta_description
        ]:
            raise WordPressError("WORDPRESS_PUBLIC_PAGE_MISMATCH")
        text = normalize("".join(page.parts))
        cursor = 0
        for block in website.blocks:
            for value in block.items if block.kind == "list" else [block.text]:
                needle = normalize(value)
                start = text.find(needle, cursor)
                if start < 0:
                    raise WordPressError("WORDPRESS_PUBLIC_PAGE_MISMATCH")
                cursor = start + len(needle)
        if website.cta and normalize(website.cta.text) not in text[cursor:]:
            raise WordPressError("WORDPRESS_PUBLIC_PAGE_MISMATCH")
        if any(link not in page.links for link in expected.links):
            raise WordPressError("WORDPRESS_PUBLIC_PAGE_MISMATCH")
        if any(image not in page.images for image in expected.images):
            raise WordPressError("WORDPRESS_PUBLIC_PAGE_MISMATCH")
        if any(
            normalize(media.caption) not in text
            for media in website.illustrations
            if media.placement == "inline" and media.caption
        ):
            raise WordPressError("WORDPRESS_PUBLIC_PAGE_MISMATCH")

    async def read_published(
        self, article: WordPressArticle, post_id: int, media_id: int, expected_url: str
    ) -> WordPressPost:
        result = await self._request("GET", f"/posts/{post_id}", fields=_post_fields(article))
        return self._post(
            result, article, "publish", id=post_id, media_id=media_id, expected_url=expected_url
        )

    async def replace_publication(
        self,
        previous: WordPressArticle,
        replacement: WordPressArticle,
        post_id: int,
        previous_media_id: int,
        replacement_media_id: int,
        expected_url: str,
    ) -> WordPressPost:
        if previous.slug != replacement.slug:
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        await self.read_published(previous, post_id, previous_media_id, expected_url)
        await self._verify_website_schema(replacement)
        result = await self._request(
            "POST",
            f"/posts/{post_id}",
            fields=_post_fields(replacement),
            json={
                "title": replacement.title,
                "content": replacement.html,
                "featured_media": replacement_media_id,
                **self._website_payload(replacement),
            },
        )
        receipt = self._post(
            result,
            replacement,
            "publish",
            id=post_id,
            media_id=replacement_media_id,
            expected_url=expected_url,
        )
        await self.verify_public_page(replacement, receipt)
        return receipt

    @staticmethod
    def _website_payload(article: WordPressArticle) -> dict[str, Any]:
        website = article.website
        if website is None:
            return {}
        return {
            "excerpt": website.excerpt,
            "categories": website.category_ids,
            "tags": website.tag_ids,
            "meta": {
                "_yoast_wpseo_title": website.seo_title,
                "_yoast_wpseo_metadesc": website.meta_description,
            },
        }

    async def _verify_website_schema(self, article: WordPressArticle) -> None:
        if article.website is None:
            return
        result = await self._request("OPTIONS", "/posts", fields="schema,endpoints")
        if not isinstance(result, dict):
            raise WordPressError("WORDPRESS_METADATA_UNSUPPORTED")
        schema = result.get("schema")
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        if not isinstance(properties, dict):
            raise WordPressError("WORDPRESS_METADATA_UNSUPPORTED")
        for field in ("excerpt", "categories", "tags", "meta"):
            descriptor = properties.get(field)
            if not isinstance(descriptor, dict) or descriptor.get("readonly") is True:
                raise WordPressError("WORDPRESS_METADATA_UNSUPPORTED")
        meta = properties["meta"].get("properties", {})
        if not isinstance(meta, dict) or any(
            not isinstance(meta.get(key), dict) or meta[key].get("readonly") is True
            for key in WEBSITE_META_FIELDS
        ):
            raise WordPressError("WORDPRESS_METADATA_UNSUPPORTED")

    async def find_replacement(
        self,
        previous: WordPressArticle,
        replacement: WordPressArticle,
        post_id: int,
        previous_media_id: int,
        replacement_media_id: int,
        expected_url: str,
    ) -> WordPressPost | None:
        if previous.slug != replacement.slug:
            raise WordPressError("WORDPRESS_APPROVED_VERSION_MISMATCH")
        result = await self._request(
            "GET",
            f"/posts/{post_id}",
            fields=_post_fields(previous if previous.website is not None else replacement),
        )
        try:
            receipt = self._post(
                result,
                replacement,
                "publish",
                id=post_id,
                media_id=replacement_media_id,
                expected_url=expected_url,
            )
            await self.verify_public_page(replacement, receipt)
            return receipt
        except WordPressError as error:
            try:
                self._post(
                    result,
                    previous,
                    "publish",
                    id=post_id,
                    media_id=previous_media_id,
                    expected_url=expected_url,
                )
            except WordPressError:
                raise error from None
            return None

    async def _find_one(
        self, endpoint: str, slug: str, status: str, fields: str
    ) -> dict[str, Any] | None:
        result = await self._request(
            "GET",
            endpoint,
            fields=fields,
            params={"slug": slug, "status": status, "per_page": 2},
        )
        if not isinstance(result, list):
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
        if len(result) > 1:
            raise WordPressError("WORDPRESS_LOOKUP_AMBIGUOUS")
        if not result:
            return None
        candidate = result[0]
        if not isinstance(candidate, dict):
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
        return candidate

    def _post(
        self,
        result: object,
        article: WordPressArticle,
        status: str,
        *,
        media_id: int,
        id: int | None = None,
        expected_url: str | None = None,
    ) -> WordPressPost:
        if not isinstance(result, dict):
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
        remote_id = _positive_id(result.get("id"))
        featured_media = result.get("featured_media")
        if (
            (id is not None and remote_id != id)
            or result.get("type") != "post"
            or result.get("status") != status
            or result.get("slug") != article.slug
            or _positive_id(result.get("author")) != self.target.author_id
            or _raw(result.get("title")) != article.title
            or _raw(result.get("content")) != article.html
            or type(featured_media) is not int
            or featured_media != media_id
        ):
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
        if article.website is not None:
            website = article.website
            meta = result.get("meta")
            if (
                _raw(result.get("excerpt")) != website.excerpt
                or not self._same_ids(result.get("categories"), website.category_ids)
                or not self._same_ids(result.get("tags"), website.tag_ids)
                or not isinstance(meta, dict)
                or meta.get("_yoast_wpseo_title") != website.seo_title
                or meta.get("_yoast_wpseo_metadesc") != website.meta_description
            ):
                raise WordPressError("WORDPRESS_METADATA_MISMATCH")
        url = result.get("link")
        if status == "publish":
            if not isinstance(url, str) or not self.target.contains_url(url):
                raise WordPressError("WORDPRESS_URL_MISMATCH")
            if expected_url is not None and expected_url != url:
                raise WordPressError("WORDPRESS_URL_MISMATCH")
            return WordPressPost(remote_id, url)
        return WordPressPost(remote_id)

    @staticmethod
    def _same_ids(actual: object, expected: list[int]) -> bool:
        return (
            isinstance(actual, list)
            and all(type(value) is int and value > 0 for value in actual)
            and len(set(actual)) == len(actual)
            and sorted(actual) == sorted(expected)
        )

    async def _image(self, result: object, image: WordPressImage, post_id: int) -> int:
        if not isinstance(result, dict) or (
            result.get("type") != "attachment"
            or result.get("slug") != image.slug
            or result.get("mime_type") != "image/webp"
            or _positive_id(result.get("author")) != self.target.author_id
            or _positive_id(result.get("post")) != post_id
            or result.get("alt_text") != image.alt
            or (image.caption is not None and _raw(result.get("caption")) != image.caption)
        ):
            raise WordPressError("WORDPRESS_RESPONSE_MISMATCH")
        media_id = _positive_id(result.get("id"))
        url = result.get("source_url")
        if not isinstance(url, str) or not self.target.contains_url(url):
            raise WordPressError("WORDPRESS_URL_MISMATCH")
        content = await self._body("GET", url, limit=image.size, auth=None)
        if len(content) != image.size or sha256(content).hexdigest() != image.sha256:
            raise WordPressError("WORDPRESS_REMOTE_MEDIA_MISMATCH")
        return media_id

    async def _request(
        self,
        method: str,
        path: str,
        *,
        fields: str,
        params: dict[str, str | int] | None = None,
        **kwargs: Any,
    ) -> Any:
        if method == "POST":
            if self.before_write is not None:
                await self.before_write()
            self.write_attempted = True
        body = await self._body(
            method,
            f"{self.target.url}/wp-json/wp/v2{path}",
            limit=MAX_RESPONSE_BYTES,
            auth=self.auth,
            params={"context": "edit", "_fields": fields, **(params or {})},
            **kwargs,
        )
        try:
            return httpx.Response(200, content=body).json()
        except ValueError:
            raise WordPressError("WORDPRESS_RESPONSE_INVALID") from None

    async def _body(self, method: str, url: str, limit: int, **kwargs: Any) -> bytes:
        try:
            async with self.client.stream(method, url, follow_redirects=False, **kwargs) as res:
                if not res.is_success:
                    raise WordPressError("WORDPRESS_HTTP_ERROR")
                content = bytearray()
                async for data in res.aiter_bytes():
                    if len(content) + len(data) > limit:
                        raise WordPressError("WORDPRESS_RESPONSE_TOO_LARGE")
                    content.extend(data)
                return bytes(content)
        except httpx.HTTPError:
            raise WordPressError("WORDPRESS_CONNECTION_ERROR") from None


class _VerifiedPage(HTMLParser):
    """Bounded structural readback; not a claim about arbitrary prose truth."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: list[str] = []
        self.descriptions: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.images: list[tuple[str, str]] = []
        self.skipped: str | None = None
        self.in_title = False
        self.anchor: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"script", "style", "noscript"}:
            self.skipped = tag
        if tag == "title":
            self.in_title = True
        if self.skipped:
            return
        if tag == "meta" and (values.get("name") or "").lower() == "description":
            self.descriptions.append(values.get("content") or "")
        if tag == "img":
            self.images.append((values.get("src") or "", values.get("alt") or ""))
        if tag == "a":
            self.anchor = (values.get("href") or "", [])
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "br"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.skipped:
            if tag == self.skipped:
                self.skipped = None
            return
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.anchor is not None:
            self.links.append((self.anchor[0], "".join(self.anchor[1])))
            self.anchor = None
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
        if not self.skipped and not self.in_title:
            self.parts.append(data)
            if self.anchor is not None:
                self.anchor[1].append(data)


class _PublicText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _public_text(value: object, limit: int) -> str:
    if isinstance(value, dict):
        value = value.get("rendered", "")
    if not isinstance(value, str):
        return ""
    parser = _PublicText()
    parser.feed(value[:100000])
    return unescape("".join(parser.parts))[:limit]


async def read_public_wordpress_catalog(
    client: httpx.AsyncClient, target: WordPressTarget, *, limit: int = 20
) -> dict[str, Any]:
    """Public bounded reads in the existing integration, with no publisher credential.

    A schema advertises fields; it does not establish authenticated write support.
    The caller freezes this projection and its digest, never the transport headers.
    """
    if type(limit) is not int or not 1 <= limit <= 50:
        raise WordPressError("WORDPRESS_CATALOG_LIMIT")
    # This instance is used exclusively for the bounded transport with auth=None;
    # no credentials are read from settings or passed by this public reader.
    reader = WordPressStudioClient(client, target, "", "")

    async def get_json(path: str, *, method: str = "GET", fields: str = "") -> Any:
        body = await reader._body(
            method,
            f"{target.url}/wp-json/wp/v2{path}",
            MAX_RESPONSE_BYTES,
            auth=None,
            params={"_fields": fields, **({"per_page": limit} if method == "GET" else {})},
        )
        try:
            return httpx.Response(200, content=body).json()
        except ValueError:
            raise WordPressError("WORDPRESS_RESPONSE_INVALID") from None

    options = await get_json("/posts", method="OPTIONS", fields="schema,endpoints")
    if not isinstance(options, dict) or not isinstance(options.get("schema"), dict):
        raise WordPressError("WORDPRESS_RESPONSE_INVALID")
    properties = options["schema"].get("properties", {})
    if not isinstance(properties, dict):
        raise WordPressError("WORDPRESS_RESPONSE_INVALID")
    meta = properties.get("meta", {})
    meta_properties = meta.get("properties", {}) if isinstance(meta, dict) else {}
    media_options = await get_json("/media", method="OPTIONS", fields="schema")
    media_schema = media_options.get("schema", {}) if isinstance(media_options, dict) else {}
    media_properties = media_schema.get("properties", {}) if isinstance(media_schema, dict) else {}
    if not isinstance(media_properties, dict):
        raise WordPressError("WORDPRESS_RESPONSE_INVALID")
    result: dict[str, Any] = {
        "origin": target.url,
        "coverage": {
            "scope": "BOUNDED_PUBLIC_INDEX",
            "limit_per_endpoint": limit,
            "complete_inventory": False,
        },
        "capabilities": {
            "verification": "DECLARED_BY_SITE",
            "write_verification": "UNVERIFIED",
            "schema_fields": sorted(properties),
            "meta_properties": sorted(meta_properties) if isinstance(meta_properties, dict) else [],
            "media_schema_fields": sorted(media_properties),
            "worker_fields": list(WEBSITE_WORKER_FIELDS),
            "verified_fields": [],
        },
    }
    for kind in ("categories", "tags"):
        rows = await get_json(f"/{kind}", fields="id,name,slug,link")
        if not isinstance(rows, list) or len(rows) > limit:
            raise WordPressError("WORDPRESS_RESPONSE_INVALID")
        if any(not isinstance(row, dict) for row in rows):
            raise WordPressError("WORDPRESS_RESPONSE_INVALID")
        result[kind] = [
            {
                "id": _positive_id(row.get("id")),
                "name": _public_text(row.get("name"), 300),
                "slug": _public_text(row.get("slug"), 200),
            }
            for row in rows
            if isinstance(row, dict)
        ]
    pages = []
    for kind in ("posts", "pages"):
        rows = await get_json(f"/{kind}", fields="id,type,link,slug,title,excerpt,modified_gmt")
        if not isinstance(rows, list) or len(rows) > limit:
            raise WordPressError("WORDPRESS_RESPONSE_INVALID")
        for row in rows:
            if not isinstance(row, dict) or not target.contains_url(row.get("link")):
                raise WordPressError("WORDPRESS_URL_MISMATCH")
            pages.append(
                {
                    "id": _positive_id(row.get("id")),
                    "type": kind,
                    "url": row["link"],
                    "title": _public_text(row.get("title"), 500),
                    "excerpt": _public_text(row.get("excerpt"), 1500),
                    "modified_gmt": _public_text(row.get("modified_gmt"), 50),
                }
            )
    result["pages"] = pages
    media = await get_json("/media", fields="id,source_url,alt_text,caption,mime_type")
    if not isinstance(media, list) or len(media) > limit:
        raise WordPressError("WORDPRESS_RESPONSE_INVALID")
    result["media"] = [
        {
            "id": _positive_id(row.get("id")),
            "url": row["source_url"],
            "alt": _public_text(row.get("alt_text"), 300),
            "caption": _public_text(row.get("caption"), 1000),
            "mime_type": row.get("mime_type"),
        }
        for row in media
        if isinstance(row, dict) and target.contains_url(row.get("source_url"))
    ]
    return result


@asynccontextmanager
async def _anonymous_public_stream(
    client: httpx.AsyncClient, url: str, *, params: dict[str, str] | None = None
) -> AsyncIterator[httpx.Response]:
    # build_request merges the client's cookie jar/default headers. Strip after
    # that merge on EVERY request, including requests following Set-Cookie.
    request = client.build_request("GET", url, params=params)
    for header in ("cookie", "authorization", "proxy-authorization"):
        request.headers.pop(header, None)
    response = await client.send(request, auth=None, follow_redirects=False, stream=True)
    try:
        yield response
    finally:
        await response.aclose()


async def read_public_wordpress_article(
    client: httpx.AsyncClient,
    target: WordPressTarget,
    post_id: int,
    expected_url: str,
) -> dict[str, Any]:
    """Fixed confirmed post ID, anonymous bounded REST read, never caller-selected URL."""
    if (
        type(post_id) is not int
        or not 0 < post_id <= 2**63 - 1
        or not target.contains_url(expected_url)
    ):
        raise WordPressError("WORDPRESS_OBSERVATION_SCOPE")
    try:
        async with _anonymous_public_stream(
            client,
            f"{target.url}/wp-json/wp/v2/posts/{post_id}",
            params={
                "_fields": "id,type,status,link,slug,title.rendered,content.rendered,modified_gmt"
            },
        ) as response:
            if not response.is_success:
                raise WordPressError("WORDPRESS_HTTP_ERROR")
            content_bytes = bytearray()
            async for data in response.aiter_bytes():
                if len(content_bytes) + len(data) > MAX_RESPONSE_BYTES:
                    raise WordPressError("WORDPRESS_RESPONSE_TOO_LARGE")
                content_bytes.extend(data)
            body = bytes(content_bytes)
    except httpx.HTTPError:
        raise WordPressError("WORDPRESS_CONNECTION_ERROR") from None
    try:
        row = httpx.Response(200, content=body).json()
    except ValueError:
        raise WordPressError("WORDPRESS_RESPONSE_INVALID") from None
    if (
        not isinstance(row, dict)
        or type(row.get("id")) is not int
        or row["id"] != post_id
        or row.get("type") != "post"
        or row.get("status") != "publish"
        or row.get("link") != expected_url
        or not target.contains_url(row.get("link"))
    ):
        raise WordPressError("WORDPRESS_OBSERVATION_MISMATCH")
    content = row.get("content", {})
    html = content.get("rendered") if isinstance(content, dict) else None
    if not isinstance(html, str) or len(html) > 100000:
        raise WordPressError("WORDPRESS_OBSERVATION_BODY_LIMIT")
    page = _VerifiedPage()
    page.feed(html)
    return {
        "post_id": post_id,
        "canonical_url": expected_url,
        "title": _public_text(row.get("title"), 500),
        "html": html,
        "text": " ".join("".join(page.parts).split()),
        "links": [{"href": url, "anchor": label[:300]} for url, label in page.links[:50]],
        "slug": _public_text(row.get("slug"), 200),
        "modified_gmt": _public_text(row.get("modified_gmt"), 50),
        "response_sha256": sha256(body).hexdigest(),
        "auth": "PUBLIC_ANONYMOUS",
        "source": "WORDPRESS_PUBLIC_REST_RENDERED",
    }


async def observe_public_wordpress_link(
    client: httpx.AsyncClient,
    target: WordPressTarget,
    url: str,
) -> dict[str, Any]:
    """Callers must first bind this exact URL to a frozen server catalog entry."""
    if not target.contains_url(url):
        raise WordPressError("WORDPRESS_OBSERVATION_SCOPE")
    try:
        async with _anonymous_public_stream(client, url) as response:
            total = 0
            async for data in response.aiter_bytes():
                total += len(data)
                if total > MAX_RESPONSE_BYTES:
                    return {
                        "state": "NOT_OBSERVED",
                        "reason": "RESPONSE_LIMIT",
                        "http_status": response.status_code,
                    }
            status = response.status_code
            return {
                "state": "HTTP_OBSERVED",
                "reason": "REACHABLE"
                if 200 <= status < 300
                else "NOT_FOUND"
                if status == 404
                else "REDIRECT_NOT_FOLLOWED"
                if 300 <= status < 400
                else "HTTP_ERROR",
                "http_status": status,
            }
    except httpx.HTTPError:
        return {"state": "NOT_OBSERVED", "reason": "CONNECTION_FAILED", "http_status": None}
