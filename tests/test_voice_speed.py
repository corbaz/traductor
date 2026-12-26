"""Our voice goes at the speed of the video, faster or slower, at its own pitch.

The pill's arrows take the video from a quarter of its speed to twice as fast. The voice planned for
the normal speed fell behind from 1.5x on and left whole sentences unsaid at 2x, and ran ahead of
the subtitles below 1x.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from tests.simulated_video import SimulatedVideo
from tests.test_audio_wish_follow import HEADSET, SINK, _Mt, _Router
from traductor.adapters.audio.dsp import speech_at_speed
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application import youtube_prebuffer_orchestrator as orchestrator_module
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator

RATE = 16_000
UNHURRIED = 1 / 0.9  # a sentence with time to spare is said a tenth slower, as it always was
REAL_SENTENCES = Path(__file__).parent / "fixtures" / "reference_sentences_300s.json"


def _tone(seconds: float, hertz: float = 200.0) -> np.ndarray:
    t = np.arange(int(RATE * seconds), dtype=np.float32) / RATE
    return (0.4 * np.sin(2.0 * np.pi * hertz * t)).astype(np.float32)


def _pitch(samples: np.ndarray) -> float:
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(samples.size)))
    return float(np.argmax(spectrum) * RATE / samples.size)


# --- Faster or slower at the same pitch -------------------------------------------------------


@pytest.mark.parametrize("speed", [0.25, 0.5, 0.75, 1.1, 1.25, 1.5, 1.75, 2.0, 3.0])
def test_speech_takes_the_exact_length_at_its_own_pitch(speed: float) -> None:
    changed = speech_at_speed(_tone(4.0), RATE, speed)

    assert changed.dtype == np.float32 and changed.ndim == 1
    assert changed.size / RATE == pytest.approx(4.0 / speed, rel=0.02)
    assert _pitch(changed) == pytest.approx(200.0, abs=2.0)
    assert 0.3 < float(np.abs(changed).max()) <= 1.0  # as loud as it was


def test_speech_at_the_normal_speed_is_left_as_it_is() -> None:
    voice = _tone(0.5)
    assert speech_at_speed(voice, RATE, 1.0) is voice
    assert speech_at_speed(np.empty(0, dtype=np.float32), RATE, 2.0).size == 0


# --- A whole dub ------------------------------------------------------------------------------


class _Video(SimulatedVideo):
    """A video at the viewer's speed, with what the viewer does while a sentence is said."""

    def __init__(self, monkeypatch, duration_sec: float, speed: float) -> None:
        super().__init__(monkeypatch, title="Talk", duration_sec=duration_sec)
        self.speed = speed
        self.elapsed_sec = 0.0
        self.viewer: list[tuple[float, object]] = []  # (at this second of the video, does this)
        dub_time = orchestrator_module.time
        # The time the dub spends saying a sentence goes by for whoever looks at the clock.
        monkeypatch.setattr(type(dub_time), "monotonic", lambda _self: time.monotonic() + self.elapsed_sec, raising=False)

    def advance(self, seconds: float) -> None:
        self.elapsed_sec += seconds
        super().advance(seconds * self.speed)
        while self.viewer and self.position_sec >= self.viewer[0][0]:
            self.viewer.pop(0)[1]()


class _Bridge:
    """The browser's side: the video's own clock and speed, and what the app asks of it."""

    is_connected = True
    tab_can_mute = True
    voice_volume = 1.0

    def __init__(self, video: _Video) -> None:
        self._video = video

    @property
    def last_reported_rate(self) -> float:
        return self._video.speed

    def get_live_clock(self):
        return self._video.get_media_clock()

    def queue_action(self, action: str) -> None:
        self._video.resume_media() if action == "play" else self._video.pause_media()

    def queue_seek_and_pause(self, position_sec: float) -> None:
        self._video.position_sec = float(position_sec)
        self._video.pause_media()

    def request_browser_captions(self, *_a: object, **_k: object) -> list[RawSubtitleCue]:
        return []

    def __getattr__(self, name: str):
        return lambda *_a, **_k: None


class _Speaker:
    """Where the dub is played: time goes by with it, and it stops when it is told to."""

    def __init__(self, video: _Video) -> None:
        self._video = video
        self.played: list[tuple[float, np.ndarray, float]] = []  # (video second, sound, seconds heard)
        self.closing = lambda: None  # what happens while a sentence that was cut is being closed

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id
        started, total, heard = self._video.position_sec, samples.shape[0] / float(sample_rate), 0.0
        while heard < total and not should_abort():
            step = min(0.05, total - heard)
            self._video.advance(step)
            heard += step
        self.played.append((started, samples, heard))
        if heard < total:
            self.closing()
        return heard

    def stop(self) -> None:
        return None


