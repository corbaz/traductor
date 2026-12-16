"""Even-pace planning for the dubbed track.

A professional dub keeps one speaking pace across neighbouring sentences and lets a sentence that
runs long borrow the pause that follows it. This module plans exactly that, as pure functions:

* every sentence starts at its source start, or right after the previous dubbed sentence when that
  one is still speaking (an elastic timeline, measured on the video clock);
* the tempo of a sentence is the smallest one that keeps the sentences ahead of it (the lookahead
  window) from starting late, so the whole window shares it instead of each sentence getting its own;
* the tempo moves by small steps from one sentence to the next;
* a sentence that would end well before the next one starts, where the source keeps speaking, is
  eased a little (never more than a tenth below the shared tempo) so it fills its place instead of
  leaving a pause the source does not have.

The video itself is never slowed down and audio is never stretched after synthesis: the tempo is
handed to the speech engine (Piper ``length_scale``, or an online voice's rate).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

__all__ = [
    "SentenceLoad",
    "SourceSpeechRate",
    "TempoPlan",
    "TimelineConfig",
    "plan_tempo",
    "simulate_timeline",
    "window_lateness",
]


@dataclass(frozen=True)
class SentenceLoad:
    """One sentence on the video timeline and how long its dub lasts at tempo 1.0."""

    start_sec: float
    end_sec: float
    natural_sec: float


@dataclass(frozen=True)
class TimelineConfig:
    horizon_sec: float = 24.0
    """How far ahead of the sentence being planned the window reaches."""
    min_gap_sec: float = 0.10
    """Breath left between two dubbed sentences that follow each other without a pause."""
    borrow_late_sec: float = 1.2
    """How late a sentence may start because the one before it ran long (it borrows that time)."""
    settle_late_sec: float = 0.45
    """How late the window as a whole may end: borrowed time is given back within the window."""
    hard_late_sec: float = 2.0
    """Lateness that justifies leaving the comfortable tempo range."""
    max_shared_tempo: float = 1.25
    """Top of the comfortable range: speech still sounds unhurried."""
    rescue_tempo: float = 1.60
    """Absolute ceiling, for speech that cannot fit otherwise: fast, but nothing is left unsaid."""
    max_step: float = 0.06
    """Largest tempo change from one sentence to the next."""
    hold_band: float = 0.04
    """A tempo this little above what the window needs is kept, so the pace does not waver."""
    quantum: float = 0.01
    tail_sec: float = 0.8
    """After the last known sentence, the time by which its dub should be over."""
    ease_ratio: float = 0.10
    """How far below the shared tempo one sentence may go to fill its place."""
    min_tempo: float = 0.90
    """Slowest tempo an eased sentence is spoken at."""
    fill_gap_sec: float = 0.30
    """Pause an eased sentence still leaves before the next one."""
    ease_tail_sec: float = 0.30
    """How far past its own source end an eased sentence may reach."""


@dataclass(frozen=True)
class TempoPlan:
    shared: float
    """The pace of the window. Hand it back as ``previous_tempo`` when planning the next sentence."""
    tempo: float
    """The tempo to speak this sentence at: the shared one, or eased to fill its place."""


DEFAULT_CONFIG = TimelineConfig()

# A dub is heard at up to about 25 characters a second without sounding rushed (YouTube's own
# Spanish dub of the reference video runs at 23.6, single sentences up to 24.5). Past 30 it is
# only worth it to keep speech from being left unsaid.
COMFORTABLE_CHARS_PER_SEC = 25.0
FASTEST_CHARS_PER_SEC = 30.0


def config_for_voice(
    seconds_per_char: float,
    base: TimelineConfig = DEFAULT_CONFIG,
) -> TimelineConfig:
    """The plan for a voice that takes ``seconds_per_char`` at tempo 1.0.

    Tempo is relative to the voice, but what is heard is its speed: a slow voice can be sped up
    more than a fast one before it sounds rushed. The ceilings are set so every voice tops out at
    the same heard speed, within sane bounds.
    """
    pace = max(1e-3, float(seconds_per_char))
    shared = round(min(1.50, max(1.15, COMFORTABLE_CHARS_PER_SEC * pace)), 2)
    rescue = round(min(1.80, max(shared + 0.10, FASTEST_CHARS_PER_SEC * pace)), 2)
    return replace(base, max_shared_tempo=shared, rescue_tempo=rescue)


def simulate_timeline(
    output_free_sec: float | None,
    loads: Sequence[SentenceLoad],
    tempos: Sequence[float],
    playback_rate: float = 1.0,
    min_gap_sec: float = DEFAULT_CONFIG.min_gap_sec,
) -> list[tuple[float, float]]:
    """Where each dubbed sentence starts and ends on the video clock.

    ``output_free_sec`` is the video time at which the previous dubbed sentence ends (``None`` when
    nothing is speaking). ``playback_rate`` is the video's own speed: at 1.5x a dubbed second
    covers 1.5 s of video.
    """
    rate = max(0.25, float(playback_rate))
    free = float("-inf") if output_free_sec is None else float(output_free_sec) + min_gap_sec
    placed: list[tuple[float, float]] = []
    for load, tempo in zip(loads, tempos, strict=True):
        start = max(load.start_sec, free)
        end = start + (max(0.0, load.natural_sec) / max(0.1, tempo)) * rate
        placed.append((start, end))
        free = end + min_gap_sec
    return placed


def window_lateness(
    output_free_sec: float | None,
    window: Sequence[SentenceLoad],
    boundary_sec: float,
    tempo: float,
    playback_rate: float = 1.0,
    min_gap_sec: float = DEFAULT_CONFIG.min_gap_sec,
) -> tuple[float, float]:
    """The delays a window's own tempo is answerable for, in seconds of video: ``(start, end)``.

    ``start`` is the latest start among the sentences after the first (the first one's start is
    inherited from what came before). ``end`` is how far the window's last dub passes
    ``boundary_sec``, the start of the first sentence after the window.
    """
    if not window:
        return 0.0, 0.0
    placed = simulate_timeline(
        output_free_sec, window, [tempo] * len(window), playback_rate, min_gap_sec
    )
    start_late = 0.0
    for load, (start, _end) in list(zip(window, placed, strict=True))[1:]:
        start_late = max(start_late, start - load.start_sec)
    return start_late, max(0.0, placed[-1][1] + min_gap_sec - boundary_sec)


def _window(
    upcoming: Sequence[SentenceLoad], config: TimelineConfig
) -> tuple[list[SentenceLoad], float]:
    first = upcoming[0]
    window = [first]
    boundary: float | None = None
    for load in upcoming[1:]:
        if load.start_sec >= first.start_sec + config.horizon_sec:
            boundary = load.start_sec
            break
        window.append(load)
    if boundary is None:
        boundary = window[-1].end_sec + config.tail_sec
    return window, boundary


def _grid(low: float, high: float, quantum: float) -> list[float]:
    steps = max(0, int(round((high - low) / quantum)))
    return [round(low + index * quantum, 4) for index in range(steps + 1)]


def plan_tempo(
    output_free_sec: float | None,
    upcoming: Sequence[SentenceLoad],
    previous_tempo: float | None = None,
    playback_rate: float = 1.0,
    config: TimelineConfig = DEFAULT_CONFIG,
) -> TempoPlan:
    """Tempo for ``upcoming[0]``: 1.0 is the voice's own pace, 1.2 is 20% faster.

    ``upcoming`` holds the sentence to plan followed by the ones after it, with measured or
    estimated ``natural_sec``. The shared tempo is the smallest one of the comfortable range that
    lets the window end on time, a long sentence borrowing from the next one on the way; beyond
    that range it only rises as far as lateness forces it to.
    """
    if not upcoming:
        return TempoPlan(1.0, 1.0)
    shared = _shared_tempo(output_free_sec, upcoming, previous_tempo, playback_rate, config)
    return TempoPlan(shared, _eased_tempo(output_free_sec, upcoming, shared, playback_rate, config))


def _shared_tempo(
    output_free_sec: float | None,
    upcoming: Sequence[SentenceLoad],
    previous_tempo: float | None,
    playback_rate: float,
    config: TimelineConfig,
) -> float:
    window, boundary = _window(upcoming, config)

    def late(tempo: float) -> tuple[float, float]:
        return window_lateness(
            output_free_sec, window, boundary, tempo, playback_rate, config.min_gap_sec
        )

    chosen: float | None = None
    for tempo in _grid(1.0, config.max_shared_tempo, config.quantum):
        start_late, end_late = late(tempo)
        if start_late <= config.borrow_late_sec and end_late <= config.settle_late_sec:
            chosen = tempo
            break
    if chosen is None:
        chosen = config.rescue_tempo
        for tempo in _grid(config.max_shared_tempo, config.rescue_tempo, config.quantum):
            if max(late(tempo)) <= config.hard_late_sec:
                chosen = tempo
                break

    if previous_tempo is not None:
        if previous_tempo - config.hold_band <= chosen < previous_tempo:
            chosen = previous_tempo
        else:
            stepped = min(
                max(chosen, previous_tempo - config.max_step), previous_tempo + config.max_step
            )
            if stepped < chosen:
                # The step is kept unless it would make the very next sentence start past the
                # hard limit; further ahead, the following plans keep stepping.
                near = window[:2]
                near_boundary = window[2].start_sec if len(window) > 2 else boundary
                next_late = window_lateness(
                    output_free_sec, near, near_boundary, stepped, playback_rate, config.min_gap_sec
                )
                if max(next_late) > config.hard_late_sec:
                    stepped = chosen
            chosen = stepped
    return round(min(config.rescue_tempo, max(1.0, chosen)), 2)


def _eased_tempo(
    output_free_sec: float | None,
    upcoming: Sequence[SentenceLoad],
    shared: float,
    playback_rate: float,
    config: TimelineConfig,
) -> float:
    first = upcoming[0]
    start = first.start_sec
    if output_free_sec is not None:
        start = max(start, output_free_sec + config.min_gap_sec)
    target_end = first.end_sec + config.ease_tail_sec
    if len(upcoming) > 1:
        target_end = min(target_end, upcoming[1].start_sec - config.fill_gap_sec)
    room = target_end - start
    if room <= 0.0:
        return shared
    filling = (max(0.0, first.natural_sec) * max(0.25, float(playback_rate))) / room
    slowest = max(config.min_tempo, shared * (1.0 - config.ease_ratio))
    return round(min(shared, max(slowest, filling)), 2)


class SourceSpeechRate:
    """Estimates how long a sentence's dub lasts at tempo 1.0 from its source text.

    Sentences further ahead are planned before they are translated and spoken, so their length is
    estimated from the source text and corrected with every dub actually synthesized.
    """

    def __init__(self, seconds_per_char: float = 0.052, weight: float = 0.25) -> None:
        self._seconds_per_char = float(seconds_per_char)
        self._weight = float(weight)
        self._observed = 0

    @property
    def seconds_per_char(self) -> float:
        return self._seconds_per_char

    def estimate(self, source_text: str) -> float:
        return max(0.4, len(source_text.strip()) * self._seconds_per_char)

    def observe(self, source_text: str, natural_sec: float) -> None:
        chars = len(source_text.strip())
        if chars < 20 or natural_sec <= 0.0:
            return
        sample = natural_sec / chars
        if not 0.02 <= sample <= 0.15:
            return
        # The first sentences count fully (a plain average): the starting value is only a guess.
        self._observed += 1
        weight = max(self._weight, 1.0 / self._observed)
        self._seconds_per_char += weight * (sample - self._seconds_per_char)
