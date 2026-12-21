"""Our voice is heard soon after it is asked for.

The video is let go once the sentences of the next few seconds are ready, a first reading that
lost its opening is made again, and the models are loaded when the app opens. The audio track
fetched ahead is in ``test_track_ahead.py``.
"""

from __future__ import annotations

from pathlib import Path
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from tests.test_doctor_window_and_tray_state import _make_tray
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.audio_track_transcriber import YouTubeAudioTrackSession
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue, extract_youtube_video_id
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application import model_manager
from traductor.application.model_manager import LocalModelManager, resolve_voice_profile
from traductor.application.youtube_prebuffer_orchestrator import (
    START_BUFFER_SEC,
    YoutubePreBufferOrchestrator,
)
from traductor.domain.models import CaptureSink, HeadsetProfile, MediaClockSnapshot

URL = "https://www.youtube.com/watch?v=AAA11111111"
LONG_OPENING = [
    RawSubtitleCue(0.0, 6.8, "A long opening sentence."),
    RawSubtitleCue(7.2, 10.7, "The second one."),
    RawSubtitleCue(11.0, 17.9, "The third one."),
    RawSubtitleCue(18.1, 21.9, "The fourth one."),
]
SHORT_OPENING = [
    RawSubtitleCue(0.0, 1.5, "Hello."),
    RawSubtitleCue(1.8, 4.5, "Welcome back."),
    RawSubtitleCue(5.5, 9.0, "Today we talk."),
    RawSubtitleCue(9.5, 13.0, "About many things."),
]
LATE_OPENING = [
    RawSubtitleCue(8.0, 11.0, "After the music."),
    RawSubtitleCue(11.5, 14.0, "We begin."),
]


class _Router:
    def supports_auto_routing(self) -> bool:
        return True

    def get_default_output_device_id(self) -> str:
        return "out"

    def set_default_output_device(self, _device: str) -> bool:
        return True


class _Playback:
    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id, should_abort
        time.sleep(0.02)
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


class _Tts:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        del length_scale
        self.spoken.append(text)
        return np.full(16000, 0.2, dtype=np.float32), 16000

    def said(self) -> list[str]:
        """Each sentence once, in the order it was first spoken."""
        return list(dict.fromkeys(self.spoken))


class _Mt:
    def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
        del source_lang, target_lang
        return text


class _Video:
    """The browser's video: where it is, and what was ready each time it was let go."""

    def __init__(self, tts: _Tts, position: float = 0.0) -> None:
        self._tts = tts
        self._position = position
        self.ready_when_let_go: list[list[str]] = []

    def pause_media(self) -> bool:
        return True

    def resume_media(self) -> bool:
        self.ready_when_let_go.append(self._tts.said())
        return True

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot:
        del include_url
        return MediaClockSnapshot("chrome", "Talk", "Channel", self._position, 1022.0, False, URL)


class _Track:
    """A video's audio track and what a reader makes of it.

    ``lost_with_hint`` is what the reader returns for the window at the start when it is given
    the video's title as a hint; ``None`` when the hint changes nothing.
    """

    def __init__(self, sentences: list[RawSubtitleCue], lost_with_hint: list[RawSubtitleCue] | None = None) -> None:
        self._sentences = sentences
        self._lost = lost_with_hint
        self.readings: list[tuple[float, bool]] = []

    def fetch_metadata_and_audio(self, youtube_url: str, source_lang: str = "en") -> YouTubeAudioTrackSession:
        return YouTubeAudioTrackSession(
            video_id=extract_youtube_video_id(youtube_url) or "",
            title="Talk",
            audio_path=Path("never-read.m4a"),
            duration_sec=1022.0,
            whisper_prompt="Talk, Draft Payment Reminders",
            protected_terms=["Duet"],
            source_lang=source_lang,
        )

    def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
        del asr
        hinted = bool(session.whisper_prompt)
        first_reading_place = not self.readings or start_sec == self.readings[0][0]
        self.readings.append((start_sec, hinted))
        if self._lost is not None and hinted and first_reading_place:
            return list(self._lost)
        return [c for c in self._sentences if c.end_sec > start_sec and c.start_sec < start_sec + window_sec]

    def readings_at_the_start(self) -> list[bool]:
        """Whether each reading of the first window was given the hint."""
        first = self.readings[0][0]
        return [hinted for start, hinted in self.readings if start == first]


def _dub(tmp_path: Path, track: _Track, position: float = 0.0, buffer_sec: float = START_BUFFER_SEC):
    tts = _Tts()
    video = _Video(tts, position)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=video,
        transcript_fetcher=object(),
        mt_provider=_Mt,
        tts_provider=lambda: tts,
        audio_transcriber=track,
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=buffer_sec,
        lookahead_buffer_seconds=60.0,
    )
    orch.start(
        youtube_url=URL,
        headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
        sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        base_length_scale=1.0,
    )
    return orch, tts, video


def _wait(condition, seconds: float = 6.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.03)
    return False


