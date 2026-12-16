import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.request

import numpy as np

from traductor._version import APP_VERSION
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.model_manager import (
    ENGLISH_VOICE_PROFILES,
    LocalModelManager,
    get_voices_for_language,
)
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import AppConfig, CaptureSink, HeadsetProfile, MediaClockSnapshot
from traductor.domain.ports import FloatAudio

VERSION_RE = re.compile(r"^\d{4}\.\d{4}\.\d{4}$")


def test_version_string_follows_yyyy_mmdd_hhss_and_is_exposed_by_bridge_and_hooks() -> None:
    assert VERSION_RE.match(APP_VERSION), f"Unexpected version format: {APP_VERSION}"

    bridge = YoutubeSpeedBridgeServer(host="127.0.0.1", port=0)
    bridge.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{bridge.port}/health", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["version"] == APP_VERSION
    finally:
        bridge.stop()

    root = Path(r"C:\www\traductor")
    assert (root / ".githooks" / "pre-commit").exists()
    assert (root / ".githooks" / "pre-push").exists()
    assert (root / "scripts" / "bump_version.py").exists()
    assert (root / "install-windows.bat").exists()
    assert (root / "install-macos.command").exists()


def test_bidirectional_es_to_en_translation_and_english_voice_profiles() -> None:
    en_voices = get_voices_for_language("en")
    assert len(en_voices) >= 4
    assert en_voices == ENGLISH_VOICE_PROFILES
    assert any(v.persona_name == "Ryan" and v.gender == "Male" for v in en_voices)
    assert any(v.persona_name == "Amy" and v.gender == "Female" for v in en_voices)

    mgr = LocalModelManager()
    mt = mgr.get_mt("nllb-600m")
    translated = mt.translate(
        "Hola, hoy vamos a probar el traductor local en tiempo real.",
        source_lang="es",
        target_lang="en",
    )
    lowered = translated.lower()
    assert any(g in lowered for g in ("hello", "hi", "hey"))
    assert "translator" in lowered or "local" in lowered


