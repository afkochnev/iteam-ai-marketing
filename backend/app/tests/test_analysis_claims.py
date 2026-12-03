"""Structured claims prove declared arithmetic only; raw prose is always unverified."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.models.agent_run import AgentRun
from app.models.content import ContentChannel
from app.models.marketing_feedback import FeedbackAnalysisStatus, MarketingFeedbackAnalysis
from app.models.publication import Publication, PublicationStatus
from app.models.publication_metrics import MetricsSource, PublicationMetricsSnapshot
from app.models.task import Task, TaskStatus
from app.schemas.feedback import FeedbackNumericClaim
from app.services.analysis_claims import exact, freeze_claim_input, verify_claims
from app.services.analysis_response_evidence import parse_model_response
from app.services.feedback_service import FeedbackService
from app.tests.test_performance_analysis import dispatch, fixture, mock_model, result
from app.workers import feedback_worker


def claim_inputs(*, baseline=12, experimental=15):
    publications = [
        {
            "publication_id": "p1",
            "content_version_id": "v1",
            "channel": "TELEGRAM",
            "published_at": "2026-01-02T00:00:00+00:00",
        },
        {
            "publication_id": "p2",
            "content_version_id": "v2",
            "channel": "TELEGRAM",
            "published_at": "2026-01-06T00:00:00+00:00",
        },
    ]
    raw = [
        {
            "id": "m1",
            "publication_id": "p1",
            "channel": "TELEGRAM",
            "observed_at": "2026-01-03T00:00:00+00:00",
            "views": 0,
            "clicks": baseline,
            "impressions": 100,
            "reactions": 1,
            "comments": 1,
            "shares": 1,
        },
        {
            "id": "m2",
            "publication_id": "p2",
            "channel": "TELEGRAM",
            "observed_at": "2026-01-07T00:00:00+00:00",
            "views": None,
            "clicks": experimental,
            "impressions": 100,
            "reactions": 2,
            "comments": 2,
            "shares": 2,
        },
    ]
    periods = [
        ("2026-01-01T00:00:00+00:00", "2026-01-04T00:00:00+00:00"),
        ("2026-01-05T00:00:00+00:00", "2026-01-08T00:00:00+00:00"),
    ]
    kpis = [
        {
            "id": f"k{i + 1}",
            "metric": "CLICKS",
            "channel": "TELEGRAM",
            "target_value": "10",
            "comparison": "GTE",
            "is_active": True,
            "period_start": window[0],
            "period_end": window[1],
        }
        for i, window in enumerate(periods)
    ]
    evaluations = [
        {
            "kpi_id": f"k{i + 1}",
            "observed_value": "999999999",
            "observations": [{"publication_id": f"p{i + 1}", "metrics_snapshot_id": f"m{i + 1}"}],
        }
        for i in range(2)
    ]
    experiment = {
        "experiment_id": "e1",
        "success_metric": "CLICKS",
        "baseline_start": periods[0][0],
        "baseline_end": periods[0][1],
        "experiment_start": periods[1][0],
        "experiment_end": periods[1][1],
        "design_validation": {
            "variant_assignment_verified": False,
            "condition_comparability_verified": False,
        },
        "publications": [
            {**publication, "role": role}
            for publication, role in zip(publications, ["BASELINE", "EXPERIMENT"], strict=True)
        ],
        "result_data": {
            "absolute_delta": 123456,
            "percent_delta": 888888,
            "used_snapshot_ids": ["m1", "m2"],
            "groups": {
                role: {
                    "mean": 999999,
                    "observations": [
                        {
                            "publication_id": f"p{i + 1}",
                            "content_version_id": f"v{i + 1}",
                            "snapshot_id": f"m{i + 1}",
                            "value": 77777,
                        }
                    ],
                }
                for i, role in enumerate(["BASELINE", "EXPERIMENT"])
            },
        },
    }
    return {
        "campaign_id": "campaign",
        "campaign": {"goal": "Observed result", "strategy": {}},
        "strategy_version": 1,
        "publications": publications,
        "publication_ids": ["p1", "p2"],
        "metrics": raw,
        "claim_metric_sources": raw,
        "publication_metrics_snapshot_ids": ["m1", "m2"],
        "marketing_feedback_ids": [],
        "campaign_kpis": kpis,
        "kpi_evaluations": evaluations,
        "completed_experiment_ids": ["e1"],
        "completed_experiments": [experiment],
    }


def numeric_claim(snapshot, calculation_id, value, *, kind="DESCRIPTIVE", **changes):
    calculation = next(
        item for item in snapshot["claim_catalog"]["calculations"] if item["id"] == calculation_id
    )
    payload = {
        "claim_id": "claim_1",
        "label": "Model prose is not verified",
        "calculation_id": calculation_id,
        "asserted_value": value,
        "source_ids": calculation["source_ids"],
        "assertion_type": kind,
        **changes,
    }
    return FeedbackNumericClaim.model_validate(payload)


def verification(snapshot, calculation_id, value, **changes):
    return verify_claims(snapshot, [numeric_claim(snapshot, calculation_id, value, **changes)])[
        "claims"
    ][0]


def test_exact_server_arithmetic_ignores_model_or_stored_derived_values():
    snapshot = freeze_claim_input(claim_inputs())
    assert verification(snapshot, "experiment:e1:absolute_delta", "3")["status"] == "VERIFIED"
    row = verification(snapshot, "experiment:e1:percent_change", "25")
    assert row["status"] == "VERIFIED" and row["computed_value"] == "25"
    assert row["source_ids"] == [
        "experiment:e1",
        "metrics_snapshot:m1",
        "metrics_snapshot:m2",
        "publication:p1",
        "publication:p2",
    ]
    assert row["exact_value"] == {"numerator": "25", "denominator": "1"}
    assert row["cohort_scope"] == (
        "DESCRIPTIVE_FROZEN_SNAPSHOT_COHORT_ARITHMETIC_NOT_PERIOD_EFFECT"
    )
    assert "OBSERVATION_AGE_NOT_STANDARDIZED" in {item["code"] for item in row["reasons"]}
    assert [item["comparison_role"] for item in row["periods"]] == ["BASELINE", "CURRENT"]
    assert verification(snapshot, "kpi:k1:value", "12")["status"] == "VERIFIED"
    assert verification(snapshot, "kpi:k1:target_met", "TRUE")["status"] == "VERIFIED"
    assert (
        verification(snapshot, "kpi-comparison:k1:k2:comparison", "GREATER")["status"] == "VERIFIED"
    )


@pytest.mark.parametrize("value", ["20", "30", "0.25", "2500"])
def test_wrong_percent_or_wrong_unit_is_rejected(value):
    snapshot = freeze_claim_input(claim_inputs())
    row = verification(snapshot, "experiment:e1:percent_change", value)
    assert row["status"] == "REJECTED" and row["reasons"][0]["code"] == "VALUE_MISMATCH"


def test_fabricated_metric_and_wrong_source_ids_are_rejected():
    snapshot = freeze_claim_input(claim_inputs())
    false_metric = FeedbackNumericClaim(
        claim_id="invented",
        calculation_id="campaign:campaign:ROI",
        asserted_value="100",
        source_ids=["metrics_snapshot:invented"],
        assertion_type="DESCRIPTIVE",
    )
    row = verify_claims(snapshot, [false_metric])["claims"][0]
    assert row["status"] == "REJECTED"
    assert {item["code"] for item in row["reasons"]} >= {"CALCULATION_UNKNOWN", "SOURCE_UNKNOWN"}
    row = verification(snapshot, "observation:m1:clicks", "12", source_ids=["metrics_snapshot:m2"])
    assert row["status"] == "REJECTED" and row["reasons"][0]["code"] == "SOURCE_SET_MISMATCH"


def test_missing_is_distinct_from_measured_zero_and_zero_baseline():
    snapshot = freeze_claim_input(claim_inputs(baseline=0))
    assert verification(snapshot, "observation:m1:views", "0")["status"] == "VERIFIED"
    missing = verification(snapshot, "observation:m2:views", "0")
    assert missing["status"] == "INSUFFICIENT_DATA" and missing["computed_value"] is None
    assert missing["reasons"][0]["code"] == "NULL_VALUE"
    zero = verification(snapshot, "experiment:e1:percent_change", "100")
    assert zero["status"] == "INSUFFICIENT_DATA"
    assert "ZERO_BASELINE" in {item["code"] for item in zero["reasons"]}


@pytest.mark.parametrize("kind", ["CAUSAL", "CORRELATION"])
def test_arithmetic_does_not_prove_correlation_or_causal_effect(kind):
    snapshot = freeze_claim_input(claim_inputs())
    row = verification(snapshot, "experiment:e1:percent_change", "25", kind=kind)
    assert row["status"] == "REJECTED"
    assert row["reasons"][0]["code"] == (
        "CAUSAL_NOT_ESTABLISHED" if kind == "CAUSAL" else "CORRELATION_NOT_ESTABLISHED"
    )


def test_free_prose_labels_remain_unverified_even_with_correct_arithmetic():
    snapshot = freeze_claim_input(claim_inputs())
    claim = numeric_claim(
        snapshot,
        "experiment:e1:percent_change",
        "25",
        label="The headline caused 500% revenue growth",
    )
    result = verify_claims(snapshot, [claim])
    assert result["free_prose_status"] == "UNVERIFIED"
    assert result["scope"] == "STRUCTURED_CALCULATIONS_ONLY"
    assert result["claims"][0]["status"] == "VERIFIED"
    assert result["claims"][0]["label_status"] == "UNVERIFIED"


@pytest.mark.parametrize(
    "change",
    ["unequal_windows", "overlap", "touching_inclusive_boundaries", "channels", "missing_source"],
)
def test_periods_cohorts_and_coverage_must_be_comparable(change):
    raw = claim_inputs()
    if change == "unequal_windows":
        raw["completed_experiments"][0]["experiment_end"] = "2026-01-09T00:00:00+00:00"
    elif change == "overlap":
        raw["completed_experiments"][0]["experiment_start"] = "2026-01-03T00:00:00+00:00"
    elif change == "touching_inclusive_boundaries":
        raw["completed_experiments"][0]["experiment_start"] = "2026-01-04T00:00:00+00:00"
        raw["completed_experiments"][0]["experiment_end"] = "2026-01-07T00:00:00+00:00"
    elif change == "channels":
        raw["publications"][1]["channel"] = "VK"
    else:
        raw["claim_metric_sources"][1]["clicks"] = None
    snapshot = freeze_claim_input(raw)
    row = verification(snapshot, "experiment:e1:percent_change", "25")
    assert row["status"] == "INSUFFICIENT_DATA"
    codes = {item["code"] for item in row["reasons"]}
    assert codes & {"PERIODS_NOT_COMPARABLE", "COHORTS_NOT_COMPARABLE", "INCOMPLETE_COVERAGE"}


@pytest.mark.parametrize("metric", ["CTR", "ENGAGEMENT_RATE"])
@pytest.mark.parametrize("all_zero", [False, True])
def test_zero_exposure_rows_never_borrow_another_rows_denominator(metric, all_zero):
    raw = claim_inputs()
    raw["campaign_kpis"] = [
        {**raw["campaign_kpis"][0], "metric": metric, "period_end": "2026-01-07T00:00:00+00:00"}
    ]
    raw["kpi_evaluations"] = [
        {
            "kpi_id": "k1",
            "observations": [
                {"publication_id": "p1", "metrics_snapshot_id": "m1"},
                {"publication_id": "p2", "metrics_snapshot_id": "m2"},
            ],
        }
    ]
    raw["claim_metric_sources"][0]["impressions"] = 0
    raw["claim_metric_sources"][1]["impressions"] = 0 if all_zero else 100
    snapshot = freeze_claim_input(raw)
    row = verification(snapshot, "kpi:k1:value", "0.27")
    assert row["status"] == "INSUFFICIENT_DATA"
    assert row["coverage"]["observed"] == (0 if all_zero else 1)
    assert row["computed_value"] == (
        None if all_zero else "0.150000" if metric == "CTR" else "0.060000"
    )


def test_exact_decimal_range_is_bounded_before_constructing_fraction():
    assert exact("1e999999999") is None
    assert exact("1e-999999999") is None
    assert exact("0") == 0
    snapshot = freeze_claim_input(claim_inputs())
    row = verification(snapshot, "observation:m1:clicks", "1e999999999")
    assert row["status"] == "REJECTED" and row["reasons"][0]["code"] == "NUMERIC_RANGE_UNSUPPORTED"


def test_repeating_ratio_has_explicit_rounding_and_exact_rational_provenance():
    raw = claim_inputs()
    raw["claim_metric_sources"][0].update(clicks=1, impressions=3)
    snapshot = freeze_claim_input(raw)
    row = verification(snapshot, "observation:m1:ctr", "0.333333")
    assert row["status"] == "VERIFIED" and row["exact_value"] == {
        "numerator": "1",
        "denominator": "3",
    }
    assert "HALF_EVEN_6" in row["method"]
    assert verification(snapshot, "observation:m1:ctr", "0.33")["status"] == "REJECTED"


def test_catalog_integrity_and_legacy_context_fail_closed_without_backfill():
    snapshot = freeze_claim_input(claim_inputs())
    claim = numeric_claim(snapshot, "observation:m1:clicks", "12")
    snapshot["claim_catalog"]["calculations"][0]["computed_value"] = "9999999"
    row = verify_claims(snapshot, [claim])["claims"][0]
    assert row["status"] == "REJECTED" and row["reasons"][0]["code"] == "CATALOG_INTEGRITY"
    snapshot.pop("claim_catalog")
    frozen = deepcopy(snapshot)
    row = verify_claims(snapshot, [claim])["claims"][0]
    assert row["status"] == "REJECTED" and row["reasons"][0]["code"] == "CATALOG_UNAVAILABLE"
    assert snapshot == frozen


@pytest.mark.parametrize(
    "raw", ['{"x":1,"x":2}', "not JSON", '{"number":NaN}', '{"number":Infinity}']
)
def test_controlled_parser_rejects_ambiguous_or_non_json(raw):
    with pytest.raises(AppError) as error:
        parse_model_response(raw)
    assert error.value.code == "FEEDBACK_RESPONSE_JSON_INVALID"


async def claim_run(session, monkeypatch):
    user, campaign, post, version, _ = await fixture(session)
    publication = Publication(
        campaign_id=campaign.id,
        content_item_id=post.id,
        content_version_id=version.id,
        channel=ContentChannel.TELEGRAM,
        status=PublicationStatus.PUBLISHED,
        published_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    session.add(publication)
    await session.flush()
    metric = PublicationMetricsSnapshot(
        publication_id=publication.id,
        channel=publication.channel,
        observed_at=datetime(2026, 1, 3, tzinfo=UTC),
        source=MetricsSource.MANUAL,
        views=10,
        clicks=None,
    )
    session.add(metric)
    await session.commit()
    row = await FeedbackService(session).prepare_analysis(campaign.id)
    run = await dispatch(session, row, monkeypatch)
    return user, row, run, metric


async def test_worker_stores_raw_before_schema_and_links_verified_arithmetic(
    db_session, monkeypatch
):
    _, row, run, metric = await claim_run(db_session, monkeypatch)
    payload = result(row)
    claim = numeric_claim(row.input_snapshot, f"observation:{metric.id}:views", "10")
    payload["numeric_claims"] = [claim.model_dump(mode="json")]
    raw = json.dumps(payload, ensure_ascii=False)
    calls = []

    async def execute(agent, *_args, **kwargs):
        assert agent.output_type is None
        calls.append(True)
        return Mock(
            final_output=raw,
            raw_responses=[
                {
                    "output": [{"type": "output_text", "text": raw}],
                    "request_headers": {"Authorization": "DO_NOT_STORE_HTTP_SECRET"},
                    "client_config": {"api_key": "DO_NOT_STORE_HTTP_SECRET"},
                }
            ],
        )

    mock_model(monkeypatch, execute)
    await feedback_worker._generate(run.id)
    await db_session.refresh(row)
    await db_session.refresh(run)
    events = run.output_data["model_response_attempts"]
    assert len(events) == 2 and events[0]["raw_response"] == raw
    assert (
        events[0]["event_type"] == "MODEL_RESPONSE"
        and events[1]["event_type"] == "RESPONSE_VALIDATION"
    )
    assert (
        events[0]["receipt_id"]
        == events[1]["receipt_id"]
        == row.claim_verification["model_response_id"]
    )
    assert row.claim_verification["verified_count"] == 1 and len(calls) == run.request_count == 1
    assert "DO_NOT_STORE_HTTP_SECRET" not in json.dumps(events)
    assert row.status is FeedbackAnalysisStatus.DRAFT
    original = deepcopy(events)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                update(AgentRun).where(AgentRun.id == run.id).values(output_data={})
            )
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            changed = deepcopy(run.output_data)
            changed["model_response_attempts"][0]["raw_response"] = "replaced"
            await db_session.execute(
                update(AgentRun).where(AgentRun.id == run.id).values(output_data=changed)
            )
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                update(MarketingFeedbackAnalysis)
                .where(MarketingFeedbackAnalysis.id == row.id)
                .values(claim_verification={"replaced": True})
            )
    await db_session.refresh(run)
    assert run.output_data["model_response_attempts"] == original


@pytest.mark.parametrize("failure", ["parse", "schema"])
@pytest.mark.parametrize("exhausted", [False, True])
async def test_raw_parse_schema_attempts_and_registered_reasons_survive_repair_or_failure(
    db_session, monkeypatch, failure, exhausted
):
    _, row, run, _ = await claim_run(db_session, monkeypatch)
    invalid = (
        '{"summary":"original raw evidence","summary":"duplicate"}'
        if failure == "parse"
        else '{"summary":"original raw evidence","invented_metric":"ROI"}'
    )
    valid = json.dumps(result(row))
    calls = []

    async def execute(*_args, **_kwargs):
        calls.append(True)
        return Mock(final_output=invalid if exhausted or len(calls) == 1 else valid)

    mock_model(monkeypatch, execute)
    if exhausted:
        with pytest.raises(AppError) as error:
            await feedback_worker._generate(run.id)
        assert error.value.code == "FEEDBACK_ANALYSIS_REPAIR_EXHAUSTED"
    else:
        await feedback_worker._generate(run.id)
    await db_session.refresh(row)
    await db_session.refresh(run)
    events = run.output_data["model_response_attempts"]
    receipts = [event for event in events if event["event_type"] == "MODEL_RESPONSE"]
    checks = [event for event in events if event["event_type"] == "RESPONSE_VALIDATION"]
    assert len(receipts) == len(checks) == len(calls) == run.request_count == 2
    assert receipts[0]["raw_response"] == invalid
    assert checks[0]["stage"] == ("PARSE" if failure == "parse" else "SCHEMA")
    assert checks[0]["reasons"][0]["code"] == (
        "JSON_INVALID" if failure == "parse" else "SCHEMA_INVALID"
    )
    assert row.status is (
        FeedbackAnalysisStatus.FAILED if exhausted else FeedbackAnalysisStatus.DRAFT
    )
    assert (row.claim_verification is None) is exhausted
    assert invalid not in (run.error_message or "")


async def test_wrong_claim_is_marked_without_hidden_paid_repair(db_session, monkeypatch):
    _, row, run, metric = await claim_run(db_session, monkeypatch)
    payload = result(row)
    payload["numeric_claims"] = [
        numeric_claim(row.input_snapshot, f"observation:{metric.id}:views", "999").model_dump(
            mode="json"
        )
    ]
    calls = []

    async def execute(*_args, **_kwargs):
        calls.append(True)
        return Mock(final_output=json.dumps(payload))

    mock_model(monkeypatch, execute)
    await feedback_worker._generate(run.id)
    await db_session.refresh(row)
    assert row.claim_verification["rejected_count"] == 1 and len(calls) == 1
    assert row.status is FeedbackAnalysisStatus.DRAFT


async def test_cancelled_late_response_is_retained_without_result_or_extra_calls(
    db_session, monkeypatch
):
    from app.services.task_service import TaskService

    _, row, run, _ = await claim_run(db_session, monkeypatch)
    raw = json.dumps(result(row))
    calls = []

    async def execute(*_args, **_kwargs):
        calls.append(True)
        from app.core.database import async_session_factory

        async with async_session_factory() as session:
            await TaskService(session).cancel_task(row.task_id)
        return Mock(final_output=raw)

    mock_model(monkeypatch, execute)
    await feedback_worker._generate(run.id)
    await db_session.refresh(row)
    await db_session.refresh(run)
    task = await db_session.get(Task, row.task_id, populate_existing=True)
    assert task.status is TaskStatus.CANCELLED and row.generated_at is None
    assert row.claim_verification is None and len(calls) == 1
    assert run.output_data["model_response_attempts"][0]["raw_response"] == raw


def test_all_channel_kpis_do_not_hide_different_actual_channel_cohorts():
    raw = claim_inputs()
    for kpi in raw["campaign_kpis"]:
        kpi["channel"] = None
    raw["publications"][1]["channel"] = "VK"
    raw["claim_metric_sources"][1]["channel"] = "VK"
    snapshot = freeze_claim_input(raw)
    row = verification(snapshot, "kpi-comparison:k1:k2:percent_change", "25")
    assert row["status"] == "INSUFFICIENT_DATA"
    assert "COHORTS_NOT_COMPARABLE" in {item["code"] for item in row["reasons"]}
    assert row["coverage"] == {
        "baseline": {"observed": 1, "eligible": 1},
        "current": {"observed": 1, "eligible": 1},
    }


def test_half_even_is_single_exact_rounding_without_decimal_context_double_round():
    from fractions import Fraction

    from app.services.analysis_claims import decimal_value

    tie = Fraction(1234565, 10**7)
    epsilon = Fraction(1, 10**100)
    assert decimal_value(tie) == "0.123456"
    assert decimal_value(tie + epsilon) == "0.123457"
    assert decimal_value(tie - epsilon) == "0.123456"
    assert decimal_value(-tie - epsilon) == "-0.123457"
