#!/usr/bin/env python3
"""Recompute signed revenue per month and per owner, compare with the ledger.

Reads only: the whole comparison runs inside a READ ONLY transaction, so the
script cannot repair or rewrite history even by accident.

Exit codes: 0 = no difference, 1 = differences or duplicate signed rows,
2 = usage or connection error.
"""
from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import ConfigError, database_url, engine_options, schema_name  # noqa: E402

# 差异 CSV 是「两段式」：每行都有 scope 列说明这段是哪一种检查，
# 未知的 scope 视为脚本 bug（见 read_diff_csv 的调用方），不会被静默忽略。
SCOPE_MONTH = "month"
SCOPE_CONTRACT = "contract"
CSV_COLUMNS = (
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
)
SCOPE_CONTRACT_ROW = "contract_row"

DERIVED_VS_LEDGER_SQL = """
WITH signed_rows AS (
    SELECT to_char(signed_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM') AS period_month,
           owner_id,
           SUM(first_year_amount_cents) AS amount_cents
    FROM contracts
    WHERE status IN ('signed', 'voided')
    GROUP BY 1, 2
),
reversal_rows AS (
    SELECT to_char(voided_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM') AS period_month,
           owner_id,
           -SUM(first_year_amount_cents) AS amount_cents
    FROM contracts
    WHERE status = 'voided' AND voided_at IS NOT NULL
    GROUP BY 1, 2
),
derived AS (
    SELECT period_month, owner_id, SUM(amount_cents) AS amount_cents
    FROM (SELECT * FROM signed_rows UNION ALL SELECT * FROM reversal_rows) parts
    GROUP BY 1, 2
),
ledger AS (
    SELECT period_month, owner_id, SUM(amount_cents) AS amount_cents
    FROM sales_performance_entries
    GROUP BY 1, 2
)
SELECT COALESCE(d.period_month, l.period_month) AS period_month,
       COALESCE(d.owner_id, l.owner_id) AS owner_id,
       COALESCE(d.amount_cents, 0) AS derived_amount_cents,
       COALESCE(l.amount_cents, 0) AS ledger_amount_cents
FROM derived d
FULL OUTER JOIN ledger l
  ON d.period_month = l.period_month AND d.owner_id = l.owner_id
ORDER BY 1, 2
"""

# 合同层：把流水的每合同汇总与合同的应有状态并列出来（全集），
# 判定留到 Python 里做，不平衡时才能把原因写进 stderr 与 CSV。
CONTRACT_BALANCE_SQL = """
WITH ledger AS (
    SELECT contract_id,
           min(contract_id::text) AS ledger_contract_id,
           SUM(CASE WHEN entry_type = 'signed' THEN 1 ELSE 0 END) AS signed_rows,
           SUM(CASE WHEN entry_type = 'reversal' THEN 1 ELSE 0 END) AS reversal_rows,
           SUM(amount_cents) AS net_cents
    FROM sales_performance_entries
    GROUP BY contract_id
),
contracts_out AS (
    SELECT c.id AS contract_id,
           c.status,
           c.first_year_amount_cents,
           CASE WHEN c.voided_at IS NOT NULL
                THEN to_char(c.voided_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM')
                ELSE '' END AS voided_month,
           CASE WHEN c.voided_at IS NOT NULL THEN 1 ELSE 0 END AS expected_reversal
    FROM contracts c
    WHERE c.status IN ('signed', 'voided')
)
SELECT COALESCE(k.contract_id, c.contract_id) AS contract_id,
       k.ledger_contract_id,
       c.status,
       COALESCE(k.signed_rows, 0) AS signed_rows,
       COALESCE(k.reversal_rows, 0) AS reversal_rows,
       COALESCE(k.net_cents, 0) AS net_cents,
       COALESCE(c.expected_reversal, 0) AS expected_reversal,
       COALESCE(c.first_year_amount_cents, 0) AS amount_cents,
       COALESCE(c.voided_month, '') AS voided_month
FROM ledger k
FULL OUTER JOIN contracts_out c ON k.contract_id = c.contract_id
ORDER BY 1
"""

