"""Server-owned, reproducible structured calculations; no free-text truth verifier."""

from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from app.services.analysis_freshness import freeze_context, sha256
from app.services.campaign_performance_service import RAW_FIELDS

CLAIM_CONTRACT_VERSION = 1
DECIMAL_PLACES = 6
MAX_NUMERIC_DIGITS = 120
REASONS = {
    "SOURCE_UNKNOWN": "Источник отсутствует в замороженном наборе.",
    "SOURCE_SET_MISMATCH": "Ссылки утверждения не совпадают с точными входами расчёта.",
    "CALCULATION_UNKNOWN": "Сервер не определял такой показатель или расчёт.",
    "CATALOG_UNAVAILABLE": "У исторического снимка нет проверяемого каталога расчётов.",
    "CATALOG_INTEGRITY": "Замороженный каталог не соответствует серверным исходным данным.",
    "VALUE_MISMATCH": "Заявленное значение не совпадает с серверным расчётом.",
    "NUMERIC_RANGE_UNSUPPORTED": "Число выходит за поддерживаемую точность и диапазон расчётов.",
    "NULL_VALUE": "Неизмеренное значение не является нулём.",
    "ZERO_DENOMINATOR": "Деление на нулевой знаменатель не определено.",
    "ZERO_BASELINE": "Процентное изменение относительно нулевого baseline не определено.",
    "NO_OBSERVATIONS": "Нет подходящих измеренных наблюдений.",
    "INCOMPLETE_COVERAGE": (
        "Для заявленного периода или группы отсутствует часть необходимых данных."
    ),
    "INVALID_PERIOD": "Период отсутствует, не упорядочен или не содержит часовой пояс.",
    "PERIODS_NOT_COMPARABLE": "Окна наблюдения перекрываются либо имеют разную длительность.",
    "COHORTS_NOT_COMPARABLE": "Группы перекрываются либо имеют разные каналы.",
    "METRICS_NOT_COMPARABLE": "Сравниваемые метрики или единицы различаются.",
    "SOURCE_PERIOD_INVALID": (
        "Наблюдение не относится к точной публикации и согласованному периоду."
    ),
    "CORRELATION_NOT_ESTABLISHED": "Корреляция не рассчитана по проверенной парной выборке.",
    "CAUSAL_NOT_ESTABLISHED": "Причинный дизайн и исполнение изменения не подтверждены.",
    "OBSERVATION_AGE_NOT_STANDARDIZED": (
        "Возраст публикаций при замере не стандартизирован. Это арифметика замороженных групп, "
        "а не оценка эффекта периода или сопоставимых условий."
    ),
}


def freeze_claim_input(snapshot: dict[str, Any]) -> dict[str, Any]:
    import json

    snapshot = json.loads(json.dumps(snapshot, ensure_ascii=False, default=str))
    snapshot["claim_catalog"] = build_claim_catalog(snapshot)
    return freeze_context(snapshot)


def reason(code: str) -> dict[str, str]:
    return {"code": code, "message": REASONS[code]}


def period(start: Any, end: Any) -> tuple[datetime, datetime] | None:
    try:
        a, b = datetime.fromisoformat(str(start)), datetime.fromisoformat(str(end))
        if a.tzinfo is None or b.tzinfo is None or a >= b:
            return None
        return a, b
    except (ValueError, TypeError):
        return None


def point(value: Any) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value))
        return result if result.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def exact(value: Any) -> Fraction | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return None
        _, digits, exponent = number.as_tuple()
        if not isinstance(exponent, int) or (
            len(digits) > MAX_NUMERIC_DIGITS
            or abs(exponent) > MAX_NUMERIC_DIGITS
            or len(digits) + exponent > MAX_NUMERIC_DIGITS
        ):
            return None
        return Fraction(number)
    except (ValueError, TypeError, ArithmeticError):
        return None


def required_exact(value: Any) -> Fraction:
    number = exact(value)
    assert number is not None
    return number


