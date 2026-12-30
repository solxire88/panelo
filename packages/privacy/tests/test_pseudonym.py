import hashlib
import hmac
from pathlib import Path

import pytest

from privacy.pseudonym import (
    HmacKey,
    KeyProblem,
    anonymous_key,
    load_hmac_key,
    normalize,
    respondent_key,
)

SECRET = bytes.fromhex("11" * 32)
KEY = HmacKey(version=1, secret=SECRET)


def test_the_respondent_key_is_the_documented_hmac() -> None:
    expected = hmac.new(SECRET, b"respondent:p-fr-000101", hashlib.sha256).hexdigest()
    assert respondent_key(KEY, "P-FR-000101") == expected
    assert len(expected) == 64


def test_equal_identities_get_equal_keys_whatever_the_spacing_or_case() -> None:
    assert respondent_key(KEY, "  P-FR-000101 ") == respondent_key(KEY, "p-fr-000101")
    assert respondent_key(KEY, "P-FR-000101") != respondent_key(KEY, "P-FR-000102")


def test_another_key_gives_other_pseudonyms() -> None:
    other = HmacKey(version=2, secret=bytes.fromhex("22" * 32))
    assert respondent_key(KEY, "x") != respondent_key(other, "x")


@pytest.mark.parametrize(
    ("value", "kind", "expected"),
    [
        ("  Ana@Example.COM ", "email", "ana@example.com"),
        (" 06 12 34 56 78", "phone_e164", "+0612345678"),
        ("+33 6 12 34 56 78", "phone_e164", "+33612345678"),
        ("  MiXed ", "trim_lower", "mixed"),
        ("  Keep Case ", "none", "Keep Case"),
        ("no digits", "phone_e164", ""),
    ],
)
def test_normalization(value: str, kind: str, expected: str) -> None:
    assert normalize(value, kind) == expected


def test_an_unknown_normalization_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown normalization"):
        normalize("x", "rot13")


def test_anonymous_keys_group_a_response_and_separate_responses() -> None:
    a = anonymous_key(KEY, "formbricks", "main", "s1", "r1")
    assert a == anonymous_key(KEY, "formbricks", "main", "s1", "r1")
    assert a != anonymous_key(KEY, "formbricks", "main", "s1", "r2")
    assert a != anonymous_key(KEY, "formbricks", "main", "s2", "r1")
    # an anonymous key can never equal an identity key (different domain prefix)
    assert a != respondent_key(KEY, "formbricks|main|s1|r1")


def test_the_key_is_never_shown() -> None:
    text = f"{KEY!r} {KEY}"
    assert SECRET.hex() not in text
    assert "11111111" not in text
    assert KEY.fingerprint in text
    assert len(KEY.fingerprint) == 8


def test_loading_a_key_from_a_file(tmp_path: Path) -> None:
    good = tmp_path / "key"
    good.write_text(SECRET.hex() + "\n", encoding="utf-8")
    assert load_hmac_key(good, 3) == HmacKey(version=3, secret=SECRET)


@pytest.mark.parametrize("content", ["", "short", "zz" * 32, "11" * 31, "11" * 33])
def test_a_malformed_key_file_is_refused(tmp_path: Path, content: str) -> None:
    bad = tmp_path / "key"
    bad.write_text(content, encoding="utf-8")
    with pytest.raises(KeyProblem, match="64 hex"):
        load_hmac_key(bad)


def test_a_missing_key_file_is_refused_without_echoing_the_path_content(tmp_path: Path) -> None:
    with pytest.raises(KeyProblem, match="cannot read"):
        load_hmac_key(tmp_path / "nope")
