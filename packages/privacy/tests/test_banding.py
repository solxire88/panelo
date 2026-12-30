"""Banders: coarse values only, and nothing ever echoed back."""

import pytest

from privacy.banding import BANDERS, UNKNOWN, age_10y, apply_band, region_fr_be


@pytest.mark.parametrize(
    ("value", "band"),
    [(34, "30-39"), ("34", "30-39"), (30, "30-39"), (39, "30-39"), (18, "10-19"), (7, "0-9"),
     (90, "90+"), (104, "90+"), (" 25 ", "20-29")],
)  # fmt: skip
def test_age_bands(value: object, band: str) -> None:
    assert age_10y(value) == band


@pytest.mark.parametrize("value", ["", "abc", "-3", "200", None, "34.5"])
def test_unreadable_ages_become_unknown(value: object) -> None:
    assert age_10y(value) == UNKNOWN


@pytest.mark.parametrize(
    ("postcode", "region"),
    [
        ("75011", "FR-IDF"), ("69003", "FR-ARA"), ("13001", "FR-PAC"), ("33000", "FR-NAQ"),
        ("20000", "FR-COR"), ("97400", "FR-DOM"), ("59000", "FR-HDF"), ("67000", "FR-GES"),
        ("1000", "BE-BRU"), ("1300", "BE-WBR"), ("2000", "BE-ANT"), ("4000", "BE-LIE"),
        ("5000", "BE-NAM"), ("6000", "BE-HAI"), ("6700", "BE-LUX"), ("9000", "BE-OVL"),
        (" 75 011 ", "FR-IDF"), ("B-1050", "BE-BRU"),
    ],
)  # fmt: skip
def test_regions(postcode: str, region: str) -> None:
    assert region_fr_be(postcode) == region


@pytest.mark.parametrize("value", ["", "0999", "00000", "99999", "ABCDE", "1234567", None])
def test_unknown_postcodes(value: object) -> None:
    assert region_fr_be(value) == UNKNOWN


def test_nothing_precise_survives_in_a_band() -> None:
    for value in ("75011", "1050", "34"):
        for kind in BANDERS:
            assert value not in apply_band(kind, value)


def test_an_unknown_bander_gives_unknown() -> None:
    assert apply_band("no_such_bander", "75011") == UNKNOWN
