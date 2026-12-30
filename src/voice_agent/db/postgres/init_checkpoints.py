"""Idempotent setup/migration runner for LangGraph PostgreSQL checkpoint tables.

Usage:
    $env:PYTHONPATH = "src"
    .\\.venv\\Scripts\\python.exe -B -m voice_agent.db.postgres.init_checkpoints
"""

from __future__ import annotations

import psycopg

from voice_agent.config import get_settings
from voice_agent.workflow.graph import close_checkpointer, create_checkpointer

CHECKPOINT_TABLES: tuple[str, ...] = (
    "checkpoint_migrations",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
)


def init_checkpoint_tables(postgres_dsn: str | None = None) -> list[str]:
    """Create/upgrade LangGraph checkpoint tables idempotently and return verified table names."""
    dsn = postgres_dsn or get_settings().postgres_dsn
    saver = create_checkpointer(use_postgres=True, postgres_dsn=dsn, auto_setup=True)
    close_checkpointer(saver)

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = 'public'
                  AND tablename = ANY(%s)
                ORDER BY tablename
                """,
                (list(CHECKPOINT_TABLES),),
            )
            return [row[0] for row in cur.fetchall()]


if __name__ == "__main__":
    tables = init_checkpoint_tables()
    print(f"LangGraph PostgreSQL checkpoint tables ready: {tables}")
