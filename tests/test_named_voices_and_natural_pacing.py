import os

import numpy as np

from traductor.adapters.youtube.transcript_fetcher import SubtitleSegment
from traductor.application.model_manager import (
    SPANISH_VOICE_PROFILES,
    LocalModelManager,
    resolve_spanish_voice_profile,
)
from traductor.application.youtube_prebuffer_orchestrator import (
    compute_fitted_length_scale,
    compute_natural_slot_budget,
)
from traductor.domain.models import AppConfig


def test_spanish_voice_catalog_has_human_named_male_and_female_profiles() -> None:
    labels = [p.display_label for p in SPANISH_VOICE_PROFILES]
    genders = {p.gender for p in SPANISH_VOICE_PROFILES}

    assert "Male" in genders and "Female" in genders
    assert any("Pedro" in lbl for lbl in labels)
    assert any("Natalia" in lbl for lbl in labels)
    assert any("Daniela" in lbl for lbl in labels)

    pedro = resolve_spanish_voice_profile("es_ES-sharvard-medium:0")
    natalia = resolve_spanish_voice_profile("es_ES-sharvard-medium:1")
    assert pedro.onnx_model_id == "es_ES-sharvard-medium"
    assert pedro.speaker_id == 0
    assert natalia.onnx_model_id == "es_ES-sharvard-medium"
    assert natalia.speaker_id == 1

    # Deprecated robotic "es_MX-ald-medium" ("Alejandro") is removed and migrates cleanly
    assert all(p.persona_name != "Alejandro" for p in SPANISH_VOICE_PROFILES)
    assert all(p.voice_id != "es_MX-ald-medium" for p in SPANISH_VOICE_PROFILES)
    legacy = resolve_spanish_voice_profile("es_MX-ald-medium")
    assert legacy.onnx_model_id != "es_MX-ald-medium"


def test_natural_pacing_borrows_neighbor_slack_and_respects_gentle_speed_floor() -> None:
    segments = [
        # Segment 0: tight 4.0s slot (120 chars), followed by Segment 1 which is short (20 chars in 6.0s!)
        SubtitleSegment(
            index=0,
            start_sec=0.0,
            end_sec=4.0,
            english_text="This first sentence has quite a lot of technical words packed together.",
        ),
        SubtitleSegment(
            index=1,
            start_sec=4.0,
            end_sec=10.0,
            english_text="Short pause here.",
        ),
    ]
    # Because Segment 1 has plenty of slack (6.0s for 17 chars!), Segment 0 borrows extra breathing room
    budget = compute_natural_slot_budget(segments, seg_idx=0)
    assert budget > 4.30

    # Gentle neural floor must never crush speech below 0.66 (no auctioneer rushing!)
    scale = compute_fitted_length_scale(
        base_scale=1.00,
        synthesized_duration_sec=8.0,
        slot_duration_sec=3.5,
    )
    assert scale >= 0.66


def test_pedro_and_natalia_synthesize_distinct_spanish_voices_locally() -> None:
    mgr = LocalModelManager()
    pedro_tts = mgr.get_tts("es_ES-sharvard-medium:0")
    natalia_tts = mgr.get_tts("es_ES-sharvard-medium:1")

    shared_phrase = "Hola, esta es una prueba local de voz en español."
    pcm_m, sr_m = pedro_tts.synthesize_spanish(shared_phrase, length_scale=1.0)
    pcm_f, sr_f = natalia_tts.synthesize_spanish(shared_phrase, length_scale=1.0)

    assert sr_m >= 16000 and sr_f >= 16000
    assert pcm_m.dtype == np.float32 and pcm_f.dtype == np.float32
    assert pcm_m.shape[0] > sr_m // 2
    assert pcm_f.shape[0] > sr_f // 2
    overlap = min(pcm_m.shape[0], pcm_f.shape[0])
    assert not np.allclose(pcm_m[:overlap], pcm_f[:overlap], atol=1e-3)


def test_control_panel_displays_named_voices_and_voice_preview_button() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from traductor.ui.control_panel import ControlPanelWindow

    _ = QApplication.instance() or QApplication([])
    preview_clicked: list[str] = []

    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
        on_preview_voice=lambda vid: preview_clicked.append(vid),
    )
    panel.populate_devices([], [], AppConfig(spanish_voice="es_ES-sharvard-medium:1"))
    assert panel.selected_spanish_voice() == "es_ES-sharvard-medium:1"
    assert "Natalia" in panel.voice_combo.currentText()

    panel.preview_voice_btn.click()
    assert preview_clicked == ["es_ES-sharvard-medium:1"]
    panel.force_close()
