import base64

import pytest

from receiver.ratelimit import RateLimiter
from receiver.verify import Rejected, expected_signature, verify_standard_webhooks

SECRET = "whsec_" + base64.b64encode(b"verify-secret-verify-secret-0001").decode()


def headers_for(body: bytes, ts: int = 1000, wid: str = "id1") -> dict[str, str]:
    return {
        "webhook-id": wid,
        "webhook-timestamp": str(ts),
        "webhook-signature": "v1," + expected_signature(SECRET, wid, str(ts), body),
    }


def test_valid_request_returns_the_webhook_id() -> None:
    body = b'{"a":1}'
    assert (
        verify_standard_webhooks(SECRET, headers_for(body), body, now=1000, tolerance_seconds=300)
        == "id1"
    )


def test_signature_covers_the_body_byte_for_byte() -> None:
    body = b'{"a":1}'
    with pytest.raises(Rejected) as error:
        verify_standard_webhooks(
            SECRET, headers_for(body), b'{"a":1} ', now=1000, tolerance_seconds=300
        )
    assert (error.value.status, error.value.reason) == (401, "bad_signature")


@pytest.mark.parametrize("missing", ["webhook-id", "webhook-timestamp", "webhook-signature"])
def test_each_missing_header_is_rejected(missing: str) -> None:
    headers = headers_for(b"x")
    del headers[missing]
    with pytest.raises(Rejected) as error:
        verify_standard_webhooks(SECRET, headers, b"x", now=1000, tolerance_seconds=300)
    assert error.value.reason == "missing_signature_headers"


def test_tolerance_is_inclusive_of_the_limit() -> None:
    body = b"x"
    verify_standard_webhooks(SECRET, headers_for(body), body, now=1300, tolerance_seconds=300)
    with pytest.raises(Rejected):
        verify_standard_webhooks(SECRET, headers_for(body), body, now=1301, tolerance_seconds=300)


def test_malformed_secret_raises_value_error_not_a_verdict() -> None:
    with pytest.raises(ValueError, match="not whsec"):
        expected_signature("whsec_***", "id", "1", b"x")


def test_rate_limiter_refills_over_time() -> None:
    now = [0.0]
    limiter = RateLimiter(2.0, clock=lambda: now[0])
    assert [limiter.allow("a") for _ in range(3)] == [True, True, False]
    assert limiter.allow("b")  # separate bucket
    now[0] += 0.5  # one token back at 2/s
    assert limiter.allow("a")
    assert not limiter.allow("a")


def test_rate_limiter_zero_means_unlimited() -> None:
    limiter = RateLimiter(0)
    assert all(limiter.allow("a") for _ in range(1000))
