"""Append-only model receipts are committed before controlled JSON/schema parsing."""

import json
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.agent_run import AgentRun


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON key")
        value[key] = item
    return value


def reject_nonfinite_constant(value: str) -> Any:
    raise ValueError("Non-finite JSON constant")


def parse_model_response(raw: Any) -> Any:
    if hasattr(raw, "model_dump"):
        return raw.model_dump(mode="json")
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(
            raw,
            parse_float=Decimal,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_nonfinite_constant,
        )
    except (ValueError, TypeError, RecursionError) as error:
        raise AppError(
            "FEEDBACK_RESPONSE_JSON_INVALID", "Ответ модели не является однозначным JSON.", 422
        ) from error


def safe_raw(raw: Any) -> Any:
    if hasattr(raw, "model_dump"):
        return raw.model_dump(mode="json")
    if isinstance(raw, str):
        return raw

    def encode(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        if is_dataclass(value) and not isinstance(value, type):
            return asdict(value)
        return str(value)

    return json.loads(json.dumps(raw, ensure_ascii=False, default=encode))


def provider_output_only(responses: Any) -> list[dict[str, Any]] | None:
    if not isinstance(responses, list):
        return None
    result = []
    for response in responses:
        fields = {
            name: response.get(name)
            if isinstance(response, dict)
            else getattr(response, name, None)
            for name in ("output", "response_id", "usage")
        }
        result.append(safe_raw(fields))
    return result


async def append_response_event(session: AsyncSession, run_id: UUID, event: dict[str, Any]) -> None:
    # Audit evidence is retained even when cancellation won during external I/O.
    # This never changes the run/task terminal state or authorizes another call.
    run = await session.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
    if run is None:
        raise AppError("AGENT_RUN_NOT_FOUND", "Запуск модели не найден.", 404)
    previous = run.output_data or {}
    events = list(previous.get("model_response_attempts", []))
    events.append(event)
    run.output_data = {**previous, "model_response_attempts": events}
    await session.commit()


async def record_raw_response(
    session: AsyncSession,
    run_id: UUID,
    analysis_id: UUID,
    request_number: int,
    raw: Any,
    *,
    response_available: bool = True,
    error_type: str | None = None,
    provider_responses: Any = None,
) -> str:
    receipt_id = str(uuid4())
    await append_response_event(
        session,
        run_id,
        {
            "event_type": "MODEL_RESPONSE",
            "receipt_id": receipt_id,
            "analysis_id": str(analysis_id),
            "agent_run_id": str(run_id),
            "request_number": request_number,
            "recorded_at": datetime.now(UTC).isoformat(),
            "response_available": response_available,
            "raw_response": safe_raw(raw),
            "raw_format": "TEXT" if isinstance(raw, str) else "JSON_VALUE",
            "error_type": error_type,
            "provider_responses": provider_output_only(provider_responses),
        },
    )
    return receipt_id


async def record_response_validation(
    session: AsyncSession,
    run_id: UUID,
    receipt_id: str,
    *,
    stage: str,
    status: str,
    reasons: list[dict[str, Any]],
    verification: dict[str, Any] | None = None,
) -> None:
    await append_response_event(
        session,
        run_id,
        {
            "event_type": "RESPONSE_VALIDATION",
            "receipt_id": receipt_id,
            "recorded_at": datetime.now(UTC).isoformat(),
            "stage": stage,
            "status": status,
            "reasons": reasons,
            "claim_verification": verification,
        },
    )