class _Fetcher:
    def __init__(self, cues: list[RawSubtitleCue]) -> None:
        self._cues = cues

    def fetch_cues(self, _query: str, source_lang: str = "en", **_k: object) -> list[RawSubtitleCue]:
        del source_lang
        return list(self._cues)


class _Voice:
    """Says each sentence in the seconds it takes, by the number written in it."""

    def __init__(self, seconds: list[float]) -> None:
        self._seconds = seconds

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        return _tone(sum(self._seconds[int(n)] for n in re.findall(r"\d+", text)) * length_scale), RATE


def _dub(monkeypatch, tmp_path: Path, sentences: list[tuple[float, float, float]], speed: float, viewer=(), closing=None, on_info=None):
    """Dubs the sentences (start, end, seconds the voice takes) at a speed. Gives back what was
    said and when, as (number, video second), and the speaker."""
    video = _Video(monkeypatch, duration_sec=sentences[-1][1] + 20.0, speed=speed)
    video.viewer = [(at, lambda act=act: act(video)) for at, act in viewer]
    speaker, said, over = _Speaker(video), [], threading.Event()
    if closing is not None:
        speaker.closing = lambda: closing(video)

    def _on_translation(event) -> None:
        for number in re.findall(r"\d+", event.translated_text):
            said.append((int(number), video.position_sec))

    cues = [RawSubtitleCue(start, end, f"This is sentence number {n}.") for n, (start, end, _) in enumerate(sentences)]
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=video,
        transcript_fetcher=_Fetcher(cues),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Voice([s[2] for s in sentences]),
        speed_bridge=_Bridge(video),
        on_translation=_on_translation,
        on_info=on_info,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url="https://www.youtube.com/watch?v=FFF66666666", headset=HEADSET, sink=SINK)
        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline and video.position_sec < sentences[-1][1] + 6.0:
            over.wait(0.02)
        assert video.position_sec >= sentences[-1][1] + 6.0, f"the video stopped at {video.position_sec:.1f}"
    finally:
        orch.stop()
    return said, speaker


@pytest.mark.parametrize("speed", [1.5, 2.0])
def test_every_sentence_of_a_real_talk_is_said_at_a_faster_speed(monkeypatch, tmp_path: Path, speed: float) -> None:
    talk = json.loads(REAL_SENTENCES.read_text(encoding="utf-8"))[:30]
    sentences = [(s["start"], s["end"], s["natural_sec"]) for s in talk]

    said, speaker = _dub(monkeypatch, tmp_path, sentences, speed)

    assert [number for number, _ in said] == list(range(len(sentences)))
    late = [at - sentences[number][0] for number, at in said]
    assert max(late) < 2.5, late
    assert all(_pitch(sound) == pytest.approx(200.0, abs=6.0) for _, sound, _ in speaker.played)


def test_nothing_is_done_to_the_voice_at_the_normal_speed(monkeypatch, tmp_path: Path) -> None:
    def _never(*_a: object) -> np.ndarray:
        raise AssertionError("the voice was changed")

    monkeypatch.setattr(orchestrator_module, "speech_at_speed", _never)
    said, speaker = _dub(monkeypatch, tmp_path, [(1.0, 4.0, 2.5), (5.0, 8.0, 2.5)], 1.0)

    assert [number for number, _ in said] == [0, 1]
    assert [sound.size / RATE for _, sound, _ in speaker.played] == pytest.approx([2.5 * UNHURRIED] * 2, abs=0.05)


@pytest.mark.parametrize("speed", [0.25, 0.5, 0.75, 1.25, 1.5, 1.75, 2.0])
def test_at_every_speed_a_sentence_fills_the_same_stretch_of_the_video(
    monkeypatch, tmp_path: Path, speed: float
) -> None:
    said, speaker = _dub(monkeypatch, tmp_path, [(1.0, 4.0, 2.5), (5.0, 8.0, 2.5)], speed)

    assert [number for number, _ in said] == [0, 1]
    assert [at for _, at in said] == pytest.approx([1.0, 5.0], abs=0.15)
    on_the_video = [heard * speed for _, _, heard in speaker.played]
    assert on_the_video == pytest.approx([2.5 * UNHURRIED] * 2, abs=0.1)


