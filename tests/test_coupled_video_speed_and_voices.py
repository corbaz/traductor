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
from traductor.application.youtube_prebuffer_orchestrator import (
    YoutubePreBufferOrchestrator,
)
from traductor.domain.models import CaptureSink, HeadsetProfile
from traductor.domain.ports import FloatAudio


def test_bridge_syncs_the_video_clock_and_never_commands_a_playback_speed() -> None:
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        assert bridge.is_connected is False
        bridge.set_controlling(True)

        payload = json.dumps(
            {
                "url": "https://www.youtube.com/watch?v=tcb5q_6jwvY",
                "title": "Architecture Talk - YouTube",
                "currentTime": 12.5,
                "duration": 600.0,
                "paused": False,
                "playbackRate": 1.5,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{bridge.port}/sync",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            reply = json.loads(resp.read().decode("utf-8"))

        assert reply["controlling"] is True
        assert "target_rate" not in reply
        # The viewer's own speed is read, never set.
        assert bridge.last_reported_rate == 1.5
        assert bridge.is_connected is True
        snap = bridge.get_live_clock()
        assert snap is not None
        assert snap.source_url == "https://www.youtube.com/watch?v=tcb5q_6jwvY"
        assert 12.5 <= snap.position_sec <= 13.0
        assert snap.is_playing is True

        bridge.release_control()
        with urllib.request.urlopen(req, timeout=2.0) as resp2:
            reply2 = json.loads(resp2.read().decode("utf-8"))
        assert reply2["controlling"] is False
        assert "target_rate" not in reply2
        with urllib.request.urlopen(f"http://127.0.0.1:{bridge.port}/health", timeout=2.0) as health:
            assert "target_rate" not in json.loads(health.read().decode("utf-8"))
    finally:
        bridge.stop()


def test_orchestrator_never_slows_the_video_and_speaks_each_sentence_once_at_its_planned_tempo(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()

    observed_rates: list[float] = []
    played_durations: list[float] = []
    done = threading.Event()

    try:
        # Simulate browser tab ticking /sync at 25x accelerated test speed
        sim_pos = 0.0
        sim_playing = True
        sim_rate = 1.0
        stop_browser = threading.Event()

        def _fake_browser_loop() -> None:
            nonlocal sim_pos, sim_playing, sim_rate
            last_t = time.monotonic()
            while not stop_browser.is_set():
                now = time.monotonic()
                if sim_playing:
                    sim_pos += (now - last_t) * 4.0 * sim_rate
                last_t = now
                body = json.dumps(
                    {
                        "url": "https://www.youtube.com/watch?v=tcb5q_6jwvY",
                        "title": "Test Video",
                        "currentTime": sim_pos,
                        "duration": 30.0,
                        "paused": not sim_playing,
                        "playbackRate": sim_rate,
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
                if "target_rate" in cmd:
                    observed_rates.append(float(cmd["target_rate"]))
                if cmd.get("action") == "pause":
                    sim_playing = False
                elif cmd.get("action") == "play":
                    sim_playing = True
                time.sleep(0.02)

        browser_thread = threading.Thread(target=_fake_browser_loop, daemon=True)
        browser_thread.start()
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

        class OneCueFetcher:
            def fetch_english_cues(self, url: str, expected_duration_sec=None):
                del url, expected_duration_sec
                return [
                    RawSubtitleCue(0.8, 4.8, "English cue of four seconds."),
                    RawSubtitleCue(4.8, 8.8, "Next English cue of four seconds."),
                ]

        class NaturalSpanishTts:
            def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0):
                del spanish_text
                # 4.44s natural Spanish speech for a 4.00s English cue!
                sr = 22050
                dur = 4.44 * length_scale
                return np.full(int(sr * dur), 0.15, dtype=np.float32), sr

        class FastPlayback:
            def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int) -> None:
                del output_device_id
                dur = samples.shape[0] / float(sample_rate)
                played_durations.append(dur)
                time.sleep(dur / 4.0)
                if len(played_durations) >= 1:
                    done.set()

            def stop(self) -> None:
                pass

        class SimpleMt:
            def translate(self, english_text: str, source_lang: str = "en", target_lang: str = "es") -> str:
                del source_lang, target_lang
                return f"Traducción natural completa: {english_text}"

        guard = AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(tmp_path))
        orch = YoutubePreBufferOrchestrator(
            route_guard=guard,
            playback_stream=FastPlayback(),
            media_transport=DummyOsMedia(),
            transcript_fetcher=OneCueFetcher(),
            mt_provider=SimpleMt,
            tts_provider=NaturalSpanishTts,
            speed_bridge=bridge,
            initial_buffer_seconds=15.0,
        )

        headset = HeadsetProfile("g432", "G432", "sd:1", "Altavoces (G432)", system_output_device_id="sys-1")
        sink = CaptureSink("sd:2", "CABLE Input", "sd:3", "CABLE Output", "virtual_cable", "sys-2")

        orch.start(youtube_url="", headset=headset, sink=sink)
        assert done.wait(timeout=4.0)
        orch.stop()

        stop_browser.set()
        browser_thread.join(timeout=1.0)

        # The video is never slowed down, and the sentence is spoken once, inside the tempo range
        # the planner works in (eased to 0.90 at most, 1.25 at the top of the comfortable range).
        assert observed_rates == []
        assert 4.44 / 1.25 - 0.06 <= played_durations[0] <= 4.44 / 0.90 + 0.06
        assert bridge.is_controlling is False
    finally:
        bridge.stop()


def test_extension_manifest_and_scripts_exist_and_are_valid_json() -> None:
    ext_dir = Path(r"C:\www\traductor\youtube_speed_bridge")
    manifest_path = ext_dir / "manifest.json"
    assert manifest_path.exists()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert "scripting" in manifest.get("permissions", [])
    assert "action" in manifest
    assert (ext_dir / "background.js").exists()
    assert (ext_dir / "content.js").exists()
    assert (ext_dir / "popup.html").exists()
    assert (ext_dir / "popup.js").exists()
    assert (ext_dir / "icon48.png").exists()
    content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
    assert "traductor-yt-speed-hud" in content_js


def test_speed_bridge_serves_interactive_setup_page_with_live_radar() -> None:
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{bridge.port}/setup", timeout=2.0) as resp:
            html = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "chrome://extensions" in html
            assert "youtube_speed_bridge" in html
    finally:
        bridge.stop()


def test_control_panel_never_crushes_buttons_when_long_multiline_transcript_arrives() -> None:
    import os
    from PySide6.QtWidgets import QApplication
    from traductor.domain.models import AppConfig, SessionStatus, TranslationEvent
    from traductor.ui.control_panel import ControlPanelWindow

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    panel = ControlPanelWindow(
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
        on_setup_speed_bridge=lambda: None,
    )
    panel.populate_devices([], AppConfig())
    panel.update_status(SessionStatus.ACTIVE)
    panel.show()
    app.processEvents()

    # Feed a very long 60-word EN + ES cue like a real YouTube coalesced paragraph
    long_en = " ".join(["This is a long coalesced YouTube technical sentence"] * 8)
    long_es = " ".join(["Esta es una oración técnica larga traducida al español"] * 8)
    panel.update_translation_preview(
        TranslationEvent(
            source_text=long_en,
            translated_text=long_es,
            asr_ms=0.0,
            mt_ms=480.0,
            tts_ms=720.0,
            total_ms=1200.0,
        )
    )
    app.processEvents()

    # Every secondary button must remain >= 28px tall (never vertically crushed!)
    # and the total panel height must stay compact (< 780px) on 1080p / 125% DPI screens!
    assert panel.setup_bridge_btn.height() >= 28
    assert panel.height() <= 780
    panel.force_close()
