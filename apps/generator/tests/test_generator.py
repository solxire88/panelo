import itertools
import json
import statistics
import threading
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from generator import scales
from generator.cli import main, plan_deliveries
from generator.payload import PayloadBuilder, truth_record
from generator.sampling import PRODUCTS, Sampler
from generator.sender import deliver, post, signed_request
from generator.signing import sign

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "contract" / "fixtures" / "formbricks"
FIXTURE_SECRET = (FIXTURES / "webhook_secret.txt").read_text(encoding="utf-8").strip()
TEST_SECRET = "whsec_" + "dGVzdC1nZW5lcmF0b3Itc2VjcmV0LTAwMDAwMDAwMDE="
START = "2026-01-01T09:00:00+00:00"


def generate(count: int, seed: int = 1, **options: Any) -> list[tuple[Any, list[Any]]]:
    from datetime import datetime

    sampler = Sampler(seed, **options)
    builder = PayloadBuilder(seed, datetime.fromisoformat(START))
    return [(p, builder.events(p)) for p in (sampler.respondent(i) for i in range(count))]


def body_of(event: Any) -> dict[str, Any]:
    return json.loads(event.body)


# ------------------------------------------------------------------ signing and shape


@pytest.mark.parametrize(
    "path", sorted(FIXTURES.glob("*/*.json")), ids=lambda p: f"{p.parent.name}/{p.stem}"
)
def test_signing_reproduces_signatures_recorded_from_real_formbricks(path: Path) -> None:
    record = json.loads(path.read_text(encoding="utf-8"))
    headers = record["headers"]
    expected = sign(
        FIXTURE_SECRET, headers["webhook-id"], headers["webhook-timestamp"], record["body"]
    )
    assert expected in headers["webhook-signature"].split(" ")


