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

CSV_COLUMNS = (
    "period_month",
    "owner_id",
    "derived_amount_cents",
    "ledger_amount_cents",
    "diff_cents",
)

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
    differences: list[dict] = field(default_factory=list)
    duplicate_signed: list[tuple] = field(default_factory=list)
    output_path: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.differences and not self.duplicate_signed


def reconcile(engine: Engine, output_path: Path) -> ReconcileResult:
    result = ReconcileResult(output_path=output_path)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = conn.execute(text(DERIVED_VS_LEDGER_SQL)).all()
        duplicates = conn.execute(text(DUPLICATE_SIGNED_SQL)).all()

    result.groups_compared = len(rows)
    for period_month, owner_id, derived, ledger in rows:
        diff = int(derived) - int(ledger)
        if diff != 0:
            result.differences.append(
                {
                    "period_month": period_month,
                    "owner_id": str(owner_id),
                    "derived_amount_cents": int(derived),
                    "ledger_amount_cents": int(ledger),
                    "diff_cents": diff,
                }
            )
    result.duplicate_signed = [(str(cid), int(count)) for cid, count in duplicates]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in result.differences:
            writer.writerow(row)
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
    print(f"duplicate_signed_contracts={len(result.duplicate_signed)}")
    print(f"diff_csv={result.output_path}")
    for contract_id, count in result.duplicate_signed:
        print(
            f"warning: contract {contract_id} has {count} signed entries",
            file=sys.stderr,
        )
    print("RESULT:", "OK" if result.ok else "DIFF")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
