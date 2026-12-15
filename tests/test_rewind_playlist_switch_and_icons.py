import json
import os
from pathlib import Path
import threading
import time
import urllib.request

import numpy as np

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile, TranslationEvent
from traductor.domain.ports import FloatAudio


def test_windows_launcher_avoids_uv_console_and_graphic_yt_icon_assets_exist() -> None:
    root = Path(r"C:\www\traductor")
    bat = (root / "traductor-windows.bat").read_text(encoding="utf-8").lower()
    assert "pythonw.exe" in bat
    assert "start \"\" uv run" not in bat

    ico_path = root / "assets" / "traductor.ico"
    assert ico_path.exists() and ico_path.stat().st_size > 500

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from traductor.ui.icons import build_app_icon

    _ = QApplication.instance() or QApplication([])
    icon = build_app_icon()
    assert not icon.isNull()


def test_speed_bridge_queues_rewind_to_zero_and_detects_playlist_video_switch() -> None:
    events: list[tuple[bool, float, str]] = []
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.set_transport_listener(lambda playing, pos, evt: events.append((playing, pos, evt)))
    bridge.start()
    try:
        bridge.queue_seek(0.0)

        def _post(url: str, pos: float) -> dict[str, object]:
            body = json.dumps(
                {
                    "url": url,
                    "title": "Video",
                    "currentTime": pos,
                    "duration": 120.0,
                    "paused": False,
                    "playbackRate": 1.0,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge.port}/sync",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0) as r:
                return json.loads(r.read().decode("utf-8"))

        # First tick receives seek_to: 0.0; second tick does NOT repeat seek_to
        r1 = _post("https://www.youtube.com/watch?v=AAAAAAAAAAA", 42.5)
        assert r1["seek_to"] == 0.0
        r2 = _post("https://www.youtube.com/watch?v=AAAAAAAAAAA", 0.5)
        assert r2["seek_to"] is None

        # User clicks a different playlist video -> bridge emits "video_changed" immediately!
        _post("https://www.youtube.com/watch?v=BBBBBBBBBBB", 0.2)
        assert any(evt == "video_changed" for _, _, evt in events)
    finally:
        bridge.stop()


def test_orchestrator_rewinds_to_zero_on_start_and_switches_buffer_when_playlist_video_changes(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()

    sim_url = "https://www.youtube.com/watch?v=VIDEO111111"
    sim_pos = 35.0  # Video is already 35s in when user hits START!
    sim_playing = True
    seen_seeks: list[float] = []
    spoken_texts: list[str] = []
    started_video_a = threading.Event()
    started_video_b = threading.Event()
    stop_browser = threading.Event()

    try:
        def _browser_loop() -> None:
            nonlocal sim_pos, sim_playing
            last_t = time.monotonic()
            while not stop_browser.is_set():
                now = time.monotonic()
                if sim_playing:
                    sim_pos += (now - last_t) * 2.0
                last_t = now
                body = json.dumps(
                    {
                        "url": sim_url,
                        "title": "Active Video",
                        "currentTime": sim_pos,
                        "duration": 180.0,
                        "paused": not sim_playing,
                        "playbackRate": 1.0,
                    }
                ).encode("utf-8")
                req = urllib.request.Request(
                    f"http://127.0.0.1:{bridge.port}/sync",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=1.0) as r:
                    cmd = json.loads(r.read().decode("utf-8"))
                if cmd.get("seek_to") is not None:
                    sim_pos = float(cmd["seek_to"])
                    seen_seeks.append(sim_pos)
                if cmd.get("action") == "pause":
                    sim_playing = False
                elif cmd.get("action") == "play":
                    sim_playing = True
                time.sleep(0.02)

        t_browser = threading.Thread(target=_browser_loop, daemon=True)
        t_browser.start()
        time.sleep(0.06)

        class DummyOsMedia:
            def pause_media(self) -> bool:
                nonlocal sim_playing
                sim_playing = False
                return True

            def resume_media(self) -> bool:
                nonlocal sim_playing
                sim_playing = True
                return True

            def get_media_clock(self):
                return None

        class PlaylistFetcher:
            def fetch_cues(self, url: str, source_lang: str = "en", expected_duration_sec=None):
                del source_lang, expected_duration_sec
                if "VIDEO222222" in url:
                    return [
                        RawSubtitleCue(0.0, 5.0, "Brand new playlist video B opening line."),
                    ]
                return [
                    RawSubtitleCue(0.0, 6.0, "Original video A opening line at zero."),
                    RawSubtitleCue(34.0, 40.0, "Video A thirty five second mark."),
                ]

        class SimpleMt:
            def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
                del source_lang, target_lang
                return f"ES:{text}"

        class ShortTts:
            def synthesize_spanish(self, text: str, length_scale: float = 1.0):
                del text, length_scale
                sr = 22050
                return np.full(int(sr * 3.0), 0.1, dtype=np.float32), sr

        class InterruptiblePlayback:
            def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int, should_abort=None) -> float:
                del output_device_id
                total_sec = samples.shape[0] / float(sample_rate)
                played = 0.0
                while played < total_sec:
                    if should_abort is not None and should_abort():
                        return played
                    time.sleep(0.02)
                    played += 0.04
                return played

            def stop(self) -> None:
                pass

        def _on_trans(ev: TranslationEvent) -> None:
            spoken_texts.append(ev.source_text)
            if "opening line at zero" in ev.source_text:
                started_video_a.set()
            if "Brand new playlist video B" in ev.source_text:
                started_video_b.set()

        guard = AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(tmp_path))
        orch = YoutubePreBufferOrchestrator(
            route_guard=guard,
            playback_stream=InterruptiblePlayback(),
            media_transport=DummyOsMedia(),
            transcript_fetcher=PlaylistFetcher(),
            mt_provider=SimpleMt,
            tts_provider=ShortTts,
            speed_bridge=bridge,
            initial_buffer_seconds=15.0,
            on_translation=_on_trans,
        )

        headset = HeadsetProfile("g432", "G432", "sd:1", "Altavoces (G432)", system_output_device_id="sys-1")
        sink = CaptureSink("sd:2", "CABLE Input", "sd:3", "CABLE Output", "virtual_cable", "sys-2")

        orch.start(youtube_url="", headset=headset, sink=sink)
        # 1. Must have rewound video A from 35s back to 0:00 and spoken the 0:00 opening line!
        assert started_video_a.wait(timeout=4.0), f"Expected 0:00 line; saw {spoken_texts}"
        assert 0.0 in seen_seeks

        # 2. User clicks another video in the playlist -> must flush video A & dub video B automatically!
        sim_url = "https://www.youtube.com/watch?v=VIDEO222222"
        sim_pos = 12.0
        assert started_video_b.wait(timeout=5.0), f"Did not switch to Video B! Saw: {spoken_texts}"

        orch.stop()
        stop_browser.set()
        t_browser.join(timeout=1.0)
    finally:
        bridge.stop()
