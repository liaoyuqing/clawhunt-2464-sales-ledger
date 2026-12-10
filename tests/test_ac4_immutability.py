import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.events.subscribers import handle_event
from app.models import SalesPerformanceEntry
from tests.support import build_signed_event, seed_contract


def _seeded(session):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    return seed


def _expect_append_only(session, statement) -> str:
    with pytest.raises(DBAPIError) as excinfo:
        session.execute(statement)
        session.flush()
    session.rollback()
    error = excinfo.value.orig
    assert error.sqlstate == "P0001"
    assert "append-only" in str(error)
    return str(error)


def test_update_is_rejected_by_the_database(session):
    _seeded(session)
    message = _expect_append_only(
        session, text("UPDATE sales_performance_entries SET amount_cents = 1")
    )
    assert "UPDATE" in message
    assert session.execute(
        select(SalesPerformanceEntry.amount_cents)
    ).scalar_one() == 1_200_000


def test_delete_is_rejected_by_the_database(session):
    _seeded(session)
    message = _expect_append_only(session, text("DELETE FROM sales_performance_entries"))
    assert "DELETE" in message
    assert session.execute(
        select(func.count()).select_from(SalesPerformanceEntry)
    ).scalar_one() == 1


def test_update_that_matches_no_row_is_still_rejected(session):
    """A statement-level trigger guards the table even when the WHERE clause
    matches nothing, so no UPDATE statement can slip through unnoticed."""
    _seeded(session)
    _expect_append_only(
        session,
        text("UPDATE sales_performance_entries SET amount_cents = 1 WHERE false"),
    )


def test_truncate_is_rejected_by_the_database(session):
    _seeded(session)
    message = _expect_append_only(
        session, text("TRUNCATE TABLE sales_performance_entries")
    )
    assert "TRUNCATE" in message


def test_normal_insert_still_works(session):
    """The guard blocks mutation, not the append path."""
    seed = _seeded(session)
    second = handle_event(session, build_signed_event(seed))
    session.commit()
    assert second.status == "inserted"
    assert session.execute(
        select(func.count()).select_from(SalesPerformanceEntry)
    ).scalar_one() == 2


def test_guard_triggers_are_installed_in_the_database(session):
    names = set(
        session.execute(
            text(
                "SELECT tgname FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE c.relname = 'sales_performance_entries' AND NOT t.tgisinternal"
            )
        ).scalars()
    )
    assert {
        "trg_perf_entries_immutable",
        "trg_perf_entries_immutable_statement",
        "trg_perf_entries_immutable_truncate",
        "trg_perf_entries_period_month",
    } <= names


def _direct_insert(session, seed, **overrides):
    """Write straight to the table, bypassing the subscriber and the writer."""
    row = {
        "id": str(uuid.uuid4()),
        "contract_id": str(seed.contract_id),
        "lead_id": str(seed.lead_id),
        "owner_id": str(seed.owner_id),
        "team_id": str(seed.team_id),
        "org_id": str(seed.org_id),
        "site_id": str(seed.site_id),
        "seats": 1,
        "period_month": "2026-06",
        "occurred_at": datetime(2026, 6, 30, 15, 59, 59, tzinfo=timezone.utc),
        "entry_type": "signed",
        "amount_cents": 100,
        "source_event_id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc),
    }
    row.update(overrides)
    session.execute(
        text(
            "INSERT INTO sales_performance_entries (id, org_id, site_id, contract_id, lead_id, owner_id, "
            "team_id, seats, period_month, occurred_at, entry_type, amount_cents, "
            "source_event_id, created_at) "
            "VALUES (CAST(:id AS uuid), CAST(:org_id AS uuid), CAST(:site_id AS uuid), "
            "CAST(:contract_id AS uuid), CAST(:lead_id AS uuid), CAST(:owner_id AS uuid), "
            "CAST(:team_id AS uuid), :seats, :period_month, "
            "CAST(:occurred_at AS timestamptz), :entry_type, :amount_cents, "
            "CAST(:source_event_id AS uuid), CAST(:created_at AS timestamptz))"
        ),
        row,
    )
    session.flush()


def test_direct_insert_with_a_wrong_period_month_is_rejected(session):
    """The month is derived in the trigger from occurred_at in Asia/Shanghai,
    so a raw INSERT cannot smuggle in a month of its own choosing."""
    seed = seed_contract(session)
    session.commit()
    with pytest.raises(DBAPIError) as excinfo:
        _direct_insert(session, seed, period_month="2026-05")
    session.rollback()
    error = excinfo.value.orig
    assert error.sqlstate == "P0001"
    assert "period_month" in str(error)
    assert "Asia/Shanghai" in str(error)


def test_direct_insert_across_the_month_boundary_uses_china_time(session):
    """2026-06-30 16:00:00+00 is 2026-07-01 00:00:00+08: the row belongs to July."""
    base = datetime(2026, 6, 30, 16, 0, 0, tzinfo=timezone.utc)
    seed = seed_contract(session)
    session.commit()
    with pytest.raises(DBAPIError) as excinfo:
        _direct_insert(session, seed, occurred_at=base, period_month="2026-06")
    session.rollback()
    assert excinfo.value.orig.sqlstate == "P0001"
    _direct_insert(session, seed, occurred_at=base, period_month="2026-07")
    session.commit()
    assert session.execute(
        select(SalesPerformanceEntry.period_month)
    ).scalar_one() == "2026-07"