# --- The video is let go with what the next seconds need ---------------------------------------------


def test_the_video_is_let_go_once_the_sentence_of_the_next_seconds_is_ready(tmp_path: Path) -> None:
    orch, _tts, video = _dub(tmp_path, _Track(LONG_OPENING))
    try:
        assert video.ready_when_let_go[0] == ["A long opening sentence."]
    finally:
        orch.stop()


def test_every_sentence_that_begins_in_the_next_seconds_is_ready_first(tmp_path: Path) -> None:
    orch, _tts, video = _dub(tmp_path, _Track(SHORT_OPENING))
    try:
        assert video.ready_when_let_go[0] == ["Hello.", "Welcome back."]
    finally:
        orch.stop()


def test_the_sentences_after_them_are_prepared_while_the_video_plays(tmp_path: Path) -> None:
    orch, tts, _video = _dub(tmp_path, _Track(LONG_OPENING))
    try:
        assert _wait(lambda: tts.said() == [cue.text for cue in LONG_OPENING]), tts.said()
    finally:
        orch.stop()


def test_a_first_sentence_that_begins_later_is_still_ready_before_the_video_goes(tmp_path: Path) -> None:
    orch, _tts, video = _dub(tmp_path, _Track(LATE_OPENING))
    try:
        assert video.ready_when_let_go[0] == ["After the music."]
    finally:
        orch.stop()


def test_a_longer_start_buffer_still_prepares_all_it_covers(tmp_path: Path) -> None:
    orch, _tts, video = _dub(tmp_path, _Track(LONG_OPENING), buffer_sec=12.0)
    try:
        assert video.ready_when_let_go[0] == [cue.text for cue in LONG_OPENING[:3]]
    finally:
        orch.stop()


# --- A first reading that lost its opening -----------------------------------------------------------

FROM_FIVE_MINUTES = [
    RawSubtitleCue(300.0, 301.6, "And draft payment reminders."),
    RawSubtitleCue(301.8, 305.5, "Or ask it for a research brief."),
    RawSubtitleCue(305.8, 313.4, "Each task has its own page."),
]
ONLY_ITS_END = [RawSubtitleCue(320.2, 321.3, "and Draft Payment Reminders.")]


def test_a_first_reading_that_lost_its_opening_is_made_again_without_the_hint(tmp_path: Path) -> None:
    track = _Track(FROM_FIVE_MINUTES, lost_with_hint=ONLY_ITS_END)
    orch, tts, video = _dub(tmp_path, track, position=300.0)
    try:
        assert track.readings_at_the_start() == [True, False]
        assert video.ready_when_let_go[0] == ["And draft payment reminders.", "Or ask it for a research brief."]
        assert "and Draft Payment Reminders." not in tts.said()
    finally:
        orch.stop()


def test_a_start_that_does_open_in_silence_keeps_its_reading(tmp_path: Path) -> None:
    after_silence = [RawSubtitleCue(309.0, 312.0, "After a long silence."), RawSubtitleCue(312.5, 316.0, "We go on.")]
    track = _Track(after_silence, lost_with_hint=after_silence)
    orch, _tts, video = _dub(tmp_path, track, position=300.0)
    try:
        assert track.readings_at_the_start() == [True, False]  # looked at twice, never more
        assert video.ready_when_let_go[0] == ["After a long silence."]
    finally:
        orch.stop()


def test_a_first_reading_that_begins_at_once_is_made_once(tmp_path: Path) -> None:
    track = _Track(FROM_FIVE_MINUTES)
    orch, _tts, _video = _dub(tmp_path, track, position=300.0)
    try:
        assert track.readings_at_the_start() == [True]
    finally:
        orch.stop()


def test_the_second_reading_is_used_only_when_it_begins_earlier(tmp_path: Path) -> None:
    class _WorseWithoutHint(_Track):
        def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
            cues = super().transcribe_window(session, asr, start_sec, window_sec)
            return cues if session.whisper_prompt else []

    hinted = [RawSubtitleCue(307.0, 310.0, "Kept from the first reading."), RawSubtitleCue(310.5, 313.0, "And on.")]
    orch, _tts, video = _dub(tmp_path, _WorseWithoutHint(hinted), position=300.0)
    try:
        assert video.ready_when_let_go[0] == ["Kept from the first reading."]
    finally:
        orch.stop()


# --- The models are loaded when the app opens --------------------------------------------------------


def _warmed(tray) -> None:
    thread = tray._warm_models()
    thread.join(timeout=3.0)
    assert not thread.is_alive()


def test_what_this_machine_already_has_is_loaded_as_the_app_opens() -> None:
    tray = _make_tray()
    tray._model_manager = MagicMock()
    _warmed(tray)
    tray._model_manager.load_what_is_here.assert_called_once_with(
        tray._config.whisper_model, source_lang="en", voice_id=tray._config.spanish_voice
    )


