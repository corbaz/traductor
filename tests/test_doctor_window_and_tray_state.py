"""Doctor-only window, tray-held state and tray menu texts (S1.5, S1.6, S2.7)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import Qt

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    SessionStatus,
)

HEADSET = HeadsetProfile("h1", "G432", "o1", "Out", "m1", "Mic")
SINK = CaptureSink("s1", "CABLE", "i1", "In", "virtual_cable")


def _qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _make_window():
    from traductor.ui.control_panel import ControlPanelWindow

    return ControlPanelWindow(
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
    )


def _make_tray(config: AppConfig | None = None):
    """A tray app without its audio devices, HTTP bridge or model managers."""
    from PySide6.QtGui import QAction

    from traductor.ui import tray_app
    from traductor.ui.control_panel import ControlPanelWindow

    _qt_app()
    tray = tray_app.TraductorTrayApp.__new__(tray_app.TraductorTrayApp)
    tray._config = config or AppConfig()
    tray._profiles = []
    tray._config_store = MagicMock()
    tray._window = MagicMock(spec=ControlPanelWindow)
    tray._speed_bridge = MagicMock()
    tray._bridge = MagicMock()
    tray._tray = MagicMock()
    tray._subtitle_overlay = MagicMock()
    tray._route_guard = MagicMock()
    tray._router = MagicMock()
    tray._router.is_default_output_silenced.return_value = False
    tray._yt_orchestrator = MagicMock()
    tray._yt_orchestrator.status = SessionStatus.IDLE
    tray._orchestrator = MagicMock()
    tray._orchestrator.status = SessionStatus.IDLE
    tray._tray_status = SessionStatus.IDLE
    tray._selected_sink = SINK
    tray._toggle_action = QAction(
        tray_app.tray_toggle_text(tray._config.direction, SessionStatus.IDLE)
    )
    return tray


def test_window_has_no_invisible_interactive_child() -> None:
    from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QPushButton, QTabWidget

    _qt_app()
    window = _make_window()
    window.populate_devices([HEADSET], AppConfig())
    window.show()

    def hidden() -> list[str]:
        return [
            f"{type(w).__name__}:{w.text() if hasattr(w, 'text') else ''}"
            for kind in (QPushButton, QComboBox, QCheckBox, QLineEdit, QTabWidget)
            for w in window.findChildren(kind)
            if not w.isVisible()
        ]

    without_error = hidden()
    window.show_error("something failed")
    with_error = hidden()
    window.force_close()
    # Only the error box waits out of sight, and it comes whole when something fails.
    assert without_error == ["QPushButton:Copy", "QPushButton:Close"]
    assert with_error == []


def test_doctor_rows_share_one_look_and_fix_button_is_enabled_only_on_a_problem() -> None:
    _qt_app()
    window = _make_window()
    window.set_doctor_results(
        headset_ok=True,
        headset_msg="G432",
        cable_ok=False,
        cable_msg="Missing",
        bridge_ok=True,
        bridge_msg="Connected",
        models_ok=False,
        models_msg="Not cached",
    )
    rows = {
        "headset": (window.doctor_headset_status, window.doctor_refresh_btn),
        "cable": (window.doctor_cable_status, window.install_cable_btn),
        "bridge": (window.doctor_bridge_status, window.setup_bridge_btn),
        "models": (window.doctor_models_status, window.preload_models_btn),
    }
    ok_rows = {"headset", "bridge"}
    for name, (label, fix_button) in rows.items():
        is_ok = name in ok_rows
        assert label.text().startswith("✓  " if is_ok else "✗  ")
        assert label.objectName() == ("DoctorOk" if is_ok else "DoctorWarn")
        assert fix_button.isEnabled() is (not is_ok)
    window.force_close()


def test_what_the_check_says_is_never_cut_short() -> None:
    app = _qt_app()
    window = _make_window()
    window.show()
    rows = dict(headset_ok=True, cable_ok=False, bridge_ok=False, models_ok=False)
    window.set_doctor_results(
        headset_msg="G432", cable_msg="Missing", bridge_msg="Not connected", models_msg="Not cached", **rows
    )
    app.processEvents()
    short = window.height()

    window.set_doctor_results(
        headset_msg="Auriculares inalámbricos MINISO con nombre largo (Hands-Free AG Audio) · Speakers and microphone",
        cable_msg="Fallback (Altavoces de la pantalla LG ULTRAGEAR en HDMI 2) — virtual driver recommended",
        bridge_msg="Outdated (v26.1224.0957 vs v26.1224.1022) — click Reload ↻ in chrome://extensions",
        models_msg="Not downloaded yet (~650 MB) · Voice: David (offline, once downloaded; online voices need the Internet)",
        **rows,
    )
    app.processEvents()

    for label in (
        window.doctor_headset_status, window.doctor_cable_status, window.doctor_bridge_status, window.doctor_models_status
    ):
        needed = label.fontMetrics().boundingRect(0, 0, label.width(), 10_000, Qt.TextFlag.TextWordWrap, label.text())
        assert label.wordWrap()
        assert needed.width() <= label.width() and needed.height() <= label.height(), label.text()
    assert window.height() > short
    buttons = (window.doctor_refresh_btn, window.install_cable_btn, window.setup_bridge_btn, window.preload_models_btn)
    assert {button.minimumWidth() for button in buttons} == {132}  # one column

    window.set_doctor_results(
        headset_msg="G432", cable_msg="Missing", bridge_msg="Not connected", models_msg="Not cached", **rows
    )
    app.processEvents()
    assert window.height() == short
    window.force_close()


def test_the_videos_direction_changes_config_saves_it_and_tray_entry_names_it() -> None:
    tray = _make_tray()
    assert "EN → ES" in tray._toggle_action.text()

    tray._on_hud_command_ui("video_direction", "es_to_en")

    assert tray._config.direction == "es_to_en"
    tray._config_store.save_config.assert_called_with(tray._config)
    assert "ES → EN" in tray._toggle_action.text()
    assert "EN → ES" not in tray._toggle_action.text()
    assert "ES → EN" in tray._tray.setToolTip.call_args.args[0]


def test_pill_voice_select_updates_the_active_language_voice_without_the_window() -> None:
    tray = _make_tray()
    tray._on_hud_command_ui("voice_select", "es_ES-sharvard-medium:1")
    assert tray._config.spanish_voice == "es_ES-sharvard-medium:1"
    assert tray._config.english_voice == AppConfig().english_voice
    tray._config_store.save_config.assert_called_with(tray._config)

    tray._on_hud_command_ui("video_direction", "es_to_en")
    tray._on_hud_command_ui("voice_select", "en_US-ryan-high")
    assert tray._config.english_voice == "en_US-ryan-high"
    assert tray._config.spanish_voice == "es_ES-sharvard-medium:1"


def test_start_tries_youtube_with_an_empty_url_and_never_reads_the_clipboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from traductor.ui import tray_app

    tray = _make_tray()
    tray._window.selected_headset.return_value = HEADSET

    class _Boom:
        @staticmethod
        def clipboard():
            raise AssertionError("the clipboard must not be read")

    class _SyncThread:
        def __init__(self, target, **_kwargs) -> None:
            self._target = target

        def start(self) -> None:
            self._target()

    monkeypatch.setattr(tray_app, "QGuiApplication", _Boom)
    monkeypatch.setattr(tray_app, "threading", SimpleNamespace(Thread=_SyncThread))

    tray.toggle_translation()

    tray._yt_orchestrator.start.assert_called_once()
    kwargs = tray._yt_orchestrator.start.call_args.kwargs
    assert kwargs["youtube_url"] == ""
    assert kwargs["headset"] == HEADSET
    assert kwargs["sink"] == SINK
    tray._bridge.error_message.emit.assert_not_called()


def test_capture_sink_comes_from_the_saved_choice_and_falls_back_to_the_first() -> None:
    from traductor.ui.tray_app import pick_capture_sink

    other = CaptureSink("s2", "Other", "i2", "In2", "wasapi_loopback")
    assert pick_capture_sink([], AppConfig()) is None
    assert pick_capture_sink([SINK, other], AppConfig()) == SINK
    assert pick_capture_sink([SINK, other], AppConfig(sink_output_name="Other")) == other
    assert pick_capture_sink([SINK, other], AppConfig(sink_output_id="s2")) == other


def test_config_with_removed_youtube_keys_loads_and_keeps_direction(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "youtube_prebuffer_mode": True,
                "last_youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                "direction": "es_to_en",
            }
        ),
        encoding="utf-8",
    )
    loaded = JsonConfigStore(config_dir=tmp_path).load_config()
    assert loaded.direction == "es_to_en"
    assert not hasattr(loaded, "youtube_prebuffer_mode")
    assert not hasattr(loaded, "last_youtube_url")
