"""Anonymous fixed-scope readers only: deterministic HTTP transports, no live requests."""

import hashlib

import httpx
import pytest
from pydantic import ValidationError

from app.integrations.studio_wordpress import (
    WordPressError,
    WordPressTarget,
    observe_public_wordpress_link,
    read_public_wordpress_article,
)
from app.schemas.website_maintenance import (
    WebsiteObservationCapture,
    WebsiteRevisionProposalApprove,
)
from app.services.website_maintenance_service import article_diff, normalized_visible

TARGET = WordPressTarget("https://site.example.test/blog", 7)
URL = TARGET.url + "/article/"


def post(**changes):
    return {
        "id": 71,
        "type": "post",
        "status": "publish",
        "link": URL,
        "slug": "article",
        "title": {"rendered": "Title"},
        "content": {"rendered": '<p>Visible &amp; exact <a href="/known/">link</a></p>'},
        "modified_gmt": "2026-12-04T10:00:00",
        **changes,
    }


async def test_public_body_uses_fixed_confirmed_id_no_auth_or_edit_context():
    calls = []

    def handle(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/blog/wp-json/wp/v2/posts/71"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert "context" not in request.url.params
        return httpx.Response(200, json=post())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await read_public_wordpress_article(client, TARGET, 71, URL)
    assert len(calls) == 1 and result["text"] == "Visible & exact link"
    assert result["auth"] == "PUBLIC_ANONYMOUS"
    assert result["links"] == [{"href": "/known/", "anchor": "link"}]
    assert (
        result["response_sha256"]
        == hashlib.sha256(httpx.Response(200, json=post()).content).hexdigest()
    )


async def test_every_anonymous_read_suppresses_default_auth_and_cookies_received_earlier():
    calls = []

    def handle(request):
        calls.append(request)
        assert not {"cookie", "authorization", "proxy-authorization"} & set(request.headers)
        headers = {"Set-Cookie": f"wcm_probe=remote{len(calls)}; Path=/"}
        if len(calls) == 1:
            return httpx.Response(200, json=post(), headers=headers)
        return httpx.Response(200, content=b"public", headers=headers)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle),
        auth=("synthetic", "unused"),
        cookies={"existing": "must-not-send"},
        headers={
            "Cookie": "default=must-not-send",
            "Authorization": "Bearer unused",
            "Proxy-Authorization": "Basic unused",
        },
    ) as client:
        assert (await read_public_wordpress_article(client, TARGET, 71, URL))[
            "auth"
        ] == "PUBLIC_ANONYMOUS"
        assert client.cookies.get("wcm_probe") == "remote1"
        await observe_public_wordpress_link(client, TARGET, TARGET.url + "/known/")
        assert client.cookies.get("wcm_probe") == "remote2"
        await observe_public_wordpress_link(client, TARGET, TARGET.url + "/next/")
    assert len(calls) == 3


@pytest.mark.parametrize(
    "remote_id,url",
    [
        (True, URL),
        (0, URL),
        (-1, URL),
        (71, "https://elsewhere.example.test/article"),
        (71, "https://user:pw@site.example.test/blog/a"),
    ],
)
async def test_invalid_fixed_scope_never_reaches_transport(remote_id, url):
    def handle(_request):
        raise AssertionError("INVALID_SCOPE_MUST_NOT_CONTACT_TRANSPORT")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(WordPressError, match="WORDPRESS_OBSERVATION_SCOPE"):
            await read_public_wordpress_article(client, TARGET, remote_id, url)


@pytest.mark.parametrize(
    "change",
    [
        {"id": 72},
        {"type": "page"},
        {"status": "draft"},
        {"link": TARGET.url + "/another/"},
        {"content": {"rendered": "x" * 100001}},
    ],
)
async def test_wrong_identity_private_status_or_oversized_body_is_not_promoted(change):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=post(**change)))
    ) as client:
        with pytest.raises(WordPressError):
            await read_public_wordpress_article(client, TARGET, 71, URL)


async def test_public_article_redirect_is_never_followed():
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://forbidden.example.test/secret"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as client:
        with pytest.raises(WordPressError, match="WORDPRESS_HTTP_ERROR"):
            await read_public_wordpress_article(client, TARGET, 71, URL)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "status,reason",
    [(200, "REACHABLE"), (404, "NOT_FOUND"), (403, "HTTP_ERROR"), (302, "REDIRECT_NOT_FOLLOWED")],
)
async def test_link_evidence_records_actual_status_and_no_redirect(status, reason):
    calls = []

    def handle(request):
        calls.append(request)
        assert "authorization" not in request.headers
        return httpx.Response(
            status, content=b"bounded", headers={"Location": "https://outside.example.test/"}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as client:
        result = await observe_public_wordpress_link(client, TARGET, URL)
    assert len(calls) == 1 and result == {
        "state": "HTTP_OBSERVED",
        "reason": reason,
        "http_status": status,
    }


async def test_connection_error_stays_unknown_with_no_invented_http_status():
    def handle(request):
        raise httpx.ConnectError("synthetic", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await observe_public_wordpress_link(client, TARGET, URL)
    assert result == {"state": "NOT_OBSERVED", "reason": "CONNECTION_FAILED", "http_status": None}


def test_visible_text_does_not_execute_or_promote_script_style_prose():
    assert (
        normalized_visible("<p>A</p><script>hidden</script><style>hidden</style><p>B</p>") == "A B"
    )
    changes = article_diff(
        {"title": "Old", "body": "same", "website": {"seo_title": "Old SEO"}},
        {"title": "New", "body": "same", "website": {"seo_title": "New SEO"}},
    )
    assert [row["field"] for row in changes] == ["title", "website.seo_title"]
    assert "-Old" in changes[0]["unified_diff"] and "+New" in changes[0]["unified_diff"]


@pytest.mark.parametrize("limit", [True, -1, 11, "1"])
def test_capture_bound_is_strict_and_payload_has_no_arbitrary_url(limit):
    from uuid import uuid4

    payload = {
        "command_id": uuid4(),
        "placement_id": uuid4(),
        "expected_current_version_id": uuid4(),
        "expected_current_revision_id": None,
        "expected_current_hash": "a" * 64,
        "link_limit": limit,
    }
    with pytest.raises(ValidationError):
        WebsiteObservationCapture.model_validate(payload)
    payload["link_limit"] = 0
    payload["url"] = "https://arbitrary.example.test/"
    with pytest.raises(ValidationError):
        WebsiteObservationCapture.model_validate(payload)


@pytest.mark.parametrize("value", [1, "true", None])
def test_human_acknowledgement_is_an_explicit_typed_boolean(value):
    with pytest.raises(ValidationError):
        WebsiteRevisionProposalApprove.model_validate(
            {
                "expected_proposal_hash": "a" * 64,
                "acknowledges_diff": value,
                "acknowledges_historical_source": False,
            }
        )
