"""Postgres access: a small connection pool and numbered SQL migrations."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from twiggy.core.config import Settings

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_MIGRATION_LOCK_ID = 7_294_118_001


class Database:
    """Hands out pooled connections. Rows come back as dicts."""

    def __init__(self, conninfo: str, *, max_size: int = 10, embedded_server: Any = None) -> None:
        # Keep a reference so an embedded server lives as long as the pool does.
        self._embedded_server = embedded_server
        self._pool = ConnectionPool(
            conninfo,
            min_size=1,
            max_size=max_size,
            # prepare_threshold=None: no server-side prepared statements, so the
            # service also works through a hosted connection pooler.
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
            # Hosted free databases drop idle connections: recycle them proactively
            # in the background instead of adding a blocking ping to every request.
            max_idle=120,
            max_lifetime=600,
            open=True,
        )
        self._pool.wait(timeout=60)

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        """One transaction: committed on success, rolled back if the block raises."""
        with self._pool.connection() as conn:
            yield conn

    def close(self) -> None:
        self._pool.close()


def open_database(settings: Settings) -> Database:
    if settings.database_url:
        return Database(settings.database_url, max_size=settings.db_pool_max)
    if settings.is_production:
        raise RuntimeError(
            "DATABASE_URL is not set. In production the service needs a hosted Postgres "
            "connection string; it will not start a local database.")
    try:
        import pixeltable_pgserver
    except ImportError as exc:
        raise RuntimeError(
            "DATABASE_URL is not set and the embedded development database is not "
            "installed. Set DATABASE_URL, or run: pip install -r requirements-dev.txt"
        ) from exc
    settings.pg_data_dir.parent.mkdir(parents=True, exist_ok=True)
    server = pixeltable_pgserver.get_server(settings.pg_data_dir, cleanup_mode="stop")
    return Database(server.get_uri(), embedded_server=server)


def migrate(db: Database) -> list[str]:
    """Apply every migration file not applied yet, in name order. Returns what ran."""
    applied: list[str] = []
    with db.connection() as conn:
        # Two instances starting together must not run the same file twice.
        conn.execute("select pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK_ID,))
        conn.execute(
            "create table if not exists schema_migrations ("
            "version text primary key, applied_at timestamptz not null default now())"
        )
        done = {row["version"] for row in conn.execute("select version from schema_migrations")}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.stem in done:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations (version) values (%s)", (path.stem,))
            applied.append(path.stem)
    return applied
