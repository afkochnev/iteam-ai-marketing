"""Bounded audit of retained public observations. No config, database, HTTP or model I/O."""

import copy
import hashlib
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app.services.performance_evidence import canonical_json
from app.services.website_inventory_projection import safe_url, timestamp

LIMIT = 100
TEXT_SCHEME = "NFC_WHITESPACE_CASE_SENSITIVE_STORED_PUBLIC_TEXT_V1"
PHRASE_SCHEME = "NFC_CASEFOLD_WHITESPACE_LITERAL_V1"
HASH = re.compile(r"[0-9a-f]{64}\Z")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalized_text(value: str) -> str:
    """Disclosed text equality only; preserve case, punctuation and words."""
    return " ".join(unicodedata.normalize("NFC", value).split())


def _id(value: Any) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value.lower()
    except (ValueError, AttributeError):
        return False


def _hash(value: Any) -> bool:
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def _criteria(topics: list[str] | None, max_age: int | None) -> tuple[list[str], int | None]:
    if max_age is not None and (type(max_age) is not int or not 1 <= max_age <= 365 * 86400):
        raise ValueError("EXPLICIT_BOUNDED_AGE_REQUIRED")
    if topics is None:
        return [], max_age
    if not isinstance(topics, list) or len(topics) > 20:
        raise ValueError("EXPLICIT_BOUNDED_TOPIC_PHRASES_REQUIRED")
    result, seen = [], set()
    for topic in topics:
        if (
            not isinstance(topic, str)
            or not 1 <= len(topic) <= 200
            or any(ord(char) < 32 or ord(char) == 127 for char in topic)
        ):
            raise ValueError("EXPLICIT_BOUNDED_TOPIC_PHRASES_REQUIRED")
        phrase = normalized_text(topic)
        if not phrase:
            raise ValueError("EXPLICIT_BOUNDED_TOPIC_PHRASES_REQUIRED")
        if phrase.casefold() not in seen:
            result.append(phrase)
            seen.add(phrase.casefold())
    return result, max_age


def _entry_scope(entry: dict[str, Any], target: dict[str, str] | None) -> dict[str, Any] | None:
    receipt, prepared, source = (
        entry.get("receipt_ref"),
        entry.get("preparation_ref"),
        entry.get("source_ref"),
    )
    if (
        entry.get("mapping_state") != "MANAGED_EXACT_BRIDGE"
        or entry.get("page_type") != "posts"
        or not target
        or not isinstance(receipt, dict)
        or not isinstance(prepared, dict)
        or not isinstance(source, dict)
        or receipt.get("server_target_id") != target.get("id")
        or not safe_url(entry.get("canonical_url"), target.get("origin", ""))
        or not all(
            _id(receipt.get(key))
            for key in ("placement_id", "original_version_id", "current_version_id")
        )
        or entry.get("key") != "placement:" + receipt["placement_id"]
        or "current_revision_id" not in receipt
        or receipt.get("current_revision_id") is not None
        and not _id(receipt["current_revision_id"])
        or not all(_id(prepared.get(key)) for key in ("preparation_id", "studio_version_id"))
        or not all(_hash(prepared.get(key)) for key in ("preparation_hash", "studio_snapshot_hash"))
        or prepared.get("studio_version_id") != receipt.get("current_version_id")
        or not all(
            _id(source.get(key)) for key in ("content_item_id", "content_version_id", "approval_id")
        )
        or type(source.get("version_number")) is not int
        or source["version_number"] < 1
        or not _hash(source.get("source_snapshot_hash"))
        or timestamp(receipt.get("current_confirmed_at")) is None
        or not isinstance(entry.get("post_id"), str)
        or not entry["post_id"].isdigit()
        or not 0 < int(entry["post_id"]) < 2**63
    ):
        return None
    return {
        "placement_id": receipt["placement_id"],
        "server_target_id": target["id"],
        "origin": target["origin"],
        "post_id": int(entry["post_id"]),
        "canonical_url": entry["canonical_url"],
        "current_version_id": receipt["current_version_id"],
        "current_revision_id": receipt["current_revision_id"],
        "current_hash": prepared["studio_snapshot_hash"],
    }


