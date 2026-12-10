from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.config import database_url, engine_options, schema_name


def build_engine(url: str | None = None, schema: str | None = None) -> Engine:
    """Engine bound to one schema via search_path; never a hard-coded address."""
    return create_engine(
        url or database_url(),
        connect_args=engine_options(schema or schema_name()),
        pool_pre_ping=True,
        future=True,
    )
