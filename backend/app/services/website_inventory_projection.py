"""Deterministic inventory of stored observations. No database, HTTP or model I/O."""

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

LIMIT = 100


def timestamp(value: Any, *, wordpress_gmt: bool = False) -> datetime | None:
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if result.tzinfo is None:
            if not wordpress_gmt:
                return None
            result = result.replace(tzinfo=UTC)
        return result.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def age(value: Any, now: datetime) -> int | None:
    observed = timestamp(value)
    return max(0, int((now - observed).total_seconds())) if observed and observed <= now else None


def safe_url(value: Any, origin: str) -> bool:
    if not isinstance(value, str) or re.search(r"[\x00-\x20\x7f\\]", value):
        return False
    try:
        target, url = urlsplit(origin), urlsplit(value)
        if url.scheme not in {"http", "https"} or url.username or url.password or url.fragment:
            return False
        if re.search(r"%(?:2f|5c|00|0a|0d)", url.path, re.IGNORECASE):
            return False
        decoded_path = unquote(url.path, errors="strict")
        if re.search(r"[\x00-\x1f\x7f\\]|%[0-9a-f]{2}", decoded_path, re.IGNORECASE) or any(
            part in {".", ".."} for part in decoded_path.split("/")
        ):
            return False
        return (url.scheme, url.hostname, url.port) == (
            target.scheme,
            target.hostname,
            target.port,
        ) and (
            decoded_path == unquote(target.path).rstrip("/")
            or decoded_path.startswith(unquote(target.path).rstrip("/") + "/")
        )
    except ValueError:
        return False


