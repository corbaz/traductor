"""The dub reaches the headset through a buffer long enough to ride out a busy moment.

Measured on the user's headsets (WASAPI, silence played the way the app plays): the stream was
opened with a 22 ms buffer, and one write was held up for 94 to 141 ms while other threads worked,
so the output ran dry and the voice crackled ("algunas voces siguen con un poco de chirrido").
"""

from __future__ import annotations

import numpy as np
import pytest

from traductor.adapters.audio import streams
from traductor.adapters.audio.streams import DirectHeadsetPlaybackStream

DEVICE_RATE = 48000


class _FakeOutputStream:
    opened: list[dict] = []
    streams: list["_FakeOutputStream"] = []
    refuse_explicit_latency = False

    def __init__(self, **kwargs) -> None:
        if _FakeOutputStream.refuse_explicit_latency and "latency" in kwargs:
            raise ValueError("this device does not take that latency")
        _FakeOutputStream.opened.append(kwargs)
        latency = kwargs.get("latency")
        self.latency = float(latency) if isinstance(latency, (int, float)) else 0.022
        self.active = False
        self.written_frames = 0
        self.aborted = False
        self.peaks: list[float] = []
        _FakeOutputStream.streams.append(self)

    def start(self) -> None:
        self.active = True

    def write(self, block: np.ndarray) -> bool:
        self.written_frames += block.shape[0]
        self.peaks.append(round(float(np.max(np.abs(block))), 4))
        return False

    def abort(self) -> None:
        self.aborted = True
        self.active = False

    def stop(self) -> None:
        self.active = False

    def close(self) -> None:
        self.active = False


class _FakeSoundDevice:
    OutputStream = _FakeOutputStream

    @staticmethod
    def query_devices(_index: int) -> dict:
        return {"default_samplerate": float(DEVICE_RATE), "max_output_channels": 2}


