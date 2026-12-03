"""Versioned interpretation context, separate from immutable evidence identity.

This module compares structured inputs. It does not evaluate the truth of prose
and never queues work or calls a provider.
"""

import hashlib
import json
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.services.performance_evidence import canonical_json, evidence_fingerprint

CONTEXT_VERSION = 1
INTERPRETATION_CONTRACT = "marketing-analysis-context-v3-experiment-evaluation"


def sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def normalized(value: Any) -> Any:
    """Normalize layout whitespace and Unicode; keep null, zero and array order distinct."""
    if isinstance(value, str):
        return " ".join(unicodedata.normalize("NFC", value).split())
    if isinstance(value, dict):
        return {key: normalized(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalized(item) for item in value]
    return value


def unordered(values: list[Any]) -> list[Any]:
    return sorted(values, key=canonical_json)


def canonical_decimal(value: Any) -> str | None:
    if value is None:
        return None
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("Analysis numeric input must be finite")
    sign, digits, exponent = number.as_tuple()
    coefficient = "".join(str(digit) for digit in digits)
    if not any(digits):
        return "0"
    assert isinstance(exponent, int)
    while coefficient.endswith("0"):
        coefficient = coefficient[:-1]
        exponent += 1
    return f"{'-' if sign else ''}{coefficient}e{exponent}"


def context_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    campaign = snapshot.get("campaign", {})
    kpis = []
    for kpi in snapshot.get("campaign_kpis", []):
        fields = {
            key: kpi.get(key)
            for key in (
                "id",
                "metric",
                "channel",
                "comparison",
                "period_start",
                "period_end",
                "is_active",
            )
        }
        target = kpi.get("target_value")
        fields["target_value"] = canonical_decimal(target)
        kpis.append(fields)
    knowledge = snapshot.get("knowledge_context", {})
    return {
        "version": CONTEXT_VERSION,
        "interpretation_contract": INTERPRETATION_CONTRACT,
        "claims_contract": {
            "version": snapshot.get("claim_catalog", {}).get("version"),
            "catalog_digest": snapshot.get("claim_catalog", {}).get("digest"),
        },
        "campaign_id": snapshot["campaign_id"],
        "goal": normalized(campaign.get("goal")),
        "strategy": normalized(campaign.get("strategy")),
        "strategy_version": snapshot.get("strategy_version"),
        "kpis": unordered(kpis),
        "experiment_evaluations": unordered(snapshot.get("experiment_evaluations", [])),
        "publications": unordered(snapshot.get("publications", [])),
        "calculations": {
            "data_quality": snapshot.get("data_quality", {}),
            "kpi_evaluations": unordered(
                [
                    {
                        "kpi_id": item.get("kpi_id"),
                        "observed_value": canonical_decimal(item.get("observed_value")),
                        "target_met": item.get("target_met"),
                        "observed_publication_count": item.get("observed_publication_count"),
                        "eligible_publication_count": item.get("eligible_publication_count"),
                        "coverage_ratio": item.get("coverage_ratio"),
                        "observations": unordered(item.get("observations", [])),
                    }
                    for item in snapshot.get("kpi_evaluations", [])
                ]
            ),
        },
        "knowledge": {
            "available": knowledge.get("available", False),
            "truncated": knowledge.get("truncated", False),
            "versions": unordered(knowledge.get("input_versions", [])),
            # IDs and exact included excerpts are interpretation inputs. Hashing
            # full excerpts/content above also detects changes beyond the bound.
            "included_items": unordered(knowledge.get("items", [])),
        },
        "published_content": unordered(
            [
                {key: item.get(key) for key in ("content_version_id", "content_sha256")}
                for item in snapshot.get("published_content", [])
            ]
        ),
    }


def freeze_context(snapshot: dict[str, Any]) -> dict[str, Any]:
    # Decimals, UUIDs and timestamps are detached exact JSON values, not ORM references.
    snapshot = json.loads(json.dumps(snapshot, ensure_ascii=False, default=str))
    payload = context_payload(snapshot)
    snapshot["analysis_context"] = {
        "version": CONTEXT_VERSION,
        "digest": sha256(payload),
        "payload": payload,
    }
    return snapshot


REASONS = {
    "GOAL_CHANGED": "Изменилась маркетинговая цель.",
    "STRATEGY_CHANGED": "Изменилась стратегия или её версия.",
    "KPI_CHANGED": "Изменились определения, периоды или активность KPI.",
    "KNOWLEDGE_CHANGED": "Изменились связанные источники знаний, их версии или доступность.",
    "CONTENT_CHANGED": "Изменились точные версии опубликованных материалов.",
    "PUBLICATIONS_CHANGED": "Изменился состав, канал или период опубликованных размещений.",
    "CALCULATION_INPUTS_CHANGED": "Изменилось покрытие или входы серверной оценки KPI.",
    "METRICS_CHANGED": "Изменился набор исходных снимков метрик.",
    "FEEDBACK_CHANGED": "Изменился набор обратной связи.",
    "EXPERIMENTS_CHANGED": "Изменились результаты завершённых экспериментов.",
    "CONTRACT_CHANGED": "Изменилась версия контракта интерпретации.",
    "LEGACY_CONTEXT_UNKNOWN": "Исторический анализ не содержит проверяемого context digest.",
    "SNAPSHOT_INTEGRITY_UNKNOWN": "Контрольная сумма замороженного входа не совпала.",
    "EVIDENCE_VALUES_CHANGED": (
        "Значения источника изменились при сохранённом ID; требуется проверка данных."
    ),
}


def compare_inputs(
    frozen: dict[str, Any],
    current: dict[str, Any],
    *,
    digest: str | None,
    version: int | None,
    snapshot_digest: str | None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    current_context = current["analysis_context"]
    codes: list[str] = []
    status = "CURRENT"
    old = frozen.get("analysis_context", {})
    if digest is None or version is None or not old:
        status, codes = "UNKNOWN", ["LEGACY_CONTEXT_UNKNOWN"]
    elif (
        snapshot_digest is None
        or sha256(frozen) != snapshot_digest
        or old.get("digest") != digest
        or sha256(old.get("payload")) != digest
    ):
        status, codes = "UNKNOWN", ["SNAPSHOT_INTEGRITY_UNKNOWN"]
    elif (
        version != CONTEXT_VERSION
        or old.get("version") != CONTEXT_VERSION
        or old["payload"].get("interpretation_contract") != INTERPRETATION_CONTRACT
    ):
        status, codes = "UNKNOWN", ["CONTRACT_CHANGED"]
    else:
        a, b = old["payload"], current_context["payload"]
        for keys, code in (
            (("goal",), "GOAL_CHANGED"),
            (("strategy", "strategy_version"), "STRATEGY_CHANGED"),
            (("kpis",), "KPI_CHANGED"),
            (("knowledge",), "KNOWLEDGE_CHANGED"),
            (("published_content",), "CONTENT_CHANGED"),
            (("publications",), "PUBLICATIONS_CHANGED"),
            (("calculations",), "CALCULATION_INPUTS_CHANGED"),
            (("experiment_evaluations",), "EXPERIMENTS_CHANGED"),
        ):
            if any(a.get(key) != b.get(key) for key in keys):
                codes.append(code)
        evidence_changed = False
        for key, fallback, code in (
            ("publication_metrics_snapshot_ids", "metrics_snapshot_ids", "METRICS_CHANGED"),
            ("marketing_feedback_ids", "feedback_ids", "FEEDBACK_CHANGED"),
            ("completed_experiment_ids", "completed_experiment_ids", "EXPERIMENTS_CHANGED"),
        ):
            if set(frozen.get(key, frozen.get(fallback, []))) != set(
                current.get(key, current.get(fallback, []))
            ):
                evidence_changed = True
                codes.append(code)
        # A completed experiment result is frozen, not just its ID. If an old
        # producer changes it in place, never call the previous interpretation current.
        if (
            unordered(frozen.get("completed_experiments", []))
            != unordered(current.get("completed_experiments", []))
            and "EXPERIMENTS_CHANGED" not in codes
        ):
            codes.append("EXPERIMENTS_CHANGED")
            evidence_changed = True
        if codes:
            status = "NEW_EVIDENCE" if evidence_changed else "CONTEXT_CHANGED"
        if status == "CURRENT" and digest != current_context["digest"]:
            # A future producer may add a semantic field before this reader
            # understands its reason code. A mismatched digest is never CURRENT.
            status, codes = "UNKNOWN", ["CONTRACT_CHANGED"]
        # Same-ID source edits violate immutable evidence identity.
        for field in ("metrics", "feedback", "claim_metric_sources"):
            old_values = {item["id"]: item for item in frozen.get(field, [])}
            new_values = {item["id"]: item for item in current.get(field, [])}
            if any(
                old_values[key] != new_values[key] for key in old_values.keys() & new_values.keys()
            ):
                codes.append("EVIDENCE_VALUES_CHANGED")
                status = "UNKNOWN"
                break
    return {
        "status": status,
        "reasons": [{"code": code, "message": REASONS[code]} for code in codes],
        "current_context_digest": current_context["digest"],
        "current_evidence_fingerprint": evidence_fingerprint(current),
        "checked_at": now,
        "reanalysis_allowed": False,
        "cooldown_until": None,
    }
