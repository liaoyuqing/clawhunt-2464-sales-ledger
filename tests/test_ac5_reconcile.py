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
    "scope",
    "period_month",
    "owner_id",
    "contract_id",
    "derived_amount_cents",
    "ledger_amount_cents",
    "diff_cents",
    "signed_cents",
    "reversal_cents",
    "voided_month",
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
    assert "contracts_compared=1" in proc.stdout
    assert "contracts_checked=1" in proc.stdout
    assert "contracts_unbalanced=0" in proc.stdout
    assert "contract_diff_rows=0" in proc.stdout
    assert "per_contract_rows=1" in proc.stdout
    assert "duplicate_signed_contracts=0" in proc.stdout
    rows = _csv_rows(out)
    assert rows[0] == HEADER
    # 一条合同层审计行 + 一条每合同明细行；两段都没有差异行
    assert len(rows) == 3
    assert [row[0] for row in rows[1:]] == ["contract", "contract_row"]
    scope, _m, _o, contract_id, derived, ledger, diff, signed, _r, _vm = rows[1]
    assert scope == "contract"
    assert contract_id == str(seed.contract_id)
    assert int(derived) == int(ledger) == AMOUNT_CENTS
    assert int(diff) == 0
    assert int(signed) == AMOUNT_CENTS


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
    # 差异段：月度 1 条 + 合同守恒 1 条；审计段：每合同 1 行（含重复 signed 造成的 1 条重复差异）
    # 合同层差异 1 条；核对范围为空另有一条 no_contract_compared 占位，属诊断行
    assert "contract_diff_rows=2" in proc.stdout
    scopes = [row[0] for row in rows[1:]]
    assert scopes.count("month") == 1
    # 合同层：1 条真实差异（signed_rows=2）+ 1 条「无合同可核对」诊断行
    assert scopes.count("contract") == 2
    # 审计段按 signed 行出：正常 1 行合同 1 条，重复 signed 会额外多一条，属预期
    assert scopes.count("contract_row") == 2
    assert scopes.index("month") < scopes.index("contract")
    assert scopes.index("contract") < len(scopes) - scopes[::-1].index("contract_row") - 1

    scope, period_month, owner_id, _contract, derived, ledger, diff = rows[1][:7]
    assert scope == "month"
    assert period_month == SIGNED_PERIOD
    assert owner_id == str(seed.owner_id)
    assert int(derived) == AMOUNT_CENTS
    assert int(ledger) == 2 * AMOUNT_CENTS + 1
    assert int(diff) == -(AMOUNT_CENTS + 1)

    _scope, _m, _o, contract_id, exp_net, got_net, _diff = rows[2][:7]
    assert contract_id == str(seed.contract_id)
    assert int(exp_net) == AMOUNT_CENTS
    assert int(got_net) == 2 * AMOUNT_CENTS + 1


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


def _void(session, seed, voided_at):
    """投递作废事件，同时把合同表置为作废（真实系统里由合同模块写入）。"""
    from sqlalchemy import update as sa_update

    from app.models import Contract
    from tests.support import build_voided_event

    outcome = handle_event(session, build_voided_event(seed, voided_at=voided_at))
    session.execute(
        sa_update(Contract)
        .where(Contract.id == seed.contract_id)
        .values(status="voided", voided_at=voided_at)
    )
    session.commit()
    return outcome


def test_cross_month_reversal_balances_per_contract(session, schema, tmp_path):
    """签约在 2026-04、作废在 2026-06：月度表里两行不为零，合同维度必须合计为 0。"""
    from datetime import datetime, timezone

    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    assert _void(session, seed, datetime(2026, 6, 8, 3, 0, tzinfo=timezone.utc)).inserted

    out = tmp_path / "diff.csv"
    proc = _run(schema, out)

    assert proc.returncode == 0, proc.stdout + proc.stderr + str(_csv_rows(out))
    assert "RESULT: OK" in proc.stdout
    assert "diff_rows=0" in proc.stdout
    assert "contract_diff_rows=0" in proc.stdout
    assert "contracts_unbalanced=0" in proc.stdout
    cross_rows = _csv_rows(out)
    assert cross_rows[0] == HEADER
    assert len(cross_rows) == 3
    assert [row[0] for row in cross_rows[1:]] == ["contract", "contract_row"]
    balance = next(row for row in cross_rows[1:] if row[0] == "contract")
    assert int(balance[5]) == 0 and balance[9] == "2026-06"

    # 月度视角下两行互不为零（这正是单看月度会漏的地方）
    monthly = session.execute(
        select(SalesPerformanceEntry.period_month, SalesPerformanceEntry.amount_cents)
        .order_by(SalesPerformanceEntry.period_month)
    ).all()
    assert [row[0] for row in monthly] == ["2026-04", "2026-06"]
    assert [row[1] for row in monthly] == [AMOUNT_CENTS, -AMOUNT_CENTS]


def test_properly_reversed_contract_is_clean(session, schema, tmp_path):
    """正常作废、冲回流水齐全：合同净额为 0，两段都不出差异行。"""
    from datetime import datetime, timezone

    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    assert _void(session, seed, datetime(2026, 6, 8, 3, 0, tzinfo=timezone.utc)).inserted

    out = tmp_path / "diff.csv"
    proc = _run(schema, out)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "contracts_unbalanced=0" in proc.stdout
    assert "contract_diff_rows=0" in proc.stdout
    rows = _csv_rows(out)
    balance = next(row for row in rows[1:] if row[0] == "contract")
    assert int(balance[4]) == 0 and int(balance[5]) == 0 and int(balance[6]) == 0
    assert balance[9] == "2026-06"


def test_missing_reversal_is_caught_by_the_contract_balance(session, schema, tmp_path):
    """合同已作废、但冲回流水没写进来（跨月，月度表两侧都非零）：必须报合同维度差异。

    真实场景里作废事件丢了，流水表自然不会有那条负数行；这里直接把负的那条「没写进去」
    ——即只投递签约事件、合同表状态改成作废，等价于事件丢失后的库内状态。
    """
    from datetime import datetime, timezone
    from sqlalchemy import update as sa_update

    from app.models import Contract

    seed = seed_contract(session)
    handle_event(session, build_signed_event(seed))
    session.commit()
    voided_at = datetime(2026, 6, 8, 3, 0, tzinfo=timezone.utc)
    session.execute(
        sa_update(Contract)
        .where(Contract.id == seed.contract_id)
        .values(status="voided", voided_at=voided_at)
    )
    session.commit()

    out = tmp_path / "diff.csv"
    proc = _run(schema, out)
    rows = _csv_rows(out)

    assert proc.returncode == 1
    assert "RESULT: DIFF" in proc.stdout
    # 合同层差异 1 条；核对范围为空另有一条 no_contract_compared 占位，属诊断行
    assert "contract_diff_rows=2" in proc.stdout
    contract_diff = next(row for row in rows[1:] if row[0] == "contract")
    _scope, _month, _owner, contract_id, derived, ledger, diff = contract_diff[:7]
    assert _scope == "contract"
    assert contract_id == str(seed.contract_id)
    assert int(derived) == 0
    assert int(ledger) == AMOUNT_CENTS
    assert int(diff) == AMOUNT_CENTS