def _request_scope(expected: dict[str, Any]) -> dict[str, Any]:
    return {
        "placement_id": expected["placement_id"],
        "expected_current_version_id": expected["current_version_id"],
        "expected_current_revision_id": expected["current_revision_id"],
        "expected_current_hash": expected["current_hash"],
    }


def _potentially_current_request(snapshot: Any, expected: dict[str, Any]) -> bool:
    # A broken scope/body cannot erase a newer row whose immutable columns and
    # capture request identify this current placement. Unknown request identity
    # also stays a candidate; only a typed, clearly historical request is skipped.
    request = snapshot.get("request") if isinstance(snapshot, dict) else None
    if (
        not isinstance(request, dict)
        or request.get("placement_id") != expected["placement_id"]
        or not _id(request.get("expected_current_version_id"))
        or not _hash(request.get("expected_current_hash"))
        or "expected_current_revision_id" not in request
        or request["expected_current_revision_id"] is not None
        and not _id(request["expected_current_revision_id"])
    ):
        return True
    if all(request.get(key) == value for key, value in _request_scope(expected).items()):
        return True
    # Contradictory request/scope identity is not proof of a historical row.
    scope = snapshot.get("scope")
    return isinstance(scope, dict) and all(
        scope.get(key) == expected[key]
        for key in ("placement_id", "current_version_id", "current_revision_id", "current_hash")
    )


def _select(
    rows: list[dict[str, Any]], campaign_id: str, expected: dict[str, Any]
) -> dict[str, Any] | None:
    candidates = []
    for row in rows:
        if (
            row.get("campaign_id") == campaign_id
            and row.get("placement_id") == expected["placement_id"]
            and _potentially_current_request(row.get("snapshot"), expected)
        ):
            candidates.append(row)
    if not candidates:
        return None
    # An unorderable matching row cannot silently be treated as older valid evidence.
    invalid_time = next(
        (row for row in candidates if timestamp(row.get("observed_at")) is None), None
    )
    return invalid_time or max(
        candidates, key=lambda row: (timestamp(row["observed_at"]), str(row.get("id")))
    )


