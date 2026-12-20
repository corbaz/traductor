"""The video's own sound during our dub: silenced in its browser tab, not by moving the system's sound.

A tab that can mute itself is told to (``mute_original`` in the reply) and the system's default
output is left alone, so nothing of the video reaches a device another program may be listening
to. A tab that cannot still gets the silent device.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from tests.test_audio_wish_follow import (  # noqa: F401 - `bridge` is the fixture
    CUES,
    HEADSET,
    SINK,
    _Fetcher,
    _Mt,
    _Playback,
    _sync,
    _Transport,
    _Tts,
    bridge,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator

URL = "https://www.youtube.com/watch?v=FFF66666666"


class _Router:
    """The system's default output device, and every change asked of it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def supports_auto_routing(self) -> bool:
        return True

    def get_default_output_device_id(self) -> str:
        return "headset_out"

    def get_default_output_device_name(self) -> str:
        return "Out"

    def set_default_output_device(self, device: str) -> bool:
        self.asked.append(device)
        return True


def _tab(server, stop: threading.Event, replies: list[dict], **fields: object) -> threading.Thread:
    def _run() -> None:
        pos = 0.0
        while not stop.is_set():
            try:
                reply = _sync(server, tab_id=77, url=URL, currentTime=pos, paused=True, **fields)
                if isinstance(reply.get("hold_paused_at"), (int, float)):
                    pos = float(reply["hold_paused_at"])
                replies.append(reply)
            except Exception:
                pass
            time.sleep(0.03)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread


def _dub(server, tmp_path: Path, router: _Router) -> YoutubePreBufferOrchestrator:
    return YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(router, JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(server, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=server,
        initial_buffer_seconds=12.0,
    )


def _told(replies: list[dict]) -> bool:
    del replies[:]
    time.sleep(0.15)
    return bool(replies) and all(reply.get("mute_original") is True for reply in replies)


def test_a_tab_that_mutes_itself_is_told_to_and_the_systems_sound_is_left_alone(bridge, tmp_path: Path) -> None:
    stop, replies, router = threading.Event(), [], _Router()
    tab = _tab(bridge, stop, replies, mutes_tab=True)
    time.sleep(0.12)
    assert bridge.tab_can_mute is True
    assert not _told(replies)  # nothing to mute before a dub
    orch = _dub(bridge, tmp_path, router)
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _told(replies)
        assert router.asked == []  # the default output was never moved
        orch.stop()
        assert not _told(replies)
        assert router.asked == []
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_dub_handed_over_to_listening_gives_the_tab_its_sound_back(bridge, tmp_path: Path) -> None:
    stop, replies, router = threading.Event(), [], _Router()
    tab = _tab(bridge, stop, replies, mutes_tab=True)
    time.sleep(0.12)
    orch = _dub(bridge, tmp_path, router)
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        orch.stop(preserve_freeze=True)  # as the tray does before it listens to the sound instead
        del replies[:]
        time.sleep(0.15)
        assert replies and all(reply.get("mute_original") is False for reply in replies)
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_tab_that_cannot_mute_itself_still_gets_the_silent_device(bridge, tmp_path: Path) -> None:
    stop, replies, router = threading.Event(), [], _Router()
    tab = _tab(bridge, stop, replies)
    time.sleep(0.12)
    assert bridge.tab_can_mute is False
    orch = _dub(bridge, tmp_path, router)
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert router.asked == ["sink_out"]
        assert not _told(replies)
        orch.stop()
        assert router.asked == ["sink_out", "headset_out"]
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_only_the_tab_followed_is_told_to_mute(bridge) -> None:
    _sync(bridge, mutes_tab=True)
    bridge.set_mute_original(True)
    assert _sync(bridge, mutes_tab=True)["mute_original"] is True
    background = _sync(
        bridge,
        tab_id=8,
        tab_active=False,
        visible=False,
        paused=True,
        url="https://www.youtube.com/watch?v=BBB22222222",
        mutes_tab=True,
    )
    assert background["owner"] is False and background["mute_original"] is False
    bridge.set_mute_original(False)
    assert _sync(bridge, mutes_tab=True)["mute_original"] is False
