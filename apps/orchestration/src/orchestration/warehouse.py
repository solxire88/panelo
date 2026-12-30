"""The warehouse connection as a Dagster resource. The password comes from a file, not config."""

from pathlib import Path

import dagster as dg
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine
from sqlalchemy.pool import NullPool


class Warehouse(dg.ConfigurableResource):  # type: ignore[type-arg]
    host: str = "postgres"
    port: int = 5432
    dbname: str = "warehouse"
    user: str = "transform_rw"
    password_file: str = "/run/secrets/transform_rw_password"  # noqa: S105 (a path, not a secret)
    role: str = ""  # tests log in as an operator and SET ROLE; production leaves this empty

    def engine(self) -> Engine:
        url = URL.create(
            "postgresql+psycopg2",
            username=self.user,
            password=Path(self.password_file).read_text(encoding="utf-8").strip(),
            host=self.host,
            port=self.port,
            database=self.dbname,
        )
        options = {"options": f"-c role={self.role}"} if self.role else {}
        return create_engine(url, poolclass=NullPool, connect_args=options)
