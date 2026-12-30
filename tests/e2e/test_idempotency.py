"""Task 9: no loss and no double count, across duplicates and a receiver crash.

A real receiver process and a real Postgres. The generator sends 1,000 distinct events plus 15%
repeats (1,150 deliveries) with retries on. A third of the way through, the receiver is killed with
SIGKILL (a crash, not a clean stop) and started again. At the end `raw.response_event` must hold
exactly the 1,000 expected dedupe keys: nothing lost to the outage, nothing counted twice.
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.db

HERE = Path(__file__).resolve().parent
RESPONSES = 250  # 4 events each = 1,000 distinct events
DUPLICATES = 0.15


def free_port() -> int:
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Receiver:
    def __init__(self, port: int, env: dict[str, str]) -> None:
        self.port = port
        self.env = env
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self.process = subprocess.Popen(  # noqa: S603 (our own interpreter and script)
            [sys.executable, str(HERE / "receiver_server.py"), str(self.port)],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.wait_until_healthy()

    def wait_until_healthy(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=1):
                    return
            except OSError:
                time.sleep(0.2)
        raise TimeoutError("receiver did not become healthy")

    def kill(self) -> None:
        assert self.process is not None
        self.process.send_signal(
            signal.SIGKILL
        )  # a crash: no graceful shutdown, in-flight work lost
        self.process.wait(timeout=10)

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)


@pytest.fixture
def receiver(db: Engine, secrets_dir: Path, tmp_path: Path) -> Iterator[Receiver]:
    password_file = tmp_path / "pg_password"
    password_file.write_text(db.url.password or "", encoding="utf-8")
    env = {
        **os.environ,
        "RECEIVER_SOURCES": "formbricks_main=formbricks",
        "SECRETS_DIR": str(secrets_dir),
        "DB_HOST": db.url.host or "127.0.0.1",
        "DB_PORT": str(db.url.port or 5432),
        "DB_NAME": db.url.database or "",
        "DB_USER": db.url.username or "postgres",
        "INGEST_RW_PASSWORD_FILE": str(password_file),
        "RATE_LIMIT_PER_SECOND": "0",  # the generator here is faster than the production limit
    }
    server = Receiver(free_port(), env)
    server.start()
    yield server
    server.stop()


def scalar(db: Engine, sql: str) -> int:
    with db.connect() as conn:
        return int(conn.execute(text(sql)).scalar() or 0)


def test_no_loss_no_dupes_across_duplicates_and_a_receiver_crash(
    db: Engine, receiver: Receiver, secrets_dir: Path, tmp_path: Path
) -> None:
    truth_file = tmp_path / "truth.jsonl"
    generator = subprocess.Popen(  # noqa: S603
        [
            sys.executable, "-m", "generator",
            "--count", str(RESPONSES),
            "--seed", "9",
            "--duplicates", str(DUPLICATES),
            "--rate", "150",
            "--retries", "15",
            "--secret-file", str(secrets_dir / "formbricks_main_webhook_secret"),
            "--url", f"http://127.0.0.1:{receiver.port}/hooks/formbricks_main",
            "--truth", str(truth_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )  # fmt: skip

    # let about a third of the distinct events land, then crash the receiver and bring it back
    deadline = time.monotonic() + 60
    while scalar(db, "select count(*) from raw.response_event") < 330:
        assert generator.poll() is None, "generator ended before the crash point"
        assert time.monotonic() < deadline, "generator never reached the crash point"
        time.sleep(0.05)
    landed_before_crash = scalar(db, "select count(*) from raw.response_event")
    receiver.kill()
    time.sleep(0.7)  # a real outage: requests sent now are refused
    receiver.start()

    stdout, stderr = generator.communicate(timeout=120)
    assert generator.returncode == 0, stderr

    truth = [json.loads(line) for line in truth_file.read_text(encoding="utf-8").splitlines()]
    expected = {f"formbricks:formbricks_main:{i}" for line in truth for i in line["event_ids"]}
    assert len(expected) == RESPONSES * 4

    with db.connect() as conn:
        stored = [row[0] for row in conn.execute(text("select dedupe_key from raw.response_event"))]
    assert len(stored) == len(set(stored)), "a dedupe_key is stored twice"
    assert set(stored) == expected, (
        f"lost {len(expected - set(stored))}, unexpected {len(set(stored) - expected)}"
    )

    print("generator summary:", stdout.strip(), f"| landed before crash: {landed_before_crash}")
    summary = dict(re.findall(r"(\w+)=(\d+)", stdout))
    assert int(summary["distinct_events"]) == 1000
    assert int(summary["deliveries"]) == 1150
    assert int(summary["failed"]) == 0
    assert int(summary["answered_duplicate"]) >= 150  # every planned repeat was recognised
    assert int(summary["retries"]) >= 1, "the outage was never observed: the test proved nothing"
    assert landed_before_crash < 1000, "everything landed before the crash: the test proved nothing"
    assert scalar(db, "select count(*) from meta.ingest_rejection") == 0
