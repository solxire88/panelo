"""Pseudonymization: a stable keyed hash of an identity value, so people can be counted and linked across
responses without the identifier ever reaching an analysis table.

    respondent_key = hex( HMAC-SHA256( key, "respondent:" + normalized identity value ) )

The key is a 32-byte secret in a file (never an environment variable, a config value or a log line); its
version and a short fingerprint (never the key) are recorded in privacy.hmac_key_registry. The "respondent:"
prefix separates this use of the key from any other, and is also what erasure intake computes later, so a
request for a panelist id finds exactly the keys that id produced.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass, field
from pathlib import Path

HEX_KEY = re.compile(r"^[0-9a-fA-F]{64}$")
IDENTITY_PREFIX = "respondent:"
ANONYMOUS_PREFIX = "anonymous:"


class KeyProblem(Exception):  # noqa: N818 (a problem report, not an Error subclass by name)
    """The pseudonymization key is missing, malformed, or not the key the registry knows."""


@dataclass(frozen=True)
class HmacKey:
    version: int
    secret: bytes = field(repr=False)  # never printed: not in repr, logs or tracebacks

    @property
    def fingerprint(self) -> str:
        """First 8 hex characters of sha256(key): enough to notice a different key, useless to attack."""
        return hashlib.sha256(self.secret).hexdigest()[:8]

    def __repr__(self) -> str:
        return f"HmacKey(version={self.version}, fingerprint={self.fingerprint})"


def load_hmac_key(path: str | Path, version: int = 1) -> HmacKey:
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise KeyProblem(
            f"cannot read the pseudonymization key file: {error.__class__.__name__}"
        ) from None
    if not HEX_KEY.match(text):
        raise KeyProblem("the pseudonymization key must be 64 hex characters (32 random bytes)")
    return HmacKey(version=version, secret=bytes.fromhex(text))


def normalize(value: str, kind: str = "trim_lower") -> str:
    """Make equal identities compare equal: the same person typed the same id with different spacing."""
    text = value.strip()
    if kind == "none":
        return text
    if kind in ("trim_lower", "email"):
        return text.lower()
    if kind == "phone_e164":
        digits = re.sub(r"\D", "", text)
        return "+" + digits if digits else ""
    raise ValueError(f"unknown normalization {kind!r}")


def _mac(key: HmacKey, message: str) -> str:
    return hmac.new(key.secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


def respondent_key(key: HmacKey, identity_value: str, *, normalization: str = "trim_lower") -> str:
    return _mac(key, IDENTITY_PREFIX + normalize(identity_value, normalization))


def anonymous_key(
    key: HmacKey, system: str, instance: str, survey_id: str, response_id: str
) -> str:
    """A respondent with no identity value: one key per response, so its events still group together."""
    return _mac(key, "|".join((ANONYMOUS_PREFIX + system, instance, survey_id, response_id)))
