import uuid

import pytest
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import IntegrityError

from app.events.subscribers import handle_event
from app.models import SalesPerformanceEntry
from tests.support import AMOUNT_CENTS, SEATS, SIGNED_AT, SIGNED_PERIOD, build_signed_event, seed_contract


def _count(session) -> int:
    return session.execute(select(func.count()).select_from(SalesPerformanceEntry)).scalar_one()


def test_second_delivery_of_same_event_creates_no_second_row(session):
    seed = seed_contract(session)
    event = build_signed_event(seed)

    first = handle_event(session, event)
    session.commit()
    second = handle_event(session, event)
    session.commit()

    assert first.status == "inserted"
    assert first.entry_type == "signed"
    assert second.status == "duplicate"
    assert second.entry_id is None
    assert _count(session) == 1

    row = session.execute(select(SalesPerformanceEntry)).scalar_one()
    assert row.source_event_id == uuid.UUID(event["event_id"])
    assert row.amount_cents == AMOUNT_CENTS
    assert row.period_month == SIGNED_PERIOD


def test_unique_constraint_is_enforced_by_the_database(session):
    found = session.execute(
        text(
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'sales_performance_entries'::regclass "
            "AND contype = 'u' AND conname = 'uq_perf_entries_source_event'"
        )
    ).scalar_one()
    assert found == "uq_perf_entries_source_event"


def test_bypassing_the_handler_still_hits_the_unique_constraint(session):
    seed = seed_contract(session)
    event = build_signed_event(seed)
    handle_event(session, event)
    session.commit()

    duplicate = {
        "org_id": seed.org_id,
        "site_id": seed.site_id,
        "entry_type": "signed",
        "contract_id": seed.contract_id,
        "lead_id": seed.lead_id,
        "owner_id": seed.owner_id,
        "team_id": seed.team_id,
        "amount_cents": AMOUNT_CENTS,
        "seats": SEATS,
        "occurred_at": SIGNED_AT,
        "period_month": SIGNED_PERIOD,
        "source_event_id": uuid.UUID(event["event_id"]),
    }
    with pytest.raises(IntegrityError) as excinfo:
        session.execute(insert(SalesPerformanceEntry).values(**duplicate))
        session.flush()
    session.rollback()

    assert excinfo.value.orig.sqlstate == "23505"
    assert "uq_perf_entries_source_event" in str(excinfo.value.orig)
    assert _count(session) == 1


def test_two_distinct_events_for_one_contract_are_kept_for_the_reconciler(session):
    """The idempotency key is the event, not the contract: a replay is
    absorbed, but a genuinely duplicated signing stays visible and is reported
    by reconcile_performance.py as a difference instead of being silently
    merged."""
    seed = seed_contract(session)
    first = build_signed_event(seed)
    second = build_signed_event(seed)
    handle_event(session, first)
    handle_event(session, second)
    session.commit()

    assert _count(session) == 2
    duplicate_signed = session.execute(
        text(
            "SELECT COUNT(*) FROM ("
            "  SELECT contract_id FROM sales_performance_entries "
            "  WHERE entry_type = 'signed' GROUP BY contract_id HAVING COUNT(*) > 1"
            ") duplicated"
        )
    ).scalar_one()
    assert duplicate_signed == 1