PER_CONTRACT_SQL = """
WITH ledger AS (
    SELECT s.contract_id,
           s.owner_id,
           s.amount_cents AS signed_cents,
           COALESCE(r.reversal_cents, 0) AS reversal_cents,
           s.amount_cents + COALESCE(r.reversal_cents, 0) AS net_cents
    FROM sales_performance_entries s
    LEFT JOIN (
        SELECT contract_id, SUM(amount_cents) AS reversal_cents
        FROM sales_performance_entries
        WHERE entry_type = 'reversal'
        GROUP BY contract_id
    ) r ON r.contract_id = s.contract_id
    WHERE s.entry_type = 'signed'
)
SELECT l.contract_id,
       l.owner_id,
       l.signed_cents,
       l.reversal_cents,
       l.net_cents,
       CASE WHEN c.status = 'voided' AND c.voided_at IS NOT NULL
            THEN COALESCE(to_char(c.voided_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM'), '')
            ELSE '' END AS voided_month
FROM ledger l
JOIN contracts c ON c.id = l.contract_id
ORDER BY 1
"""

DUPLICATE_SIGNED_SQL = """
SELECT contract_id, COUNT(*) AS signed_rows
FROM sales_performance_entries
WHERE entry_type = 'signed'
GROUP BY contract_id
HAVING COUNT(*) > 1
ORDER BY 2 DESC, 1
"""


@dataclass
class ReconcileResult:
    groups_compared: int = 0
    contracts_compared: int = 0
    contracts_unbalanced: int = 0
    contracts_checked: int = 0
    differences: list[dict] = field(default_factory=list)
    contract_differences: list[dict] = field(default_factory=list)
    contract_rows: list[dict] = field(default_factory=list)
    duplicate_signed: list[tuple] = field(default_factory=list)
    per_contract_rows: list[dict] = field(default_factory=list)
    output_path: Path | None = None

    @property
    def ok(self) -> bool:
        return (
            not self.differences
            and not self.contract_differences
            and not self.duplicate_signed
        )


def _contract_reason(signed_rows, reversal_rows, expected_reversal, net_ok) -> str:
    """一句话说明这个合同为什么不平衡，便于运维直接定位。"""
    if int(signed_rows) != 1:
        return "signed_rows_must_be_1"
    if int(reversal_rows) != int(expected_reversal):
        return "reversal_rows_must_match_voided"
    if not net_ok:
        return "net_amount_not_zero_for_voided_contract" if int(expected_reversal) else "net_amount_not_equal_first_year"
    return ""