@pytest.mark.parametrize(("before", "after"), [(1.0, 2.0), (2.0, 1.0), (1.0, 1.25), (1.25, 0.75), (1.0, 0.25)])
def test_a_speed_changed_in_the_middle_of_a_sentence_is_taken_at_once(
    monkeypatch, tmp_path: Path, before: float, after: float
) -> None:
    def _change(video: _Video) -> None:
        video.speed = after

    # Ten seconds in one breath: read with the old speed, the video would seem to have jumped.
    said, speaker = _dub(monkeypatch, tmp_path, [(1.0, 11.0, 10.0), (12.0, 15.0, 2.0)], before, viewer=[(2.0, _change)])

    assert [number for number, _ in said] == [0, 1]
    (_, _, first_heard), (_, rest, rest_heard), _last = speaker.played
    assert first_heard * before == pytest.approx(1.0, abs=0.2)
    assert rest_heard == pytest.approx(rest.size / RATE)
    assert rest_heard * after == pytest.approx(9.0, abs=0.3)  # what was left of it when it changed


def test_a_speed_that_changes_and_comes_back_loses_nothing_of_the_sentence(monkeypatch, tmp_path: Path) -> None:
    def _faster(video: _Video) -> None:
        video.speed = 2.0

    def _back(video: _Video) -> None:
        video.speed = 1.0

    # Back at the first speed before the sound that was cut has even closed.
    said, speaker = _dub(
        monkeypatch, tmp_path, [(1.0, 11.0, 10.0), (12.0, 15.0, 2.0)], 1.0, viewer=[(3.0, _faster)], closing=_back
    )

    assert [number for number, _ in said] == [0, 1]
    whole = speaker.played[0][1].size / RATE
    assert speaker.played[0][2] + speaker.played[1][2] == pytest.approx(whole, abs=0.1)


def test_a_tail_too_short_to_speed_up_is_counted_as_it_is_said() -> None:
    tail = _tone(0.01)
    said, speed = YoutubePreBufferOrchestrator._at_speed(MagicMock(), tail, RATE, 4.0)
    assert said.size * speed == pytest.approx(tail.size, abs=RATE * 0.002)


def test_a_fast_sentence_that_was_paused_goes_on_from_where_it_was(monkeypatch, tmp_path: Path) -> None:
    def _pause(video: _Video) -> None:
        video.pause_media()
        threading.Timer(0.3, video.resume_media).start()

    said, speaker = _dub(monkeypatch, tmp_path, [(1.0, 9.0, 8.0), (12.0, 15.0, 2.0)], 2.0, viewer=[(5.0, _pause)])

    assert [number for number, _ in said] == [0, 1]
    (_, _, first_heard), (_, rest, _), _last = speaker.played
    assert first_heard == pytest.approx(2.0, abs=0.15)  # four seconds of it, twice as fast
    assert rest.size / RATE == pytest.approx(2.0, abs=0.15)  # and the other four


def test_a_voice_that_cannot_be_sped_up_is_still_said(monkeypatch, tmp_path: Path) -> None:
    def _broken(*_a: object) -> np.ndarray:
        raise RuntimeError("no such filter")

    monkeypatch.setattr(orchestrator_module, "speech_at_speed", _broken)
    told: list[str] = []
    said, speaker = _dub(
        monkeypatch, tmp_path, [(1.0, 4.0, 2.5), (8.0, 11.0, 2.5), (14.0, 17.0, 2.5)], 2.0, on_info=told.append
    )

    assert [number for number, _ in said] == [0, 1, 2]
    assert len(speaker.played) == 3  # each in one go
    assert [text for text in told if "cannot" in text] == [
        "Our voice cannot follow the speed of the video on this computer (no such filter)"
    ]  # once, not for every sentence


def test_a_voice_that_cannot_be_sped_up_is_planned_for_the_speed_of_the_video(monkeypatch, tmp_path: Path) -> None:
    def _broken(*_a: object) -> np.ndarray:
        raise RuntimeError("no such filter")

    monkeypatch.setattr(orchestrator_module, "speech_at_speed", _broken)
    dense = [(n * 3.0, n * 3.0 + 2.9, 2.8) for n in range(16)]
    _, speaker = _dub(monkeypatch, tmp_path, dense, 1.5)

    # Said faster by the voice itself, as far as it goes, once it is known that nothing else will.
    # (Two of these short sentences are said together: 5.6 s at the voice's own pace.)
    assert speaker.played[0][1].size / RATE > 5.5
    assert min(sound.size / RATE for _, sound, _ in speaker.played) < 5.6 / 1.3
