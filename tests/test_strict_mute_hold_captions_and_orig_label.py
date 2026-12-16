"""Tests for S26: explicit (orig) direction label, big bottom-center toggleable CC, & strict zero-leak mute+pause hold."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import urllib.request

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile, MediaClockSnapshot
from traductor.ui.tray_app import run_with_youtube_caption_fallback


def _post_json(url: str, payload: dict[str, object]) -> dict[str, object]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_speed_bridge_publishes_dual_subtitles_and_clears_on_reset() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.start() is True
    try:
        bridge.set_subtitle("Hello everyone.", "Hola a todos.")
        sync_url = f"http://127.0.0.1:{bridge.port}/sync"
        r1 = _post_json(
            sync_url,
            {
                "event": "tick",
                "tab_id": 11,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=GGG77777777",
                "title": "Demo - YouTube",
                "currentTime": 1.0,
                "duration": 60.0,
                "paused": False,
                "playbackRate": 1.0,
            },
        )
        assert r1["subtitle_orig"] == "Hello everyone."
        assert r1["subtitle_trans"] == "Hola a todos."

        bridge.release_control()
        r2 = _post_json(
            sync_url,
            {
                "event": "tick",
                "tab_id": 11,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=GGG77777777",
                "title": "Demo - YouTube",
                "currentTime": 1.2,
                "duration": 60.0,
                "paused": False,
                "playbackRate": 1.0,
            },
        )
        assert r2["subtitle_orig"] == ""
        assert r2["subtitle_trans"] == ""
    finally:
        bridge.stop()


def test_content_js_has_orig_direction_label_big_bottom_center_cc_and_strict_play_freeze() -> None:
    content = (
        Path(__file__).resolve().parents[1] / "youtube_speed_bridge" / "content.js"
    ).read_text(encoding="utf-8")
    assert "(orig)" in content
    assert "traductor-yt-captions-box" in content
    assert "toggle_cc" in content
    assert "video.muted = true" in content
    assert "localHoldUntil" in content


def test_failed_youtube_start_with_fallback_keeps_video_frozen_and_muted_until_whisper_starts(
    tmp_path: Path,
) -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.start() is True
    events: list[str] = []

    class _TrackingRouter:
        def supports_auto_routing(self) -> bool:
            return True

        def get_default_output_device_id(self) -> str:
            return "headset_out"

        def set_default_output_device(self, dev_id: str) -> bool:
            events.append(f"route:{dev_id}")
            return True

    class _Fail429Fetcher:
        def fetch_cues(self, *_a: object, **_k: object) -> list[object]:
            raise RuntimeError("HTTP Error 429: Too Many Requests")

    class _DummyPlayback:
        def play_pcm(self, *_a: object, **_k: object) -> float:
            return 0.0

        def stop(self) -> None:
            return None

    class _DummyTransport:
        def pause_media(self) -> bool:
            return True

        def resume_media(self) -> bool:
            events.append("resume_called")
            return True

        def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
            del include_url
            return None

    stop_sim = threading.Event()

    def _sim_tab() -> None:
        sync_url = f"http://127.0.0.1:{bridge.port}/sync"
        while not stop_sim.is_set():
            try:
                _post_json(
                    sync_url,
                    {
                        "event": "tick",
                        "tab_id": 88,
                        "visible": True,
                        "url": "https://www.youtube.com/watch?v=HHH88888888",
                        "title": "Test - YouTube",
                        "currentTime": 0.0,
                        "duration": 60.0,
                        "paused": True,
                        "playbackRate": 1.0,
                    },
                )
            except Exception:
                pass
            time.sleep(0.04)

    t = threading.Thread(target=_sim_tab, daemon=True)
    t.start()
    time.sleep(0.12)

    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_TrackingRouter(), JsonConfigStore(tmp_path)),
        playback_stream=_DummyPlayback(),
        media_transport=_DummyTransport(),
        transcript_fetcher=_Fail429Fetcher(),
        mt_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        tts_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        speed_bridge=bridge,
    )
    headset = HeadsetProfile("h1", "G432", "headset_out", "Out", "mic", "Mic", "headset_out")
    sink = CaptureSink("sink_out", "CABLE", "in", "In", "virtual_cable", "sink_out")

    hold_seen_inside_whisper_start: list[float | None] = []

    def _start_whisper() -> None:
        # STRICT REQUIREMENT: video MUST STILL BE HELD PAUSED AT 0:00 and headset NOT restored yet!
        hold_seen_inside_whisper_start.append(bridge.hold_paused_at)
        assert "route:headset_out" not in events
        assert "resume_called" not in events

    try:
        used_fb = run_with_youtube_caption_fallback(
            start_youtube=lambda: orch.start(
                youtube_url="https://www.youtube.com/watch?v=HHH88888888",
                headset=headset,
                sink=sink,
                suppress_start_error_callback=True,
                keep_frozen_on_error=True,
            ),
            stop_youtube=lambda: orch.stop(preserve_freeze=True),
            start_live_whisper=_start_whisper,
        )
        assert used_fb is True
        assert hold_seen_inside_whisper_start == [0.0]
    finally:
        stop_sim.set()
        t.join(timeout=1.0)
        bridge.stop()
