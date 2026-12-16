import json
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
from traductor.domain.models import CaptureSink, HeadsetProfile
from traductor.domain.ports import FloatAudio


def test_speed_bridge_handles_on_video_gender_click_and_exposes_spinner_state() -> None:
    requested_genders: list[str] = []
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.set_gender_switch_listener(requested_genders.append)
    bridge.set_voice_state(gender="Male", busy_message="Switching to Daniela...")
    bridge.start()
    try:
        body = json.dumps(
            {
                "event": "gender_switch",
                "gender_switch": "Female",
                "url": "https://www.youtube.com/watch?v=AAAAAAAAAAA",
                "title": "Demo",
                "currentTime": 10.0,
                "duration": 100.0,
                "paused": False,
                "playbackRate": 0.90,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{bridge.port}/sync",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as r:
            reply = json.loads(r.read().decode("utf-8"))

        assert reply["voice_gender"] == "Male"
        assert reply["busy_message"] == "Switching to Daniela..."
        assert requested_genders == ["Female"]

        # Content script must expose clickable Male/Female controls and spinner animation
        content_js = Path(r"C:\www\traductor\youtube_speed_bridge\content.js").read_text(
            encoding="utf-8"
        )
        assert "gender_switch" in content_js
        assert "traductor-spin" in content_js
    finally:
        bridge.stop()


def test_live_voice_switch_reuses_translations_shows_spinner_resumes_video_and_never_raises_index_error(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()

    sim_url = "https://www.youtube.com/watch?v=SPINNER1111"
    sim_pos = 0.0
    sim_playing = True
    seen_busy_messages: list[str] = []
    errors_seen: list[str] = []
    mt_call_count = 0
    played_amps: list[float] = []
    switched_voice_played = threading.Event()
    stop_browser = threading.Event()

    try:
        def _browser_loop() -> None:
            nonlocal sim_pos, sim_playing
            last_t = time.monotonic()
            while not stop_browser.is_set():
                now = time.monotonic()
                if sim_playing:
                    sim_pos += (now - last_t) * 3.0
                last_t = now
                body = json.dumps(
                    {
                        "url": sim_url,
                        "title": "Spinner Voice Switch Test",
                        "currentTime": sim_pos,
                        "duration": 90.0,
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
                if cmd.get("busy_message"):
                    seen_busy_messages.append(str(cmd["busy_message"]))
                if cmd.get("seek_to") is not None:
                    sim_pos = float(cmd["seek_to"])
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
                return True

            def resume_media(self) -> bool:
                return True

            def get_media_clock(self):
                return None

        class FourCuesFetcher:
            def fetch_cues(self, url: str, source_lang: str = "en", expected_duration_sec=None):
                del url, source_lang, expected_duration_sec
                return [
                    RawSubtitleCue(0.0, 4.0, "Cue zero opening sentence."),
                    RawSubtitleCue(4.0, 8.0, "Cue one second sentence."),
                    RawSubtitleCue(8.0, 12.0, "Cue two third sentence."),
                    RawSubtitleCue(12.0, 16.0, "Cue three fourth sentence."),
                ]

        class CountingMt:
            def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
                nonlocal mt_call_count
                del source_lang, target_lang
                mt_call_count += 1
                return f"ES:{text}"

        current_amp = 0.20

        class SlowMarkerTts:
            def __init__(self, amp: float) -> None:
                self._amp = amp

            def synthesize_spanish(self, text: str, length_scale: float = 1.0):
                del text, length_scale
                time.sleep(0.03)
                sr = 22050
                return np.full(int(sr * 1.8), self._amp, dtype=np.float32), sr

        class SimPlayback:
            def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int, should_abort=None) -> float:
                del output_device_id
                amp = float(np.mean(np.abs(samples)))
                played_amps.append(round(amp, 2))
                if amp > 0.55:
                    switched_voice_played.set()
                total = samples.shape[0] / float(sample_rate)
                played = 0.0
                while played < total:
                    if should_abort is not None and should_abort():
                        return played
                    time.sleep(0.02)
                    played += 0.06
                return played

            def stop(self) -> None:
                pass

        guard = AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(tmp_path))
        orch = YoutubePreBufferOrchestrator(
            route_guard=guard,
            playback_stream=SimPlayback(),
            media_transport=DummyOsMedia(),
            transcript_fetcher=FourCuesFetcher(),
            mt_provider=CountingMt,
            tts_provider=lambda: SlowMarkerTts(current_amp),
            speed_bridge=bridge,
            initial_buffer_seconds=16.0,
            on_error=errors_seen.append,
        )

        headset = HeadsetProfile("g432", "G432", "sd:1", "Altavoces (G432)", system_output_device_id="sys-1")
        sink = CaptureSink("sd:2", "CABLE Input", "sd:3", "CABLE Output", "virtual_cable", "sys-2")

        orch.start(youtube_url="", headset=headset, sink=sink)
        time.sleep(0.15)
        mt_before_switch = mt_call_count

        # Switch voice mid-session -> must pause with spinner, reuse translations (0 new MT calls!),
        # rebuild quickly in Female voice (0.75), resume video cleanly, and emit ZERO errors!
        current_amp = 0.75
        orch.switch_voice_live(
            new_base_length_scale=1.0,
            voice_gender="Female",
            voice_label="Daniela",
        )

        assert switched_voice_played.wait(timeout=4.0), f"Never played new voice! amps={played_amps}"
        assert sim_playing is True, "Video remained paused after voice switch!"
        assert seen_busy_messages, "Expected spinner busy_message while switching voice!"
        assert mt_call_count == mt_before_switch, (
            f"Voice switch must reuse cached translations without re-running MT! ({mt_before_switch} -> {mt_call_count})"
        )
        assert errors_seen == [], f"Unexpected buffer errors: {errors_seen}"

        orch.stop()
        stop_browser.set()
        t_browser.join(timeout=1.0)
    finally:
        bridge.stop()
