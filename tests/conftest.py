from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_SCHEMA = os.environ.get("PERF_TEST_SCHEMA", "sales2464_test")


def _alembic_config(schema: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    os.environ["PERF_SCHEMA"] = schema
    return cfg


def reset_schema(url: str, schema: str) -> None:
    engine = create_engine(url, future=True)
    try:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    finally:
        engine.dispose()


def upgrade_schema(url: str, schema: str) -> None:
    command.upgrade(_alembic_config(schema), "head")


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        pytest.exit(
            "DATABASE_URL must point at a PostgreSQL 16 instance; "
            "the ledger relies on real triggers and unique constraints",
            returncode=2,
        )
    if not url.startswith("postgresql"):
        pytest.exit("DATABASE_URL must be a PostgreSQL URL", returncode=2)
    return url


@pytest.fixture()
def schema(database_url: str) -> str:
    reset_schema(database_url, TEST_SCHEMA)
    upgrade_schema(database_url, TEST_SCHEMA)
    yield TEST_SCHEMA


@pytest.fixture()
def engine(database_url: str, schema: str) -> Engine:
    eng = create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema},public"},
        future=True,
    )
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def session(engine: Engine) -> Session:
    with Session(engine) as sess:
        yield sess
