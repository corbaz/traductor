import os
from pathlib import Path
import threading
import time

import numpy as np

from traductor.adapters.audio.dsp import estimate_speaker_gender_from_pcm
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.model_manager import pick_voice_for_gender
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    MediaClockSnapshot,
    SessionStatus,
)
from traductor.domain.ports import FloatAudio


def _make_harmonic_voice(f0_hz: float, duration_sec: float = 1.2, sr: int = 16000) -> np.ndarray:
    t = np.linspace(0.0, duration_sec, int(sr * duration_sec), endpoint=False, dtype=np.float32)
    # Realistic glottal pulse harmonics (fundamental + 2nd + 3rd + 4th harmonic)
    sig = (
        0.50 * np.sin(2.0 * np.pi * f0_hz * t)
        + 0.30 * np.sin(2.0 * np.pi * 2.0 * f0_hz * t)
        + 0.15 * np.sin(2.0 * np.pi * 3.0 * f0_hz * t)
        + 0.08 * np.sin(2.0 * np.pi * 4.0 * f0_hz * t)
    )
    return (sig * 0.35).astype(np.float32)


def test_yin_pitch_estimator_distinguishes_male_female_and_rejects_noise() -> None:
    male_pcm = _make_harmonic_voice(118.0)
    female_pcm = _make_harmonic_voice(218.0)
    rng = np.random.default_rng(42)
    noise_pcm = (rng.standard_normal(16000) * 0.05).astype(np.float32)

    assert estimate_speaker_gender_from_pcm(male_pcm, sample_rate=16000) == "Male"
    assert estimate_speaker_gender_from_pcm(female_pcm, sample_rate=16000) == "Female"
    assert estimate_speaker_gender_from_pcm(noise_pcm, sample_rate=16000) is None


def test_pick_voice_for_gender_returns_matching_persona_for_spanish_and_english() -> None:
    es_female = pick_voice_for_gender("Female", target_lang="es", current_voice_id="es_ES-davefx-medium")
    es_male = pick_voice_for_gender("Male", target_lang="es", current_voice_id="es_AR-daniela-high")
    en_female = pick_voice_for_gender("Female", target_lang="en", current_voice_id="en_US-ryan-high")
    en_male = pick_voice_for_gender("Male", target_lang="en", current_voice_id="en_US-lessac-high")

    assert es_female.gender == "Female" and es_female.language == "es"
    assert es_male.gender == "Male" and es_male.language == "es"
    assert en_female.gender == "Female" and en_female.language == "en"
    assert en_male.gender == "Male" and en_male.language == "en"

    # If current voice already matches detected gender, preserve user's chosen voice!
    keep_natalia = pick_voice_for_gender("Female", target_lang="es", current_voice_id="es_ES-sharvard-medium:1")
    assert keep_natalia.voice_id == "es_ES-sharvard-medium:1"


def test_control_panel_keeps_voice_combo_enabled_while_active_and_has_auto_gender_switch() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from traductor.ui.control_panel import ControlPanelWindow

    _ = QApplication.instance() or QApplication([])
    changed = 0

    def _on_changed() -> None:
        nonlocal changed
        changed += 1

    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=_on_changed,
        on_quit_app=lambda: None,
    )
    panel.populate_devices([], [], AppConfig())
    assert panel.selected_auto_gender_match() is True

    # Even when ACTIVE (red STOP button), user MUST be able to change voice live!
    panel.update_status(SessionStatus.ACTIVE)
    assert panel.voice_combo.isEnabled() is True
    assert panel.auto_gender_checkbox.isEnabled() is True

    # Switching voice live while ACTIVE triggers on_selection_changed!
    panel.voice_combo.setCurrentIndex(1)
    assert changed >= 1
    panel.force_close()


def test_youtube_orchestrator_hot_swaps_voice_live_without_stopping_playback(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    played_voice_markers: list[float] = []
    saw_female_voice = threading.Event()

    class ClockMedia:
        def __init__(self) -> None:
            self.is_playing = True
            self.pos = 0.0
            self._wall = time.monotonic()

        def pause_media(self) -> bool:
            self.pos = self.now_pos()
            self.is_playing = False
            return True

        def resume_media(self) -> bool:
            self._wall = time.monotonic()
            self.is_playing = True
            return True

        def now_pos(self) -> float:
            if not self.is_playing:
                return self.pos
            return self.pos + (time.monotonic() - self._wall) * 8.0

        def get_media_clock(self) -> MediaClockSnapshot:
            return MediaClockSnapshot(
                app_id="Chrome",
                title="Live Voice Swap",
                artist="YT",
                position_sec=self.now_pos(),
                duration_sec=60.0,
                is_playing=self.is_playing,
                source_url="https://www.youtube.com/watch?v=SWAP1111111",
            )

    media = ClockMedia()

    class ThreeCuesFetcher:
        def fetch_cues(self, url: str, source_lang: str = "en", expected_duration_sec=None):
            del url, source_lang, expected_duration_sec
            return [
                RawSubtitleCue(0.2, 4.2, "Sentence one in original male voice."),
                RawSubtitleCue(4.5, 8.5, "Sentence two after live switch to female voice."),
                RawSubtitleCue(9.0, 13.0, "Sentence three definitely in female voice."),
            ]

    class SimpleMt:
        def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return text

    class MarkerTts:
        def __init__(self, marker_amp: float) -> None:
            self._amp = marker_amp

        def synthesize_spanish(self, text: str, length_scale: float = 1.0):
            del text, length_scale
            sr = 22050
            return np.full(int(sr * 1.5), self._amp, dtype=np.float32), sr

    current_tts_amp = 0.20  # 0.20 = Male voice, 0.70 = Female voice

    class RecordingPlayback:
        def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int, should_abort=None) -> float:
            del output_device_id, should_abort
            amp = float(np.mean(np.abs(samples)))
            played_voice_markers.append(round(amp, 2))
            if amp > 0.55:
                saw_female_voice.set()
            dur = samples.shape[0] / float(sample_rate)
            time.sleep(dur / 8.0)
            return dur

        def stop(self) -> None:
            pass

    guard = AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(tmp_path))
    orch = YoutubePreBufferOrchestrator(
        route_guard=guard,
        playback_stream=RecordingPlayback(),
        media_transport=media,
        transcript_fetcher=ThreeCuesFetcher(),
        mt_provider=SimpleMt,
        tts_provider=lambda: MarkerTts(current_tts_amp),
        initial_buffer_seconds=15.0,
    )

    headset = HeadsetProfile("g432", "G432", "sd:1", "Altavoces (G432)", system_output_device_id="sys-1")
    sink = CaptureSink("sd:2", "CABLE Input", "sd:3", "CABLE Output", "virtual_cable", "sys-2")

    # Pre-buffer all 3 sentences in Male voice (amp=0.20)
    orch.start(youtube_url="", headset=headset, sink=sink)
    # Immediately hot-swap to Female voice (amp=0.70) while ACTIVE without stopping!
    current_tts_amp = 0.70
    orch.switch_voice_live(new_base_length_scale=1.0)

    assert saw_female_voice.wait(timeout=4.0), f"Never switched to new voice! Markers: {played_voice_markers}"
    orch.stop()
