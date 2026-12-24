import json
from pathlib import Path
import sys
import threading
import urllib.request

import numpy as np

from tests.simulated_video import SimulatedVideo
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.speed_bridge import (
    YoutubeSpeedBridgeServer,
    request_previous_bridge_shutdown,
)
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile
from traductor.domain.ports import FloatAudio


def test_speed_bridge_enforces_exclusive_port_and_supports_graceful_shutdown_replacement() -> None:
    shutdown_called = threading.Event()
    b1 = YoutubeSpeedBridgeServer(
        host="127.0.0.1",
        port=0,
        on_shutdown_requested=shutdown_called.set,
    )
    assert b1.start() is True
    bound_port = b1.port

    try:
        if sys.platform == "win32":
            # A second server on the exact same port MUST NOT silently hijack or co-bind!
            b2 = YoutubeSpeedBridgeServer(host="127.0.0.1", port=bound_port)
            assert b2.start() is False

        # Requesting graceful shutdown over localhost triggers callback and confirms ok
        assert request_previous_bridge_shutdown(port=bound_port, timeout_sec=1.5) is True
        assert shutdown_called.wait(timeout=1.5) is True
    finally:
        b1.stop()


def test_youtube_prebuffer_never_pauses_video_mid_sentence_even_on_wordy_overflow(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    done = threading.Event()

    video = SimulatedVideo(
        monkeypatch,
        title="Continuous Video",
        duration_sec=40.0,
        source_url="https://www.youtube.com/watch?v=6xXjHM3V1zM",
    )

    class TwoDenseCuesFetcher:
        def fetch_english_cues(self, url: str, expected_duration_sec=None):
            del url, expected_duration_sec
            return [
                RawSubtitleCue(0.4, 3.4, "Very short three second cue with huge Spanish output."),
                RawSubtitleCue(3.4, 8.4, "Second roomy sentence right after."),
            ]

    class ExtraLongSpanishTts:
        def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0):
            del spanish_text
            # Even at min scale 0.66, returns 4.6s for a 3.0s slot (overflow > 0.6s!)
            sr = 22050
            dur = 4.6 if length_scale <= 0.75 else 2.2
            return np.full(int(sr * dur), 0.15, dtype=np.float32), sr

    played = 0

    class SimPlayback:
        def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int) -> None:
            nonlocal played
            del output_device_id
            video.advance(samples.shape[0] / float(sample_rate))
            played += 1
            if played >= 2:
                done.set()

        def stop(self) -> None:
            pass

    class SimpleMt:
        def translate(self, english_text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return f"Traducción extensa: {english_text}"

    guard = AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(tmp_path))
    orch = YoutubePreBufferOrchestrator(
        route_guard=guard,
        playback_stream=SimPlayback(),
        media_transport=video,
        transcript_fetcher=TwoDenseCuesFetcher(),
        mt_provider=SimpleMt,
        tts_provider=ExtraLongSpanishTts,
        initial_buffer_seconds=15.0,
    )

    headset = HeadsetProfile("miniso", "MINISO X15PRO", "sd:1", "Auriculares (MINISO X15PRO)", system_output_device_id="sys-1")
    sink = CaptureSink("sd:2", "CABLE Input", "sd:3", "CABLE Output", "virtual_cable", "sys-2")

    orch.start(youtube_url="", headset=headset, sink=sink)
    assert done.wait(timeout=30.0)
    orch.stop()

    # Video MUST pause ONLY ONCE during initial pre-buffering, NEVER mid-sentence!
    assert video.events.count("pause_video") == 1
    assert video.events.count("resume_video") == 1
