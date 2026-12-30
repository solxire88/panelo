"""Sign and POST events. Standard library only."""

import http.client
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from generator.payload import Event
from generator.signing import sign


@dataclass(frozen=True)
class SignedRequest:
    headers: dict[str, str]
    body: str


def signed_request(event: Event, secret: str, *, now: float | None = None) -> SignedRequest:
    timestamp = str(int(time.time() if now is None else now))
    return SignedRequest(
        headers={
            "content-type": "application/json",
            "webhook-id": event.webhook_id,
            "webhook-timestamp": timestamp,
            "webhook-signature": sign(secret, event.webhook_id, timestamp, event.body),
        },
        body=event.body,
    )


@dataclass(frozen=True)
class Delivery:
    status: int  # HTTP status, 0 when the server cannot be reached
    body: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def retryable(self) -> bool:
        """Network errors, rate limiting and server errors are worth retrying; other 4xx are not."""
        return self.status == 0 or self.status == 429 or self.status >= 500

    @property
    def was_duplicate(self) -> bool:
        return self.ok and '"duplicate"' in self.body


def post(url: str, request: SignedRequest, *, timeout: float = 10.0) -> Delivery:
    http_request = urllib.request.Request(  # noqa: S310 (URL comes from the operator)
        url, data=request.body.encode(), headers=request.headers, method="POST"
    )
    try:
        with urllib.request.urlopen(http_request, timeout=timeout) as response:  # noqa: S310
            return Delivery(int(response.status), response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        return Delivery(error.code, error.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
        # HTTPException: the server died halfway through its answer (IncompleteRead)
        return Delivery(0)


def deliver(
    url: str,
    event: Event,
    secret: str,
    *,
    retries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[Delivery, int]:
    """POST one event, signing it afresh on every attempt (a retry carries a new timestamp, the same
    webhook-id). Returns the last delivery and the number of retries it took."""
    attempt = 0
    while True:
        result = post(url, signed_request(event, secret))
        if result.ok or not result.retryable or attempt >= retries:
            return result, attempt
        sleep(min(0.2 * 2**attempt, 2.0))
        attempt += 1


def read_secret(path: str) -> str:
    return Path(path).read_text(encoding="utf-8").strip()


def pace(events_per_second: float) -> Iterator[None]:
    """Yield once per event, sleeping to hold the average rate. Rate 0 means no pause."""
    interval = 1.0 / events_per_second if events_per_second > 0 else 0.0
    next_at = time.monotonic()
    while True:
        delay = next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        next_at = max(next_at, time.monotonic()) + interval
        yield
