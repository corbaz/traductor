import os

import numpy as np

from traductor.adapters.ml.silero_vad import SileroOnnxVad
from traductor.application.model_manager import LocalModelManager
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    SessionStatus,
    TranslationEvent,
)


def test_silero_onnx_vad_runs_streaming_frames_on_cpu() -> None:
    vad = SileroOnnxVad()
    silence = np.zeros(512, dtype=np.float32)
    prob = vad.speech_probability(silence)
    assert 0.0 <= prob <= 1.0
    assert prob < 0.3


def test_qt_control_panel_and_tray_icons_render_headless() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from traductor.ui.control_panel import ControlPanelWindow
    from traductor.ui.icons import build_tray_icon

    app = QApplication.instance() or QApplication([])
    assert app is not None

    for st in SessionStatus:
        icon = build_tray_icon(st)
        assert not icon.isNull()

    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
    )
    headsets = [
        HeadsetProfile(
            profile_id="g432",
            display_name="G432 Gaming Headset",
            output_device_id="sd:11",
            output_device_name="Altavoces (G432 Gaming Headset)",
            mic_device_id="sd:12",
            mic_device_name="Micrófono (G432 Gaming Headset)",
        )
    ]
    sinks = [
        CaptureSink(
            sink_output_id="sd:10",
            sink_output_name="Beyond TV",
            capture_input_id="wpatch:13",
            capture_input_name="Beyond TV [Loopback]",
            mode="wasapi_loopback",
        )
    ]
    panel.populate_devices(headsets, sinks, AppConfig(selected_profile_id="g432"))
    assert panel.selected_headset() == headsets[0]
    assert panel.selected_sink() == sinks[0]

    panel.update_status(SessionStatus.ACTIVE)
    assert "STOP" in panel.toggle_btn.text()

    panel.update_translation_preview(
        TranslationEvent(
            source_text="Hello world",
            translated_text="Hola mundo",
            asr_ms=180.0,
            mt_ms=22.0,
            tts_ms=65.0,
            total_ms=267.0,
        )
    )
    assert "Hola mundo" in panel.es_preview_label.text()
    panel.force_close()


def test_local_marian_mt_and_piper_tts_end_to_end_cpu() -> None:
    manager = LocalModelManager()
    mt = manager.get_mt()
    tts = manager.get_tts("es_MX-ald-medium")

    spanish = mt.translate_en_to_es(
        "Hello everyone, welcome to this video about software architecture."
    )
    assert spanish
    assert any(word in spanish.lower() for word in ("hola", "bienvenido", "video", "arquitectura"))

    pcm, rate = tts.synthesize_spanish(spanish, length_scale=0.95)
    assert rate >= 16000
    assert pcm.dtype == np.float32
    assert pcm.shape[0] > rate // 2  # At least 0.5s of synthesized Spanish audio
    assert float(np.max(np.abs(pcm))) > 0.05