def _observation_error(
    row: dict[str, Any], entry: dict[str, Any], expected: dict[str, Any], now: datetime
) -> str | None:
    snapshot = row.get("snapshot")
    if not isinstance(snapshot, dict):
        return "OBSERVATION_CONTRACT_INVALID"
    scope, body, request = snapshot.get("scope"), snapshot.get("body"), snapshot.get("request")
    if not isinstance(scope, dict) or not all(
        scope.get(key) == value for key, value in expected.items()
    ):
        return "OBSERVATION_SCOPE_UNVERIFIED"
    observed = timestamp(row.get("observed_at"))
    if observed is None or timestamp(snapshot.get("observed_at")) != observed:
        return "OBSERVATION_TIME_INVALID"
    if observed > now:
        return "OBSERVATION_TIME_IN_FUTURE"
    confirmed = timestamp(entry["receipt_ref"]["current_confirmed_at"])
    if confirmed is None or observed < confirmed:
        return "OBSERVATION_PREDATES_CURRENT_RECEIPT"
    confirmed_key = (
        "current_revision_confirmed_at"
        if expected["current_revision_id"]
        else "publication_confirmed_at"
    )
    if timestamp(scope.get(confirmed_key)) != confirmed:
        return "OBSERVATION_RECEIPT_TIME_MISMATCH"
    if (
        type(snapshot.get("version")) is not int
        or snapshot["version"] != 1
        or not _id(row.get("id"))
    ):
        return "OBSERVATION_CONTRACT_INVALID"
    try:
        if (
            not _hash(row.get("observation_hash"))
            or _digest(canonical_json(snapshot)) != row["observation_hash"]
        ):
            return "OBSERVATION_HASH_MISMATCH"
    except (TypeError, ValueError, UnicodeError):
        return "OBSERVATION_HASH_MISMATCH"
    if snapshot.get("source_ref") != entry["source_ref"]:
        return "OBSERVATION_SOURCE_MISMATCH"
    author = scope.get("author_id")
    if (
        type(author) is not int
        or not 1 <= author < 2**63
        or type(scope.get("post_id")) is not int
        or "wp:" + _digest(canonical_json({"url": expected["origin"], "author_id": author}))[:32]
        != expected["server_target_id"]
        or not _id(scope.get("publication_operation_id"))
    ):
        return "OBSERVATION_TARGET_UNVERIFIED"
    if (
        not isinstance(request, dict)
        or not all(request.get(key) == value for key, value in _request_scope(expected).items())
        or not _id(request.get("command_id"))
        or type(request.get("link_limit")) is not int
        or not 0 <= request["link_limit"] <= 10
    ):
        return "OBSERVATION_REQUEST_UNVERIFIED"
    if (
        not isinstance(body, dict)
        or body.get("hash_scheme") != "SHA256_UTF8_RENDERED_HTML"
        or not isinstance(body.get("html"), str)
        or len(body["html"]) > 100000
        or not isinstance(body.get("text"), str)
        or len(body["text"]) > 100000
        or body.get("canonical_url") != expected["canonical_url"]
        or body.get("auth") != "PUBLIC_ANONYMOUS"
        or body.get("source") != "WORDPRESS_PUBLIC_REST_RENDERED"
        or not _hash(body.get("sha256"))
        or _digest(body["html"]) != body["sha256"]
    ):
        return "OBSERVATION_BODY_UNVERIFIED"
    refs = snapshot.get("source_refs")
    if not isinstance(refs, list) or not all(
        ref in refs
        for ref in (
            {"type": "publication_operation", "id": scope["publication_operation_id"]},
            {
                "type": "studio_version",
                "id": expected["current_version_id"],
                "hash": expected["current_hash"],
            },
        )
    ):
        return "OBSERVATION_REFERENCES_UNVERIFIED"
    return None


def _links(snapshot: dict[str, Any], origin: str) -> list[dict[str, Any]]:
    values = snapshot.get("links")
    if not isinstance(values, list):
        return [
            {
                "state": "UNVERIFIED",
                "reason": "STORED_LINK_EVIDENCE_INVALID",
                "url": None,
                "http_status": None,
                "source_ref": None,
                "current_reachability": "NOT_OBSERVED",
            }
        ]
    result = []
    for value in values[:50]:
        if not isinstance(value, dict):
            value = {}
        source, status, reason = (
            value.get("source_ref"),
            value.get("http_status"),
            value.get("reason"),
        )
        source_valid = (
            isinstance(source, dict)
            and _id(source.get("site_snapshot_id"))
            and _hash(source.get("snapshot_hash"))
            and type(source.get("page_id")) is int
            and source["page_id"] > 0
            and source.get("page_type") in {"posts", "pages"}
        )
        state = "UNVERIFIED"
        if value.get("state") == "NOT_OBSERVED":
            if reason == "OUTSIDE_CATALOG_ALLOWLIST" and source is None and status is None:
                state = "NOT_OBSERVED"
            elif source_valid and safe_url(value.get("url"), origin):
                if reason in {"READ_LIMIT_NOT_AUTHORIZED", "CONNECTION_FAILED"} and status is None:
                    state = "NOT_OBSERVED"
                elif reason == "RESPONSE_LIMIT" and type(status) is int and 100 <= status < 600:
                    state = "NOT_OBSERVED"
        elif (
            value.get("state") == "HTTP_OBSERVED"
            and source_valid
            and type(status) is int
            and safe_url(value.get("url"), origin)
        ):
            if 200 <= status < 300 and reason == "REACHABLE":
                state = "HTTP_SUCCESS_AS_OBSERVED"
            elif status == 404 and reason == "NOT_FOUND":
                state = "HTTP_NOT_FOUND_AS_OBSERVED"
            elif 300 <= status < 400 and reason == "REDIRECT_NOT_FOLLOWED":
                state = "REDIRECT_AS_OBSERVED"
            elif 400 <= status < 600 and status != 404 and reason == "HTTP_ERROR":
                state = "HTTP_ERROR_AS_OBSERVED"
        url = value.get("url")
        result.append(
            {
                "state": state,
                "reason": reason if state != "UNVERIFIED" else "STORED_LINK_EVIDENCE_INVALID",
                "url": url if safe_url(url, origin) else None,
                "http_status": status if type(status) is int and 100 <= status < 600 else None,
                "source_ref": copy.deepcopy(source) if source_valid else None,
                "current_reachability": "NOT_OBSERVED",
            }
        )
    return result


