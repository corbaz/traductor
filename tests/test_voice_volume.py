"""Our voice is as loud as the video's own volume bar says, and silent when that bar is muted.

While our dub replaces a video's sound its tab is muted, so YouTube's volume bar no longer did
anything: the viewer had no way to turn our voice down ("el volumen se puede manejar desde la barra").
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
from tests.test_late_sentence import URL, _playing_tab, _until
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator

# --- What the tab tells -----------------------------------------------------------------------


def test_the_app_knows_the_volume_of_the_tab_it_follows(bridge) -> None:
    assert bridge.voice_volume == 1.0  # nothing said yet: full
    _sync(bridge, volume=0.3)
    assert bridge.voice_volume == 0.3
    _sync(bridge, volume=0)
    assert bridge.voice_volume == 0.0  # muted on the player's bar


def test_a_tab_that_does_not_tell_its_volume_leaves_it_as_it_was(bridge) -> None:
    _sync(bridge, volume=0.4)
    _sync(bridge)  # an extension from before this
    assert bridge.voice_volume == 0.4


def test_a_volume_that_makes_no_sense_is_brought_into_range_or_left_out(bridge) -> None:
    _sync(bridge, volume=7)
    assert bridge.voice_volume == 1.0
    _sync(bridge, volume=-2)
    assert bridge.voice_volume == 0.0
    _sync(bridge, volume=0.6)
    for nonsense in ("loud", None, True, float("nan")):
        _sync(bridge, volume=nonsense)
        assert bridge.voice_volume == 0.6, nonsense


def test_the_volume_of_a_tab_the_app_does_not_follow_is_not_taken(bridge) -> None:
    _sync(bridge, tab_id=7, event="audio_choice", audio_wish="ours", wish_by="hand", dub_direction="en_to_es", volume=0.5)
    other = _sync(bridge, tab_id=8, url="https://www.youtube.com/watch?v=BBB22222222", volume=0.1)
    assert other["owner"] is False
    assert bridge.voice_volume == 0.5


# --- The dub ----------------------------------------------------------------------------------

CUES = [
    RawSubtitleCue(0.2, 1.6, "Primera frase."),
    RawSubtitleCue(2.4, 3.8, "Segunda frase."),
    RawSubtitleCue(4.6, 6.0, "Tercera frase."),
]


class _Speaker:
    """Where the dub is played: remembers how loud it was told to play, sentence by sentence."""

    def __init__(self) -> None:
        self.volume = 1.0
        self.set_to: list[float] = []
        self.said_at: list[float] = []

    def set_volume(self, volume: float) -> None:
        self.volume = volume
        self.set_to.append(volume)

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            if should_abort is not None and should_abort():
                return 0.0
            time.sleep(0.02)
        self.said_at.append(self.volume)
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


def test_our_voice_follows_the_players_volume_and_is_full_again_after_the_dub(bridge, tmp_path: Path) -> None:
    stop, seen, speaker, told = threading.Event(), [], _Speaker(), {"volume": 0.4}
    tab = _playing_tab(bridge, stop, seen, told)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _until(lambda: len(speaker.said_at) == 1, timeout=10.0)
        assert speaker.said_at == [0.4]  # the first sentence already at the bar's volume

        told["volume"] = 0.9  # the viewer drags the bar
        assert _until(lambda: speaker.volume == 0.9, timeout=2.0)  # also while nothing is being said
        assert _until(lambda: len(speaker.said_at) == 3, timeout=12.0)
        assert speaker.said_at[-1] == 0.9
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)
    assert speaker.volume == 1.0  # whatever plays through it next is not left turned down


def test_a_player_that_cannot_be_turned_down_still_says_the_dub(bridge, tmp_path: Path) -> None:
    class _Plain:
        def __init__(self) -> None:
            self.played = 0

        def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
            del output_device_id, should_abort
            self.played += 1
            return samples.shape[0] / float(sample_rate)

        def stop(self) -> None:
            return None

    stop, seen, speaker = threading.Event(), [], _Plain()
    tab = _playing_tab(bridge, stop, seen, {"volume": 0.4})
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _until(lambda: speaker.played == 3, timeout=15.0)
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


# --- The pill's own volume bar ---------------------------------------------------------------------


def test_the_scripts_that_set_the_players_volume_and_speed_run_in_the_pages_own_world() -> None:
    """Only the page's world can ask the player for them: new tabs and tabs already open get it."""
    import json
    from pathlib import Path

    ext = Path(__file__).resolve().parents[1] / "youtube_speed_bridge"
    manifest = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))
    main_world = [e for e in manifest["content_scripts"] if e.get("world") == "MAIN"]
    background = (ext / "background.js").read_text(encoding="utf-8")
    for script in ("player_volume.js", "player_speed.js"):
        assert any(script in e["js"] for e in main_world)
        assert (ext / script).is_file()
        assert f'"{script}"' in background  # injected into the tabs that were open on an update


def test_our_voice_is_heard_again_when_the_bar_goes_up_from_nothing(bridge, tmp_path: Path) -> None:
    stop, seen, speaker, told = threading.Event(), [], _Speaker(), {"volume": 0}
    tab = _playing_tab(bridge, stop, seen, told)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _until(lambda: len(speaker.said_at) == 1, timeout=10.0)
        assert speaker.said_at == [0.0]  # the bar at nothing: said in time, and silent

        told["volume"] = 0.6
        assert _until(lambda: speaker.volume == 0.6, timeout=2.0)
        assert _until(lambda: len(speaker.said_at) == 3, timeout=12.0)
        assert speaker.said_at[-1] == 0.6
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_the_pill_is_told_in_spanish_that_another_video_is_being_prepared(bridge, tmp_path: Path) -> None:
    stop, seen, speaker, told = threading.Event(), [], _Speaker(), {}
    said_to_the_pill: list[str] = []  # every message, however briefly it is shown
    for name in ("set_voice_state", "set_hud_state"):
        original = getattr(bridge, name)

        def _recording(*args, _original=original, **kwargs):
            if kwargs.get("busy_message"):
                said_to_the_pill.append(str(kwargs["busy_message"]))
            return _original(*args, **kwargs)

        setattr(bridge, name, _recording)
    tab = _playing_tab(bridge, stop, seen, told)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _until(lambda: len(speaker.said_at) == 1, timeout=10.0)
        before = len(said_to_the_pill)

        told["url"] = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"  # the viewer opens another video
        assert _until(
            lambda: "Preparando la voz..." in said_to_the_pill[before:], timeout=10.0
        ), said_to_the_pill[before:]
        assert not [m for m in said_to_the_pill[before:] if "Buffering" in m]
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_a_late_look_at_the_bar_after_the_dub_does_not_turn_the_output_down_again(bridge, tmp_path: Path) -> None:
    stop, seen, speaker, told = threading.Event(), [], _Speaker(), {"volume": 0.4}
    tab = _playing_tab(bridge, stop, seen, told)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK)
        assert _until(lambda: len(speaker.said_at) == 1, timeout=10.0)
        orch.stop()
        assert speaker.volume == 1.0
        orch._follow_voice_volume()  # the playback thread's last look, after the sound was given back
        assert speaker.volume == 1.0  # what plays next through this output is not turned down
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)
