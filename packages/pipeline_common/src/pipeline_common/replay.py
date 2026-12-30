"""Replay (brief 3.7, SC4): rebuild every dbt-owned table from `raw` and check it comes out identical.

The order of rows in a table does not matter; its columns, their order and every value do.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

DBT_SCHEMAS = ("staging", "intermediate", "core", "marts", "quarantine")


@dataclass(frozen=True)
class TableState:
    row_count: int
    checksum: str


def checksums(conn: Connection) -> dict[tuple[str, str], TableState]:
    relations = conn.execute(
        text(
            "select table_schema, table_name from information_schema.tables "
            "where table_schema = any(:schemas) order by 1, 2"
        ),
        {"schemas": list(DBT_SCHEMAS)},
    ).all()
    found: dict[tuple[str, str], TableState] = {}
    quote = conn.dialect.identifier_preparer.quote_identifier
    for schema, table in relations:
        row = conn.execute(
            text(
                "select count(*), "  # noqa: S608 (identifiers from the catalogue, quoted)
                "coalesce(md5(string_agg(md5(t::text), '' order by md5(t::text))), '') "
                f"from {quote(schema)}.{quote(table)} as t"
            )
        ).one()
        found[(schema, table)] = TableState(row[0], row[1])
    return found


def _store(conn: Connection, state: dict[tuple[str, str], TableState]) -> None:
    build = str(uuid.uuid4())
    for (schema, table), table_state in state.items():
        conn.execute(
            text(
                "insert into meta.table_checksum (build_id, schema_name, table_name, row_count, checksum) "
                "values (:b, :s, :t, :n, :c)"
            ),
            {
                "b": build,
                "s": schema,
                "t": table,
                "n": table_state.row_count,
                "c": table_state.checksum,
            },
        )


def replay(engine: Engine, full_refresh: Callable[[], None]) -> list[str]:
    """Record the current tables, rebuild them all, record again. Returns one line per table that differs."""
    with engine.begin() as conn:
        before = checksums(conn)
        _store(conn, before)
    full_refresh()
    with engine.begin() as conn:
        after = checksums(conn)
        _store(conn, after)
    differences = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old != new:
            differences.append(
                f"{key[0]}.{key[1]}: {old.row_count if old else 'missing'} rows before, "
                f"{new.row_count if new else 'missing'} after"
                + (
                    ", same count but different content"
                    if old and new and old.row_count == new.row_count
                    else ""
                )
            )
    return differences