def test_loading_ahead_does_not_hold_the_app_back() -> None:
    tray = _make_tray()
    tray._model_manager = MagicMock()
    release = threading.Event()
    tray._model_manager.load_what_is_here.side_effect = lambda *_a, **_k: release.wait(3.0)
    started = time.monotonic()
    thread = tray._warm_models()
    took = time.monotonic() - started
    release.set()
    thread.join(timeout=3.0)
    assert took < 0.5


def test_loading_ahead_that_fails_leaves_the_app_alone() -> None:
    tray = _make_tray()
    tray._model_manager = MagicMock()
    tray._model_manager.load_what_is_here.side_effect = RuntimeError("broken model")
    _warmed(tray)  # ends by itself, raising nothing


def _models(tmp_path: Path, monkeypatch, reader_here: bool = True, translator_here: bool = True, voice_here: bool = True):
    """A model manager over an empty folder, told what is 'already on this machine'."""
    manager = LocalModelManager(cache_root=tmp_path)
    asked: list[tuple] = []
    monkeypatch.setattr(model_manager, "_whisper_is_here", lambda model, _folder: asked.append(("looked for", model)) or reader_here)
    monkeypatch.setattr(manager, "_ensure_asr_unlocked", lambda model, _p: asked.append(("reader", model)))
    monkeypatch.setattr(manager, "_ensure_mt_unlocked", lambda _p: asked.append(("translator",)))
    monkeypatch.setattr(manager, "_ensure_tts_unlocked", lambda voice, _p: asked.append(("voice", voice)))
    if translator_here:
        (tmp_path / "nllb-200-600m-ct2-int8" / "model.bin").write_bytes(b"x")
    if voice_here:
        for ending in (".onnx", ".onnx.json"):
            (tmp_path / "piper" / f"es_ES-davefx-medium{ending}").write_bytes(b"x")
    return manager, asked


def test_the_reader_the_translator_and_the_voice_on_this_machine_are_loaded(tmp_path: Path, monkeypatch) -> None:
    manager, asked = _models(tmp_path, monkeypatch)
    loaded = manager.load_what_is_here("small.en", source_lang="en", voice_id="es_ES-davefx-medium")
    assert loaded == ["reader", "translator", "voice"]
    assert asked == [("looked for", "small.en"), ("reader", "small.en"), ("translator",), ("voice", "es_ES-davefx-medium")]


def test_nothing_is_downloaded_to_load_ahead(tmp_path: Path, monkeypatch) -> None:
    manager, asked = _models(tmp_path, monkeypatch, reader_here=False, translator_here=False, voice_here=False)
    assert manager.load_what_is_here("small.en", source_lang="en", voice_id="es_ES-davefx-medium") == []
    assert asked == [("looked for", "small.en")]  # looked for, and nothing fetched or loaded


@pytest.mark.parametrize("missing", ["reader_here", "translator_here", "voice_here"])
def test_what_is_missing_is_left_and_the_rest_is_loaded(tmp_path: Path, monkeypatch, missing: str) -> None:
    manager, _asked = _models(tmp_path, monkeypatch, **{missing: False})
    loaded = manager.load_what_is_here("small.en", source_lang="en", voice_id="es_ES-davefx-medium")
    assert loaded == [name for name in ("reader", "translator", "voice") if not missing.startswith(name)]


def test_a_model_that_fails_to_load_leaves_the_others_loaded(tmp_path: Path, monkeypatch) -> None:
    manager, _asked = _models(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "_ensure_mt_unlocked", lambda _p: (_ for _ in ()).throw(RuntimeError("broken")))
    assert manager.load_what_is_here("small.en", source_lang="en", voice_id="es_ES-davefx-medium") == ["reader", "voice"]


def test_a_video_in_spanish_loads_the_reader_that_reads_spanish(tmp_path: Path, monkeypatch) -> None:
    manager, asked = _models(tmp_path, monkeypatch)
    manager.load_what_is_here("small.en", source_lang="es", voice_id="es_ES-davefx-medium")
    assert ("reader", "small") in asked
    monkeypatch.undo()
    monkeypatch.setattr(manager, "_ensure_asr_unlocked", lambda model, _p: model)
    assert manager.get_asr("small.en", source_lang="es") == "small"  # the same one a dub asks for
    assert manager.get_asr("small.en", source_lang="en") == "small.en"


def test_an_online_voice_is_here_when_its_local_stand_in_is(tmp_path: Path, monkeypatch) -> None:
    manager, asked = _models(tmp_path, monkeypatch, voice_here=False)
    online = "edge:es-MX-JorgeNeural"
    stand_in = resolve_voice_profile(resolve_voice_profile(online).fallback_voice_id, target_lang="es")
    assert "voice" not in manager.load_what_is_here("small.en", source_lang="en", voice_id=online)
    for ending in (".onnx", ".onnx.json"):
        (tmp_path / "piper" / f"{stand_in.onnx_model_id}{ending}").write_bytes(b"x")
    assert "voice" in manager.load_what_is_here("small.en", source_lang="en", voice_id=online)
    assert ("voice", online) in asked
