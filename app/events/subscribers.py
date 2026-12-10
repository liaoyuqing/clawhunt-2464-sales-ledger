from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Mapping

from sqlalchemy.orm import Session

from app.services.performance_ledger import (
    LedgerOutcome,
    MissingSnapshotError,
    PerformanceLedger,
)

logger = logging.getLogger(__name__)

EVENT_CONTRACT_SIGNED = "sales.contract_signed"
EVENT_CONTRACT_VOIDED = "sales.contract_voided"

SUPPORTED_EVENTS = (EVENT_CONTRACT_SIGNED, EVENT_CONTRACT_VOIDED)


class MalformedEventError(ValueError):
    """Raised when an envelope is missing a field the ledger cannot guess."""


def _uuid(payload: Mapping[str, Any], key: str, *, required: bool = True) -> uuid.UUID | None:
    raw = payload.get(key)
    if raw in (None, ""):
        if required:
            raise MalformedEventError(f"event payload is missing required field {key!r}")
        return None
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError) as exc:
        raise MalformedEventError(f"field {key!r} is not a UUID: {raw!r}") from exc


def _timestamp(payload: Mapping[str, Any], key: str, *, required: bool = True) -> datetime | None:
    raw = payload.get(key)
    if raw in (None, ""):
        if required:
            raise MalformedEventError(f"event payload is missing required field {key!r}")
        return None
    if isinstance(raw, datetime):
        value = raw
    else:
        text = str(raw).strip().replace("Z", "+00:00")
        try:
            value = datetime.fromisoformat(text)
        except ValueError as exc:
            raise MalformedEventError(f"field {key!r} is not ISO-8601: {raw!r}") from exc
    if value.tzinfo is None:
        raise MalformedEventError(f"field {key!r} must carry an explicit UTC offset")
    return value


def _int(payload: Mapping[str, Any], key: str, *, required: bool = True) -> int | None:
    raw = payload.get(key)
    if raw in (None, ""):
        if required:
            raise MalformedEventError(f"event payload is missing required field {key!r}")
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise MalformedEventError(f"field {key!r} must be an integer number of cents: {raw!r}")
    return raw


def handle_event(session: Session, event: Mapping[str, Any]) -> LedgerOutcome:
    """Dispatch one envelope to the ledger.

    Unknown event types are ignored on purpose: swallowing them keeps the queue
    moving, and the ledger only reacts to the two sales events it owns.
    """
    event_type = (event.get("event_type") or "").strip()
    payload = event.get("payload") or {}
    if not isinstance(payload, Mapping):
        raise MalformedEventError("event.payload must be an object")
    event_id = _uuid({"event_id": event.get("event_id") or event.get("id")}, "event_id")
    ledger = PerformanceLedger(session)

    if event_type == EVENT_CONTRACT_SIGNED:
        owner_id = _uuid(payload, "owner_id", required=False)
        team_id = _uuid(payload, "team_id", required=False)
        if owner_id is None or team_id is None:
            raise MissingSnapshotError(
                "sales.contract_signed must carry the signing-time owner_id and team_id "
                "snapshot; refusing to fall back to the live lead owner, which may "
                "already have been reassigned"
            )
        signed_at = _timestamp(payload, "signed_at", required=False) or _timestamp(
            {"occurred_at": event.get("occurred_at")}, "occurred_at"
        )
        outcome = ledger.record_signed(
            event_id=event_id,
            org_id=_uuid(payload, "org_id"),
            site_id=_uuid(payload, "site_id"),
            contract_id=_uuid(payload, "contract_id"),
            lead_id=_uuid(payload, "lead_id"),
            owner_id=owner_id,
            team_id=team_id,
            amount_cents=_int(payload, "first_year_amount_cents"),
            seats=_int(payload, "seats", required=False) or 0,
            occurred_at=signed_at,
            created_by=payload.get("created_by"),
        )
    elif event_type == EVENT_CONTRACT_VOIDED:
        voided_at = _timestamp(payload, "voided_at", required=False) or _timestamp(
            {"occurred_at": event.get("occurred_at")}, "occurred_at"
        )
        outcome = ledger.record_reversal(
            event_id=event_id,
            contract_id=_uuid(payload, "contract_id"),
            occurred_at=voided_at,
            created_by=payload.get("created_by"),
        )
    else:
        logger.info("ignoring unsupported event type %r (event %s)", event_type, event_id)
        return LedgerOutcome(status="ignored", reason="unsupported_event_type")

    logger.info(
        "ledger %s for event %s (%s)", outcome.status, event_id, outcome.entry_type
    )
    return outcome
