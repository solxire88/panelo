"""Database connection from the environment. No password is ever in a variable: only a file path."""

import os
from collections.abc import Mapping
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine
from sqlalchemy.pool import NullPool


def engine_from_env(env: Mapping[str, str] | None = None) -> Engine:
    """Connect as DB_USER (default transform_rw) with the password read from DB_PASSWORD_FILE."""
    env = os.environ if env is None else env
    user = env.get("DB_USER", "transform_rw")
    password_file = env.get("DB_PASSWORD_FILE", f"/run/secrets/{user}_password")
    url = URL.create(
        "postgresql+psycopg2",
        username=user,
        password=Path(password_file).read_text(encoding="utf-8").strip(),
        host=env.get("DB_HOST", "127.0.0.1"),
        port=int(env.get("DB_PORT", "5432")),
        database=env.get("DB_NAME", "warehouse"),
    )
    return create_engine(url, poolclass=NullPool)
