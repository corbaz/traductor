"""S3: a video that brings its own audio track in the target language is not dubbed by the app."""

from __future__ import annotations

import json
from unittest.mock import MagicMock
import urllib.request

import pytest

from tests.test_doctor_window_and_tray_state import _make_tray
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.application.native_track_policy import next_mode
from traductor.domain.models import SessionStatus
from traductor.ui import tray_app


@pytest.mark.parametrize(
    ("mode", "track", "expected"),
    [
        # Switched off: nothing starts by itself, whatever the video offers.
        ("idle", "target", "idle"),
        ("idle", "none", "idle"),
        ("idle", "unknown", "idle"),
        # Dubbing: the target track showing up (new video, or picked by hand) ends the dubbing.
        ("dub", "target", "native"),
        ("dub", "none", "dub"),
        ("dub", "unknown", "dub"),
        # YouTube's track in use: its absence (new video, or the viewer went back) starts the dubbing.
        ("native", "none", "dub"),
        ("native", "target", "native"),
        ("native", "unknown", "native"),
    ],
)
def test_the_mode_follows_what_the_video_offers(mode: str, track: str, expected: str) -> None:
    assert next_mode(mode, track) == expected


def _sync(bridge: YoutubeSpeedBridgeServer, **fields: object) -> dict:
    payload = {
        "event": "tick",
        "tab_id": 7,
        "tab_active": True,
        "visible": True,
        "url": "https://www.youtube.com/watch?v=piFzI2TU0eI",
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


def test_bridge_keeps_what_the_tab_reports_about_its_audio_track() -> None:
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        # Nothing heard from a browser yet.
        assert bridge.native_track_state == "unknown"
        assert bridge.native_track_name == ""

        _sync(bridge, audio_track_state="target", audio_track_name="Spanish (United States)")
        assert bridge.native_track_state == "target"
        assert bridge.native_track_name == "Spanish (United States)"

        _sync(bridge, audio_track_state="none", audio_track_name="")
        assert bridge.native_track_state == "none"

        # An extension that does not report it (older version), or reports nonsense: unknown.
        _sync(bridge)
        assert bridge.native_track_state == "unknown"
        _sync(bridge, audio_track_state="whatever")
        assert bridge.native_track_state == "unknown"
    finally:
        bridge.stop()


def test_a_background_tab_does_not_change_the_reported_audio_track() -> None:
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        _sync(bridge, audio_track_state="target", audio_track_name="Spanish (United States)")
        _sync(
            bridge,
            tab_id=8,
            tab_active=False,
            visible=False,
            paused=True,
            url="https://www.youtube.com/watch?v=BBB22222222",
            audio_track_state="none",
        )
        assert bridge.native_track_state == "target"
    finally:
        bridge.stop()


def test_bridge_tells_the_tab_when_youtubes_own_track_is_in_use() -> None:
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        bridge.set_hud_state(session_state="native")
        reply = _sync(bridge)
        assert reply["session_state"] == "native"
        assert reply["controlling"] is False
        bridge.set_hud_state(session_state="idle")
        assert _sync(bridge)["session_state"] == "idle"
    finally:
        bridge.stop()


def _tray(track_state: str, name: str = "Spanish (United States)"):
    tray = _make_tray()
    tray._speed_bridge.native_track_state = track_state
    tray._speed_bridge.native_track_name = name if track_state == "target" else ""
    tray._start_dubbing = MagicMock()
    return tray


def _last_session_state(tray) -> str | None:
    states = [
        call.kwargs["session_state"]
        for call in tray._speed_bridge.set_hud_state.call_args_list
        if call.kwargs.get("session_state") is not None
    ]
    return states[-1] if states else None


def test_power_on_uses_youtubes_track_when_the_video_has_one_and_starts_no_dubbing() -> None:
    tray = _tray("target")
    tray._window.selected_headset.return_value = None  # no headset is needed for YouTube's own audio

    tray.toggle_translation()

    assert tray.native_track_in_use is True
    tray._start_dubbing.assert_not_called()
    tray._yt_orchestrator.start.assert_not_called()
    assert _last_session_state(tray) == "native"


def test_power_on_dubs_when_the_video_has_no_such_track_or_it_is_not_known_yet() -> None:
    for state in ("none", "unknown"):
        tray = _tray(state)
        tray.toggle_translation()
        assert tray.native_track_in_use is False
        tray._start_dubbing.assert_called_once()


def test_power_off_while_youtubes_track_is_in_use_goes_idle() -> None:
    tray = _tray("target")
    tray.toggle_translation()

    tray.toggle_translation()

    assert tray.native_track_in_use is False
    assert _last_session_state(tray) == "idle"
    tray._start_dubbing.assert_not_called()


def test_dubbing_stops_when_the_target_track_shows_up() -> None:
    tray = _tray("target")
    tray._yt_orchestrator.status = SessionStatus.ACTIVE

    tray._follow_native_track()

    tray._yt_orchestrator.stop.assert_called_once()
    assert tray.native_track_in_use is True
    assert _last_session_state(tray) == "native"


def test_dubbing_starts_when_the_track_in_use_is_gone() -> None:
    tray = _tray("target")
    tray.toggle_translation()
    tray._speed_bridge.native_track_state = "none"

    tray._follow_native_track()

    assert tray.native_track_in_use is False
    tray._start_dubbing.assert_called_once()


def test_an_unknown_track_state_changes_nothing() -> None:
    dubbing = _tray("unknown")
    dubbing._yt_orchestrator.status = SessionStatus.ACTIVE
    dubbing._follow_native_track()
    dubbing._yt_orchestrator.stop.assert_not_called()
    assert dubbing.native_track_in_use is False

    native = _tray("target")
    native.toggle_translation()
    native._speed_bridge.native_track_state = "unknown"
    native._follow_native_track()
    assert native.native_track_in_use is True
    native._start_dubbing.assert_not_called()

    idle = _tray("target")
    idle._follow_native_track()
    assert idle.native_track_in_use is False
    idle._start_dubbing.assert_not_called()


def test_the_pill_keeps_hearing_native_after_the_stopped_dubbing_reports_idle() -> None:
    tray = _tray("target")
    tray._yt_orchestrator.status = SessionStatus.ACTIVE
    tray._follow_native_track()
    tray._yt_orchestrator.status = SessionStatus.IDLE

    tray._on_status_changed_ui(SessionStatus.IDLE)  # the stopped session's last word

    assert _last_session_state(tray) == "native"


def test_pill_power_stop_leaves_youtubes_track_mode() -> None:
    tray = _tray("target")
    tray.toggle_translation()

    tray._on_hud_command_ui("toggle_power", "stop")

    assert tray.native_track_in_use is False
    assert _last_session_state(tray) == "idle"


def test_tray_texts_say_that_youtubes_track_is_in_use() -> None:
    text = tray_app.tray_toggle_text("en_to_es", SessionStatus.IDLE, native_track=True)
    tip = tray_app.tray_tooltip("en_to_es", SessionStatus.IDLE, native_track=True)
    assert text == "Stop Using YouTube's Audio Track"
    assert "YouTube's own Spanish audio track" in tip
    # Unchanged without it.
    assert tray_app.tray_toggle_text("en_to_es", SessionStatus.IDLE) == "Start Live Translation (EN → ES)"


def test_bridge_tells_each_tab_whether_it_is_the_one_the_app_follows() -> None:
    # Only the followed tab may have its audio track changed (the extension reads ``owner``).
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        followed = _sync(bridge)
        background = _sync(
            bridge,
            tab_id=8,
            tab_active=False,
            visible=False,
            paused=True,
            url="https://www.youtube.com/watch?v=BBB22222222",
        )
        assert followed["owner"] is True
        assert background["owner"] is False
    finally:
        bridge.stop()


def test_the_track_name_is_forgotten_once_the_tab_stops_reporting(monkeypatch) -> None:
    from traductor.adapters.youtube import speed_bridge

    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        _sync(bridge, audio_track_state="target", audio_track_name="Spanish (United States)")
        assert bridge.native_track_name == "Spanish (United States)"
        monkeypatch.setattr(speed_bridge, "_CONNECTION_TTL_SEC", -1.0)  # as if the tab had gone quiet
        assert bridge.native_track_state == "unknown"
        assert bridge.native_track_name == ""
    finally:
        bridge.stop()
