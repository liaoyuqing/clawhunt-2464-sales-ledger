from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.sales_performance import ENTRY_REVERSAL, ENTRY_SIGNED, SalesPerformanceEntry

SHANGHAI = ZoneInfo("Asia/Shanghai")


class MissingSnapshotError(ValueError):
    """Raised when a signed event carries no signing-time owner snapshot."""


@dataclass(frozen=True)
class LedgerOutcome:
    status: str
    entry_type: str | None = None
    entry_id: uuid.UUID | None = None
    reason: str | None = None

    @property
    def inserted(self) -> bool:
        return self.status == "inserted"

    @property
    def duplicate(self) -> bool:
        return self.status == "duplicate"

    def as_dict(self) -> dict:
        data = asdict(self)
        data["entry_id"] = str(self.entry_id) if self.entry_id else None
        return data


def period_month(occurred_at: datetime) -> str:
    """Asia/Shanghai calendar month of an instant, as YYYY-MM."""
    if occurred_at.tzinfo is None:
        occurred_at = occurred_at.replace(tzinfo=ZoneInfo("UTC"))
    return occurred_at.astimezone(SHANGHAI).strftime("%Y-%m")


class PerformanceLedger:
    """Append-only writer; the database trigger is the real enforcement."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _insert(self, values: dict) -> LedgerOutcome:
        stmt = (
            pg_insert(SalesPerformanceEntry)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["source_event_id"])
            .returning(SalesPerformanceEntry.id)
        )
        row = self.session.execute(stmt).first()
        if row is None:
            return LedgerOutcome(
                status="duplicate",
                entry_type=values["entry_type"],
                reason="source_event_id already applied",
            )
        return LedgerOutcome(
            status="inserted",
            entry_type=values["entry_type"],
            entry_id=row[0],
        )

    def record_signed(
        self,
        *,
        event_id: uuid.UUID,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        contract_id: uuid.UUID,
        lead_id: uuid.UUID,
        owner_id: uuid.UUID,
        team_id: uuid.UUID,
        amount_cents: int,
        seats: int,
        occurred_at: datetime,
        created_by: str | None = None,
    ) -> LedgerOutcome:
        return self._insert(
            {
                "org_id": org_id,
                "site_id": site_id,
                "entry_type": ENTRY_SIGNED,
                "contract_id": contract_id,
                "lead_id": lead_id,
                "owner_id": owner_id,
                "team_id": team_id,
                "amount_cents": amount_cents,
                "seats": seats,
                "occurred_at": occurred_at,
                "period_month": period_month(occurred_at),
                "source_event_id": event_id,
                "created_by": created_by,
            }
        )

    def record_reversal(
        self,
        *,
        event_id: uuid.UUID,
        contract_id: uuid.UUID,
        occurred_at: datetime,
        created_by: str | None = None,
    ) -> LedgerOutcome:
        signed = self.session.execute(
            select(SalesPerformanceEntry)
            .where(
                SalesPerformanceEntry.contract_id == contract_id,
                SalesPerformanceEntry.entry_type == ENTRY_SIGNED,
            )
            .order_by(SalesPerformanceEntry.occurred_at, SalesPerformanceEntry.id)
            .limit(1)
        ).scalar_one_or_none()
        if signed is None:
            return LedgerOutcome(
                status="ignored",
                entry_type=ENTRY_REVERSAL,
                reason="no_signed_entry_for_contract",
            )
        return self._insert(
            {
                "org_id": signed.org_id,
                "site_id": signed.site_id,
                "entry_type": ENTRY_REVERSAL,
                "contract_id": contract_id,
                "lead_id": signed.lead_id,
                "owner_id": signed.owner_id,
                "team_id": signed.team_id,
                "amount_cents": -signed.amount_cents,
                "seats": signed.seats,
                "occurred_at": occurred_at,
                "period_month": period_month(occurred_at),
                "source_event_id": event_id,
                "created_by": created_by,
            }
        )
