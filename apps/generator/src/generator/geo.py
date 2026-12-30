"""Where the synthetic respondents live: a region first, then a postcode inside it.

The region is the ground truth that the pipeline's banding is checked against, so this table is written
independently of `privacy.banding`: it lists the regions and a few real postcode areas in each.
"""

import random

# region -> (weight, departments or Belgian postcode ranges to draw from)
FR_AREAS: dict[str, tuple[float, tuple[str, ...]]] = {
    "FR-IDF": (0.22, ("75", "92", "93", "94", "78")),
    "FR-ARA": (0.13, ("69", "38", "73", "42")),
    "FR-PAC": (0.09, ("13", "06", "83", "84")),
    "FR-NAQ": (0.09, ("33", "64", "87", "17")),
    "FR-OCC": (0.09, ("31", "34", "66", "30")),
    "FR-HDF": (0.09, ("59", "62", "80")),
    "FR-GES": (0.08, ("67", "68", "54", "51")),
    "FR-BRE": (0.05, ("35", "29", "56")),
    "FR-PDL": (0.06, ("44", "49", "85")),
    "FR-NOR": (0.04, ("76", "14")),
    "FR-BFC": (0.03, ("21", "25")),
    "FR-CVL": (0.02, ("45", "37")),
    "FR-COR": (0.01, ("20",)),
}
BE_AREAS: dict[str, tuple[float, tuple[int, int]]] = {
    "BE-BRU": (0.18, (1000, 1299)),
    "BE-WBR": (0.05, (1300, 1499)),
    "BE-VBR": (0.12, (1500, 1999)),
    "BE-ANT": (0.17, (2000, 2999)),
    "BE-LIM": (0.07, (3500, 3999)),
    "BE-LIE": (0.12, (4000, 4999)),
    "BE-NAM": (0.05, (5000, 5999)),
    "BE-HAI": (0.12, (6000, 6599)),
    "BE-WVL": (0.07, (8000, 8999)),
    "BE-OVL": (0.05, (9000, 9999)),
}


def draw_postcode(rng: random.Random, country: str) -> tuple[str, str]:
    """(postcode, region) for a country code, FR or BE."""
    if country == "BE":
        region = rng.choices(list(BE_AREAS), weights=[w for w, _ in BE_AREAS.values()])[0]
        low, high = BE_AREAS[region][1]
        return str(rng.randint(low, high)), region
    region = rng.choices(list(FR_AREAS), weights=[w for w, _ in FR_AREAS.values()])[0]
    department = rng.choice(FR_AREAS[region][1])
    return f"{department}{rng.randint(0, 999):03d}", region
