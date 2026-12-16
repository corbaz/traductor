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
    compute_coupled_dubbing_plan,
)
from traductor.domain.models import CaptureSink, HeadsetProfile
from traductor.domain.ports import FloatAudio


def test_coupled_dubbing_plan_slows_video_around_90_percent_and_keeps_voice_natural() -> None:
    # 1) 4.45s natural Spanish inside a 4.00s English cue -> slows video to ~0.89 (89%)
    # and keeps the Spanish voice 100% natural (tempo == 1.0, length_scale == 1.0)!
    plan = compute_coupled_dubbing_plan(
        natural_spanish_sec=4.45,
        video_slot_sec=4.00,
        base_voice_scale=1.00,
        can_adjust_video_speed=True,
    )
    assert 0.87 <= plan.video_playback_rate <= 0.92
    assert plan.voice_length_scale == 1.00
    assert plan.wsola_tempo == 1.00

    # 2) Short Spanish phrase (3.1s in 4.0s slot) -> keeps video at 100% (1.00) & voice natural!
    roomy = compute_coupled_dubbing_plan(
        natural_spanish_sec=3.10,
        video_slot_sec=4.00,
        base_voice_scale=1.00,
        can_adjust_video_speed=True,
    )
    assert roomy.video_playback_rate == 1.00
    assert roomy.voice_length_scale == 1.00

    # 3) Extra-wordy phrase (5.2s in 4.0s slot) -> video never drops below 0.86 (no noticeable slow-mo!),
    # and voice only nudges gently (~0.90 scale / <= 1.08x tempo) instead of 1.30x rushing!
    dense = compute_coupled_dubbing_plan(
        natural_spanish_sec=5.20,
        video_slot_sec=4.00,
        base_voice_scale=1.00,
        can_adjust_video_speed=True,
    )
    assert dense.video_playback_rate >= 0.86
    assert dense.voice_length_scale >= 0.84
    assert dense.wsola_tempo <= 1.10


def test_local_youtube_speed_bridge_server_syncs_telemetry_and_commands_playback_rate() -> None:
    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        assert bridge.is_connected is False
        bridge.set_target_rate(0.90)

        payload = json.dumps(
            {
                "url": "https://www.youtube.com/watch?v=tcb5q_6jwvY",
                "title": "Architecture Talk - YouTube",
                "currentTime": 12.5,
                "duration": 600.0,
                "paused": False,
                "playbackRate": 1.0,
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

        assert reply["target_rate"] == 0.90
        assert bridge.is_connected is True
        snap = bridge.get_live_clock()
        assert snap is not None
        assert snap.source_url == "https://www.youtube.com/watch?v=tcb5q_6jwvY"
        assert 12.5 <= snap.position_sec <= 13.0
        assert snap.is_playing is True

        bridge.reset_rate()
        with urllib.request.urlopen(req, timeout=2.0) as resp2:
            reply2 = json.loads(resp2.read().decode("utf-8"))
        assert reply2["target_rate"] == 1.0
    finally:
        bridge.stop()


def test_orchestrator_coordinates_90_percent_video_speed_without_accelerating_voice(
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
                sim_rate = float(cmd["target_rate"])
                if sim_rate < 0.99:
                    observed_rates.append(sim_rate)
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

        # Video was slowed smoothly into ~0.87..0.92 (~90%) AND voice played at FULL 4.44s natural duration!
        assert observed_rates, "Expected bridge to command ~0.90x playbackRate"
        assert all(0.86 <= r <= 0.94 for r in observed_rates)
        assert abs(played_durations[0] - 4.44) < 0.06
        # On stop(), target_rate resets to 1.0!
        assert bridge.target_rate == 1.0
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
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
        on_preview_voice=lambda _v: None,
        on_setup_speed_bridge=lambda: None,
    )
    panel.populate_devices([], [], AppConfig(youtube_prebuffer_mode=True))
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
    assert panel.paste_yt_btn.height() >= 28
    assert panel.reset_subtitles_btn.height() >= 28
    assert panel.height() <= 780
    panel.force_close()
