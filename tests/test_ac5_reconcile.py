import csv
import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import func, insert, select

from app.events.subscribers import handle_event
from app.models import SalesPerformanceEntry
from tests.support import (
    AMOUNT_CENTS,
    SEATS,
    SIGNED_AT,
    SIGNED_PERIOD,
    build_signed_event,
    seed_contract,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "reconcile_performance.py"
HEADER = [
    "period_month",
    "owner_id",
    "derived_amount_cents",
    "ledger_amount_cents",
    "diff_cents",
]


def _run(schema: str, out_path: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PERF_SCHEMA"] = schema
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--out", str(out_path)],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _csv_rows(out_path: Path) -> list[list[str]]:
    with out_path.open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def test_clean_dataset_reports_no_difference_and_exits_zero(session, schema, tmp_path):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()

    out = tmp_path / "diff.csv"
    proc = _run(schema, out)

    assert proc.returncode == 0, proc.stderr
    assert "RESULT: OK" in proc.stdout
    assert "diff_rows=0" in proc.stdout
    assert "duplicate_signed_contracts=0" in proc.stdout
    assert _csv_rows(out) == [HEADER]


def test_a_tampered_ledger_produces_one_diff_row_and_exit_code_1(session, schema, tmp_path):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.execute(
        insert(SalesPerformanceEntry).values(
            org_id=seed.org_id,
            site_id=seed.site_id,
            entry_type="signed",
            contract_id=seed.contract_id,
            lead_id=seed.lead_id,
            owner_id=seed.owner_id,
            team_id=seed.team_id,
            amount_cents=AMOUNT_CENTS + 1,
            seats=SEATS,
            occurred_at=SIGNED_AT,
            period_month=SIGNED_PERIOD,
            source_event_id=uuid.uuid4(),
        )
    )
    session.commit()

    out = tmp_path / "diff.csv"
    proc = _run(schema, out)
    rows = _csv_rows(out)

    assert proc.returncode == 1
    assert "RESULT: DIFF" in proc.stdout
    assert "diff_rows=1" in proc.stdout
    assert rows[0] == HEADER
    assert len(rows) == 2
    period_month, owner_id, derived, ledger, diff = rows[1]
    assert period_month == SIGNED_PERIOD
    assert owner_id == str(seed.owner_id)
    assert int(derived) == AMOUNT_CENTS
    assert int(ledger) == 2 * AMOUNT_CENTS + 1
    assert int(diff) == -(AMOUNT_CENTS + 1)


def test_reconcile_is_read_only(session, schema, tmp_path):
    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()

    def snapshot() -> list[tuple]:
        return [
            (str(row.id), row.entry_type, row.amount_cents, row.period_month)
            for row in session.execute(
                select(SalesPerformanceEntry).order_by(SalesPerformanceEntry.id)
            ).scalars()
        ]

    before = snapshot()
    proc = _run(schema, tmp_path / "diff.csv")
    session.expire_all()
    assert proc.returncode == 0
    assert snapshot() == before
    assert session.execute(
        select(func.count()).select_from(SalesPerformanceEntry)
    ).scalar_one() == 1