def decimal_value(value: Fraction) -> str:
    # Integer arithmetic and rational provenance are exact. Repeating ratios
    # have a declared six-place HALF_EVEN representation, never hidden float math.
    if value.denominator == 1:
        return str(value.numerator)
    # Round the rational once, using integer remainder comparison. An
    # intermediate finite Decimal context could double-round a value very
    # slightly above/below a six-place tie.
    scaled, remainder = divmod(abs(value.numerator) * 10**DECIMAL_PLACES, value.denominator)
    twice = remainder * 2
    if twice > value.denominator or (twice == value.denominator and scaled % 2):
        scaled += 1
    digits = str(scaled).zfill(DECIMAL_PLACES + 1)
    sign = "-" if value < 0 else ""
    return f"{sign}{digits[:-DECIMAL_PLACES]}.{digits[-DECIMAL_PLACES:]}"


def build_claim_catalog(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Use raw source values only; never consume model/caller-produced derived values."""
    sources: dict[str, dict[str, Any]] = {}
    calculations: list[dict[str, Any]] = []
    publications = {str(item["publication_id"]): item for item in snapshot.get("publications", [])}
    raw_metrics = {str(item["id"]): item for item in snapshot.get("claim_metric_sources", [])}
    allowed_metrics = set(snapshot.get("publication_metrics_snapshot_ids", []))
    for key, item in publications.items():
        sources[f"publication:{key}"] = {"id": f"publication:{key}", "type": "publication", **item}
    for key, item in raw_metrics.items():
        if key in allowed_metrics:
            sources[f"metrics_snapshot:{key}"] = {
                "id": f"metrics_snapshot:{key}",
                "type": "metrics_snapshot",
                "snapshot_id": key,
                "publication_id": item.get("publication_id"),
                "observed_at": item.get("observed_at"),
                "channel": item.get("channel"),
                "values": {field: item.get(field) for field in RAW_FIELDS},
            }

    def add(
        calculation_id: str,
        metric: str,
        unit: str,
        value: Fraction | str | None,
        source_ids: list[str],
        *,
        method: str,
        periods: list[dict[str, Any]] | None = None,
        scope: str = "EXACT_FROZEN_OBSERVATIONS",
        codes: list[str] | None = None,
        coverage: dict[str, Any] | None = None,
        limitations: list[str] | None = None,
    ) -> dict[str, Any]:
        codes = list(dict.fromkeys(codes or []))
        row = {
            "id": calculation_id,
            "metric": metric,
            "unit": unit,
            "computed_value": decimal_value(value) if isinstance(value, Fraction) else value,
            "exact_value": {
                "numerator": str(value.numerator),
                "denominator": str(value.denominator),
            }
            if isinstance(value, Fraction)
            else None,
            "status": "INSUFFICIENT_DATA" if codes or value is None else "READY",
            "source_ids": sorted(set(source_ids)),
            "method": method,
            "periods": periods or [],
            "cohort_scope": scope,
            "coverage": coverage or {},
            "reasons": [reason(code) for code in codes],
            "limitations": [reason(code) for code in limitations or []],
            "assertion_type": "DESCRIPTIVE",
        }
        calculations.append(row)
        return row

    def refs(items: list[dict[str, Any]]) -> list[str]:
        return [f"metrics_snapshot:{item['id']}" for item in items] + [
            f"publication:{item['publication_id']}"
            for item in items
            if str(item.get("publication_id")) in publications
        ]

    def metric_value(
        items: list[dict[str, Any]], metric: str
    ) -> tuple[Fraction | None, list[str], int]:
        fields = (
            ("clicks", "impressions")
            if metric == "CTR"
            else ("reactions", "comments", "shares", "impressions")
            if metric == "ENGAGEMENT_RATE"
            else (metric.lower(),)
        )
        if any(field not in RAW_FIELDS for field in fields):
            return None, ["CALCULATION_UNKNOWN"], 0
        complete = [
            item for item in items if all(exact(item.get(field)) is not None for field in fields)
        ]
        present = len(complete)
        if len(fields) > 1:
            # A zero-denominator publication must not contribute its numerator
            # to another publication's exposure. Keep incomplete coverage visible.
            complete = [item for item in complete if required_exact(item[fields[-1]]) > 0]
        if not complete:
            return (
                None,
                ["ZERO_DENOMINATOR" if present and len(fields) > 1 else "NO_OBSERVATIONS"],
                0,
            )
        if len(fields) == 1:
            return (
                sum((required_exact(item[fields[0]]) for item in complete), Fraction()),
                [],
                len(complete),
            )
        denominator = sum((required_exact(item[fields[-1]]) for item in complete), Fraction())
        if not denominator:
            return None, ["ZERO_DENOMINATOR"], len(complete)
        numerator = sum(
            (
                sum((required_exact(item[field]) for field in fields[:-1]), Fraction())
                for item in complete
            ),
            Fraction(),
        )
        return numerator / denominator, [], len(complete)

    for key, item in sorted(raw_metrics.items()):
        if key not in allowed_metrics:
            continue
        for field in RAW_FIELDS:
            value = exact(item.get(field))
            add(
                f"observation:{key}:{field}",
                field.upper(),
                "COUNT",
                value,
                refs([item]),
                method="EXACT_SOURCE_VALUE",
                codes=["NULL_VALUE"] if value is None else [],
            )
        for metric in ("CTR", "ENGAGEMENT_RATE"):
            value, codes, _ = metric_value([item], metric)
            add(
                f"observation:{key}:{metric.lower()}",
                metric,
                "RATIO",
                value,
                refs([item]),
                method="RATIO_OF_EXACT_SOURCE_FIELDS; HALF_EVEN_6",
                codes=codes,
            )
    latest = [
        raw_metrics[str(item["id"])]
        for item in snapshot.get("metrics", [])
        if str(item["id"]) in raw_metrics
    ]
    for field in RAW_FIELDS:
        value, codes, observed = metric_value(latest, field.upper())
        add(
            f"campaign:{snapshot['campaign_id']}:{field}:observed_sum",
            field.upper(),
            "COUNT",
            value,
            refs([item for item in latest if item.get(field) is not None]),
            method="SUM_OBSERVED_VALUES",
            scope="OBSERVED_ONLY_NOT_CAMPAIGN_TOTAL",
            codes=codes,
            coverage={"observed": observed, "eligible": len(publications)},
        )

    kpi_values: dict[str, dict[str, Any]] = {}
    evaluations = {str(item["kpi_id"]): item for item in snapshot.get("kpi_evaluations", [])}
    for kpi in snapshot.get("campaign_kpis", []):
        key = str(kpi["id"])
        source_id = f"kpi:{key}"
        sources[source_id] = {"id": source_id, "type": "kpi", "definition": kpi}
        window = period(kpi.get("period_start"), kpi.get("period_end"))
        codes = [] if window is not None else ["INVALID_PERIOD"]
        eligible = []
        if window:
            eligible = [
                item
                for item in publications.values()
                if (published := point(item.get("published_at"))) is not None
                and window[0] <= published <= window[1]
                and (kpi.get("channel") is None or item.get("channel") == kpi["channel"])
            ]
        observations = evaluations.get(key, {}).get("observations", [])
        items = []
        for observation in observations:
            source = raw_metrics.get(str(observation.get("metrics_snapshot_id")))
            published = publications.get(str(observation.get("publication_id")))
            observed_at = point(source.get("observed_at")) if source else None
            published_at = point(published.get("published_at")) if published else None
            if (
                source
                and published
                and window
                and observed_at
                and published_at
                and (
                    source.get("publication_id") == observation.get("publication_id")
                    and published in eligible
                    and published_at <= observed_at <= window[1]
                )
            ):
                items.append(source)
            elif observation.get("metrics_snapshot_id") is not None:
                codes.append("SOURCE_PERIOD_INVALID")
        value, value_codes, count = metric_value(items, kpi["metric"])
        codes += value_codes
        if not eligible or count < len(eligible):
            codes.append("INCOMPLETE_COVERAGE")
        unit = "RATIO" if kpi["metric"] in ("CTR", "ENGAGEMENT_RATE") else "COUNT"
        row = add(
            f"kpi:{key}:value",
            kpi["metric"],
            unit,
            value,
            refs(items) + [source_id],
            method="RECOMPUTED_FROM_EXACT_KPI_PERIOD_OBSERVATIONS; HALF_EVEN_6",
            periods=[
                {
                    "role": "KPI",
                    "start": kpi.get("period_start"),
                    "end": kpi.get("period_end"),
                    "channel": kpi.get("channel"),
                }
            ],
            scope="COMPLETE_KPI_PERIOD",
            codes=codes,
            coverage={"observed": count, "eligible": len(eligible)},
        )
        kpi_values[key] = {
            "row": row,
            "value": value,
            "window": window,
            "publications": {str(item["publication_id"]) for item in eligible},
            "channels": {item.get("channel") for item in eligible},
            "definition": kpi,
        }
        target = exact(kpi.get("target_value"))
        result = (
            None
            if value is None or target is None
            else (
                "TRUE"
                if (value >= target if kpi.get("comparison") == "GTE" else value <= target)
                else "FALSE"
            )
        )
        add(
            f"kpi:{key}:target_met",
            kpi["metric"],
            "BOOLEAN",
            result,
            row["source_ids"],
            method="EXACT_TARGET_COMPARISON",
            periods=row["periods"],
            scope=row["cohort_scope"],
            codes=codes,
        )

    def compare_groups(
        prefix: str,
        metric: str,
        unit: str,
        a: dict[str, Any],
        b: dict[str, Any],
        *,
        extra: list[str],
    ) -> None:
        codes = list(extra)
        if a["row"]["status"] != "READY" or b["row"]["status"] != "READY":
            codes.append("INCOMPLETE_COVERAGE")
        wa, wb = a["window"], b["window"]
        if wa is None or wb is None:
            codes.append("INVALID_PERIOD")
        elif wa[1] >= wb[0] or wa[1] - wa[0] != wb[1] - wb[0]:
            codes.append("PERIODS_NOT_COMPARABLE")
        if a["publications"] & b["publications"]:
            codes.append("COHORTS_NOT_COMPARABLE")
        if a.get("channels") != b.get("channels"):
            codes.append("COHORTS_NOT_COMPARABLE")
        av, bv = a["value"], b["value"]
        delta = bv - av if av is not None and bv is not None else None
        periods = [
            {**item, "comparison_role": comparison_role}
            for group, comparison_role in ((a, "BASELINE"), (b, "CURRENT"))
            for item in group["row"]["periods"]
        ]
        ids = a["row"]["source_ids"] + b["row"]["source_ids"]
        for suffix, value, output_unit, method, additional in (
            ("absolute_delta", delta, unit, "CURRENT_MINUS_BASELINE", []),
            (
                "percent_change",
                delta / av * 100 if delta is not None and av else None,
                "PERCENT",
                "(CURRENT_MINUS_BASELINE)/BASELINE*100; HALF_EVEN_6",
                ["ZERO_BASELINE"] if av == 0 else [],
            ),
            (
                "comparison",
                None
                if delta is None
                else "GREATER"
                if delta > 0
                else "LESS"
                if delta < 0
                else "EQUAL",
                "COMPARISON",
                "EXACT_NUMERIC_ORDER",
                [],
            ),
        ):
            add(
                f"{prefix}:{suffix}",
                metric,
                output_unit,
                value,
                ids,
                method=method,
                periods=periods,
                scope="DESCRIPTIVE_FROZEN_SNAPSHOT_COHORT_ARITHMETIC_NOT_PERIOD_EFFECT",
                codes=codes + additional,
                limitations=["OBSERVATION_AGE_NOT_STANDARDIZED"],
                coverage={"baseline": a["row"]["coverage"], "current": b["row"]["coverage"]},
            )

    active_kpis = sorted(
        (key, value) for key, value in kpi_values.items() if value["definition"].get("is_active")
    )
    for index, (ka, a) in enumerate(active_kpis):
        for kb, b in active_kpis[index + 1 :]:
            left_id, right_id, left, right = ka, kb, a, b
            if left["window"] and right["window"] and left["window"][0] > right["window"][0]:
                left_id, right_id, left, right = kb, ka, b, a
            comparable = (
                left["row"]["metric"] == right["row"]["metric"]
                and left["row"]["unit"] == right["row"]["unit"]
            )
            channels = left["definition"].get("channel") == right["definition"].get("channel")
            compare_groups(
                f"kpi-comparison:{left_id}:{right_id}",
                left["row"]["metric"],
                left["row"]["unit"],
                left,
                right,
                extra=[] if comparable and channels else ["METRICS_NOT_COMPARABLE"],
            )

    for experiment in snapshot.get("completed_experiments", []):
        key = str(experiment["experiment_id"])
        sid = f"experiment:{key}"
        sources[sid] = {
            "id": sid,
            "type": "experiment",
            "definition": {
                field: experiment.get(field)
                for field in (
                    "success_metric",
                    "baseline_start",
                    "baseline_end",
                    "experiment_start",
                    "experiment_end",
                    "design_validation",
                )
            },
        }
        metric = experiment["success_metric"]
        groups = {}
        links = {str(item["publication_id"]): item for item in experiment.get("publications", [])}
        for role, start, end in [
            ("BASELINE", "baseline_start", "baseline_end"),
            ("EXPERIMENT", "experiment_start", "experiment_end"),
        ]:
            window = period(experiment.get(start), experiment.get(end))
            members = [item for item in links.values() if item.get("role") == role]
            selected = []
            codes = [] if window else ["INVALID_PERIOD"]
            for observation in (
                experiment.get("result_data", {})
                .get("groups", {})
                .get(role, {})
                .get("observations", [])
            ):
                source = raw_metrics.get(str(observation.get("snapshot_id")))
                link = links.get(str(observation.get("publication_id")))
                publication = publications.get(str(observation.get("publication_id")))
                observed_at = point(source.get("observed_at")) if source else None
                published_at = point(publication.get("published_at")) if publication else None
                if (
                    source
                    and link
                    and publication
                    and window
                    and observed_at
                    and published_at
                    and (
                        link.get("role") == role
                        and source.get("publication_id") == publication["publication_id"]
                        and publication.get("content_version_id") == link.get("content_version_id")
                        and window[0] <= published_at <= observed_at <= window[1]
                    )
                ):
                    selected.append(source)
                elif observation.get("snapshot_id") is not None:
                    codes.append("SOURCE_PERIOD_INVALID")
            value, value_codes, count = metric_value(selected, metric)
            codes += value_codes
            mean = value / count if value is not None and count else None
            if not members or count != len(members):
                codes.append("INCOMPLETE_COVERAGE")
            row = add(
                f"experiment:{key}:{role.lower()}:mean",
                metric,
                "COUNT_PER_PUBLICATION",
                mean,
                refs(selected) + [sid],
                method="EXACT_SUM/OBSERVED_PUBLICATION_COUNT; HALF_EVEN_6",
                periods=[
                    {"role": role, "start": experiment.get(start), "end": experiment.get(end)}
                ],
                scope="DESCRIPTIVE_LINKED_PUBLICATION_GROUP",
                codes=codes,
                coverage={"observed": count, "eligible": len(members)},
            )
            groups[role] = {
                "row": row,
                "value": mean,
                "window": window,
                "publications": {str(item["publication_id"]) for item in members},
                "channels": {
                    publications[str(item["publication_id"])].get("channel")
                    for item in members
                    if str(item["publication_id"]) in publications
                },
            }
        a, b = groups["BASELINE"], groups["EXPERIMENT"]
        compare_groups(
            f"experiment:{key}",
            metric,
            "COUNT_PER_PUBLICATION",
            a,
            b,
            extra=[] if a["channels"] == b["channels"] else ["COHORTS_NOT_COMPARABLE"],
        )

    catalog = {
        "version": CLAIM_CONTRACT_VERSION,
        "arithmetic": {
            "ratio_decimal_places": DECIMAL_PLACES,
            "rounding": "ROUND_HALF_EVEN",
            "exact_rational_provenance": True,
        },
        "sources": sorted(sources.values(), key=lambda item: item["id"]),
        "calculations": sorted(calculations, key=lambda item: item["id"]),
    }
    return {**catalog, "digest": sha256(catalog)}


def verify_claims(snapshot: dict[str, Any], claims: list[Any]) -> dict[str, Any]:
    stored = snapshot.get("claim_catalog")
    catalog = build_claim_catalog(snapshot)
    valid_catalog = stored is not None and stored == catalog
    calculations = {item["id"]: item for item in catalog["calculations"]}
    known_sources = {item["id"] for item in catalog["sources"]}
    results = []
    for claim in claims:
        data = claim.model_dump(mode="json") if hasattr(claim, "model_dump") else dict(claim)
        calculation = calculations.get(data["calculation_id"])
        codes = []
        status = "VERIFIED"
        if not valid_catalog:
            codes.append("CATALOG_UNAVAILABLE" if stored is None else "CATALOG_INTEGRITY")
        if calculation is None:
            codes.append("CALCULATION_UNKNOWN")
        elif set(data.get("source_ids", [])) != set(calculation["source_ids"]):
            codes.append("SOURCE_SET_MISMATCH")
        if any(source_id not in known_sources for source_id in data.get("source_ids", [])):
            codes.append("SOURCE_UNKNOWN")
        if data["assertion_type"] == "CAUSAL":
            codes.append("CAUSAL_NOT_ESTABLISHED")
        elif data["assertion_type"] == "CORRELATION":
            codes.append("CORRELATION_NOT_ESTABLISHED")
        if codes:
            status = "REJECTED"
        elif calculation is not None and calculation["status"] != "READY":
            status = "INSUFFICIENT_DATA"
        else:
            assert calculation is not None
            actual, asserted = calculation["computed_value"], data.get("asserted_value")
            matches = (
                actual == asserted
                if calculation["unit"] in ("BOOLEAN", "COMPARISON")
                else (exact(actual) is not None and exact(actual) == exact(asserted))
            )
            if not matches:
                status, codes = (
                    "REJECTED",
                    [
                        "NUMERIC_RANGE_UNSUPPORTED"
                        if asserted is not None
                        and exact(asserted) is None
                        and calculation["unit"] not in ("BOOLEAN", "COMPARISON")
                        else "VALUE_MISMATCH"
                    ],
                )
        results.append(
            {
                "claim_id": data["claim_id"],
                "label": data.get("label", ""),
                "label_status": "UNVERIFIED",
                "assertion_type": data["assertion_type"],
                "calculation_id": data["calculation_id"],
                "status": status,
                "asserted_value": data.get("asserted_value"),
                "computed_value": calculation["computed_value"] if calculation else None,
                "unit": calculation["unit"] if calculation else None,
                "metric": calculation["metric"] if calculation else None,
                "source_ids": calculation["source_ids"] if calculation else [],
                "method": calculation["method"] if calculation else None,
                "periods": calculation["periods"] if calculation else [],
                "cohort_scope": calculation["cohort_scope"] if calculation else None,
                "coverage": calculation["coverage"] if calculation else {},
                "exact_value": calculation["exact_value"] if calculation else None,
                "reasons": [reason(code) for code in codes]
                + (calculation["reasons"] if calculation and status == "INSUFFICIENT_DATA" else [])
                + (calculation.get("limitations", []) if calculation else []),
            }
        )
    return {
        "version": CLAIM_CONTRACT_VERSION,
        "scope": "STRUCTURED_CALCULATIONS_ONLY",
        "free_prose_status": "UNVERIFIED",
        "catalog_digest": catalog["digest"] if stored else None,
        "input_snapshot_digest": sha256(snapshot),
        "analysis_context_digest": snapshot.get("analysis_context", {}).get("digest"),
        "verified_count": sum(item["status"] == "VERIFIED" for item in results),
        "rejected_count": sum(item["status"] == "REJECTED" for item in results),
        "insufficient_data_count": sum(item["status"] == "INSUFFICIENT_DATA" for item in results),
        "claims": results,
    }