def project_website_audit(
    *,
    campaign_id: str,
    target: dict[str, str] | None,
    inventory: dict[str, Any],
    observations: list[dict[str, Any]],
    now: datetime,
    topics: list[str] | None = None,
    max_observation_age_seconds: int | None = None,
    observation_limit_reached: bool = False,
) -> dict[str, Any]:
    """Pure server-scoped evidence projection; findings convey no mutation authority."""
    phrases, max_age = _criteria(topics, max_observation_age_seconds)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("AWARE_CHECK_TIME_REQUIRED")
    now = now.astimezone(UTC)
    if (
        type(inventory.get("version")) is not int
        or inventory["version"] != 1
        or inventory.get("campaign_id") != campaign_id
        or not isinstance(inventory.get("entries"), list)
    ):
        raise ValueError("EXACT_INVENTORY_CONTRACT_REQUIRED")
    if not isinstance(observations, list):
        raise ValueError("BOUNDED_RAW_OBSERVATIONS_REQUIRED")
    rows = [row for row in observations[:LIMIT] if isinstance(row, dict)]
    entries, usable = [], []
    seen_pages = set()
    for entry in inventory["entries"][:LIMIT]:
        if not isinstance(entry, dict):
            continue
        projected: dict[str, Any] = {
            "entry_key": entry.get("key"),
            "title": entry.get("title"),
            "mapping_state": entry.get("mapping_state"),
            "assessment_state": "NOT_OBSERVED",
            "reasons": [],
            "retained_source_review_reasons": [
                value
                for value in entry.get("reasons", [])
                if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z_]{0,99}", value)
            ]
            if isinstance(entry.get("reasons", []), list)
            else [],
            "source_ref": None,
            "preparation_ref": None,
            "receipt_ref": None,
            "observation_ref": None,
            "text_sha256": None,
            "observation_age_seconds": None,
            "age_review": "NOT_ASSESSED",
            "links": [],
            "links_complete": False,
            "stored_link_limit_reached": False,
            "can_update": False,
            "can_restore": False,
        }
        expected = _entry_scope(entry, target)
        if expected is None:
            projected["reasons"] = ["EXACT_CURRENT_BRIDGE_UNVERIFIED"]
            entries.append(projected)
            continue
        projected.update(
            {
                key: copy.deepcopy(entry[key])
                for key in ("source_ref", "preparation_ref", "receipt_ref")
            }
        )
        page_identity = (
            expected["server_target_id"],
            expected["post_id"],
            expected["canonical_url"],
        )
        if page_identity in seen_pages:
            projected["reasons"] = ["DUPLICATE_REMOTE_PAGE_IN_PARTIAL_INPUTS"]
            entries.append(projected)
            continue
        seen_pages.add(page_identity)
        selected = _select(rows, campaign_id, expected)
        if selected is None:
            projected["reasons"] = ["MATCHING_CURRENT_OBSERVATION_NOT_OBSERVED"]
        else:
            error = _observation_error(selected, entry, expected, now)
            if error:
                projected["reasons"] = [error]
            else:
                observed = timestamp(selected["observed_at"])
                assert observed is not None
                elapsed = now - observed
                age = int(elapsed.total_seconds())
                age_review = "NOT_ASSESSED"
                if max_age is not None:
                    age_review = (
                        "EXCEEDS_EXPLICIT_MAX_AGE"
                        if elapsed > timedelta(seconds=max_age)
                        else "WITHIN_EXPLICIT_MAX_AGE"
                    )
                text = normalized_text(selected["snapshot"]["body"]["text"])
                ref = {
                    "id": selected["id"],
                    "observation_hash": selected["observation_hash"],
                    "observed_at": observed.isoformat(),
                }
                projected.update(
                    assessment_state="AS_OBSERVED",
                    observation_ref=ref,
                    text_sha256=_digest(text),
                    observation_age_seconds=age,
                    age_review=age_review,
                    links=_links(selected["snapshot"], expected["origin"]),
                    stored_link_limit_reached=isinstance(selected["snapshot"].get("links"), list)
                    and len(selected["snapshot"]["links"]) > 50,
                )
                if text:
                    usable.append((projected, text))
                else:
                    projected["reasons"] = ["EMPTY_STORED_PUBLIC_TEXT"]
        entries.append(projected)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry, text in usable:
        grouped.setdefault(text, []).append(entry)
    groups = [
        {
            "text_sha256": _digest(text),
            "entry_keys": [entry["entry_key"] for entry in members],
            "observation_refs": [copy.deepcopy(entry["observation_ref"]) for entry in members],
        }
        for text, members in grouped.items()
        if len(members) > 1
    ]
    topic_rows = []
    for phrase in phrases:
        matched = [entry for entry, text in usable if phrase.casefold() in text.casefold()]
        topic_rows.append(
            {
                "phrase": phrase,
                "status": "NOT_ASSESSED"
                if not usable
                else "PHRASE_OBSERVED"
                if matched
                else "PHRASE_NOT_OBSERVED_IN_PARTIAL_INPUTS",
                "entry_keys": [entry["entry_key"] for entry in matched],
                "observation_refs": [copy.deepcopy(entry["observation_ref"]) for entry in matched],
            }
        )
    return {
        "version": 1,
        "campaign_id": campaign_id,
        "checked_at": now.isoformat(),
        "scope": "STORED_PARTIAL_AUDIT",
        "complete_inventory": False,
        "limit_per_source": LIMIT,
        "inventory_limit_reached": len(inventory["entries"]) > LIMIT
        or bool(inventory.get("receipt_limit_reached"))
        or bool(inventory.get("catalog_limit_reached")),
        "observation_limit_reached": observation_limit_reached or len(observations) > LIMIT,
        "criteria": {"topics": phrases, "max_observation_age_seconds": max_age},
        "entries": entries,
        "duplicates": {
            "status": "EXACT_TEXT_GROUPS_AS_OBSERVED" if len(usable) >= 2 else "NOT_ASSESSED",
            "comparison_scheme": TEXT_SCHEME,
            "field": "STORED_PUBLIC_BODY_TEXT",
            "usable_entries": len(usable),
            "groups": groups,
        },
        "topic_coverage": {
            "status": "AS_OBSERVED" if phrases and usable else "NOT_ASSESSED",
            "comparison_scheme": PHRASE_SCHEME,
            "field": "STORED_PUBLIC_BODY_TEXT",
            "topics": topic_rows,
        },
        "semantic_duplicates_status": "NOT_ASSESSED",
        "semantic_topic_gaps_status": "NOT_ASSESSED",
        "semantic_staleness_status": "NOT_ASSESSED",
        "authenticated_metadata_freshness": "NOT_ASSESSED",
        "current_reachability": "NOT_OBSERVED",
        "web_metrics_status": "NOT_IMPLEMENTED",
        "external_reads": 0,
        "model_calls": 0,
        "business_mutations": 0,
        "can_update": False,
        "can_restore": False,
    }
