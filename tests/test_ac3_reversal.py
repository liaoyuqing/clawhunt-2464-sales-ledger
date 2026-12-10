from datetime import datetime, timezone

from sqlalchemy import func, select

from app.events.subscribers import handle_event
from app.models import SalesPerformanceEntry
from tests.support import AMOUNT_CENTS, build_signed_event, build_voided_event, seed_contract

VOIDED_AT = datetime(2026, 5, 20, 3, 0, tzinfo=timezone.utc)  # 2026-05 in Shanghai


def _rows(session) -> list[SalesPerformanceEntry]:
    return list(
        session.execute(
            select(SalesPerformanceEntry).order_by(SalesPerformanceEntry.entry_type)
        ).scalars()
    )


def _sign_and_void(session, voided_at: datetime = VOIDED_AT):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    void_event = build_voided_event(seed, voided_at=voided_at)
    outcome = handle_event(session, void_event)
    session.commit()
    return seed, void_event, outcome


def test_void_writes_exactly_one_negative_reversal(session):
    _seed, _event, outcome = _sign_and_void(session)
    rows = _rows(session)

    assert outcome.status == "inserted"
    assert len(rows) == 2
    signed = next(r for r in rows if r.entry_type == "signed")
    reversal = next(r for r in rows if r.entry_type == "reversal")
    assert signed.amount_cents == AMOUNT_CENTS
    assert reversal.amount_cents == -AMOUNT_CENTS
    assert reversal.period_month == "2026-05"
    assert signed.period_month == "2026-04"
    assert session.execute(
        select(func.sum(SalesPerformanceEntry.amount_cents))
    ).scalar_one() == 0


def test_original_signed_row_is_untouched_by_the_void(session):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    signed = session.execute(
        select(SalesPerformanceEntry).where(SalesPerformanceEntry.entry_type == "signed")
    ).scalar_one()
    snapshot = {
        "id": signed.id,
        "amount_cents": signed.amount_cents,
        "owner_id": signed.owner_id,
        "team_id": signed.team_id,
        "occurred_at": signed.occurred_at,
        "period_month": signed.period_month,
        "source_event_id": signed.source_event_id,
        "created_at": signed.created_at,
    }

    handle_event(session, build_voided_event(seed, voided_at=VOIDED_AT))
    session.commit()

    again = session.execute(
        select(SalesPerformanceEntry).where(SalesPerformanceEntry.entry_type == "signed")
    ).scalar_one()
    after = {
        "id": again.id,
        "amount_cents": again.amount_cents,
        "owner_id": again.owner_id,
        "team_id": again.team_id,
        "occurred_at": again.occurred_at,
        "period_month": again.period_month,
        "source_event_id": again.source_event_id,
        "created_at": again.created_at,
    }
    assert after == snapshot


def test_reversal_books_into_the_void_month_not_the_signed_month(session):
    _seed, _event, _outcome = _sign_and_void(
        session, voided_at=datetime(2026, 4, 30, 17, 0, tzinfo=timezone.utc)
    )
    reversal = next(r for r in _rows(session) if r.entry_type == "reversal")
    assert reversal.period_month == "2026-05"


def test_replayed_void_event_adds_no_second_reversal(session):
    _seed, void_event, _outcome = _sign_and_void(session)
    replay = handle_event(session, void_event)
    session.commit()

    assert replay.status == "duplicate"
    assert len(_rows(session)) == 2


def test_void_of_a_contract_without_a_signed_entry_is_ignored(session):
    seed = seed_contract(session)
    outcome = handle_event(session, build_voided_event(seed, voided_at=VOIDED_AT))
    session.commit()

    assert outcome.status == "ignored"
    assert outcome.reason == "no_signed_entry_for_contract"
    assert _rows(session) == []
