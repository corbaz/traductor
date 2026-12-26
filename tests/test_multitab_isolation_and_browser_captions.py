"""Tests for S22: multi-tab YouTube bridge isolation & browser-authenticated captions (zero 429)."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import urllib.request

import numpy as np

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.transcript_fetcher import (
    RawSubtitleCue,
    YoutubeTranscriptFetcher,
)
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile, MediaClockSnapshot


def _post_json(url: str, payload: dict[str, object]) -> dict[str, object]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_background_youtube_tab_never_steals_play_command_or_triggers_video_pingpong() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.start() is True
    transport_events: list[str] = []
    bridge.set_transport_listener(lambda _p, _pos, evt: transport_events.append(evt))

    try:
        sync_url = f"http://127.0.0.1:{bridge.port}/sync"
        bridge.set_controlling(True)

        # Visible active Tab 2 is watching Anthropic video (BBB22222222)
        r_active = _post_json(
            sync_url,
            {
                "event": "tick",
                "tab_id": 202,
                "tab_active": True,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=BBB22222222",
                "title": "Teamed up with Anthropic - YouTube",
                "currentTime": 12.0,
                "duration": 180.0,
                "paused": False,
                "playbackRate": 1.0,
            },
        )
        assert r_active["controlling"] is True
        transport_events.clear()

        # Orchestrator queues "play" for the active tab after voice switch
        bridge.queue_action("play")

        # Background hidden Tab 1 (paused old video AAA11111111) sends a tick BEFORE Tab 2!
        r_bg = _post_json(
            sync_url,
            {
                "event": "tick",
                "tab_id": 101,
                "tab_active": False,
                "visible": False,
                "url": "https://www.youtube.com/watch?v=AAA11111111",
                "title": "Old background video - YouTube",
                "currentTime": 45.0,
                "duration": 200.0,
                "paused": True,
                "playbackRate": 1.0,
            },
        )
        # Background tab must NOT steal "play", must NOT take control, and must NOT overwrite video_id!
        assert r_bg["action"] == "none"
        assert r_bg["controlling"] is False
        assert "video_changed" not in transport_events
        clk = bridge.get_live_clock()
        assert clk is not None
        assert clk.source_url == "https://www.youtube.com/watch?v=BBB22222222"

        # Now active Tab 2 ticks and receives its rightful "play" command!
        r_active2 = _post_json(
            sync_url,
            {
                "event": "tick",
                "tab_id": 202,
                "tab_active": True,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=BBB22222222",
                "title": "Teamed up with Anthropic - YouTube",
                "currentTime": 12.2,
                "duration": 180.0,
                "paused": True,
                "playbackRate": 0.92,
            },
        )
        assert r_active2["action"] == "play"
        assert r_active2["controlling"] is True
    finally:
        bridge.stop()


def test_browser_authenticated_captions_endpoint_feeds_orchestrator_without_hitting_ytdlp(
    tmp_path: Path,
) -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.start() is True

    class _FailIfCalledFetcher:
        def fetch_cues(self, *_args: object, **_kwargs: object) -> list[RawSubtitleCue]:
            raise RuntimeError("HTTP Error 429: Too Many Requests — should never be called!")

    class _DummyRouter:
        def supports_auto_routing(self) -> bool:
            return False

        def get_default_output_device_id(self) -> str:
            return "out"

        def set_default_output_device(self, _d: str) -> None:
            return None

    class _DummyPlayback:
        def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
            del output_device_id, should_abort
            time.sleep(0.05)
            return samples.shape[0] / float(sample_rate)

        def stop(self) -> None:
            return None

    class _DummyTransport:
        def pause_media(self) -> bool:
            return True

        def resume_media(self) -> bool:
            return True

        def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
            del include_url
            return None

    class _DummyMt:
        def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return f"ES: {text}"

        def translate_en_to_es(self, text: str) -> str:
            return f"ES: {text}"

    class _DummyTts:
        def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
            del text, length_scale
            return np.full(16000, 0.2, dtype=np.float32), 16000

    stop_sim = threading.Event()
    pushed_captions = threading.Event()

    def _sim_browser() -> None:
        sync_url = f"http://127.0.0.1:{bridge.port}/sync"
        cap_url = f"http://127.0.0.1:{bridge.port}/captions"
        while not stop_sim.is_set():
            try:
                reply = _post_json(
                    sync_url,
                    {
                        "event": "tick",
                        "tab_id": 505,
                        "tab_active": True,
                        "visible": True,
                        "url": "https://www.youtube.com/watch?v=CCC33333333",
                        "title": "Anthropic Demo - YouTube",
                        "currentTime": 0.0,
                        "duration": 60.0,
                        "paused": False,
                        "playbackRate": 1.0,
                    },
                )
                need = reply.get("need_captions")
                if isinstance(need, dict) and need.get("video_id") == "CCC33333333" and not pushed_captions.is_set():
                    _post_json(
                        cap_url,
                        {
                            "video_id": "CCC33333333",
                            "lang": need.get("lang", "en"),
                            "cues": [
                                {"start_sec": 0.2, "end_sec": 3.0, "text": "So I have teamed up with Anthropic."},
                                {"start_sec": 3.2, "end_sec": 6.0, "text": "Here is how fast browser captions work."},
                            ],
                        },
                    )
                    pushed_captions.set()
            except Exception:
                pass
            time.sleep(0.04)

    sim_thread = threading.Thread(target=_sim_browser, daemon=True)
    sim_thread.start()
    until = time.monotonic() + 5.0
    while not bridge.is_connected and time.monotonic() < until:
        time.sleep(0.02)

    errors: list[str] = []
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_DummyRouter(), JsonConfigStore(tmp_path)),
        playback_stream=_DummyPlayback(),
        media_transport=_DummyTransport(),
        transcript_fetcher=_FailIfCalledFetcher(),
        mt_provider=lambda: _DummyMt(),
        tts_provider=lambda: _DummyTts(),
        speed_bridge=bridge,
        initial_buffer_seconds=10.0,
        on_error=errors.append,
    )
    headset = HeadsetProfile("h1", "G432", "out", "Out", "mic", "Mic")
    sink = CaptureSink("sink", "CABLE", "in", "In", "virtual_cable")

    try:
        orch.start(
            youtube_url="https://www.youtube.com/watch?v=CCC33333333",
            headset=headset,
            sink=sink,
        )
        # The dubbing goes on as soon as the captions arrive, maybe before the browser hears that they did.
        assert pushed_captions.wait(5.0)
        assert not errors, f"Unexpected errors: {errors}"
    finally:
        orch.stop()
        stop_sim.set()
        sim_thread.join(timeout=1.0)
        bridge.stop()


def test_transcript_fetcher_caches_cues_and_avoids_wildcard_subtitleslangs(monkeypatch) -> None:
    fetcher = YoutubeTranscriptFetcher()
    calls = 0

    def _fake_api(video_id: str, source_lang: str = "en") -> list[RawSubtitleCue]:
        nonlocal calls
        calls += 1
        assert video_id == "DDD44444444"
        assert source_lang == "en"
        return [RawSubtitleCue(start_sec=0.0, end_sec=2.0, text="Cached caption line.")]

    monkeypatch.setattr(YoutubeTranscriptFetcher, "_fetch_via_transcript_api", staticmethod(_fake_api))

    first = fetcher.fetch_cues("https://www.youtube.com/watch?v=DDD44444444", source_lang="en")
    second = fetcher.fetch_cues("https://www.youtube.com/watch?v=DDD44444444", source_lang="en")
    assert len(first) == 1 and first == second
    assert calls == 1  # Second call hit cache — zero extra HTTP calls!

    # Ensure yt-dlp helper does not use en.* wildcard (which triggers HTTP 429 on en-orig)
    assert "en.*" not in YoutubeTranscriptFetcher._ytdlp_lang_list("en")
    assert "es.*" not in YoutubeTranscriptFetcher._ytdlp_lang_list("es")