def shape(value: Any) -> Any:
    """Keys and value types only, so two payloads compare by structure."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return "list"
    return "null" if value is None else type(value).__name__


def test_generated_bodies_have_the_recorded_structure() -> None:
    recorded = json.loads(
        json.loads((FIXTURES / "adult_smoker" / "04_response_finished.json").read_text())["body"]
    )
    ((_, events),) = [r for r in generate(40) if r[0].qualified][:1]
    generated = body_of(events[-1])
    # answers and hidden fields differ by respondent; everything around them must match
    for payload in (recorded, generated):
        del payload["data"]["data"], payload["data"]["dataByQuestionCode"]
        payload["data"]["meta"] = "meta"
        payload["data"]["language"] = "language"
    assert shape(generated) == shape(recorded)


def test_generated_headers_match_what_formbricks_sends() -> None:
    ((_, events),) = generate(1)
    request = signed_request(events[0], TEST_SECRET, now=1_800_000_000)
    assert set(request.headers) == {
        "content-type",
        "webhook-id",
        "webhook-timestamp",
        "webhook-signature",
    }
    assert len(request.headers["webhook-id"]) == 64
    assert request.headers["webhook-signature"].startswith("v1,")
    assert request.headers["webhook-timestamp"] == "1800000000"


def test_body_is_compact_json_like_formbricks() -> None:
    ((_, events),) = generate(1)
    assert '{"webhookId":"' in events[0].body  # no spaces after separators
    assert events[0].body == json.dumps(
        json.loads(events[0].body), separators=(",", ":"), ensure_ascii=False
    )


# ------------------------------------------------------------------ sequence and answers


def test_a_normal_response_sends_the_recorded_four_event_sequence() -> None:
    for person, events in generate(30):
        if person.qualified:
            assert [e.event_type for e in events] == [
                "responseCreated",
                "responseUpdated",
                "responseUpdated",
                "responseFinished",
            ]
            assert [body_of(e)["data"]["finished"] for e in events] == [False, False, True, True]
            assert len({e.response_id for e in events}) == 1
            assert len({e.webhook_id for e in events}) == 4


def test_answers_are_cumulative_and_hidden_fields_sit_in_data() -> None:
    person, events = next(r for r in generate(30) if r[0].qualified)
    answers = [body_of(e)["data"]["data"] for e in events]
    for earlier, later in itertools.pairwise(answers):
        assert earlier.items() <= later.items()
    first = answers[0]
    assert first["panelist_id"] == person.panelist_id
    assert {"panel_source", "sample_cell", "product_code", "consent"} <= first.keys()
    assert {"overall_liking", "jar_strength", "purchase_intent"} <= answers[-1].keys()


def test_screen_outs_end_after_the_screener() -> None:
    outs = [(p, e) for p, e in generate(300) if not p.qualified]
    assert outs
    for person, events in outs:
        assert person.smoker_type is not None
        assert person.smoker_type.value in (3, 4)
        assert "overall_liking" not in body_of(events[-1])["data"]["data"]


def test_french_and_english_labels_map_back_to_the_truth_values() -> None:
    options = {
        o.label(lang): o.value
        for scale in (scales.LIKING, scales.JAR, scales.PURCHASE_INTENT)
        for o in scale
        for lang in ("en", "fr")
    }
    seen = set()
    for person, events in generate(400):
        seen.add(person.language)
        truth = truth_record(person, events, "s")
        data = body_of(events[-1])["data"]["data"]
        if truth["liking"] is not None:
            assert options[data["overall_liking"]] == truth["liking"]
            assert options[data["jar_strength"]] == truth["jar"]
            assert options[data["purchase_intent"]] == truth["purchase_intent"]
    assert seen == {"fr", "en"}


# ------------------------------------------------------------------ determinism and distribution


def test_same_seed_same_output_and_other_seed_differs() -> None:
    def bodies(seed: int) -> list[str]:
        return [e.body for _, events in generate(50, seed) for e in events]

    assert bodies(3) == bodies(3)
    assert bodies(3) != bodies(4)


def test_products_rank_as_designed_and_liking_is_skewed_to_like() -> None:
    by_product: dict[str, list[int]] = defaultdict(list)
    for person, _ in generate(4000):
        if person.liking:
            by_product[person.product_code].append(person.liking.value)
    means = {code: statistics.mean(values) for code, values in by_product.items()}
    assert means["384"] > means["517"] > means["921"]
    assert 6.0 < means["384"] < 7.2
    assert 3.5 < means["921"] < 5.2
    top = by_product["384"]
    assert sum(v >= 6 for v in top) / len(top) > 0.7  # skewed toward "like"
    assert all(1 <= v <= 9 for values in by_product.values() for v in values)


def test_purchase_intent_follows_liking() -> None:
    pairs = [
        (p.liking.value, p.purchase_intent.value)
        for p, _ in generate(3000)
        if p.liking and p.purchase_intent
    ]
    low = [pi for liking, pi in pairs if liking <= 3]
    high = [pi for liking, pi in pairs if liking >= 8]
    assert statistics.mean(high) - statistics.mean(low) > 1.5


def test_products_are_balanced_inside_each_quota_cell() -> None:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for person, _ in generate(1500):
        counts[person.sample_cell][person.product_code] += 1
    assert len(counts) == 6
    for cell, per_product in counts.items():
        assert set(per_product) == {p.code for p in PRODUCTS}, cell
        assert max(per_product.values()) - min(per_product.values()) <= 1, cell


def test_two_panels_and_screen_out_rate() -> None:
    people = [p for p, _ in generate(3000)]
    assert {p.panel_source for p in people} == {"panel_fr_a", "panel_be_b"}
    assert {p.country for p in people} == {"FR", "BE"}
    share = sum(not p.qualified for p in people) / len(people)
    assert 0.07 < share < 0.13


# ------------------------------------------------------------------ defects and truth


def test_no_defects_by_default() -> None:
    assert all(p.defect is None for p, _ in generate(2000))
    assert all(p.consent == "accepted" for p, _ in generate(200))


def test_screener_defects_have_the_documented_rates_and_truth_labels() -> None:
    results = generate(8000, defects=frozenset({"screener"}))
    kinds = Counter(p.defect for p, _ in results)
    total = len(results)
    assert abs(kinds["underage"] / total - 0.03) < 0.01
    assert abs(kinds["no_consent"] / total - 0.03) < 0.01
    assert abs(kinds["screener_incomplete"] / total - 0.01) < 0.006
    for person, events in results:
        truth = truth_record(person, events, "s")
        assert (
            truth["expected_outcome"]
            == {
                None: "accepted",
                "underage": "purged_underage",
                "no_consent": "purged_no_consent",
                "screener_incomplete": "purged_screener_incomplete",
            }[person.defect]
        )
        data = body_of(events[-1])["data"]["data"]
        if person.defect == "underage":
            assert data["age_band"] in {scales.UNDERAGE.en, scales.UNDERAGE.fr}
            assert data["consent"] == "accepted"
        if person.defect == "no_consent":
            assert data["consent"] == scales.CONSENT_REFUSED
            assert "age_band" not in data
        if person.defect == "screener_incomplete":
            assert "consent" not in data
            assert len(events) == 1


def test_truth_lists_the_webhook_ids_that_are_sent() -> None:
    person, events = generate(1)[0]
    truth = truth_record(person, events, "survey1")
    assert truth["event_ids"] == [e.webhook_id for e in events]
    assert truth["source_response_id"] == events[0].response_id
    assert truth["expected_flags"] == []


# ------------------------------------------------------------------ the done condition: POST 100 signed events


class Sink(BaseHTTPRequestHandler):
    received: list[tuple[dict[str, str], str]] = []  # noqa: RUF012

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        Sink.received.append(({k.lower(): v for k, v in self.headers.items()}, body))
        self.send_response(202)
        self.end_headers()

    def log_message(self, *_: object) -> None:
        pass


def test_posts_100_signed_events_to_a_url(tmp_path: Path) -> None:
    Sink.received = []
    server = HTTPServer(("127.0.0.1", 0), Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    secret_file = tmp_path / "secret"
    secret_file.write_text(TEST_SECRET + "\n", encoding="utf-8")
    truth_file = tmp_path / "truth.jsonl"
    try:
        code = main(
            [
                "--count",
                "25",
                "--seed",
                "11",
                "--secret-file",
                str(secret_file),
                "--url",
                f"http://127.0.0.1:{server.server_port}/hooks/formbricks_main",
                "--truth",
                str(truth_file),
                "--start",
                START,
            ]
        )
    finally:
        server.shutdown()
    assert code == 0
    assert len(Sink.received) == 100
    for headers, body in Sink.received:
        expected = sign(TEST_SECRET, headers["webhook-id"], headers["webhook-timestamp"], body)
        assert headers["webhook-signature"] == expected
    truth = [json.loads(line) for line in truth_file.read_text(encoding="utf-8").splitlines()]
    assert len(truth) == 25
    sent_ids = {headers["webhook-id"] for headers, _ in Sink.received}
    assert sent_ids == {i for line in truth for i in line["event_ids"]}


def test_exit_code_is_1_when_the_server_rejects(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret"
    secret_file.write_text(TEST_SECRET, encoding="utf-8")
    unreachable = ["--url", "http://127.0.0.1:9/x", "--secret-file", str(secret_file)]
    assert main(["--count", "1", "--retries", "0", *unreachable]) == 1


def test_out_file_holds_replayable_signed_requests(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret"
    secret_file.write_text(TEST_SECRET, encoding="utf-8")
    out = tmp_path / "requests.jsonl"
    assert main(["--count", "5", "--secret-file", str(secret_file), "--out", str(out)]) == 0
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 20
    for line in lines:
        h = line["headers"]
        assert (
            sign(TEST_SECRET, h["webhook-id"], h["webhook-timestamp"], line["body"])
            == h["webhook-signature"]
        )


def test_cli_needs_somewhere_to_write(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(["--count", "1"])


# ------------------------------------------------------------------ duplicates and retries


def test_plan_sends_every_event_once_and_a_fraction_again_later() -> None:
    order = plan_deliveries(1000, 0.15, seed=3)
    assert len(order) == 1150
    counts = Counter(order)
    assert set(counts) == set(range(1000))
    assert sum(n - 1 for n in counts.values()) == 150
    assert max(counts.values()) == 2
    first_seen: dict[int, int] = {}
    for position, index in enumerate(order):
        if index in first_seen:
            assert position > first_seen[index]  # a repeat never precedes its original
        first_seen.setdefault(index, position)


def test_plan_is_deterministic_and_zero_means_no_repeats() -> None:
    assert plan_deliveries(200, 0.15, 5) == plan_deliveries(200, 0.15, 5)
    assert plan_deliveries(200, 0.15, 5) != plan_deliveries(200, 0.15, 6)
    assert plan_deliveries(200, 0.0, 5) == list(range(200))


class Flaky(BaseHTTPRequestHandler):
    fail_first = 2
    seen: list[dict[str, str]] = []  # noqa: RUF012

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        Flaky.seen.append({k.lower(): v for k, v in self.headers.items()})
        failing = len(Flaky.seen) <= Flaky.fail_first
        self.send_response(503 if failing else 202)
        self.end_headers()
        self.wfile.write(b"" if failing else b'{"status":"accepted"}')

    def log_message(self, *_: object) -> None:
        pass


def test_retries_keep_the_webhook_id_and_resign(tmp_path: Path) -> None:
    Flaky.seen = []
    Flaky.fail_first = 2
    server = HTTPServer(("127.0.0.1", 0), Flaky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ((_, events),) = generate(1)
    try:
        sleeps: list[float] = []
        result, retries = deliver(
            f"http://127.0.0.1:{server.server_port}/h",
            events[0],
            TEST_SECRET,
            retries=3,
            sleep=sleeps.append,
        )
    finally:
        server.shutdown()
    assert result.ok
    assert retries == 2
    assert sleeps == [0.2, 0.4]
    assert len({h["webhook-id"] for h in Flaky.seen}) == 1
    assert all(h["webhook-signature"].startswith("v1,") for h in Flaky.seen)


def test_client_errors_are_not_retried() -> None:
    Flaky.seen = []
    Flaky.fail_first = 0
    server = HTTPServer(("127.0.0.1", 0), Flaky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ((_, events),) = generate(1)
    try:
        # port of a closed socket would retry; a 4xx must not: emulate with a handler that returns 401
        class Unauthorized(Flaky):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                Flaky.seen.append({})
                self.send_response(401)
                self.end_headers()

        bad = HTTPServer(("127.0.0.1", 0), Unauthorized)
        threading.Thread(target=bad.serve_forever, daemon=True).start()
        result, retries = deliver(
            f"http://127.0.0.1:{bad.server_port}/h",
            events[0],
            TEST_SECRET,
            retries=5,
            sleep=lambda _: None,
        )
        bad.shutdown()
    finally:
        server.shutdown()
    assert (result.status, retries, len(Flaky.seen)) == (401, 0, 1)


def test_cli_sends_duplicates_and_reports_them(tmp_path: Path) -> None:
    Sink.received = []
    server = HTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret_file = tmp_path / "secret"
    secret_file.write_text(TEST_SECRET, encoding="utf-8")
    truth_file = tmp_path / "truth.jsonl"
    try:
        code = main(
            [
                "--count",
                "10",
                "--seed",
                "2",
                "--duplicates",
                "0.25",
                "--secret-file",
                str(secret_file),
                "--url",
                f"http://127.0.0.1:{server.server_port}/h",
                "--truth",
                str(truth_file),
            ]
        )
    finally:
        server.shutdown()
    assert code == 0
    ids = [headers["webhook-id"] for headers, _ in Sink.received]
    assert len(ids) == 50  # 40 distinct events + 10 repeats
    assert len(set(ids)) == 40
    truth = [json.loads(line) for line in truth_file.read_text(encoding="utf-8").splitlines()]
    assert sum(line["duplicate_deliveries"] for line in truth) == 10


def test_an_answer_cut_off_halfway_counts_as_unreachable() -> None:
    class CutOff(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(202)
            self.send_header("content-length", "21")
            self.end_headers()  # and then no body: the server died

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), CutOff)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        event = generate(1)[0][1][0]
        result = post(f"http://127.0.0.1:{server.server_port}/", signed_request(event, TEST_SECRET))
    finally:
        server.shutdown()
        server.server_close()
    assert (result.status, result.retryable) == (0, True)
