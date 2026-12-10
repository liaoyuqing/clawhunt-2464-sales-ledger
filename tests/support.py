from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models import Contract, Lead

# 2026-03-31T16:30Z is already 2026-04-01 00:30 in Asia/Shanghai: the ledger
# must book it into 2026-04, which is the timezone boundary this suite pins.
SIGNED_AT = datetime(2026, 3, 31, 16, 30, tzinfo=timezone.utc)
SIGNED_PERIOD = "2026-04"
AMOUNT_CENTS = 1_200_000
DEPOSIT_CENTS = 50_000
SEATS = 12


@dataclass(frozen=True)
class Seed:
    org_id: uuid.UUID
    site_id: uuid.UUID
    owner_id: uuid.UUID
    team_id: uuid.UUID
    other_owner_id: uuid.UUID
    other_team_id: uuid.UUID
    lead_id: uuid.UUID
    contract_id: uuid.UUID


def seed_contract(
    session: Session,
    *,
    signed_at: datetime = SIGNED_AT,
    amount_cents: int = AMOUNT_CENTS,
) -> Seed:
    org_id, site_id = uuid.uuid4(), uuid.uuid4()
    owner_id, team_id = uuid.uuid4(), uuid.uuid4()
    other_owner_id, other_team_id = uuid.uuid4(), uuid.uuid4()
    lead_id, contract_id = uuid.uuid4(), uuid.uuid4()
    session.execute(
        insert(Lead).values(
            id=lead_id,
            org_id=org_id,
            site_id=site_id,
            owner_id=owner_id,
            team_id=team_id,
            name="虚构线索-会员空间招商",
        )
    )
    session.execute(
        insert(Contract).values(
            id=contract_id,
            org_id=org_id,
            site_id=site_id,
            lead_id=lead_id,
            contract_no=f"HT-{contract_id.hex[:8].upper()}",
            owner_id=owner_id,
            team_id=team_id,
            first_year_amount_cents=amount_cents,
            deposit_cents=DEPOSIT_CENTS,
            seats=SEATS,
            status="signed",
            signed_at=signed_at,
        )
    )
    session.commit()
    return Seed(
        org_id=org_id,
        site_id=site_id,
        owner_id=owner_id,
        team_id=team_id,
        other_owner_id=other_owner_id,
        other_team_id=other_team_id,
        lead_id=lead_id,
        contract_id=contract_id,
    )


def build_signed_event(
    seed: Seed,
    event_id: uuid.UUID | None = None,
    *,
    owner_id: uuid.UUID | None = None,
    team_id: uuid.UUID | None = None,
    signed_at: datetime | None = None,
    amount_cents: int | None = None,
    drop_owner: bool = False,
) -> dict:
    moment = signed_at or SIGNED_AT
    payload = {
        "org_id": str(seed.org_id),
        "site_id": str(seed.site_id),
        "contract_id": str(seed.contract_id),
        "lead_id": str(seed.lead_id),
        "team_id": str(team_id or seed.team_id),
        "first_year_amount_cents": AMOUNT_CENTS if amount_cents is None else amount_cents,
        "seats": SEATS,
        "signed_at": moment.isoformat(),
        "created_by": "contract-service",
    }
    if not drop_owner:
        payload["owner_id"] = str(owner_id or seed.owner_id)
    return {
        "event_id": str(event_id or uuid.uuid4()),
        "event_type": "sales.contract_signed",
        "occurred_at": moment.isoformat(),
        "payload": payload,
    }


def build_voided_event(
    seed: Seed,
    event_id: uuid.UUID | None = None,
    *,
    voided_at: datetime,
) -> dict:
    return {
        "event_id": str(event_id or uuid.uuid4()),
        "event_type": "sales.contract_voided",
        "occurred_at": voided_at.isoformat(),
        "payload": {
            "contract_id": str(seed.contract_id),
            "voided_at": voided_at.isoformat(),
            "reason": "客户撤回签约",
            "created_by": "contract-service",
        },
    }


def build_reassigned_event(seed: Seed, *, new_owner_id: uuid.UUID | None = None) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": "crm.lead_reassigned",
        "occurred_at": "2026-05-06T02:00:00+00:00",
        "payload": {
            "lead_id": str(seed.lead_id),
            "owner_id": str(new_owner_id or seed.other_owner_id),
            "team_id": str(seed.other_team_id),
        },
    }
