import os
import threading
from pathlib import Path

import numpy as np

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.session_orchestrator import LiveTranslationOrchestrator
from traductor.domain.models import AppConfig, CaptureSink, HeadsetProfile, SessionStatus
from traductor.domain.ports import FloatAudio


class OrderedLogMediaTransport:
    def __init__(self, timeline: list[str]) -> None:
        self.timeline = timeline
        self.paused = False
        self.done_resume = threading.Event()

    def pause_media(self) -> bool:
        self.timeline.append("pause_media")
        self.paused = True
        return True

    def resume_media(self) -> bool:
        if self.paused:
            self.timeline.append("resume_media")
            self.paused = False
            self.done_resume.set()
            return True
        return False


def test_auto_pause_sync_pauses_before_translation_and_resumes_after_headset_playback(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import (
        AlwaysSpeechThenSilenceVad,
        FakeCaptureStream,
        FakeRouter,
    )

    timeline: list[str] = []
    media = OrderedLogMediaTransport(timeline)

    class LoggedAsr:
        def transcribe_english(self, audio_16k: FloatAudio, music_mode: bool = False) -> str:
            del audio_16k, music_mode
            timeline.append("asr")
            return "First step of the tutorial."

    class LoggedMt:
        def translate_en_to_es(self, english_text: str) -> str:
            del english_text
            timeline.append("mt")
            return "Primer paso del tutorial."

    class LoggedTts:
        def synthesize_spanish(
            self,
            spanish_text: str,
            length_scale: float = 1.0,
        ) -> tuple[FloatAudio, int]:
            del spanish_text, length_scale
            timeline.append("tts")
            return np.full(2205, 0.2, dtype=np.float32), 22050

    class LoggedPlayback:
        def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int) -> None:
            del output_device_id, samples, sample_rate
            timeline.append("headset_playback_finished")

        def stop(self) -> None:
            pass

    store = JsonConfigStore(config_dir=tmp_path)
    guard = AudioRouteGuard(router=FakeRouter(), config_store=store)
    capture = FakeCaptureStream()

    orchestrator = LiveTranslationOrchestrator(
        route_guard=guard,
        capture_stream=capture,
        playback_stream=LoggedPlayback(),
        vad_factory=AlwaysSpeechThenSilenceVad,
        asr_provider=LoggedAsr,
        mt_provider=LoggedMt,
        tts_provider=LoggedTts,
        media_transport=media,
    )

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432 Gaming Headset",
        output_device_id="sd:11",
        output_device_name="Altavoces (G432 Gaming Headset)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:10",
        sink_output_name="CABLE Input",
        capture_input_id="sd:12",
        capture_input_name="CABLE Output",
        mode="virtual_cable",
        system_sink_output_id="sys-cable",
    )

    orchestrator.start(headset=headset, sink=sink, auto_pause_media=True)
    for _ in range(42):
        capture.emit(np.full(512, 0.25, dtype=np.float32))

    assert media.done_resume.wait(timeout=3.0)
    assert timeline == [
        "pause_media",
        "asr",
        "mt",
        "tts",
        "headset_playback_finished",
        "resume_media",
    ]
    orchestrator.stop()


def test_auto_pause_resumes_immediately_when_asr_returns_empty_noise(tmp_path: Path) -> None:
    from tests.test_session_orchestrator import (
        AlwaysSpeechThenSilenceVad,
        FakeCaptureStream,
        FakeMt,
        FakePlaybackStream,
        FakeRouter,
        FakeTts,
    )

    timeline: list[str] = []
    media = OrderedLogMediaTransport(timeline)

    class EmptyNoiseAsr:
        def transcribe_english(self, audio_16k: FloatAudio, music_mode: bool = False) -> str:
            del audio_16k, music_mode
            timeline.append("asr_empty")
            return ""

    store = JsonConfigStore(config_dir=tmp_path)
    guard = AudioRouteGuard(router=FakeRouter(), config_store=store)
    capture = FakeCaptureStream()

    orchestrator = LiveTranslationOrchestrator(
        route_guard=guard,
        capture_stream=capture,
        playback_stream=FakePlaybackStream(),
        vad_factory=AlwaysSpeechThenSilenceVad,
        asr_provider=EmptyNoiseAsr,
        mt_provider=FakeMt,
        tts_provider=FakeTts,
        media_transport=media,
    )

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432",
        output_device_id="sd:11",
        output_device_name="Altavoces (G432)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:10",
        sink_output_name="CABLE Input",
        capture_input_id="sd:12",
        capture_input_name="CABLE Output",
        mode="virtual_cable",
        system_sink_output_id="sys-cable",
    )

    orchestrator.start(headset=headset, sink=sink, auto_pause_media=True)
    for _ in range(42):
        capture.emit(np.full(512, 0.25, dtype=np.float32))

    assert media.done_resume.wait(timeout=3.0)
    assert timeline == ["pause_media", "asr_empty", "resume_media"]
    assert media.paused is False
    orchestrator.stop()


def test_control_panel_and_config_persist_auto_pause_switch(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from traductor.ui.control_panel import ControlPanelWindow

    store = JsonConfigStore(config_dir=tmp_path)
    assert store.load_config().auto_pause_media is False
    store.save_config(AppConfig(auto_pause_media=True))
    assert store.load_config().auto_pause_media is True

    _ = QApplication.instance() or QApplication([])
    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
    )
    panel.populate_devices([], [], AppConfig(auto_pause_media=True))
    assert panel.selected_auto_pause_media() is True
    panel.update_status(SessionStatus.ACTIVE)
    assert panel.auto_pause_checkbox.isEnabled() is True
    panel.force_close()