@pytest.fixture(autouse=True)
def fake_sound_device(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeOutputStream.opened = []
    _FakeOutputStream.streams = []
    _FakeOutputStream.refuse_explicit_latency = False
    monkeypatch.setattr(streams, "sd", _FakeSoundDevice)


def _speech(seconds: float) -> np.ndarray:
    return np.full(int(seconds * DEVICE_RATE), 0.1, dtype=np.float32)


def test_the_headset_is_opened_with_a_buffer_that_rides_out_a_busy_moment() -> None:
    DirectHeadsetPlaybackStream().play_pcm("sd:7", _speech(1.0), DEVICE_RATE)

    latency = _FakeOutputStream.opened[0].get("latency")
    # Longer than the longest write hold-up measured (141 ms), and never the device's shortest.
    assert isinstance(latency, float) and 0.2 <= latency <= 0.4


def test_a_whole_sentence_is_reported_as_played_in_full() -> None:
    played = DirectHeadsetPlaybackStream().play_pcm("sd:7", _speech(1.0), DEVICE_RATE)

    assert played == pytest.approx(1.0, abs=0.01)


def test_a_sentence_cut_short_reports_what_was_heard_not_what_was_still_in_the_buffer() -> None:
    # On a pause the buffer is thrown away: speech handed to it but not yet heard must be said
    # again when the video plays, so it is not counted as played.
    checks = {"count": 0}

    def pause_after_half_a_second() -> bool:
        checks["count"] += 1
        return checks["count"] > 22  # two checks before the first block, then one per 25 ms block

    playback = DirectHeadsetPlaybackStream()
    played = playback.play_pcm("sd:7", _speech(2.0), DEVICE_RATE, should_abort=pause_after_half_a_second)

    written = 20 * 0.025
    buffered = _FakeOutputStream.opened[0]["latency"]
    assert played == pytest.approx(written - buffered, abs=0.03)


def test_a_cut_right_at_the_start_never_reports_less_than_nothing() -> None:
    checks = {"count": 0}

    def pause_at_once() -> bool:
        checks["count"] += 1
        return checks["count"] > 4

    played = DirectHeadsetPlaybackStream().play_pcm("sd:7", _speech(2.0), DEVICE_RATE, should_abort=pause_at_once)

    assert played == 0.0


def test_a_device_that_refuses_the_buffer_still_plays() -> None:
    _FakeOutputStream.refuse_explicit_latency = True

    played = DirectHeadsetPlaybackStream().play_pcm("sd:7", _speech(1.0), DEVICE_RATE)

    assert played == pytest.approx(1.0, abs=0.01)
    assert "latency" not in _FakeOutputStream.opened[0]


def test_the_end_of_a_sentence_is_waited_for_so_a_late_pause_still_cuts_it() -> None:
    # The last quarter of a second is in the buffer when everything has been handed over.
    speech = _speech(0.5)
    blocks = 20
    checks = {"count": 0}

    def pause_once_all_is_handed_over() -> bool:
        checks["count"] += 1
        return checks["count"] > 2 + blocks

    playback = DirectHeadsetPlaybackStream()
    played = playback.play_pcm("sd:7", speech, DEVICE_RATE, should_abort=pause_once_all_is_handed_over)

    assert 0.2 <= played < 0.5


def test_stop_cuts_a_sentence_whose_end_is_still_in_the_buffer() -> None:
    import threading
    import time

    playback = DirectHeadsetPlaybackStream()
    result: dict[str, float] = {}
    worker = threading.Thread(
        target=lambda: result.update(played=playback.play_pcm("sd:7", _speech(0.5), DEVICE_RATE))
    )
    worker.start()
    time.sleep(0.05)  # everything is handed over at once here; the end is being waited for
    started = time.monotonic()
    playback.stop()
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert time.monotonic() - started < 0.15
    assert result["played"] < 0.5


# --- How loud the voice is played -------------------------------------------------------------


def test_the_voice_is_played_as_loud_as_it_is_set() -> None:
    playback = DirectHeadsetPlaybackStream()
    playback.play_pcm("sd:7", _speech(0.5), DEVICE_RATE)
    full = set(_FakeOutputStream.streams[0].peaks)
    assert full == {0.1}  # untouched until a volume is set

    playback.set_volume(0.5)
    playback.play_pcm("sd:7", _speech(0.5), DEVICE_RATE)
    assert set(_FakeOutputStream.streams[0].peaks[-20:]) == {0.05}

    playback.set_volume(0.0)
    playback.play_pcm("sd:7", _speech(0.5), DEVICE_RATE)
    assert set(_FakeOutputStream.streams[0].peaks[-20:]) == {0.0}  # silenced, and still "said" in time


def test_a_volume_changed_while_a_sentence_is_said_is_heard_from_the_next_block() -> None:
    playback = DirectHeadsetPlaybackStream()
    checks = {"count": 0}

    def turn_it_down_half_way() -> bool:
        checks["count"] += 1
        if checks["count"] == 23:  # two checks before the first block, then one per 25 ms block
            playback.set_volume(0.25)
        return False

    played = playback.play_pcm("sd:7", _speech(1.0), DEVICE_RATE, should_abort=turn_it_down_half_way)

    peaks = _FakeOutputStream.streams[0].peaks
    assert played == pytest.approx(1.0, abs=0.01)
    assert set(peaks[:20]) == {0.1} and set(peaks[20:]) == {0.025}


def test_a_volume_out_of_range_is_brought_into_it() -> None:
    playback = DirectHeadsetPlaybackStream()
    for asked, kept in ((3.0, 1.0), (-1.0, 0.0), (float("nan"), 1.0)):
        playback.set_volume(asked)
        playback.play_pcm("sd:7", _speech(0.1), DEVICE_RATE)
        assert _FakeOutputStream.streams[0].peaks[-1] == pytest.approx(0.1 * kept), asked
