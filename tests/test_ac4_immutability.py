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
