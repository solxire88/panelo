"""The debounce rule of brief section 2.2, as plain facts in and a decision out."""

import pytest

from orchestration.sensors import (
    BACKLOG_EVENTS,
    BACKLOG_GAP_SECONDS,
    MIN_GAP_SECONDS,
    SensorState,
    decide,
)

NOW = 1_000_000.0


def state(seconds_ago: float | None, last_event_id: int = 100) -> SensorState:
    return SensorState(last_event_id, None if seconds_ago is None else NOW - seconds_ago)


def test_nothing_new_means_no_run_however_long_it_has_been() -> None:
    decision = decide(state(10_000), now=NOW, new_events=0, run_in_progress=False)
    assert not decision.launch
    assert "no new events" in decision.reason


def test_the_first_ever_run_starts_at_once() -> None:
    assert decide(state(None), now=NOW, new_events=1, run_in_progress=False).launch


def test_a_run_in_progress_blocks_everything() -> None:
    assert not decide(state(10_000), now=NOW, new_events=50, run_in_progress=True).launch
    assert not decide(
        state(10_000), now=NOW, new_events=BACKLOG_EVENTS + 1, run_in_progress=True
    ).launch


@pytest.mark.parametrize(
    ("seconds_ago", "launches"),
    [
        (0, False),
        (60, False),
        (MIN_GAP_SECONDS - 1, False),
        (MIN_GAP_SECONDS, True),
        (MIN_GAP_SECONDS + 1, True),
    ],
)
def test_normal_traffic_waits_for_the_five_minute_gap(seconds_ago: float, launches: bool) -> None:
    assert (
        decide(state(seconds_ago), now=NOW, new_events=3, run_in_progress=False).launch is launches
    )


@pytest.mark.parametrize(
    ("seconds_ago", "launches"),
    [(10, False), (BACKLOG_GAP_SECONDS - 1, False), (BACKLOG_GAP_SECONDS, True), (200, True)],
)
def test_a_big_backlog_only_needs_the_two_minute_gap(seconds_ago: float, launches: bool) -> None:
    decision = decide(
        state(seconds_ago), now=NOW, new_events=BACKLOG_EVENTS + 1, run_in_progress=False
    )
    assert decision.launch is launches


def test_exactly_the_backlog_threshold_is_not_yet_a_backlog() -> None:
    assert not decide(state(200), now=NOW, new_events=BACKLOG_EVENTS, run_in_progress=False).launch


def test_the_cursor_round_trips_and_an_empty_cursor_is_a_fresh_start() -> None:
    original = SensorState(4321, 1_700_000_000.5)
    assert SensorState.from_cursor(original.to_cursor()) == original
    assert SensorState.from_cursor(None) == SensorState()
    assert SensorState.from_cursor("") == SensorState()


def test_a_failed_last_run_is_retried_even_with_nothing_new() -> None:
    """The cursor moves at launch, so without this a failed run would strand its events."""
    waiting = decide(state(10), now=NOW, new_events=0, run_in_progress=False, last_run_failed=True)
    assert not waiting.launch
    assert "retry" in waiting.reason
    retry = decide(
        state(MIN_GAP_SECONDS + 1),
        now=NOW,
        new_events=0,
        run_in_progress=False,
        last_run_failed=True,
    )
    assert retry.launch
    assert "failed" in retry.reason


def test_a_failed_run_still_waits_while_another_run_is_in_progress() -> None:
    blocked = decide(
        state(10_000), now=NOW, new_events=0, run_in_progress=True, last_run_failed=True
    )
    assert not blocked.launch


def test_a_successful_last_run_with_nothing_new_still_means_no_run() -> None:
    assert not decide(
        state(10_000), now=NOW, new_events=0, run_in_progress=False, last_run_failed=False
    ).launch
