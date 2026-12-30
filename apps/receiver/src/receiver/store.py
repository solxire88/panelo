"""Where events go: Postgres in production, memory in tests.

The receiver connects as `ingest_rw`, which can only INSERT. So the insert is a plain
`INSERT ... ON CONFLICT DO NOTHING` with NO conflict target and NO RETURNING (both would need
SELECT); a row count of 0 means the dedupe_key already existed.
"""

import hashlib
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import psycopg2
from psycopg2.extras import Json
from psycopg2.pool import PoolError, ThreadedConnectionPool

from receiver.settings import Settings


class StoreUnavailable(Exception):  # noqa: N818
    """The database cannot be reached or refuses us: answer 503 so the source retries."""


@dataclass(frozen=True)
class NewEvent:
    source_system: str
    source_instance: str
    source_survey_id: str
    source_response_id: str
    source_event_id: str  # the webhook-id header
    event_type: str
    source_event_at: datetime | None
    payload: dict[str, Any]
    payload_sha256: bytes
    http_headers: dict[str, str]
    channel: str = "webhook"
    signature_status: str = "valid"
    batch_id: str | None = None

    @property
    def dedupe_key(self) -> str:
        return f"{self.source_system}:{self.source_instance}:{self.source_event_id}"


@dataclass(frozen=True)
class NewRejection:
    path: str
    reason: str
    body_sha256: bytes | None
    body_bytes: int | None


class Store(Protocol):
    def insert_event(self, event: NewEvent) -> bool:
        """True if stored, False if the dedupe_key already existed."""

    def insert_rejection(self, rejection: NewRejection) -> None: ...

    def start_batch(self, batch_id: str, system: str, instance: str, survey_id: str) -> None: ...

    def finish_batch(self, batch_id: str, received: int, inserted: int) -> None: ...

    def ping(self) -> None:
        """Raise StoreUnavailable when the database cannot be used."""


class MemoryStore:
    """Same contract as PostgresStore, for tests and local experiments."""

    def __init__(self) -> None:
        self.events: dict[str, NewEvent] = {}
        self.rejections: list[NewRejection] = []
        self.available = True
        self.batches: dict[str, tuple[int, int] | None] = {}

    def start_batch(self, batch_id: str, system: str, instance: str, survey_id: str) -> None:
        if not self.available:
            raise StoreUnavailable("memory store switched off")
        self.batches[batch_id] = None

    def finish_batch(self, batch_id: str, received: int, inserted: int) -> None:
        self.batches[batch_id] = (received, inserted)

    def insert_event(self, event: NewEvent) -> bool:
        if not self.available:
            raise StoreUnavailable("memory store switched off")
        if event.dedupe_key in self.events:
            return False
        self.events[event.dedupe_key] = event
        return True

    def insert_rejection(self, rejection: NewRejection) -> None:
        if not self.available:
            raise StoreUnavailable("memory store switched off")
        self.rejections.append(rejection)

    def ping(self) -> None:
        if not self.available:
            raise StoreUnavailable("memory store switched off")


_INSERT_EVENT = """
insert into raw.response_event
  (source_system, source_instance, ingest_channel, source_survey_id, source_response_id,
   source_event_id, event_type, dedupe_key, source_event_at, payload, payload_sha256,
   http_headers, signature_status, batch_id)
values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
on conflict do nothing
"""
_START_BATCH = """
insert into raw.ingest_batch
  (batch_id, source_system, source_instance, source_survey_id, channel, status)
values (%s, %s, %s, %s, 'upload', 'running')
"""
_FINISH_BATCH = """
update raw.ingest_batch
set status = 'succeeded', finished_at = now(), rows_received = %s, rows_inserted = %s
where batch_id = %s
"""
_INSERT_REJECTION = """
insert into meta.ingest_rejection (path, reason, body_sha256, body_bytes) values (%s, %s, %s, %s)
"""


class PostgresStore:
    def __init__(self, settings: Settings, *, set_role: str | None = None) -> None:
        self._settings = settings
        self._set_role = (
            set_role  # tests connect as a superuser and drop to ingest_rw with SET ROLE
        )
        self._pool: ThreadedConnectionPool | None = None
        self._lock = threading.Lock()

    def _password(self) -> str:
        try:
            return Path(self._settings.db_password_file).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise StoreUnavailable(f"cannot read database password file: {error}") from error

    def _get_pool(self) -> ThreadedConnectionPool:
        with self._lock:
            if self._pool is None:
                s = self._settings
                try:
                    self._pool = ThreadedConnectionPool(
                        1,
                        s.pool_max,
                        host=s.db_host,
                        port=s.db_port,
                        dbname=s.db_name,
                        user=s.db_user,
                        password=self._password(),
                        connect_timeout=5,
                        application_name="receiver",
                    )
                except psycopg2.Error as error:
                    raise StoreUnavailable(f"cannot connect: {error.__class__.__name__}") from error
            return self._pool

    def _execute(self, sql: str, params: tuple[Any, ...]) -> int:
        pool = self._get_pool()
        try:
            conn = pool.getconn()
        except PoolError as error:
            raise StoreUnavailable("connection pool exhausted") from error
        broken = False
        try:
            with conn, conn.cursor() as cursor:  # `with conn` commits, or rolls back on error
                if self._set_role:
                    cursor.execute(f"set local role {self._set_role}")
                cursor.execute(sql, params)
                return int(cursor.rowcount)
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as error:
            broken = True
            raise StoreUnavailable(f"database error: {error.__class__.__name__}") from error
        finally:
            pool.putconn(conn, close=broken)

    def insert_event(self, event: NewEvent) -> bool:
        rows = self._execute(
            _INSERT_EVENT,
            (
                event.source_system,
                event.source_instance,
                event.channel,
                event.source_survey_id,
                event.source_response_id,
                event.source_event_id,
                event.event_type,
                event.dedupe_key,
                event.source_event_at,
                Json(event.payload),
                event.payload_sha256,
                Json(event.http_headers),
                event.signature_status,
                event.batch_id,
            ),
        )
        return rows == 1

    def insert_rejection(self, rejection: NewRejection) -> None:
        self._execute(
            _INSERT_REJECTION,
            (rejection.path, rejection.reason, rejection.body_sha256, rejection.body_bytes),
        )

    def start_batch(self, batch_id: str, system: str, instance: str, survey_id: str) -> None:
        self._execute(_START_BATCH, (batch_id, system, instance, survey_id))

    def finish_batch(self, batch_id: str, received: int, inserted: int) -> None:
        self._execute(_FINISH_BATCH, (received, inserted, batch_id))

    def ping(self) -> None:
        pool = self._get_pool()
        try:
            conn = pool.getconn()
        except PoolError as error:
            raise StoreUnavailable("connection pool exhausted") from error
        broken = False
        try:
            with conn, conn.cursor() as cursor:
                cursor.execute("select 1")
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as error:
            broken = True
            raise StoreUnavailable(f"database error: {error.__class__.__name__}") from error
        finally:
            pool.putconn(conn, close=broken)


def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()
