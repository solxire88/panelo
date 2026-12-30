"""Banders: replace a precise personal value by a coarse band, before the value reaches staging.

A postcode narrows a person down to a street; its region does not. An exact age is a birthday away from a
birth date; a ten-year band is not. A value a bander cannot read becomes `unknown`: it is never raised and
never echoed, so a malformed value cannot leak through an error message.
"""

import re
from collections.abc import Callable
from typing import Any

UNKNOWN = "unknown"

# French departments (the first two digits of a postcode) to regions; 20xxx is Corsica, 97xxx overseas
FR_REGIONS: dict[str, str] = {}
for _region, _departments in {
    "ARA": "01 03 07 15 26 38 42 43 63 69 73 74",
    "BFC": "21 25 39 58 70 71 89 90",
    "BRE": "22 29 35 56",
    "CVL": "18 28 36 37 41 45",
    "COR": "20",
    "GES": "08 10 51 52 54 55 57 67 68 88",
    "HDF": "02 59 60 62 80",
    "IDF": "75 77 78 91 92 93 94 95",
    "NOR": "14 27 50 61 76",
    "NAQ": "16 17 19 23 24 33 40 47 64 79 86 87",
    "OCC": "09 11 12 30 31 32 34 46 48 65 66 81 82",
    "PDL": "44 49 53 72 85",
    "PAC": "04 05 06 13 83 84",
    "DOM": "97",
}.items():
    FR_REGIONS.update(dict.fromkeys(_departments.split(), _region))

# Belgian postcodes by range to provinces (Brussels is a region of its own)
BE_PROVINCES = (
    (1000, 1299, "BRU"),
    (1300, 1499, "WBR"),
    (1500, 1999, "VBR"),
    (2000, 2999, "ANT"),
    (3000, 3499, "VBR"),
    (3500, 3999, "LIM"),
    (4000, 4999, "LIE"),
    (5000, 5999, "NAM"),
    (6000, 6599, "HAI"),
    (6600, 6999, "LUX"),
    (7000, 7999, "HAI"),
    (8000, 8999, "WVL"),
    (9000, 9999, "OVL"),
)
POSTCODE = re.compile(r"^(?:[A-Za-z]{1,2}[- ])?(\d{4,5})$")


def age_10y(value: Any) -> str:
    """34 -> '30-39'; under 10 -> '0-9'; 90 and over -> '90+'."""
    try:
        age = int(str(value).strip())
    except ValueError:
        return UNKNOWN
    if age < 0 or age > 120:
        return UNKNOWN
    return "90+" if age >= 90 else f"{age // 10 * 10}-{age // 10 * 10 + 9}"


def region_fr_be(value: Any) -> str:
    """A French (5 digits) or Belgian (4 digits) postcode -> 'FR-IDF', 'BE-BRU', ..."""
    match = POSTCODE.match(str(value).strip().replace(" ", "")) or POSTCODE.match(
        str(value).strip()
    )
    if not match:
        return UNKNOWN
    digits = match.group(1)
    if len(digits) == 5:
        region = FR_REGIONS.get(digits[:2])
        return f"FR-{region}" if region else UNKNOWN
    number = int(digits)
    for low, high, province in BE_PROVINCES:
        if low <= number <= high:
            return f"BE-{province}"
    return UNKNOWN


BANDERS: dict[str, Callable[[Any], str]] = {"age_10y": age_10y, "region_fr_be": region_fr_be}


def apply_band(kind: str, value: Any) -> str:
    bander = BANDERS.get(kind)
    return bander(value) if bander else UNKNOWN
