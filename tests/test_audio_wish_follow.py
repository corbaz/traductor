"""The app follows what the viewer hears in the pill: it dubs when our voices are asked for.

The tab reports its choice on every tick (``audio_wish``); the app starts and stops by itself when
that choice changes, never on a repeat of it, so a start or stop made from the tray is not undone.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock
import urllib.request

import numpy as np
import pytest

from tests.test_doctor_window_and_tray_state import _make_tray
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube import speed_bridge as speed_bridge_module
from traductor.adapters.youtube.speed_bridge import AudioWish, YoutubeSpeedBridgeServer
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import (
    DubStopped,
    YoutubePreBufferOrchestrator,
)
from traductor.domain.models import CaptureSink, HeadsetProfile, MediaClockSnapshot, SessionStatus
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.ui import tray_app

VIDEO = "piFzI2TU0eI"


def _sync(bridge: YoutubeSpeedBridgeServer, **fields: object) -> dict:
    payload = {
        "event": "tick",
        "tab_id": 7,
        "tab_active": True,
        "visible": True,
        "url": f"https://www.youtube.com/watch?v={VIDEO}",
        "title": "Talk - YouTube",
        "currentTime": 3.0,
        "duration": 600.0,
        "paused": False,
        "playbackRate": 1.0,
    }
    payload.update(fields)
    req = urllib.request.Request(
        f"http://127.0.0.1:{bridge.port}/sync",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


@pytest.fixture
def bridge():
    server = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    server.start()
    try:
        yield server
    finally:
        server.stop()


# --- What the tab reports -----------------------------------------------------------------------


def test_bridge_keeps_what_the_tab_reports_about_what_is_heard(bridge) -> None:
    assert bridge.audio_wish is None

    _sync(bridge, audio_wish="ours", wish_by="auto", dub_direction="en_to_es", dub_from=75.0)
    assert bridge.audio_wish == AudioWish(
        video_id=VIDEO, audio="ours", by="auto", direction="en_to_es", start_at=75.0, track_name=""
    )

    _sync(
        bridge,
        audio_wish="youtube",
        wish_by="hand",
        dub_direction="en_to_es",
        audio_track_name="Español (US)",
    )
    wish = bridge.audio_wish
    assert (wish.audio, wish.by, wish.start_at, wish.track_name) == ("youtube", "hand", 0.0, "Español (US)")


def test_a_choice_not_made_yet_or_not_understood_is_no_wish(bridge) -> None:
    _sync(bridge, audio_wish="", dub_direction="en_to_es")
    assert bridge.audio_wish is None
    _sync(bridge, audio_wish="whatever", wish_by="auto")
    assert bridge.audio_wish is None
    _sync(bridge, audio_wish="ours", wish_by="auto", dub_direction="fr_to_es", dub_from="x")
    assert bridge.audio_wish == AudioWish(video_id=VIDEO, audio="ours", by="auto", direction="", start_at=0.0, track_name="")


def test_an_older_extension_that_reports_no_choice_is_no_wish(bridge) -> None:
    _sync(bridge)
    assert bridge.audio_wish is None


def test_the_wish_is_forgotten_once_the_tab_stops_reporting(bridge, monkeypatch) -> None:
    _sync(bridge, audio_wish="ours", wish_by="auto", dub_direction="en_to_es")
    assert bridge.audio_wish is not None
    monkeypatch.setattr(speed_bridge_module, "_CONNECTION_TTL_SEC", -1.0)
    assert bridge.audio_wish is None


def test_the_wish_of_a_tab_the_app_does_not_follow_is_not_taken(bridge) -> None:
    _sync(bridge, audio_wish="youtube", wish_by="auto", dub_direction="en_to_es")
    background = _sync(
        bridge,
        tab_id=8,
        tab_active=False,
        visible=False,
        paused=True,
        url="https://www.youtube.com/watch?v=BBB22222222",
        audio_wish="ours",
        wish_by="auto",
        dub_direction="en_to_es",
    )
    assert background["owner"] is False
    assert bridge.audio_wish.audio == "youtube"
    assert bridge.audio_wish.video_id == VIDEO


def test_a_choice_made_in_the_pill_makes_that_tab_the_one_followed(bridge) -> None:
    _sync(bridge, audio_wish="youtube", wish_by="auto")
    chosen = _sync(
        bridge,
        event="audio_choice",
        tab_id=8,
        tab_active=False,
        visible=False,
        paused=True,
        url="https://www.youtube.com/watch?v=BBB22222222",
        audio_wish="ours",
        wish_by="hand",
        dub_direction="en_to_es",
    )
    assert chosen["owner"] is True
    assert bridge.audio_wish.video_id == "BBB22222222"


def test_the_videos_direction_is_told_once_and_before_a_voice_asked_for_in_the_same_tick(bridge) -> None:
    heard: list[tuple[str, str]] = []
    bridge.set_hud_command_listener(lambda kind, value: heard.append((kind, value)))
    bridge.set_gender_switch_listener(lambda gender: heard.append(("gender", gender)))

    _sync(bridge, audio_wish="original", wish_by="auto", dub_direction="es_to_es")
    _sync(bridge, audio_wish="original", wish_by="auto", dub_direction="es_to_es")
    assert heard == [("video_direction", "es_to_es")]

    _sync(
        bridge,
        event="gender_switch",
        gender_switch="Female",
        audio_wish="ours",
        wish_by="hand",
        dub_direction="es_to_en",
    )
    assert heard[1:] == [("video_direction", "es_to_en"), ("gender", "Female")]

    _sync(bridge, audio_wish="ours", wish_by="hand", dub_direction="")
    assert len(heard) == 3  # a video that cannot be dubbed changes nothing


def test_a_tab_that_is_not_followed_never_changes_the_videos_direction(bridge) -> None:
    heard: list[tuple[str, str]] = []
    bridge.set_hud_command_listener(lambda kind, value: heard.append((kind, value)))
    _sync(bridge, audio_wish="youtube", wish_by="auto", dub_direction="en_to_es")
    for _ in range(3):
        background = _sync(
            bridge,
            tab_id=8,
            tab_active=False,
            visible=False,
            paused=True,
            url="https://www.youtube.com/watch?v=BBB22222222",
            audio_wish="original",
            wish_by="auto",
            dub_direction="es_to_es",
        )
        assert background["owner"] is False
        _sync(bridge, audio_wish="youtube", wish_by="auto", dub_direction="en_to_es")
    assert heard == [("video_direction", "en_to_es")]


def test_the_reply_carries_no_subtitles_of_ours_and_no_track_mode(bridge) -> None:
    reply = _sync(bridge)
    assert "subtitle_orig" not in reply and "subtitle_trans" not in reply
    assert not hasattr(bridge, "set_subtitle")
    bridge.set_hud_state(session_state="native")
    assert _sync(bridge)["session_state"] == "idle"


def test_the_pill_sends_no_power_or_direction_commands_any_more(bridge) -> None:
    heard: list[tuple[str, str]] = []
    bridge.set_hud_command_listener(lambda kind, value: heard.append((kind, value)))
    _sync(bridge, event="toggle_power", power_action="start", direction_switch="es_to_en")
    assert heard == []


# --- The app follows it -----------------------------------------------------------------------------


def _wish(audio: str, by: str = "auto", direction: str = "en_to_es", video: str = VIDEO, start_at: float = 0.0):
    return AudioWish(video_id=video, audio=audio, by=by, direction=direction, start_at=start_at, track_name="")


def _tray(wish: AudioWish | None, monkeypatch=None):
    tray = _make_tray()
    tray._speed_bridge.audio_wish = wish
    tray._start_dubbing = MagicMock()
    if monkeypatch is not None:
        # A restart waits a moment for the stopped session; in a test it happens at once.
        monkeypatch.setattr(tray_app.QTimer, "singleShot", lambda _ms, fn: fn())
    return tray


def _dubbing(tray, direction: str = "en_to_es") -> None:
    tray._yt_orchestrator.status = SessionStatus.ACTIVE
    tray._dub_direction = direction


def test_our_voices_asked_for_start_the_dub_once() -> None:
    tray = _tray(_wish("ours", start_at=75.0))

    tray._follow_audio_wish()
    tray._follow_audio_wish()
    tray._follow_audio_wish()

    tray._start_dubbing.assert_called_once_with(automatic=True, direction="en_to_es", start_at=75.0)


def test_our_voices_asked_for_by_hand_are_not_an_automatic_start() -> None:
    tray = _tray(_wish("ours", by="hand", direction="es_to_es"))
    tray._follow_audio_wish()
    tray._start_dubbing.assert_called_once_with(automatic=False, direction="es_to_es", start_at=0.0)


@pytest.mark.parametrize("audio", ["youtube", "original"])
def test_another_choice_stops_the_dub_and_starts_nothing(audio: str) -> None:
    tray = _tray(_wish(audio))
    _dubbing(tray)

    tray._follow_audio_wish()

    tray._yt_orchestrator.stop.assert_called_once()
    tray._start_dubbing.assert_not_called()


@pytest.mark.parametrize("audio", ["youtube", "original"])
def test_another_choice_changes_nothing_while_nothing_is_dubbed(audio: str) -> None:
    tray = _tray(_wish(audio))
    tray._follow_audio_wish()
    tray._yt_orchestrator.stop.assert_not_called()
    tray._orchestrator.stop.assert_not_called()
    tray._start_dubbing.assert_not_called()


def test_no_wish_changes_nothing() -> None:
    tray = _tray(None)
    _dubbing(tray)
    tray._follow_audio_wish()
    tray._yt_orchestrator.stop.assert_not_called()
    tray._start_dubbing.assert_not_called()


def test_a_stop_made_from_the_tray_is_not_undone() -> None:
    tray = _tray(_wish("ours"))
    tray._follow_audio_wish()
    _dubbing(tray)

    tray.toggle_translation()  # the tray's own entry: stop
    tray._yt_orchestrator.stop.assert_called_once()
    tray._yt_orchestrator.status = SessionStatus.IDLE
    tray._follow_audio_wish()
    tray._follow_audio_wish()

    tray._start_dubbing.assert_called_once()  # only the first one


def test_a_start_made_from_the_tray_is_not_undone() -> None:
    tray = _tray(_wish("youtube"))
    tray._follow_audio_wish()

    tray.toggle_translation()  # the tray's own entry: start
    tray._start_dubbing.assert_called_once()
    _dubbing(tray)
    tray._follow_audio_wish()

    tray._yt_orchestrator.stop.assert_not_called()


def test_the_next_video_keeps_the_same_dub_going() -> None:
    tray = _tray(_wish("ours"))
    tray._follow_audio_wish()
    _dubbing(tray)

    tray._speed_bridge.audio_wish = _wish("ours", video="BBB22222222")
    tray._follow_audio_wish()

    tray._yt_orchestrator.stop.assert_not_called()
    tray._start_dubbing.assert_called_once()


def test_the_next_video_starts_the_dub_again_when_it_had_stopped() -> None:
    tray = _tray(_wish("ours"))
    tray._follow_audio_wish()

    tray._speed_bridge.audio_wish = _wish("ours", video="BBB22222222")
    tray._follow_audio_wish()

    assert tray._start_dubbing.call_count == 2


def test_another_direction_restarts_the_dub(monkeypatch) -> None:
    tray = _tray(_wish("ours"), monkeypatch)
    tray._follow_audio_wish()
    _dubbing(tray, "en_to_es")

    tray._speed_bridge.audio_wish = _wish("ours", by="hand", direction="es_to_en", video="BBB22222222")
    tray._follow_audio_wish()

    tray._yt_orchestrator.stop.assert_called_once()
    assert tray._start_dubbing.call_args.kwargs == {"automatic": False, "direction": "es_to_en", "start_at": 0.0}


def test_a_video_that_cannot_be_dubbed_starts_nothing() -> None:
    tray = _tray(_wish("ours", direction=""))
    tray._follow_audio_wish()
    tray._start_dubbing.assert_not_called()


def test_youtubes_track_in_use_is_said_in_the_window() -> None:
    tray = _tray(AudioWish(VIDEO, "youtube", "auto", "en_to_es", 0.0, "Español (US)"))
    tray._follow_audio_wish()
    status, message = tray._window.update_status.call_args.args
    assert status == SessionStatus.IDLE
    assert message == "Playing YouTube's own audio track: Español (US)"


def test_the_tray_entry_starts_and_stops_the_dub() -> None:
    tray = _tray(None)
    tray.toggle_translation()
    tray._start_dubbing.assert_called_once_with()
    _dubbing(tray)
    tray.toggle_translation()
    tray._yt_orchestrator.stop.assert_called_once()


# --- The video's direction --------------------------------------------------------------------------


def test_the_videos_direction_sets_the_language_of_the_voices() -> None:
    tray = _make_tray()

    tray._on_hud_command_ui("video_direction", "es_to_en")
    assert tray._config.direction == "es_to_en"
    tray._config_store.save_config.assert_called_with(tray._config)
    assert tray._dub_source_lang() == "es"

    tray._on_hud_command_ui("video_direction", "es_to_es")  # our Spanish voice over a video in Spanish
    assert tray._config.direction == "en_to_es"  # Spanish voices
    assert tray._dub_source_lang() == "es"

    tray._on_hud_command_ui("video_direction", "en_to_es")
    assert tray._config.direction == "en_to_es"
    assert tray._dub_source_lang() == "en"


def test_the_videos_direction_alone_starts_and_stops_nothing() -> None:
    tray = _tray(None)
    _dubbing(tray)
    tray._on_hud_command_ui("video_direction", "es_to_en")
    tray._yt_orchestrator.stop.assert_not_called()
    tray._start_dubbing.assert_not_called()


def test_tray_texts_name_the_direction() -> None:
    assert tray_app.tray_toggle_text("en_to_es", SessionStatus.IDLE) == "Start Live Translation (EN → ES)"
    assert tray_app.tray_toggle_text("en_to_es", SessionStatus.ACTIVE) == "Stop & Restore Original Audio"


# --- A dub started by itself asks nothing -----------------------------------------------------------


def test_an_automatic_start_without_a_headset_shows_no_dialog(monkeypatch) -> None:
    tray = _make_tray()
    tray._window.selected_headset.return_value = None
    asked: list[str] = []
    monkeypatch.setattr(tray_app.QMessageBox, "warning", lambda *_a, **_k: asked.append("dialog"))

    tray._start_dubbing(automatic=True, direction="en_to_es", start_at=0.0)

    assert asked == []
    tray._yt_orchestrator.start.assert_not_called()
    assert "headset" in tray._window.update_status.call_args.args[1].lower()


def test_a_start_by_hand_without_a_headset_still_says_so_in_a_dialog(monkeypatch) -> None:
    tray = _make_tray()
    tray._window.selected_headset.return_value = None
    asked: list[str] = []
    monkeypatch.setattr(tray_app.QMessageBox, "warning", lambda *_a, **_k: asked.append("dialog"))
    tray._start_dubbing()
    assert asked == ["dialog"]


# --- The dub itself: where it starts, and a video dubbed in its own language ---------------------------


class _Router:
    def supports_auto_routing(self) -> bool:
        return True

    def get_default_output_device_id(self) -> str:
        return "headset_out"

    def set_default_output_device(self, _dev_id: str) -> bool:
        return True


class _Playback:
    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id, should_abort
        time.sleep(0.05)
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


class _Transport:
    def pause_media(self) -> bool:
        return True

    def resume_media(self) -> bool:
        return True

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
        del include_url
        return None


class _Mt:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []

    def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
        self.asked.append((text, source_lang, target_lang))
        return f"ES: {text}"


class _Tts:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        del length_scale
        self.spoken.append(text)
        return np.full(16000, 0.2, dtype=np.float32), 16000


class _Fetcher:
    def __init__(self, bridge: YoutubeSpeedBridgeServer, cues: list[RawSubtitleCue]) -> None:
        self._bridge = bridge
        self._cues = cues
        self.held_at: list[float | None] = []
        self.asked_lang: list[str] = []

    def fetch_cues(self, _query: str, source_lang: str = "en", **_k: object) -> list[RawSubtitleCue]:
        self.held_at.append(self._bridge.hold_paused_at)
        self.asked_lang.append(source_lang)
        return list(self._cues)


def _tab(bridge: YoutubeSpeedBridgeServer, position: float, stop: threading.Event, seen: list[float]) -> threading.Thread:
    """A browser tab on the video: it reports its position and goes where the app holds it."""

    def _run() -> None:
        pos = position
        while not stop.is_set():
            try:
                reply = _sync(bridge, tab_id=77, url="https://www.youtube.com/watch?v=FFF66666666", currentTime=pos, paused=True)
                if isinstance(reply.get("hold_paused_at"), (int, float)):
                    pos = float(reply["hold_paused_at"])
                elif isinstance(reply.get("seek_to"), (int, float)):
                    pos = float(reply["seek_to"])
                seen.append(pos)
            except Exception:
                pass
            time.sleep(0.03)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread


HEADSET = HeadsetProfile("h1", "G432", "headset_out", "Out", "mic", "Mic", "headset_out")
SINK = CaptureSink("sink_out", "CABLE", "in", "In", "virtual_cable", "sink_out")
CUES = [
    RawSubtitleCue(0.2, 3.0, "Primera frase del video."),
    RawSubtitleCue(70.0, 73.0, "Una frase ya pasada."),
    RawSubtitleCue(76.0, 79.0, "La frase que sigue."),
    RawSubtitleCue(80.0, 83.0, "Y otra más."),
]


def _orchestrator(bridge, tmp_path: Path, fetcher: _Fetcher, mt: _Mt, tts: _Tts) -> YoutubePreBufferOrchestrator:
    return YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=_Transport(),
        transcript_fetcher=fetcher,
        mt_provider=lambda: mt,
        tts_provider=lambda: tts,
        speed_bridge=bridge,
        initial_buffer_seconds=12.0,
    )


def test_a_dub_asked_for_in_the_middle_of_a_video_starts_there(bridge, tmp_path: Path) -> None:
    stop, seen = threading.Event(), []
    tab = _tab(bridge, 75.0, stop, seen)
    time.sleep(0.12)
    fetcher, mt, tts = _Fetcher(bridge, CUES), _Mt(), _Tts()
    orch = _orchestrator(bridge, tmp_path, fetcher, mt, tts)
    try:
        orch.start(
            youtube_url="https://www.youtube.com/watch?v=FFF66666666",
            headset=HEADSET,
            sink=SINK,
            start_at_sec=75.0,
        )
        assert fetcher.held_at == [75.0]  # held where the video was, not at 0:00
        assert min(seen) >= 74.9  # the video was never taken back
        first_spoken = tts.spoken[0]
        assert first_spoken == "ES: La frase que sigue."  # nothing already said is said again
        assert all("pasada" not in text and "Primera" not in text for text in tts.spoken)
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_dub_still_starts_at_the_beginning_by_default(bridge, tmp_path: Path) -> None:
    stop, seen = threading.Event(), []
    tab = _tab(bridge, 42.0, stop, seen)
    time.sleep(0.12)
    fetcher, mt, tts = _Fetcher(bridge, CUES), _Mt(), _Tts()
    orch = _orchestrator(bridge, tmp_path, fetcher, mt, tts)
    try:
        orch.start(youtube_url="https://www.youtube.com/watch?v=FFF66666666", headset=HEADSET, sink=SINK)
        assert fetcher.held_at == [0.0]
        assert tts.spoken[0] == "ES: Primera frase del video."
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_video_dubbed_in_its_own_language_is_spoken_as_it_is(bridge, tmp_path: Path) -> None:
    stop, seen = threading.Event(), []
    tab = _tab(bridge, 0.0, stop, seen)
    time.sleep(0.12)
    fetcher, mt, tts = _Fetcher(bridge, CUES), _Mt(), _Tts()
    orch = _orchestrator(bridge, tmp_path, fetcher, mt, tts)
    try:
        orch.start(
            youtube_url="https://www.youtube.com/watch?v=FFF66666666",
            headset=HEADSET,
            sink=SINK,
            direction="es_to_es",
        )
        assert fetcher.asked_lang == ["es"]  # the video's own Spanish text
        assert mt.asked == []  # nothing to translate
        assert tts.spoken[0] == "Primera frase del video."
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


# --- Subtitles of ours ------------------------------------------------------------------------------


def test_a_dub_of_a_youtube_video_shows_none_of_our_floating_subtitles() -> None:
    tray = _make_tray()  # floating subtitles are on by default
    tray._window.selected_headset.return_value = HEADSET

    tray._start_dubbing()
    tray._launch_thread.join(timeout=2.0)
    tray._on_status_changed_ui(SessionStatus.ACTIVE)
    tray._on_translation_ui(MagicMock())

    tray._subtitle_overlay.show.assert_not_called()
    tray._subtitle_overlay.update_subtitles.assert_not_called()


def test_a_start_that_ends_up_listening_to_the_sound_shows_our_floating_subtitles_again() -> None:
    tray = _make_tray()
    tray._window.selected_headset.return_value = HEADSET
    tray._model_manager = MagicMock()
    tray._yt_orchestrator.start.side_effect = RuntimeError("No YouTube URL found in the browser.")

    tray._start_dubbing()
    tray._launch_thread.join(timeout=2.0)
    tray._orchestrator.start.assert_called_once()  # the sound is listened to instead
    assert tray._floating_subtitles_wanted() is True
    tray._on_status_changed_ui(SessionStatus.ACTIVE)
    tray._on_translation_ui(MagicMock())
    tray._subtitle_overlay.update_subtitles.assert_called_once()


def test_sound_that_is_listened_to_keeps_our_floating_subtitles() -> None:
    tray = _make_tray()
    tray._on_status_changed_ui(SessionStatus.ACTIVE)
    tray._on_translation_ui(MagicMock())
    tray._subtitle_overlay.show.assert_called()
    tray._subtitle_overlay.update_subtitles.assert_called_once()


# --- A dub stopped while it is still starting --------------------------------------------------------


def _start_in_thread(orch: YoutubePreBufferOrchestrator, **kwargs: object):
    raised: list[BaseException] = []

    def _run() -> None:
        try:
            orch.start(
                youtube_url="https://www.youtube.com/watch?v=FFF66666666",
                headset=HEADSET,
                sink=SINK,
                **kwargs,  # type: ignore[arg-type]
            )
        except BaseException as exc:  # noqa: BLE001 - the test looks at what start raised
            raised.append(exc)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread, raised


def test_a_dub_stopped_while_it_looks_for_the_video_leaves_nothing_held(bridge, tmp_path: Path, monkeypatch) -> None:
    stop, seen = threading.Event(), []
    tab = _tab(bridge, 20.0, stop, seen)
    time.sleep(0.12)
    fetcher, mt, tts = _Fetcher(bridge, CUES), _Mt(), _Tts()
    orch = _orchestrator(bridge, tmp_path, fetcher, mt, tts)
    looking, go_on = threading.Event(), threading.Event()
    real_clock = bridge.get_live_clock

    def _slow_clock():
        looking.set()
        go_on.wait(timeout=5.0)
        return real_clock()

    monkeypatch.setattr(bridge, "get_live_clock", _slow_clock)
    try:
        thread, raised = _start_in_thread(orch, start_at_sec=20.0)
        assert looking.wait(timeout=3.0)
        orch.stop()  # the viewer chose something else
        go_on.set()
        thread.join(timeout=5.0)

        assert not thread.is_alive()
        assert [type(exc) for exc in raised] == [DubStopped]
        assert bridge.hold_paused_at is None  # the video is not left frozen
        assert orch.status == SessionStatus.IDLE
        assert fetcher.held_at == []  # and nothing more was fetched for it
    finally:
        go_on.set()
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_dub_stopped_while_its_first_sentences_are_prepared_never_becomes_active(bridge, tmp_path: Path) -> None:
    stop, seen = threading.Event(), []
    tab = _tab(bridge, 0.0, stop, seen)
    time.sleep(0.12)
    speaking, go_on = threading.Event(), threading.Event()

    class _SlowTts(_Tts):
        def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
            speaking.set()
            go_on.wait(timeout=5.0)
            return super().synthesize_spanish(text, length_scale)

    fetcher, mt, tts = _Fetcher(bridge, CUES[:1]), _Mt(), _SlowTts()
    orch = _orchestrator(bridge, tmp_path, fetcher, mt, tts)
    try:
        thread, raised = _start_in_thread(orch)
        assert speaking.wait(timeout=8.0)
        orch.stop()
        go_on.set()
        thread.join(timeout=5.0)

        assert [type(exc) for exc in raised] == [DubStopped]
        assert orch.status == SessionStatus.IDLE  # not ACTIVE with nothing running
        assert bridge.hold_paused_at is None
        assert orch._player_thread is None and orch._producer_thread is None
    finally:
        go_on.set()
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_dub_called_off_before_it_began_does_nothing(bridge, tmp_path: Path) -> None:
    fetcher, mt, tts = _Fetcher(bridge, CUES), _Mt(), _Tts()
    orch = _orchestrator(bridge, tmp_path, fetcher, mt, tts)
    with pytest.raises(DubStopped):
        orch.start(
            youtube_url="https://www.youtube.com/watch?v=FFF66666666",
            headset=HEADSET,
            sink=SINK,
            called_off=lambda: True,
        )
    assert orch.status == SessionStatus.IDLE
    assert bridge.hold_paused_at is None
    assert fetcher.held_at == [] and tts.spoken == []


def test_a_dub_stopped_on_purpose_is_not_taken_for_missing_captions() -> None:
    stopped = DubStopped("Stopped while downloading audio track.")
    assert tray_app._is_youtube_caption_unavailable_error(stopped) is False
    live: list[str] = []

    def _start() -> None:
        raise stopped

    with pytest.raises(DubStopped):
        tray_app.run_with_youtube_caption_fallback(
            start_youtube=_start,
            stop_youtube=lambda: None,
            start_live_whisper=lambda: live.append("live"),
        )
    assert live == []


def _timers(monkeypatch) -> list:
    """Timers asked for, kept to be run by the test when it chooses."""
    asked: list = []
    monkeypatch.setattr(tray_app.QTimer, "singleShot", lambda _ms, fn: asked.append(fn))
    return asked


def _run(timers: list) -> None:
    while timers:
        timers.pop(0)()


def _last_session_state(tray) -> str | None:
    states = [
        call.kwargs["session_state"]
        for call in tray._speed_bridge.set_hud_state.call_args_list
        if call.kwargs.get("session_state") is not None
    ]
    return states[-1] if states else None


def test_a_dub_never_starts_while_the_one_called_off_before_it_is_still_ending(monkeypatch) -> None:
    timers = _timers(monkeypatch)
    tray = _tray(_wish("ours"))
    tray._START_WAIT_TRIES = 4
    tray._launch_thread = MagicMock()
    tray._launch_thread.is_alive.return_value = True
    tray._abandoned_seq = tray._launch_seq = 1  # that launch was called off

    tray._follow_audio_wish()
    assert _last_session_state(tray) == "preparing"  # the pill is told the dub is on its way
    _run(timers)

    tray._start_dubbing.assert_not_called()  # not even once the wait ran out
    assert _last_session_state(tray) == "idle"
    assert "still stopping" in tray._window.update_status.call_args.args[1]


def test_a_dub_starts_as_soon_as_the_one_called_off_before_it_has_ended(monkeypatch) -> None:
    timers = _timers(monkeypatch)
    tray = _tray(_wish("ours"))
    tray._launch_thread = MagicMock()
    tray._launch_thread.is_alive.return_value = True
    tray._abandoned_seq = tray._launch_seq = 1

    tray._follow_audio_wish()
    tray._launch_thread.is_alive.return_value = False
    _run(timers)

    tray._start_dubbing.assert_called_once_with(automatic=True, direction="en_to_es", start_at=0.0)


def test_a_restart_for_another_direction_outlives_the_tab_mirroring_the_stop(monkeypatch) -> None:
    timers = _timers(monkeypatch)
    tray = _tray(_wish("ours", direction="es_to_es"))
    tray._follow_audio_wish()
    _dubbing(tray, "es_to_es")

    tray._speed_bridge.audio_wish = _wish("ours", by="hand", direction="es_to_en")
    tray._follow_audio_wish()
    tray._yt_orchestrator.status = SessionStatus.IDLE
    tray._on_status_changed_ui(SessionStatus.IDLE)  # the stopped dub's last word
    assert _last_session_state(tray) == "preparing"  # the pill never reads the restart as a stop

    tray._speed_bridge.audio_wish = _wish("original", by="app", direction="es_to_en")
    tray._follow_audio_wish()  # an overdue poll, before the restart's own timer
    _run(timers)

    assert tray._start_dubbing.call_args.kwargs == {"automatic": False, "direction": "es_to_en", "start_at": 0.0}


def test_a_restart_is_dropped_when_the_viewer_chooses_something_else_meanwhile(monkeypatch) -> None:
    timers = _timers(monkeypatch)
    tray = _tray(_wish("ours", direction="es_to_es"))
    tray._follow_audio_wish()
    _dubbing(tray, "es_to_es")
    tray._speed_bridge.audio_wish = _wish("ours", by="hand", direction="es_to_en")
    tray._follow_audio_wish()
    tray._yt_orchestrator.status = SessionStatus.IDLE

    tray._speed_bridge.audio_wish = _wish("original", by="hand", direction="es_to_en")
    tray._follow_audio_wish()
    _run(timers)

    assert tray._start_dubbing.call_count == 1  # only the first one
    assert _last_session_state(tray) == "idle"


def _tray_launching():
    """A tray whose dub is being started: the start has been asked for and has not returned."""
    tray = _make_tray()
    tray._window.selected_headset.return_value = HEADSET
    began, go_on = threading.Event(), threading.Event()
    asked: dict = {}

    def _start(**kwargs: object) -> None:
        asked.update(kwargs)
        began.set()
        go_on.wait(timeout=5.0)

    tray._yt_orchestrator.start = _start
    tray._speed_bridge.audio_wish = _wish("ours")
    tray._follow_audio_wish()
    assert began.wait(timeout=3.0)
    return tray, asked, go_on


def test_another_choice_calls_off_a_dub_whose_start_has_only_just_been_asked_for() -> None:
    tray, asked, go_on = _tray_launching()  # the orchestrator does not say "preparing" yet
    try:
        assert asked["called_off"]() is False
        tray._speed_bridge.audio_wish = _wish("original", by="hand")
        tray._follow_audio_wish()

        assert asked["called_off"]() is True
    finally:
        go_on.set()
        tray._launch_thread.join(timeout=3.0)
    tray._yt_orchestrator.stop.assert_called()  # and it is stopped should it have got through


def test_the_tray_entry_stops_a_dub_whose_start_has_only_just_been_asked_for() -> None:
    tray, asked, go_on = _tray_launching()
    try:
        tray.toggle_translation()
        assert asked["called_off"]() is True
        assert tray._launch_seq == 1  # no second start
    finally:
        go_on.set()
        tray._launch_thread.join(timeout=3.0)
