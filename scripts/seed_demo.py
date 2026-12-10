#!/usr/bin/env python3
"""Seed a small fictional dataset and drive the ledger through real events.

Every identifier is derived with uuid5 from a fixed namespace, so running the
script twice re-delivers the same source_event_ids: the second run exercises
the idempotency path instead of creating duplicates.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import ConfigError  # noqa: E402
from app.db import build_engine  # noqa: E402
from app.events.subscribers import handle_event  # noqa: E402
from app.models import Contract, Lead, SalesPerformanceEntry  # noqa: E402

NAMESPACE = uuid.UUID("6f1c6b1e-2f6b-4d9a-9d1a-2b7e0f5c8a10")


def _id(kind: str, name: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"{kind}:{name}")


ORG = _id("org", "demo-org")
SITE = _id("site", "demo-site")
TEAM_A = _id("team", "alpha")
TEAM_B = _id("team", "beta")
OWNER_A = _id("user", "chen")
OWNER_B = _id("user", "lin")
OWNER_C = _id("user", "zhao")

LEADS = (
    ("lead-1", OWNER_A, TEAM_A, "虚构线索-共享办公"),
    ("lead-2", OWNER_B, TEAM_B, "虚构线索-会员企业"),
    ("lead-3", OWNER_C, TEAM_B, "虚构线索-产业园区"),
)

# contract key, lead key, contract_no, seats, first-year cents, deposit cents,
# signed_at, status, voided_at
CONTRACTS = (
    ("c-1", "lead-1", "HT-DEMO-001", 12, 1_200_000, 60_000,
     datetime(2026, 3, 5, 2, 0, tzinfo=timezone.utc), "signed", None),
    # 2026-04-30T17:00Z is 2026-05-01 01:00 in Asia/Shanghai.
    ("c-2", "lead-2", "HT-DEMO-002", 8, 860_000, 40_000,
     datetime(2026, 4, 30, 17, 0, tzinfo=timezone.utc), "voided",
     datetime(2026, 7, 2, 3, 0, tzinfo=timezone.utc)),
    ("c-3", "lead-3", "HT-DEMO-003", 20, 2_400_000, 120_000,
     datetime(2026, 6, 11, 6, 30, tzinfo=timezone.utc), "signed", None),
    # 跨年跨月：签约 2026-06、作废 2027-01（签约与冲回分属不同年份与月份）。
    ("c-4", "lead-1", "HT-DEMO-004", 6, 540_000, 20_000,
     datetime(2026, 6, 20, 1, 0, tzinfo=timezone.utc), "voided",
     datetime(2027, 1, 15, 9, 0, tzinfo=timezone.utc)),
)


def signed_event(contract) -> dict:
    key, lead_key, contract_no, seats, amount, _deposit, signed_at, _status, _voided = contract
    lead = next(item for item in LEADS if item[0] == lead_key)
    return {
        "event_id": str(_id("event", f"signed:{key}")),
        "event_type": "sales.contract_signed",
        "occurred_at": signed_at.isoformat(),
        "payload": {
            "org_id": str(ORG),
            "site_id": str(SITE),
            "contract_id": str(_id("contract", key)),
            "lead_id": str(_id("lead", lead_key)),
            "owner_id": str(lead[1]),
            "team_id": str(lead[2]),
            "first_year_amount_cents": amount,
            "seats": seats,
            "signed_at": signed_at.isoformat(),
            "created_by": "demo-seed",
        },
    }


def voided_event(contract) -> dict | None:
    key, _lead_key, _no, _seats, _amount, _deposit, _signed, status, voided_at = contract
    if status != "voided" or voided_at is None:
        return None
    return {
        "event_id": str(_id("event", f"voided:{key}")),
        "event_type": "sales.contract_voided",
        "occurred_at": voided_at.isoformat(),
        "payload": {
            "contract_id": str(_id("contract", key)),
            "voided_at": voided_at.isoformat(),
            "reason": "demo: customer withdrew before move-in",
            "created_by": "demo-seed",
        },
    }


def main() -> int:
    try:
        engine = build_engine()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        with Session(engine) as session:
            for lead_key, owner, team, name in LEADS:
                session.execute(
                    pg_insert(Lead)
                    .values(
                        id=_id("lead", lead_key),
                        org_id=ORG,
                        site_id=SITE,
                        owner_id=owner,
                        team_id=team,
                        name=name,
                    )
                    .on_conflict_do_nothing(index_elements=["id"])
                )
            for contract in CONTRACTS:
                key, lead_key, contract_no, seats, amount, deposit, signed_at, status, voided_at = contract
                lead = next(item for item in LEADS if item[0] == lead_key)
                session.execute(
                    pg_insert(Contract)
                    .values(
                        id=_id("contract", key),
                        org_id=ORG,
                        site_id=SITE,
                        lead_id=_id("lead", lead_key),
                        contract_no=contract_no,
                        owner_id=lead[1],
                        team_id=lead[2],
                        first_year_amount_cents=amount,
                        deposit_cents=deposit,
                        seats=seats,
                        status=status,
                        signed_at=signed_at,
                        voided_at=voided_at,
                    )
                    .on_conflict_do_nothing(index_elements=["id"])
                )
            session.commit()

            for contract in CONTRACTS:
                outcome = handle_event(session, signed_event(contract))
                session.commit()
                print(f"signed   {contract[2]}: {outcome.status}")
                event = voided_event(contract)
                if event:
                    outcome = handle_event(session, event)
                    session.commit()
                    print(f"voided   {contract[2]}: {outcome.status}")

            # Reassignment after signing: the lead moves, the ledger snapshot does not.
            session.execute(
                update(Lead)
                .where(Lead.id == _id("lead", "lead-2"))
                .values(owner_id=OWNER_C, team_id=TEAM_B)
            )
            session.commit()

            rows = session.execute(
                select(
                    SalesPerformanceEntry.entry_type,
                    func.count(),
                    func.sum(SalesPerformanceEntry.amount_cents),
                ).group_by(SalesPerformanceEntry.entry_type)
            ).all()
            for entry_type, count, total in rows:
                print(f"ledger   {entry_type}: rows={count} sum_cents={total}")

            lead_owner = session.execute(
                select(Lead.owner_id).where(Lead.id == _id("lead", "lead-2"))
            ).scalar_one()
            ledger_owner = session.execute(
                select(SalesPerformanceEntry.owner_id).where(
                    SalesPerformanceEntry.contract_id == _id("contract", "c-2"),
                    SalesPerformanceEntry.entry_type == "signed",
                )
            ).scalar_one()
            print(f"reassigned lead owner: {lead_owner}")
            print(f"ledger owner snapshot : {ledger_owner}")
            print("owner snapshot preserved:", lead_owner != ledger_owner)
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
