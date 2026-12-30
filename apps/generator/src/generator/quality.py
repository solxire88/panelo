"""Ground truth for the quality flags (brief SC5): which flags each generated response must get.

The flags are defined by rules over a response's answers and timings, so the truth applies the same
rules to what was actually generated. A defect the sampler injected is therefore found by its rule, and
a chance hit (two panelists who happen to give identical answers) counts as a true flag too. The rules
mirror transform/models/intermediate/int_quality_signals.sql and core/fact_response.sql: a change to
one needs the same change in the other, and tests/e2e/test_quality_flags.py compares them.
"""

import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from generator.sampling import Respondent

# the same defaults as `quality:` in the survey config
SPEEDER_RATIO = 0.33
SPEEDER_MIN_SAMPLE = 50
SPEEDER_FALLBACK_SECONDS = 20.0
BOT_SPEED_SECONDS = 5.0
BOT_SPEED_MIN_ANSWERS = 3
STRAIGHTLINE_MIN_ITEMS = 4
DUPLICATE_MIN_ANSWERS = 8
DUPLICATE_WINDOW_SECONDS = 600.0


def answer_count(person: Respondent) -> int:
    """Answered questions: consent, age band, smoker type, and every product question given."""
    count = 1 + (person.age_band is not None) + (person.smoker_type is not None)
    count += sum(x is not None for x in (person.liking, person.jar, person.purchase_intent))
    count += len(person.attributes or {}) + (person.comment is not None)
    count += person.aftertaste_jar is not None
    return count


def signature(person: Respondent) -> tuple[Any, ...]:
    """What two responses must share to be one payload: every answer, in the answer's own language.
    Product, cell, panelist and timing are not part of it (the dbt hash covers answers only)."""
    lang = person.language
    options = (person.age_band, person.smoker_type, person.jar, person.purchase_intent)
    labels = tuple(o.label(lang) if o else None for o in options)
    grid = tuple(sorted((k, o.value) for k, o in (person.attributes or {}).items()))
    aftertaste = person.aftertaste_jar.value if person.aftertaste_jar else None
    liking = person.liking.value if person.liking else None
    return (lang, labels, liking, grid, aftertaste, person.comment)


def add_expected_flags(people: list[Respondent], records: list[dict[str, Any]]) -> None:
    """Fill `expected_flags` in each truth record, given the respondents it was made from."""
    # only responses that reach the facts count: the gate removes the others before any flag is computed
    kept = [i for i, r in enumerate(records) if r["expected_outcome"] == "accepted"]
    finished = [i for i in kept if records[i]["finished"]]
    durations = [records[i]["duration_seconds"] for i in finished]
    if len(durations) >= SPEEDER_MIN_SAMPLE:
        threshold = SPEEDER_RATIO * statistics.median(durations)
    else:
        threshold = SPEEDER_FALLBACK_SECONDS
    flags: dict[int, set[str]] = defaultdict(set)
    for i in kept:
        person, record = people[i], records[i]
        if person.honeypot:
            flags[i].add("bot_honeypot")
        if not record["finished"]:
            flags[i].add("partial")
            continue
        duration = record["duration_seconds"]
        if duration < BOT_SPEED_SECONDS and answer_count(person) >= BOT_SPEED_MIN_ANSWERS:
            flags[i].add("bot_speed")
        if duration < threshold:
            flags[i].add("speeder")
        scored = [person.liking.value] if person.liking else []
        scored += [o.value for o in (person.attributes or {}).values()]
        if scored and max(Counter(scored).values()) >= STRAIGHTLINE_MIN_ITEMS:
            flags[i].add("straightliner")
    # completes: finished and answered the product questions
    completes = [i for i in finished if people[i].liking is not None]
    by_panelist: dict[str, list[int]] = defaultdict(list)
    for i in completes:
        by_panelist[people[i].panelist_id].append(i)
    for members in by_panelist.values():
        members.sort(key=lambda i: (_submitted(records[i]), i))
        for i in members[1:]:
            flags[i].add("duplicate_superseded")
    by_signature: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in completes:
        if answer_count(people[i]) >= DUPLICATE_MIN_ANSWERS:
            by_signature[signature(people[i])].append(i)
    for members in by_signature.values():
        members.sort(key=lambda i: (_created(records[i]), i))
        for earlier, later in pairwise(members):
            gap = (_created(records[later]) - _created(records[earlier])).total_seconds()
            if gap <= DUPLICATE_WINDOW_SECONDS:
                flags[later].add("duplicate_payload")
    for i, record in enumerate(records):
        record["expected_flags"] = sorted(flags.get(i, ()))


def _created(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(record["created_at"])


def _submitted(record: dict[str, Any]) -> datetime:
    return _created(record) + timedelta(seconds=record["duration_seconds"])
