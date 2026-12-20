"""A sentence whose voice is not ready when the video reaches it.

The video waits for it and the pill says why; however long it takes, the dub goes on with it and
with the sentences after it.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np

from tests.test_audio_wish_follow import (  # noqa: F401 - `bridge` is the fixture
    HEADSET,
    SINK,
    _Fetcher,
    _Mt,
    _Router,
    _sync,
    _Transport,
    _Tts,
    bridge,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application import youtube_prebuffer_orchestrator as orchestrator_module
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator

URL = "https://www.youtube.com/watch?v=FFF66666666"
CUES = [
    RawSubtitleCue(0.2, 1.6, "Primera frase."),
    RawSubtitleCue(6.0, 7.4, "La frase que tarda."),  # past what is prepared before the dub starts
    RawSubtitleCue(8.0, 9.4, "La frase de después."),
]
WAITING = "Leyendo lo que sigue..."


class _Speaker:
    """Where the dub is played: remembers every sentence it was given."""

    def __init__(self) -> None:
        self.played = 0

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id, should_abort
        self.played += 1
        time.sleep(0.05)
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


class _LateTts(_Tts):
    """The second sentence's voice arrives only when the test lets it."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        if "tarda" in text:
            self.release.wait(timeout=20.0)
        return super().synthesize_spanish(text, length_scale)


def _playing_tab(server, stop: threading.Event, seen: list[dict], extra: dict | None = None) -> threading.Thread:
    """A tab whose video plays, and pauses, plays and holds as the app tells it.

    `extra` is sent with every tick, as it stands at that moment (the player's volume, say).
    """

    def _run() -> None:
        pos, paused, last = 0.0, False, time.monotonic()
        while not stop.is_set():
            now = time.monotonic()
            if not paused:
                pos += now - last
            last = now
            try:
                fields = {"url": URL, **(extra or {})}  # another video, when the test says so
                reply = _sync(server, tab_id=77, currentTime=pos, paused=paused, **fields)
            except Exception:
                time.sleep(0.03)
                continue
            hold = reply.get("hold_paused_at")
            if isinstance(hold, (int, float)):
                pos, paused = float(hold), True
            elif reply.get("action") == "pause":
                paused = True
            elif reply.get("action") == "play":
                paused = False
            seen.append({"busy": reply.get("busy_message"), "paused": paused, "pos": pos})
            time.sleep(0.03)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread


def _until(condition, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.03)
    return False


def test_a_sentence_that_is_late_is_waited_for_and_the_dub_goes_on(bridge, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(orchestrator_module, "_CHUNK_WAIT_SEC", 0.3)  # several waits fit in the test
    stop, seen, speaker, tts = threading.Event(), [], _Speaker(), _LateTts()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: tts,
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)

        # The video reaches the late sentence: it waits, and the pill says why.
        assert _until(lambda: any(tick["busy"] == WAITING for tick in seen), timeout=15.0)
        assert seen[-1]["paused"] is True
        waited_at = seen[-1]["pos"]
        time.sleep(1.2)  # much longer than one wait
        assert seen[-1]["busy"] == WAITING and seen[-1]["paused"] is True
        assert abs(seen[-1]["pos"] - waited_at) < 0.3  # the video did not go on without the voice
        assert speaker.played == 1

        tts.release.set()

        assert _until(lambda: speaker.played == 3, timeout=10.0)  # the late sentence, and the one after it
        assert _until(lambda: seen[-1]["busy"] == "" and seen[-1]["paused"] is False, timeout=3.0)
    finally:
        tts.release.set()
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


class _FailingTts(_Tts):
    """The voice of the second sentence fails every time it is asked for."""

    def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0):
        if "tarda" in spanish_text:
            raise RuntimeError("the voice engine failed on this sentence")
        return super().synthesize_spanish(spanish_text, length_scale)


def test_a_sentence_whose_voice_keeps_failing_is_not_waited_for_ever(bridge, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(orchestrator_module, "_CHUNK_WAIT_SEC", 0.5)
    stop, seen, speaker = threading.Event(), [], _Speaker()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _FailingTts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
        on_error=lambda _message: None,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        # The second sentence is due some six seconds in: the video waits for it, then goes on.
        assert _until(lambda: any(t["busy"] == WAITING for t in seen), timeout=12.0)
        assert _until(lambda: seen[-1]["busy"] == "" and not seen[-1]["paused"], timeout=6.0), seen[-1]
        time.sleep(1.0)
        assert seen[-1]["busy"] == "" and not seen[-1]["paused"]  # and it stays so
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


class _HungTts(_Tts):
    """The voice of the second sentence never answers: no sound, no error."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0):
        if "tarda" in spanish_text:
            self.release.wait()
        return super().synthesize_spanish(spanish_text, length_scale)


def test_a_sentence_whose_voice_never_answers_is_not_waited_for_ever(bridge, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(orchestrator_module, "_CHUNK_WAIT_SEC", 0.3)
    monkeypatch.setattr(orchestrator_module, "_CHUNK_STUCK_SEC", 1.0, raising=False)
    stop, seen, speaker, tts = threading.Event(), [], _Speaker(), _HungTts()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: tts,
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _until(lambda: any(t["busy"] == WAITING for t in seen), timeout=12.0)
        assert _until(lambda: seen[-1]["busy"] == "" and not seen[-1]["paused"], timeout=6.0), seen[-1]
        time.sleep(1.0)
        assert seen[-1]["busy"] == "" and not seen[-1]["paused"]  # and it stays so
    finally:
        tts.release.set()
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_seek_made_before_a_late_sentence_does_not_let_the_video_go_on_without_it(
    bridge, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(orchestrator_module, "_CHUNK_WAIT_SEC", 0.3)
    stop, seen, speaker, tts = threading.Event(), [], _Speaker(), _LateTts()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: tts,
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        # Between the first sentence and the late one the viewer moves the video a little.
        assert _until(lambda: speaker.played == 1 and seen[-1]["pos"] >= 2.5 and not seen[-1]["paused"], timeout=12.0)
        _sync(bridge, tab_id=77, url=URL, currentTime=seen[-1]["pos"], event="seeked")

        assert _until(lambda: any(tick["busy"] == WAITING for tick in seen), timeout=15.0)
        time.sleep(0.3)
        waited_at = seen[-1]["pos"]
        time.sleep(1.5)
        assert seen[-1]["busy"] == WAITING and seen[-1]["paused"] is True
        assert abs(seen[-1]["pos"] - waited_at) < 0.3  # the video did not go on without the voice

        tts.release.set()
        assert _until(lambda: speaker.played == 3, timeout=10.0)
    finally:
        tts.release.set()
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)
