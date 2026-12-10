import os

DEFAULT_SCHEMA = "public"


class ConfigError(RuntimeError):
    """Raised when a required connection setting is absent."""


def database_url() -> str:
    """Return the SQLAlchemy URL from the environment.

    The URL is never stored in the repository, never logged and never echoed by
    the CLI tools; it only lives in the process environment.
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise ConfigError(
            "DATABASE_URL is not set; export it in the shell before running "
            "migrations, tests or the reconcile script"
        )
    return url


def schema_name() -> str:
    """Schema that holds the tables; isolated per environment, default public."""
    return os.environ.get("PERF_SCHEMA", DEFAULT_SCHEMA).strip() or DEFAULT_SCHEMA


def engine_options(schema: str) -> dict:
    """libpq options pinning search_path so no shared schema is touched."""
    return {"options": f"-csearch_path={schema},public"}