def reconcile(engine: Engine, output_path: Path) -> ReconcileResult:
    result = ReconcileResult(output_path=output_path)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = conn.execute(text(DERIVED_VS_LEDGER_SQL)).all()
        contract_rows = conn.execute(text(CONTRACT_BALANCE_SQL)).all()
        per_contract = conn.execute(text(PER_CONTRACT_SQL)).all()
        duplicates = conn.execute(text(DUPLICATE_SIGNED_SQL)).all()

    result.groups_compared = len(rows)
    for period_month, owner_id, derived, ledger in rows:
        diff = int(derived) - int(ledger)
        if diff != 0:
            result.differences.append(
                {
                    "scope": SCOPE_MONTH,
                    "period_month": period_month,
                    "owner_id": str(owner_id),
                    "contract_id": "",
                    "derived_amount_cents": int(derived),
                    "ledger_amount_cents": int(ledger),
                    "diff_cents": diff,
                }
            )
    for (
        contract_id,
        ledger_contract_id,
        status,
        signed_rows,
        reversal_rows,
        net_cents,
        expected_reversal,
        amount_cents,
        voided_month,
    ) in contract_rows:
        signed_cents = int(net_cents) if int(expected_reversal) == 0 else None
        reversal_cents = -int(net_cents) if int(expected_reversal) == 1 else 0
        if signed_cents is None:
            # 作废合同：净额为 0 才算平，不是「净额 = 首年金额」
            signed_cents = int(amount_cents)
            net_ok = int(net_cents) == 0
            expected_net = 0
        else:
            net_ok = int(net_cents) == int(amount_cents)
            expected_net = int(amount_cents)
        row_ok = (
            int(signed_rows) == 1
            and int(reversal_rows) == int(expected_reversal)
            and net_ok
        )
        entry = {
            "scope": SCOPE_CONTRACT,
            "period_month": voided_month,
            "owner_id": "",
            "contract_id": str(contract_id),
            "derived_amount_cents": expected_net,
            "ledger_amount_cents": int(net_cents),
            "diff_cents": int(net_cents) - expected_net,
            "signed_cents": signed_cents,
            "reversal_cents": reversal_cents,
            "voided_month": voided_month or "",
            # 定位用，不写进 CSV
            "_status": status,
            "_signed_rows": int(signed_rows),
            "_reversal_rows": int(reversal_rows),
            "_expected_reversal": int(expected_reversal),
            "_ok": row_ok,
            "_ledger_contract_id": None if ledger_contract_id is None else str(ledger_contract_id),
        }
        if row_ok:
            result.contract_rows.append(entry)
        else:
            entry["_reason"] = _contract_reason(
                signed_rows, reversal_rows, expected_reversal, net_ok
            )
            result.contract_differences.append(entry)
    result.contracts_compared = len(contract_rows)
    result.contracts_checked = len(contract_rows)
    for (
        contract_id,
        owner_id,
        signed_cents,
        reversal_cents,
        net_cents,
        voided_month,
    ) in per_contract:
        result.per_contract_rows.append(
            {
                "scope": SCOPE_CONTRACT_ROW,
                "period_month": "",
                "owner_id": str(owner_id),
                "contract_id": str(contract_id),
                "derived_amount_cents": "",
                "ledger_amount_cents": int(net_cents),
                "diff_cents": "",
                "signed_cents": int(signed_cents),
                "reversal_cents": int(reversal_cents),
                "voided_month": voided_month,
            }
        )
    result.duplicate_signed = [(str(cid), int(count)) for cid, count in duplicates]
    result.contracts_unbalanced = len(result.contract_differences)
    if result.contracts_compared == 0:
        # 合同层一条都没比到：查询或数据断了，不能当「无差异」放过。
        # 这条是「核对没跑成」，不是某个合同不平衡，所以不计入 contracts_unbalanced。
        result.contract_differences.append(
            {"scope": SCOPE_CONTRACT, "contract_id": "", "_reason": "no_contract_compared"}
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        # 先写差异段（month / contract），再写每合同审计段（contract_row）
        rows_out = (
            result.differences
            + result.contract_differences
            + result.contract_rows
            + result.per_contract_rows
        )
        for row in rows_out:
            writer.writerow({key: row.get(key, "") for key in CSV_COLUMNS})
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="diff.csv", help="difference CSV path")
    parser.add_argument(
        "--schema",
        default=None,
        help="database schema holding the tables (defaults to PERF_SCHEMA)",
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="SQLAlchemy URL (defaults to the DATABASE_URL environment variable)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        url = args.dsn or database_url()
        schema = args.schema or schema_name()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    engine = create_engine(url, connect_args=engine_options(schema), future=True)
    try:
        result = reconcile(engine, Path(args.out))
    except Exception as exc:  # noqa: BLE001 - reported as a usage failure
        print(f"error: reconciliation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()

    print(f"groups_compared={result.groups_compared}")
    print(f"diff_rows={len(result.differences)}")
    print(f"contracts_compared={result.contracts_compared}")
    print(f"contracts_checked={result.contracts_checked}")
    print(f"contract_diff_rows={len(result.contract_differences)}")
    print(f"contracts_unbalanced={result.contracts_unbalanced}")
    print(f"per_contract_rows={len(result.per_contract_rows)}")
    print(f"duplicate_signed_contracts={len(result.duplicate_signed)}")
    print(f"diff_csv={result.output_path}")
    for entry in result.contract_differences:
        print(
            f"contract {entry.get('contract_id') or '-'}: {entry.get('_reason', '')}",
            file=sys.stderr,
        )
    for contract_id, count in result.duplicate_signed:
        print(
            f"warning: contract {contract_id} has {count} signed entries",
            file=sys.stderr,
        )
    print("RESULT:", "OK" if result.ok else "DIFF")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
