import pytest
from sqlalchemy import func, select, update

from app.events.subscribers import handle_event
from app.models import Lead, SalesPerformanceEntry
from app.services.performance_ledger import MissingSnapshotError
from tests.support import build_reassigned_event, build_signed_event, seed_contract


def _entry(session) -> SalesPerformanceEntry:
    return session.execute(select(SalesPerformanceEntry)).scalar_one()


def test_owner_and_team_snapshot_survive_a_later_reassignment(session):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()

    session.execute(
        update(Lead)
        .where(Lead.id == seed.lead_id)
        .values(owner_id=seed.other_owner_id, team_id=seed.other_team_id)
    )
    session.commit()
    current = session.execute(select(Lead).where(Lead.id == seed.lead_id)).scalar_one()
    assert current.owner_id == seed.other_owner_id

    row = _entry(session)
    assert row.owner_id == seed.owner_id
    assert row.team_id == seed.team_id
    assert row.owner_id != current.owner_id


def test_reassignment_event_never_rewrites_the_ledger(session):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    before = _entry(session)
    snapshot = (before.owner_id, before.team_id, before.amount_cents, before.occurred_at)

    outcome = handle_event(session, build_reassigned_event(seed))
    session.commit()

    assert outcome.status == "ignored"
    assert outcome.reason == "unsupported_event_type"
    assert session.execute(
        select(func.count()).select_from(SalesPerformanceEntry)
    ).scalar_one() == 1
    after = _entry(session)
    assert (after.owner_id, after.team_id, after.amount_cents, after.occurred_at) == snapshot


def test_signed_event_without_owner_snapshot_is_refused(session):
    """Falling back to the live lead owner would book the wrong person as soon
    as the lead has been reassigned, so the event is refused instead."""
    seed = seed_contract(session)
    event = build_signed_event(seed, drop_owner=True)

    with pytest.raises(MissingSnapshotError):
        handle_event(session, event)
    session.rollback()

    assert session.execute(
        select(func.count()).select_from(SalesPerformanceEntry)
    ).scalar_one() == 0
