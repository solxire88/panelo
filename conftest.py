"""Fixtures shared by every test package (receiver unit tests and the contract tests)."""

import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError

from receiver.app import create_app
from receiver.settings import Settings
from receiver.store import MemoryStore

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "tests" / "contract" / "fixtures" / "formbricks"


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir()
    # the recorded fixtures were signed with this (test-only) secret
    (directory / "formbricks_main_webhook_secret").write_text(
        (FIXTURES / "webhook_secret.txt").read_text(encoding="utf-8").strip(), encoding="utf-8"
    )
    return directory


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def make_client(secrets_dir: Path, store: MemoryStore) -> Callable[..., TestClient]:
    def build(*, now: float = 1_795_911_019.0, **overrides: object) -> TestClient:
        settings = Settings(
            sources={"formbricks_main": "formbricks"},
            secrets_dir=secrets_dir,
            **overrides,  # type: ignore[arg-type]
        )
        return TestClient(create_app(settings, store, clock=lambda: now))

    return build


# ---------------------------------------------------------------- database fixtures (marker: db)
# They need a reachable Postgres: `make up` provides one on 127.0.0.1:5432 (CI provides its own).
# Each module migrates a throwaway database, so dev data is never touched. Roles are cluster-wide:
# the migration creates them only if missing and never changes an existing password.

APP_ROLES = ("ingest_rw", "transform_rw", "bi_ro", "privacy_admin", "health_ro")


def admin_url(database: str) -> URL:
    password = os.environ.get("TEST_POSTGRES_PASSWORD")
    if password is None:
        secret = ROOT / "secrets" / "postgres_superuser"
        if not secret.exists():
            pytest.skip(
                "no Postgres superuser password: run `make secrets` or set TEST_POSTGRES_PASSWORD"
            )
        password = secret.read_text(encoding="utf-8").strip()
    return URL.create(
        "postgresql+psycopg2",
        username=os.environ.get("TEST_POSTGRES_USER", "postgres"),
        password=password,
        host=os.environ.get("TEST_POSTGRES_HOST", "127.0.0.1"),
        port=int(os.environ.get("TEST_POSTGRES_PORT", "5432")),
        database=database,
    )


@pytest.fixture(scope="module")
def cluster() -> Iterator[Engine]:
    engine = create_engine(admin_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text("select 1"))
    except OperationalError:
        pytest.skip(
            "Postgres is not reachable (start it with `make up`, or set TEST_POSTGRES_HOST/PORT)"
        )
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def role_secrets(cluster: Engine, tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Point the migration at throwaway password files so no real secret is needed.

    A dev cluster keeps its real role passwords. If the cluster had no such roles, the tests create
    them with throwaway passwords and drop them again afterwards, so a later `make up` creates
    them with the real secrets.
    """
    with cluster.connect() as conn:
        existing = set(
            conn.execute(
                text("select rolname from pg_roles where rolname = any(:r)"), {"r": list(APP_ROLES)}
            ).scalars()
        )
    directory = tmp_path_factory.mktemp("role-secrets")
    patch = pytest.MonkeyPatch()
    for role in APP_ROLES:
        file = directory / f"{role}_password"
        file.write_text(f"test-{uuid.uuid4().hex}", encoding="utf-8")
        patch.setenv(f"{role.upper()}_PASSWORD_FILE", str(file))
    yield
    patch.undo()
    with cluster.connect() as conn:
        for role in APP_ROLES:
            if role not in existing:
                conn.execute(text(f"drop role if exists {role}"))


@pytest.fixture(scope="module")
def throwaway_database(cluster: Engine) -> Callable[[], AbstractContextManager[Engine]]:
    @contextmanager
    def create() -> Iterator[Engine]:
        name = f"test_db_{uuid.uuid4().hex[:12]}"
        with cluster.connect() as conn:
            conn.execute(text(f'create database "{name}"'))
            # like infra/deploy/postgres/init: nothing for PUBLIC, so a missing grant shows up here
            conn.execute(text(f'revoke all on database "{name}" from public'))
        engine = create_engine(admin_url(name))
        try:
            yield engine
        finally:
            engine.dispose()
            with cluster.connect() as conn:
                conn.execute(text(f'drop database "{name}" with (force)'))

    return create


@pytest.fixture(scope="module")
def run_alembic() -> Callable[[Engine, str, str], None]:
    def run(engine: Engine, action: str, revision: str) -> None:
        config = Config(str(ROOT / "db" / "alembic.ini"))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, action)(config, revision)

    return run


@pytest.fixture(scope="module")
def db(
    role_secrets: None,
    throwaway_database: Callable[[], AbstractContextManager[Engine]],
    run_alembic: Callable[[Engine, str, str], None],
) -> Iterator[Engine]:
    """A freshly migrated throwaway database (superuser connection)."""
    with throwaway_database() as engine:
        run_alembic(engine, "upgrade", "head")
        yield engine


@pytest.fixture
def fresh_db(
    role_secrets: None,
    throwaway_database: Callable[[], AbstractContextManager[Engine]],
    run_alembic: Callable[[Engine, str, str], None],
) -> Iterator[Engine]:
    """A migrated database of its own, so a test does not see the other tests' data."""
    with throwaway_database() as engine:
        run_alembic(engine, "upgrade", "head")
        yield engine
