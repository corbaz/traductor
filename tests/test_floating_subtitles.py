import os
from pathlib import Path

from PySide6.QtCore import QRect, Qt

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.domain.models import AppConfig, SessionStatus, TranslationEvent
from traductor.ui.floating_subtitles import (
    FloatingSubtitleOverlay,
    clamp_point_to_screens,
)


def test_config_persists_floating_subtitles_toggle_and_coordinates(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    default_cfg = store.load_config()
    assert default_cfg.show_floating_subtitles is True
    assert default_cfg.subtitle_pos_x is None
    assert default_cfg.subtitle_pos_y is None

    saved = AppConfig(
        selected_profile_id="g432",
        show_floating_subtitles=True,
        subtitle_pos_x=2150,
        subtitle_pos_y=840,
    )
    store.save_config(saved)
    reloaded = store.load_config()
    assert reloaded.show_floating_subtitles is True
    assert reloaded.subtitle_pos_x == 2150
    assert reloaded.subtitle_pos_y == 840


def test_clamp_point_to_screens_preserves_second_monitor_and_rescues_offscreen() -> None:
    screens = [
        QRect(0, 0, 1920, 1080),
        QRect(1920, 0, 1920, 1080),  # Secondary monitor to the right
    ]
    # Position on 2nd monitor stays on 2nd monitor
    x, y = clamp_point_to_screens(2200, 820, width=680, height=120, screen_rects=screens)
    assert 1920 <= x <= 3840 - 680
    assert y == 820

    # Disconnected 3rd monitor position (x=5500) snaps safely onto available screen
    rx, ry = clamp_point_to_screens(5500, 2500, width=680, height=120, screen_rects=screens)
    assert any(rect.contains(rx + 20, ry + 20) for rect in screens)


def test_floating_subtitle_overlay_displays_english_top_and_spanish_bottom() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    _ = QApplication.instance() or QApplication([])
    closed_called = False
    moved_coords: list[tuple[int, int]] = []

    def _on_closed() -> None:
        nonlocal closed_called
        closed_called = True

    overlay = FloatingSubtitleOverlay(
        on_position_changed=lambda x, y: moved_coords.append((x, y)),
        on_user_hide=_on_closed,
    )

    flags = overlay.windowFlags()
    assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
    assert bool(flags & Qt.WindowType.FramelessWindowHint)

    overlay.show_listening_state(music_mode=False)
    assert "EN" in overlay.en_label.text()

    overlay.update_subtitles(
        TranslationEvent(
            source_text="We are testing the floating subtitle screen.",
            translated_text="Estamos probando la pantalla flotante de subtítulos.",
            asr_ms=250.0,
            mt_ms=35.0,
            tts_ms=190.0,
            total_ms=475.0,
        ),
        music_mode=True,
    )
    assert "We are testing the floating subtitle screen." in overlay.en_label.text()
    assert "Estamos probando la pantalla flotante de subtítulos." in overlay.es_label.text()

    overlay.hide_btn.click()
    assert closed_called is True


def test_control_panel_exposes_floating_subtitles_switch_while_active() -> None:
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
    )
    panel.populate_devices([], [], AppConfig(show_floating_subtitles=True))
    assert panel.selected_floating_subtitles() is True

    panel.update_status(SessionStatus.ACTIVE)
    assert panel.floating_subtitles_checkbox.isEnabled() is True

    panel.floating_subtitles_checkbox.setChecked(False)
    assert panel.selected_floating_subtitles() is False
    panel.force_close()
