"""Rich Worker payload/media boundaries without a database or live CMS transport."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.integrations.studio_wordpress import (
    WordPressArticle,
    WordPressError,
    WordPressImage,
    WordPressPost,
)
from app.workers.website_revision_work import (
    RevisionMedia,
    WebsiteRevisionWork,
    execute_website_revision,
    verified_media,
)


def job(label, *, featured=False):
    return RevisionMedia(
        str(uuid4()),
        "a" * 64,
        WordPressImage(label, "b" * 64, 10, label, label),
        SimpleNamespace(id=uuid4()),
        featured,
    )


def receipt(media, media_id):
    return {
        "asset_version_id": media.version_id,
        "snapshot_hash": media.snapshot_hash,
        "media_id": media_id,
        "source_url": f"https://site.example.test/uploads/{media_id}.png",
        "media_slug": media.image.slug,
    }


def work(
    *, phase="replace", previous=(), replacement=(), previous_receipts=(), replacement_receipts=()
):
    return WebsiteRevisionWork(
        phase,
        uuid4(),
        WordPressArticle("article", "Title", "<p>Before</p>"),
        WordPressArticle("article", "Title", "<p>After</p>"),
        71,
        "https://site.example.test/article/",
        tuple(previous),
        tuple(replacement),
        tuple(previous_receipts),
        tuple(replacement_receipts),
    )


def adapter():
    return SimpleNamespace(
        verify_actor=AsyncMock(),
        verified_image_url=AsyncMock(
            side_effect=lambda _image,
            _post,
            media_id: f"https://site.example.test/uploads/{media_id}.png"
        ),
        read_published=AsyncMock(),
        find_image=AsyncMock(),
        upload_image=AsyncMock(),
        replace_publication=AsyncMock(
            return_value=WordPressPost(71, "https://site.example.test/article/")
        ),
        find_replacement=AsyncMock(
            return_value=WordPressPost(71, "https://site.example.test/article/")
        ),
    )


@pytest.mark.parametrize("reconciliation", [False, True])
async def test_exact_rich_replace_and_reconciliation_use_existing_adapter(reconciliation):
    remote, selected = adapter(), work()
    result = await execute_website_revision(remote, selected, reconciliation=reconciliation)
    assert result.id == 71
    method = remote.find_replacement if reconciliation else remote.replace_publication
    method.assert_awaited_once_with(
        selected.previous, selected.replacement, 71, 0, 0, selected.post_url
    )
    (remote.replace_publication if reconciliation else remote.find_replacement).assert_not_awaited()
    remote.upload_image.assert_not_awaited()


async def test_inline_and_featured_receipts_are_both_verified_before_replace():
    old, inline, featured = (
        job("previous", featured=True),
        job("inline"),
        job("featured", featured=True),
    )
    selected = work(
        previous=[old],
        replacement=[inline, featured],
        previous_receipts=[receipt(old, 20)],
        replacement_receipts=[receipt(inline, 21), receipt(featured, 22)],
    )
    remote = adapter()
    await execute_website_revision(remote, selected, reconciliation=False)
    assert remote.verified_image_url.await_count == 3
    remote.replace_publication.assert_awaited_once_with(
        selected.previous, selected.replacement, 71, 20, 22, selected.post_url
    )


@pytest.mark.parametrize(
    "change,code",
    [
        ({"snapshot_hash": "c" * 64}, "WORDPRESS_APPROVED_VERSION_MISMATCH"),
        ({"media_id": True}, "WORDPRESS_APPROVED_VERSION_MISMATCH"),
        ({"media_id": 0}, "WORDPRESS_APPROVED_VERSION_MISMATCH"),
        ({"source_url": "https://other.example.test/a.png"}, "WORDPRESS_REMOTE_MEDIA_MISMATCH"),
    ],
)
async def test_bad_media_receipt_never_reaches_replace(change, code):
    image = job("inline")
    selected = work(replacement=[image], replacement_receipts=[receipt(image, 21) | change])
    remote = adapter()
    with pytest.raises(WordPressError, match=code):
        await execute_website_revision(remote, selected, reconciliation=False)
    remote.replace_publication.assert_not_awaited()


async def test_receipt_set_does_not_accept_missing_duplicate_or_unrelated_media():
    first, second = job("first"), job("second")
    for rows in [[], [receipt(first, 1)], [receipt(first, 1), receipt(first, 1)]]:
        with pytest.raises(WordPressError, match="WORDPRESS_MEDIA_REQUIRED"):
            await verified_media(adapter(), (first, second), tuple(rows), 71)


async def test_partial_image_reconciliation_preserves_each_observed_receipt_without_post():
    first, second = job("first"), job("second")
    remote, audit = adapter(), AsyncMock()
    remote.find_image.side_effect = [21, None]
    selected = work(phase="image", replacement=[first, second])
    result = await execute_website_revision(
        remote, selected, reconciliation=True, on_media_observed=audit
    )
    assert result is None
    audit.assert_awaited_once_with(receipt(first, 21))
    remote.upload_image.assert_not_awaited()
    remote.replace_publication.assert_not_awaited()


async def test_media_phase_verifies_upload_and_records_receipt_before_next_upload():
    first, second = job("inline"), job("featured", featured=True)
    remote, events = adapter(), []
    remote.find_image.return_value = None

    async def upload(image, post_id, binary):
        assert post_id == 71 and binary == b"bounded-test-image"
        events.append(("upload", image.slug))
        return 21 if image == first.image else 22

    async def observed(value):
        events.append(("audit", value["media_slug"]))

    remote.upload_image.side_effect = upload
    with patch(
        "app.workers.website_revision_work.website_image_bytes",
        AsyncMock(return_value=b"bounded-test-image"),
    ):
        result = await execute_website_revision(
            remote,
            work(phase="image", replacement=[first, second]),
            reconciliation=False,
            on_media_observed=observed,
        )
    assert result.media_receipts == [receipt(first, 21), receipt(second, 22)]
    assert events == [
        ("upload", "inline"),
        ("audit", "inline"),
        ("upload", "featured"),
        ("audit", "featured"),
    ]
    remote.replace_publication.assert_not_awaited()


async def test_upload_receipt_failure_keeps_prior_media_audit_and_stops_following_uploads():
    first, second = job("first"), job("second")
    remote, audit = adapter(), AsyncMock()
    remote.find_image.side_effect = [21, 22]
    remote.verified_image_url.side_effect = [
        receipt(first, 21)["source_url"],
        WordPressError("WORDPRESS_REMOTE_MEDIA_MISMATCH"),
    ]
    with pytest.raises(WordPressError, match="WORDPRESS_REMOTE_MEDIA_MISMATCH"):
        await execute_website_revision(
            remote,
            work(phase="image", replacement=[first, second]),
            reconciliation=False,
            on_media_observed=audit,
        )
    audit.assert_awaited_once_with(receipt(first, 21))
    remote.replace_publication.assert_not_awaited()