def test_youtube_orchestrator_cuts_audio_on_pause_resumes_and_jumps_immediately_on_seek(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    paused_mid_cue = threading.Event()
    jumped_to_cue_2 = threading.Event()
    started_cues: list[str] = []

    class InteractiveMedia:
        def __init__(self) -> None:
            self.is_playing = True
            self.pos = 0.0
            self._wall = time.monotonic()

        def set_playing(self, playing: bool) -> None:
            self.pos = self.now_pos()
            self.is_playing = playing
            self._wall = time.monotonic()

        def seek_to(self, target_sec: float) -> None:
            self.pos = target_sec
            self._wall = time.monotonic()

        def pause_media(self) -> bool:
            self.set_playing(False)
            return True

        def resume_media(self) -> bool:
            self.set_playing(True)
            return True

        def now_pos(self) -> float:
            if not self.is_playing:
                return self.pos
            return self.pos + (time.monotonic() - self._wall)

        def get_media_clock(self) -> MediaClockSnapshot:
            return MediaClockSnapshot(
                app_id="Chrome",
                title="Interactive Seek Test",
                artist="YT",
                position_sec=self.now_pos(),
                duration_sec=60.0,
                is_playing=self.is_playing,
                source_url="https://www.youtube.com/watch?v=6xXjHM3V1zM",
            )

    media = InteractiveMedia()

    class ThreeCuesFetcher:
        def fetch_cues(self, url: str, source_lang: str = "en", expected_duration_sec=None):
            del url, source_lang, expected_duration_sec
            return [
                RawSubtitleCue(0.0, 6.0, "First long sentence on the timeline."),
                RawSubtitleCue(10.0, 15.0, "Middle sentence we will skip over."),
                RawSubtitleCue(25.0, 31.0, "Target sentence after timeline seek."),
            ]

    class SimpleMt:
        def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return f"ES:{text}"

        def translate_en_to_es(self, text: str) -> str:
            return f"ES:{text}"

    class LongTts:
        def synthesize_spanish(self, text: str, length_scale: float = 1.0):
            del text, length_scale
            sr = 22050
            return np.full(int(sr * 5.0), 0.1, dtype=np.float32), sr

    interrupt_durations: list[float] = []

    class InterruptibleFakePlayback:
        def play_pcm(
            self,
            output_device_id: str,
            samples: FloatAudio,
            sample_rate: int,
            should_abort=None,
        ) -> float:
            del output_device_id
            total_sec = samples.shape[0] / float(sample_rate)
            t0 = time.monotonic()
            played = 0.0
            while played < total_sec:
                if should_abort is not None and should_abort():
                    interrupt_durations.append(time.monotonic() - t0)
                    paused_mid_cue.set()
                    return played
                time.sleep(0.02)
                played += 0.02
            return played

        def stop(self) -> None:
            pass

    def _on_trans(ev) -> None:
        started_cues.append(ev.source_text)
        if "Target sentence after timeline seek" in ev.source_text:
            jumped_to_cue_2.set()

    guard = AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(tmp_path))
    orch = YoutubePreBufferOrchestrator(
        route_guard=guard,
        playback_stream=InterruptibleFakePlayback(),
        media_transport=media,
        transcript_fetcher=ThreeCuesFetcher(),
        mt_provider=SimpleMt,
        tts_provider=LongTts,
        initial_buffer_seconds=15.0,
        on_translation=_on_trans,
    )

    headset = HeadsetProfile("g432", "G432", "sd:1", "Altavoces (G432)", system_output_device_id="sys-1")
    sink = CaptureSink("sd:2", "CABLE Input", "sd:3", "CABLE Output", "virtual_cable", "sys-2")

    orch.start(youtube_url="", headset=headset, sink=sink)
    time.sleep(0.15)
    # 1. User hits PAUSE during the 5-second first sentence -> audio must cut immediately!
    media.set_playing(False)
    assert paused_mid_cue.wait(timeout=1.0), "Audio did not cut immediately when video paused!"
    assert interrupt_durations[0] < 0.8

    # 2. User drags timeline forward to 25.0s and hits PLAY -> must jump straight to Cue 2!
    media.seek_to(25.0)
    media.set_playing(True)
    assert jumped_to_cue_2.wait(timeout=3.0), f"Did not jump to seeked cue! Seen: {started_cues}"
    orch.stop()


def test_two_tab_consumer_ui_has_start_and_config_doctor_without_music_mode_and_prints_version() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from traductor.ui.control_panel import ControlPanelWindow

    _ = QApplication.instance() or QApplication([])
    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
        on_preview_voice=lambda _v: None,
        on_setup_speed_bridge=lambda: None,
    )
    panel.populate_devices([], [], AppConfig())

    # Minimal Doctor-focused desktop UI (all live controls live directly in YouTube's browser pill)
    assert hasattr(panel, "doctor_summary_label")
    # Version string printed visibly in UI footer
    assert f"version: {APP_VERSION}" in panel.version_label.text()
    # Music Mode UI clutter removed
    assert not hasattr(panel, "music_mode_checkbox")
    # Direction switch flips voices between Spanish and English personas
    assert panel.selected_direction() == "en_to_es"
    panel.set_direction("es_to_en")
    assert panel.selected_direction() == "es_to_en"
    assert any(
        "Ryan" in panel.voice_combo.itemText(i) for i in range(panel.voice_combo.count())
    )
    # Config & Doctor tab exposes diagnostic readiness checker
    assert hasattr(panel, "run_doctor_btn")
    assert hasattr(panel, "doctor_headset_status")
    assert hasattr(panel, "doctor_cable_status")
    assert hasattr(panel, "doctor_bridge_status")
    assert hasattr(panel, "doctor_models_status")
    panel.force_close()
