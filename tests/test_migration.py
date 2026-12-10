import pytest
from alembic import command
from sqlalchemy import create_engine, text

from tests.conftest import _alembic_config, reset_schema, upgrade_schema

MIGRATION_SCHEMA = "sales2464_migration"


def _scalar(database_url: str, schema: str, sql: str, params=None):
    engine = create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema},public"},
        future=True,
    )
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql), params or {}).scalars().all()
    finally:
        engine.dispose()


def test_upgrade_creates_tables_and_triggers(database_url):
    reset_schema(database_url, MIGRATION_SCHEMA)
    upgrade_schema(database_url, MIGRATION_SCHEMA)

    tables = set(
        _scalar(
            database_url,
            MIGRATION_SCHEMA,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = :s",
            {"s": MIGRATION_SCHEMA},
        )
    )
    assert {"leads", "contracts", "sales_performance_entries"} <= tables

    triggers = set(
        _scalar(
            database_url,
            MIGRATION_SCHEMA,
            "SELECT tgname FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND NOT t.tgisinternal",
            {"s": MIGRATION_SCHEMA},
        )
    )
    assert {
        "trg_perf_entries_immutable",
        "trg_perf_entries_immutable_statement",
        "trg_perf_entries_immutable_truncate",
        "trg_perf_entries_period_month",
    } <= triggers


def test_downgrade_drops_triggers_before_the_table_and_can_be_re_applied(database_url):
    reset_schema(database_url, MIGRATION_SCHEMA)
    upgrade_schema(database_url, MIGRATION_SCHEMA)

    command.downgrade(_alembic_config(MIGRATION_SCHEMA), "base")

    tables = set(
        _scalar(
            database_url,
            MIGRATION_SCHEMA,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = :s",
            {"s": MIGRATION_SCHEMA},
        )
    )
    assert "sales_performance_entries" not in tables
    assert "contracts" not in tables

    functions = set(
        _scalar(
            database_url,
            MIGRATION_SCHEMA,
            "SELECT p.proname FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :s",
            {"s": MIGRATION_SCHEMA},
        )
    )
    assert "perf_entries_reject_mutation" not in functions
    assert "perf_entries_guard_period_month" not in functions

    upgrade_schema(database_url, MIGRATION_SCHEMA)
    tables = set(
        _scalar(
            database_url,
            MIGRATION_SCHEMA,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = :s",
            {"s": MIGRATION_SCHEMA},
        )
    )
    assert "sales_performance_entries" in tables
