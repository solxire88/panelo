"""survey-generator: send synthetic Formbricks webhooks and write ground-truth labels."""

import argparse
import json
import random
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from generator.payload import ARRIVAL_GAP_SECONDS, PayloadBuilder, truth_record
from generator.quality import add_expected_flags
from generator.sampling import Sampler
from generator.sender import deliver, pace, read_secret, signed_request

DEFAULT_SECRET_FILE = "secrets/formbricks_main_webhook_secret"  # noqa: S105 (a path, not a secret)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="survey-generator",
        description="Synthetic cig_product_test_q1 respondents as signed Formbricks webhooks.",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=100,
        help="responses to generate (default 100); a finished response sends 4 events",
    )
    parser.add_argument(
        "--seed", type=int, default=1, help="same seed, same respondents (default 1)"
    )
    parser.add_argument(
        "--rate", type=float, default=0.0, help="events per second; 0 = as fast as possible"
    )
    parser.add_argument(
        "--url", help="webhook URL to POST to, e.g. http://localhost:8080/hooks/formbricks_main"
    )
    parser.add_argument(
        "--out", type=Path, help="also write each signed request to this JSONL file"
    )
    parser.add_argument(
        "--truth", type=Path, help="write one ground-truth line per response to this JSONL file"
    )
    parser.add_argument(
        "--secret-file", default=DEFAULT_SECRET_FILE, help="webhook signing secret (whsec_...)"
    )
    parser.add_argument(
        "--defects",
        action="append",
        choices=["screener", "quality"],
        default=[],
        help="inject defects: screener = under-18 (3%%), refused (3%%), unanswered (1%%) consent; "
        "quality = bots, speeders, straightliners, duplicates and partials (adds an attribute grid)",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        choices=["rename"],
        default=[],
        help="rename = also ask the aftertaste JAR question added on 2026-01-25; use with --start and "
        "--span-days around the 2026-02-01 taste rename",
    )
    parser.add_argument(
        "--span-days",
        type=float,
        help="spread the responses evenly over this many days (default: one every 7 seconds)",
    )
    parser.add_argument(
        "--screen-out-rate",
        type=float,
        default=0.10,
        help="share of respondents who are not current smokers and end after the screener",
    )
    parser.add_argument(
        "--duplicates",
        type=float,
        default=0.0,
        help="send this fraction of events a second time, later (e.g. 0.15)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="retries per event on network errors, 429 and 5xx (default 3)",
    )
    parser.add_argument("--start", help="ISO time of the first response (default: now)")
    args = parser.parse_args(argv)
    if not args.url and not args.out:
        parser.error("give --url to send, --out to write requests to a file, or both")
    return args


def plan_deliveries(count: int, fraction: float, seed: int) -> list[int]:
    """Order in which events are sent, as indexes: every event once, plus `fraction` of them sent
    again later (the same event, as a webhook sender retrying after a timeout would).

    Each delivery gets a sort key: an event's first delivery sorts at its own index, its repeat at a
    random later point, so a repeat never arrives before the original.
    """
    rng = random.Random(f"{seed}:duplicates")  # noqa: S311 (simulation, not security)
    keyed = [(float(i), i) for i in range(count)]
    for original in rng.sample(range(count), round(count * fraction)):
        keyed.append((original + rng.uniform(0.001, count - original), original))
    return [index for _, index in sorted(keyed)]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    secret = read_secret(args.secret_file)
    # Default: begin in the past, so the simulated clock never runs ahead of the real one even when the whole
    # batch is sent in a burst (a submission timestamp more than 10 minutes ahead is quarantined, rule R020).
    gap = args.span_days * 86400 / args.count if args.span_days else ARRIVAL_GAP_SECONDS
    span = timedelta(seconds=args.count * gap + 600)
    start = datetime.fromisoformat(args.start) if args.start else datetime.now(UTC) - span
    sampler = Sampler(
        args.seed,
        defects=frozenset(args.defects),
        screen_out_rate=args.screen_out_rate,
        scenarios=frozenset(args.scenario),
    )
    builder = PayloadBuilder(args.seed, start, gap_seconds=gap)

    people = [sampler.respondent(index) for index in range(args.count)]
    per_person = [builder.events(person) for person in people]
    events = [event for group in per_person for event in group]
    order = plan_deliveries(len(events), args.duplicates, args.seed)
    deliveries = Counter(order)

    if args.truth:
        records = [
            truth_record(person, group, builder.survey_id)
            for person, group in zip(people, per_person, strict=True)
        ]
        add_expected_flags(people, records)
        first = 0
        with args.truth.open("w", encoding="utf-8") as truth:
            for record, group in zip(records, per_person, strict=True):
                record["duplicate_deliveries"] = sum(
                    deliveries[first + n] - 1 for n in range(len(group))
                )
                first += len(group)
                truth.write(json.dumps(record, ensure_ascii=False) + "\n")

    pacer = pace(args.rate)
    out = args.out.open("w", encoding="utf-8") if args.out else None
    sent = failed = retried = answered_duplicate = 0
    try:
        for index in order:
            event = events[index]
            if out:
                request = signed_request(event, secret)
                out.write(
                    json.dumps(
                        {"headers": request.headers, "body": request.body}, ensure_ascii=False
                    )
                    + "\n"
                )
            if args.url:
                next(pacer)
                result, retries_used = deliver(args.url, event, secret, retries=args.retries)
                sent += 1
                retried += retries_used
                answered_duplicate += result.was_duplicate
                if not result.ok:
                    failed += 1
                    print(
                        f"event {event.webhook_id[:8]} {event.event_type}: HTTP {result.status}"
                        f" after {retries_used} retries",
                        file=sys.stderr,
                    )
    finally:
        if out:
            out.close()

    if args.url:
        print(
            f"deliveries={sent} distinct_events={len(events)} responses={args.count} "
            f"answered_duplicate={answered_duplicate} retries={retried} failed={failed}"
        )
    return 1 if failed else 0
