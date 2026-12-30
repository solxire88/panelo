"""Alembic environment. Migrations are raw SQL and run as the Postgres superuser (an operator tool).

Connection settings come from the environment, never from a file in git:
DB_HOST (postgres), DB_PORT (5432), DB_NAME (warehouse), DB_USER (postgres), and the password
from the file named by DB_PASSWORD_FILE (default /run/secrets/postgres_superuser).
Tests pass an open connection through ``config.attributes["connection"]`` instead.
"""

import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

config = context.config


def _url() -> URL:
    password_file = os.environ.get("DB_PASSWORD_FILE", "/run/secrets/postgres_superuser")
    return URL.create(
        "postgresql+psycopg2",
        username=os.environ.get("DB_USER", "postgres"),
        password=Path(password_file).read_text(encoding="utf-8").strip(),
        host=os.environ.get("DB_HOST", "postgres"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=os.environ.get("DB_NAME", "warehouse"),
    )


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(_url(), poolclass=NullPool)
    with engine.connect() as conn:
        context.configure(connection=conn)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline mode is not supported: migrations read role passwords at run time.")
run_migrations_online()
