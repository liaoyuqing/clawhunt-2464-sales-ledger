import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.support import (
    AMOUNT_CENTS,
    SEATS,
    SIGNED_AT,
    SIGNED_PERIOD,
    seed_contract,
)


def test_database_rejects_a_period_month_that_disagrees_with_occurred_at(session):
    seed = seed_contract(session)
    with pytest.raises(DBAPIError) as excinfo:
        session.execute(
            text(
                "INSERT INTO sales_performance_entries "
                "(org_id, site_id, entry_type, contract_id, lead_id, owner_id, "
                " team_id, amount_cents, seats, occurred_at, period_month, source_event_id) "
                "VALUES (:org, :site, 'signed', :contract, :lead, :owner, :team, "
                "        :amount, :seats, :occurred, '2026-03', gen_random_uuid())"
            ),
            {
                "org": seed.org_id,
                "site": seed.site_id,
                "contract": seed.contract_id,
                "lead": seed.lead_id,
                "owner": seed.owner_id,
                "team": seed.team_id,
                "amount": AMOUNT_CENTS,
                "seats": SEATS,
                "occurred": SIGNED_AT,
            },
        )
        session.flush()
    session.rollback()

    error = excinfo.value.orig
    assert error.sqlstate == "P0001"
    assert "Asia/Shanghai" in str(error)


def test_database_accepts_the_month_it_computes_itself(session):
    seed = seed_contract(session)
    session.execute(
        text(
            "INSERT INTO sales_performance_entries "
            "(org_id, site_id, entry_type, contract_id, lead_id, owner_id, "
            " team_id, amount_cents, seats, occurred_at, period_month, source_event_id) "
            "VALUES (:org, :site, 'signed', :contract, :lead, :owner, :team, "
            "        :amount, :seats, :occurred, "
            "        to_char(:occurred AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM'), "
            "        gen_random_uuid())"
        ),
        {
            "org": seed.org_id,
            "site": seed.site_id,
            "contract": seed.contract_id,
            "lead": seed.lead_id,
            "owner": seed.owner_id,
            "team": seed.team_id,
            "amount": AMOUNT_CENTS,
            "seats": SEATS,
            "occurred": SIGNED_AT,
        },
    )
    session.commit()

    stored = session.execute(
        text("SELECT period_month FROM sales_performance_entries")
    ).scalar_one()
    assert stored == SIGNED_PERIOD