def project_inventory(
    *,
    campaign_id: str,
    target: dict[str, str] | None,
    placements: list[dict[str, Any]],
    catalog: dict[str, Any] | None,
    materials: dict[str, dict[str, Any]],
    now: datetime,
    reasons: list[str] | None = None,
    receipt_limit_reached: bool = False,
) -> dict[str, Any]:
    """Inputs are server-scoped facts, never HTTP/model supplied identity or support flags."""
    top_reasons = list(reasons or [])
    if target is None:
        top_reasons.append("TARGET_NOT_CONFIGURED")
    if catalog is None:
        top_reasons.append("CATALOG_NOT_OBSERVED")
    pages = catalog.get("pages", []) if catalog else []
    observed_at = catalog.get("observed_at") if catalog else None
    catalog_ref = (
        {
            "snapshot_id": catalog["id"],
            "snapshot_hash": catalog["snapshot_hash"],
            "observed_at": observed_at,
        }
        if catalog
        else None
    )
    entries: list[dict[str, Any]] = []
    catalog_snapshot_id = catalog_ref["snapshot_id"] if catalog_ref else "unobserved"
    used: set[int] = set()
    for placement in placements[:LIMIT]:
        material = materials.get(placement["placement_id"], {})
        item_reasons = list(material.get("reasons", []))
        exact = material.get("mapping_valid") is True
        if not exact:
            item_reasons.append("EXACT_SOURCE_BRIDGE_UNVERIFIED")
        if (
            target is None
            or placement["site_url"].rstrip("/") != target["origin"].rstrip("/")
            or placement.get("server_target_id") != target["id"]
        ):
            item_reasons.append("TARGET_CHANGED")
        matched = None
        for index, page in enumerate(pages[:LIMIT]):
            if (
                target is not None
                and placement.get("server_target_id") == target["id"]
                and page["type"] == "posts"
                and str(page["id"]) == placement["post_id"]
                and page["url"] == placement["canonical_url"]
                and page["url"].startswith(placement["site_url"].rstrip("/") + "/")
            ):
                matched = page
                used.add(index)
                break
        confirmed = timestamp(placement.get("current_confirmed_at"))
        observation = timestamp(observed_at)
        if matched is None:
            item_reasons.append("PAGE_NOT_IN_BOUNDED_CATALOG")
        elif observation is None:
            item_reasons.append("CATALOG_TIME_UNKNOWN")
        elif observation > now:
            item_reasons.append("CATALOG_TIME_IN_FUTURE")
        elif confirmed and observation < confirmed:
            item_reasons.append("CATALOG_PREDATES_RECEIPT")
        elif confirmed:
            modified = timestamp(matched.get("modified_gmt"), wordpress_gmt=True)
            if modified and confirmed < modified <= observation:
                item_reasons.append("REMOTE_MODIFIED_AFTER_RECEIPT")
        links = []
        for link in material.get("internal_links", [])[:LIMIT]:
            in_catalog = any(
                page["id"] == link.get("page_id") and page["url"] == link.get("url")
                for page in pages[:LIMIT]
            )
            links.append(
                {
                    "page_id": link.get("page_id"),
                    "url": link.get("url")
                    if target and safe_url(link.get("url"), target["origin"])
                    else None,
                    "anchor": str(link.get("anchor", ""))[:1000],
                    "catalog_state": "IN_STORED_CATALOG"
                    if in_catalog
                    else "NOT_IN_BOUNDED_CATALOG",
                    "reachability": "NOT_OBSERVED",
                    "catalog_ref": catalog_ref,
                }
            )
        if links:
            item_reasons.append("LINK_REACHABILITY_NOT_OBSERVED")
        item_reasons.append("REMOTE_BODY_NOT_OBSERVED")
        entries.append(
            {
                "key": "placement:" + placement["placement_id"],
                "title": placement["current_title"],
                "post_id": placement["post_id"],
                "page_type": "posts",
                "canonical_url": placement["canonical_url"]
                if safe_url(placement["canonical_url"], placement["site_url"])
                else None,
                "mapping_state": "MANAGED_EXACT_BRIDGE" if exact else "UNVERIFIED",
                "source_ref": material.get("source_ref") if exact else None,
                "preparation_ref": material.get("preparation_ref") if exact else None,
                "receipt_ref": {
                    key: placement.get(key)
                    for key in (
                        "placement_id",
                        "server_target_id",
                        "original_version_id",
                        "current_version_id",
                        "current_revision_id",
                        "current_confirmed_at",
                    )
                },
                "catalog_ref": catalog_ref if matched else None,
                "observation_age_seconds": age(observed_at, now) if matched else None,
                "publication_age_seconds": age(placement.get("published_at"), now),
                "review_status": "REVIEW_REQUIRED"
                if any(
                    code
                    not in {
                        "REMOTE_BODY_NOT_OBSERVED",
                        "LINK_REACHABILITY_NOT_OBSERVED",
                        "PAGE_NOT_IN_BOUNDED_CATALOG",
                    }
                    for code in item_reasons
                )
                else "NOT_OBSERVED",
                "reasons": list(dict.fromkeys(item_reasons)),
                "links": links,
                "can_update": False,
                "can_restore": False,
            }
        )
    for index, page in enumerate(pages[:LIMIT]):
        if index in used:
            continue
        entries.append(
            {
                "key": f"catalog:{catalog_snapshot_id}:{page['type']}:{page['id']}",
                "title": page["title"],
                "post_id": str(page["id"]),
                "page_type": page["type"],
                "canonical_url": page["url"],
                "mapping_state": "UNVERIFIED",
                "source_ref": None,
                "preparation_ref": None,
                "receipt_ref": None,
                "catalog_ref": catalog_ref,
                "observation_age_seconds": age(observed_at, now),
                "publication_age_seconds": None,
                "review_status": "NOT_OBSERVED",
                "reasons": [
                    "EXACT_SOURCE_BRIDGE_UNVERIFIED",
                    "REMOTE_BODY_NOT_OBSERVED",
                    "LINK_REACHABILITY_NOT_OBSERVED",
                ],
                "links": [],
                "can_update": False,
                "can_restore": False,
            }
        )
    return {
        "version": 1,
        "campaign_id": campaign_id,
        "checked_at": now.isoformat(),
        "scope": "STORED_PARTIAL_INVENTORY",
        "complete_inventory": False,
        "limit_per_source": LIMIT,
        "receipt_limit_reached": receipt_limit_reached or len(placements) > LIMIT,
        "catalog_limit_reached": bool(catalog and catalog.get("limit_reached"))
        or len(pages) > LIMIT,
        "catalog_ref": catalog_ref,
        "reasons": list(dict.fromkeys(top_reasons)),
        "entries": entries,
        "web_metrics_status": "NOT_IMPLEMENTED",
        "remote_body_status": "NOT_OBSERVED",
        "link_reachability_status": "NOT_OBSERVED",
        "external_reads": 0,
    }
