"""Even-pace planning: one shared tempo for neighbouring sentences on an elastic timeline."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from traductor.application.dub_timeline import (
    DEFAULT_CONFIG,
    SentenceLoad,
    SourceSpeechRate,
    TimelineConfig,
    config_for_voice,
    plan_tempo,
    simulate_timeline,
    window_lateness,
)

FIXTURE = Path(__file__).parent / "fixtures" / "reference_sentences_300s.json"


def _back_to_back(count: int, slot: float, natural: float) -> list[SentenceLoad]:
    """Sentences that follow each other, the source speaking until 0.2 s before the next one."""
    return [SentenceLoad(index * slot, index * slot + slot - 0.2, natural) for index in range(count)]


def _plan_all(
    loads: list[SentenceLoad],
    playback_rate: float = 1.0,
    config: TimelineConfig = TimelineConfig(),
) -> tuple[list[float], list[float], list[tuple[float, float]]]:
    """Plans sentence after sentence, the way the producer does: shared tempos, own tempos, places."""
    shared: list[float] = []
    tempos: list[float] = []
    placed: list[tuple[float, float]] = []
    free: float | None = None
    previous: float | None = None
    for index, load in enumerate(loads):
        plan = plan_tempo(free, loads[index:], previous, playback_rate, config)
        start, end = simulate_timeline(free, [load], [plan.tempo], playback_rate, config.min_gap_sec)[0]
        shared.append(plan.shared)
        tempos.append(plan.tempo)
        placed.append((start, end))
        free, previous = end, plan.shared
    return shared, tempos, placed


def test_speech_that_fits_its_place_keeps_the_voice_at_its_own_pace() -> None:
    loads = _back_to_back(count=8, slot=5.0, natural=4.7)

    shared, tempos, placed = _plan_all(loads)

    assert shared == [1.0] * 8
    assert tempos[:-1] == [1.0] * 7  # the last one has no sentence after it and may reach its tail
    assert [start for start, _ in placed] == [load.start_sec for load in loads]


def test_a_dense_stretch_shares_one_tempo_instead_of_one_per_sentence() -> None:
    # Sentences need 4.4, 5.6 and 3.9 s in 4.0 s slots: fitting each alone would mean 1.10x, 1.40x, 1.0x.
    naturals = [4.4, 5.6, 3.9, 4.4, 5.6, 3.9, 4.4, 5.6, 3.9, 4.4, 5.6, 3.9]
    loads = [SentenceLoad(index * 4.0, index * 4.0 + 3.8, natural) for index, natural in enumerate(naturals)]

    shared, tempos, placed = _plan_all(loads)

    assert max(shared) <= 1.25
    # While the stretch lasts (the last sentences already see the pause after it) the pace holds.
    assert max(shared[:9]) - min(shared[:9]) <= 0.06 + 1e-9
    assert all(abs(after - before) <= 0.06 + 1e-9 for before, after in zip(shared, shared[1:]))
    assert all(0.90 * pace - 0.006 <= own <= pace for pace, own in zip(shared, tempos))
    assert max(start - load.start_sec for load, (start, _) in zip(loads, placed)) <= 2.0


def test_a_long_sentence_borrows_the_pause_after_it_without_speeding_up() -> None:
    loads = [
        SentenceLoad(0.0, 3.8, 3.5),
        SentenceLoad(4.0, 7.8, 5.2),  # runs 1.2 s over its own slot
        SentenceLoad(11.0, 14.0, 3.0),  # the source pauses 3 s before this one
        SentenceLoad(15.0, 18.0, 3.0),
    ]

    shared, tempos, placed = _plan_all(loads)

    assert shared == [1.0, 1.0, 1.0, 1.0]
    assert tempos[1] == 1.0
    assert placed[1] == (4.0, pytest.approx(9.2))
    assert placed[2][0] == 11.0


def test_a_short_sentence_is_eased_to_fill_its_place_but_never_more_than_a_tenth() -> None:
    loads = [
        SentenceLoad(0.0, 6.8, 6.0),  # 6.0 s of speech where the source speaks for 6.8 s
        SentenceLoad(7.0, 13.8, 3.0),  # far too short: easing stops at a tenth
        SentenceLoad(14.0, 17.0, 3.0),
    ]

    shared, tempos, placed = _plan_all(loads)

    assert shared[:2] == [1.0, 1.0]
    assert tempos[0] == pytest.approx(0.90)  # ends at 6.67, leaving the 0.3 s breath
    assert placed[0][1] == pytest.approx(6.0 / 0.90)
    assert tempos[1] == pytest.approx(0.90)


def test_a_sentence_is_not_eased_into_a_pause_the_source_makes() -> None:
    loads = [
        SentenceLoad(0.0, 4.0, 3.9),  # the source stops at 4.0 and stays silent until 12.0
        SentenceLoad(12.0, 15.0, 3.0),
    ]

    _, tempos, placed = _plan_all(loads)

    assert tempos[0] == pytest.approx(0.91)  # reaches 4.3 at most: its own end plus the tail
    assert placed[0][1] <= 4.3 + 1e-6


def test_a_late_sentence_follows_the_previous_one_after_a_breath_and_never_overlaps() -> None:
    loads = [SentenceLoad(0.0, 2.8, 4.0), SentenceLoad(3.0, 5.8, 2.0)]

    placed = simulate_timeline(None, loads, [1.0, 1.0], min_gap_sec=0.1)

    assert placed[0] == (0.0, 4.0)
    assert placed[1] == (pytest.approx(4.1), pytest.approx(6.1))


def test_tempo_never_passes_the_ceiling_even_when_speech_cannot_fit() -> None:
    loads = _back_to_back(count=10, slot=3.0, natural=6.0)

    shared, tempos, _ = _plan_all(loads)

    assert max(tempos) == 1.60
    assert all(1.0 <= pace <= 1.60 for pace in shared)


def test_tempo_moves_by_small_steps_between_neighbours() -> None:
    loads = _back_to_back(count=10, slot=4.0, natural=4.7)

    plan = plan_tempo(None, loads, previous_tempo=1.0)

    assert plan.shared == pytest.approx(1.06)
    assert plan.tempo == pytest.approx(1.06)


def test_a_tempo_slightly_above_what_is_needed_is_kept_so_the_pace_does_not_waver() -> None:
    loads = _back_to_back(count=10, slot=4.0, natural=4.7)
    needed = plan_tempo(None, loads).shared

    assert plan_tempo(None, loads, previous_tempo=needed + 0.03).shared == pytest.approx(needed + 0.03)
    assert plan_tempo(None, loads, previous_tempo=needed + 0.10).shared == pytest.approx(needed + 0.04)


def test_a_small_step_gives_way_when_lateness_would_pass_the_hard_limit() -> None:
    loads = _back_to_back(count=10, slot=3.0, natural=6.0)

    # Already 1.9 s behind: a 0.06 step from 1.0 would let the next sentence start far too late.
    plan = plan_tempo(output_free_sec=1.9, upcoming=loads, previous_tempo=1.0)

    assert plan.shared == 1.60


def test_speech_far_too_long_for_its_place_is_sped_up_past_the_usual_range_rather_than_left_unsaid() -> None:
    # 5.8 s of speech for every 4.0 s of video, without a pause: 1.45x is what fits.
    loads = _back_to_back(count=12, slot=4.0, natural=5.8)

    shared, _, placed = _plan_all(loads)

    assert 1.40 < max(shared) <= 1.60
    assert max(start - load.start_sec for load, (start, _) in zip(loads, placed)) <= 2.0 + 1e-6


def test_a_faster_video_leaves_less_room_for_the_same_speech() -> None:
    loads = _back_to_back(count=8, slot=5.0, natural=4.2)

    at_normal_speed = plan_tempo(None, loads)
    at_one_and_a_half = plan_tempo(None, loads, playback_rate=1.5)

    assert at_normal_speed.shared == 1.0
    assert at_one_and_a_half.shared > 1.2


def test_lateness_reports_late_starts_after_the_first_sentence_and_the_window_end() -> None:
    window = [SentenceLoad(0.0, 3.8, 5.0), SentenceLoad(4.0, 7.8, 4.0)]

    start_late, end_late = window_lateness(None, window, boundary_sec=8.0, tempo=1.0, min_gap_sec=0.1)

    # Second starts at 5.1 (1.1 late) and ends at 9.1; with the breath it passes the boundary by 1.2.
    assert start_late == pytest.approx(1.1)
    assert end_late == pytest.approx(1.2)


def test_nothing_to_plan_is_the_voice_own_pace() -> None:
    plan = plan_tempo(None, [])

    assert (plan.shared, plan.tempo) == (1.0, 1.0)


def test_source_speech_rate_learns_from_what_was_actually_spoken() -> None:
    rate = SourceSpeechRate(seconds_per_char=0.050)
    text = "x" * 100

    assert rate.estimate(text) == pytest.approx(5.0)
    rate.observe(text, natural_sec=6.0)
    assert rate.estimate(text) == pytest.approx(6.0)  # the first sentence replaces the starting guess
    rate.observe(text, natural_sec=8.0)
    assert rate.estimate(text) == pytest.approx(7.0)  # then a plain average while there are few
    for _ in range(40):
        rate.observe(text, natural_sec=6.0)
    assert rate.estimate(text) == pytest.approx(6.0, abs=0.05)

    rate.observe("short", natural_sec=9.0)  # too short to tell anything
    rate.observe(text, natural_sec=0.0)
    assert rate.estimate(text) == pytest.approx(6.0, abs=0.05)


def test_reference_video_is_dubbed_at_an_even_pace_without_long_pauses() -> None:
    """Measured sentences of the reference video (first 300 s): the acceptance numbers of S4."""
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    loads = [SentenceLoad(row["start"], row["end"], row["natural_sec"]) for row in rows]

    shared, tempos, placed = _plan_all(loads)

    assert max(tempos) <= 1.30
    assert all(abs(after - before) <= 0.06 + 1e-9 for before, after in zip(shared, shared[1:]))
    assert all(0.90 * pace - 0.006 <= own <= pace for pace, own in zip(shared, tempos))
    assert max(start - load.start_sec for load, (start, _) in zip(loads, placed)) <= 2.0
    assert all(later[0] >= earlier[1] for earlier, later in zip(placed, placed[1:]))
    # Where the source speaks without a pause, the dub does not leave one of more than 1.5 s.
    for index in range(len(loads) - 1):
        source_pause = loads[index + 1].start_sec - loads[index].end_sec
        dub_pause = placed[index + 1][0] - placed[index][1]
        if source_pause <= 0.6:
            assert dub_pause <= 1.5, (index, dub_pause)


def test_a_slow_voice_may_be_sped_up_more_than_a_fast_one_up_to_the_same_spoken_speed() -> None:
    slow = config_for_voice(seconds_per_char=0.058)  # about 17 characters a second
    fast = config_for_voice(seconds_per_char=0.049)  # about 20 characters a second

    assert slow.max_shared_tempo > fast.max_shared_tempo
    # Both top out at the same speed as heard: about 25 characters a second.
    assert slow.max_shared_tempo / 0.058 == pytest.approx(25.0, abs=0.3)
    assert fast.max_shared_tempo / 0.049 == pytest.approx(25.0, abs=0.3)
    assert slow.rescue_tempo > slow.max_shared_tempo
    assert fast.rescue_tempo > fast.max_shared_tempo


def test_the_tempo_ceiling_stays_within_sane_bounds_for_any_voice() -> None:
    very_slow = config_for_voice(seconds_per_char=0.12)
    very_fast = config_for_voice(seconds_per_char=0.02)

    assert very_slow.max_shared_tempo == 1.50
    assert very_slow.rescue_tempo == 1.80
    assert very_fast.max_shared_tempo == 1.15
    assert very_fast.rescue_tempo == pytest.approx(1.25)
    # Everything else is the default plan.
    assert very_fast.borrow_late_sec == DEFAULT_CONFIG.borrow_late_sec
