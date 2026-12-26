"""An error in the window is read whole, copied whole, and stays until it is dealt with."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from tests.test_doctor_window_and_tray_state import _make_tray, _make_window, _qt_app
from traductor._version import APP_VERSION
from traductor.domain.models import SessionStatus

LONG_ERROR = (
    "Model check failed: Got: HfHubHTTPError: 403 Forbidden: None.\n"
    "Cannot access content at: https://huggingface.co/api/models/"
    "JustFrederik/nllb-200-distilled-600M-ct2-int8/revision/main.\n"
    "Make sure your token has the correct permissions."
)


@pytest.fixture
def window():
    _qt_app()
    win = _make_window()
    win.show()
    QApplication.processEvents()
    yield win
    win.force_close()


def test_no_error_box_until_something_fails(window) -> None:
    assert not window.error_card.isVisible()


def test_a_long_error_is_shown_whole_inside_the_window(window) -> None:
    height_before = window.height()
    window.show_error(LONG_ERROR)
    QApplication.processEvents()

    assert window.error_card.isVisible()
    assert window.error_text.toPlainText() == LONG_ERROR
    assert window.error_text.isReadOnly()
    # The address has no spaces: it is broken to the box's width instead of running out of it.
    assert window.error_text.horizontalScrollBar().maximum() == 0
    assert window.rect().contains(window.error_card.geometry())
    # The box has room of its own: nothing else is squeezed for it.
    assert window.height() >= height_before + window.error_card.height()


def test_what_the_window_says_is_never_cut_at_its_side(window) -> None:
    label = window.status_label

    def _is_whole() -> bool:
        QApplication.processEvents()
        return label.wordWrap() and label.height() >= label.heightForWidth(label.width())

    assert _is_whole()  # the text it opens with
    window.update_status(SessionStatus.IDLE, "Ready")
    assert _is_whole()
    short = window.height()

    window.update_status(SessionStatus.IDLE, "Output selected from YouTube: " + "a long name " * 20)
    assert _is_whole()
    assert window.height() > short

    window.update_status(SessionStatus.IDLE, "Ready")
    assert _is_whole()
    assert window.height() == short


def test_a_huge_error_scrolls_and_does_not_grow_the_window(window) -> None:
    window.show_error(LONG_ERROR)
    QApplication.processEvents()
    height = window.height()
    window.show_error("\n".join(f"line {n}" for n in range(200)))
    QApplication.processEvents()

    assert window.height() == height
    assert window.error_text.verticalScrollBar().maximum() > 0


def test_copy_puts_the_whole_error_and_the_version_on_the_clipboard(window) -> None:
    window.show_error(LONG_ERROR)
    window.copy_error_btn.click()

    copied = QApplication.clipboard().text()
    assert LONG_ERROR in copied
    assert APP_VERSION in copied
    assert window.copy_error_btn.text() == "Copied"

    window.show_error("another one")
    assert window.copy_error_btn.text() == "Copy"


def test_closing_the_box_gives_the_window_its_size_back(window) -> None:
    height_before = window.height()
    window.show_error(LONG_ERROR)
    QApplication.processEvents()
    window.close_error_btn.click()
    QApplication.processEvents()

    assert not window.error_card.isVisible()
    assert window.height() == height_before


def test_a_later_message_does_not_take_the_error_away_but_a_new_start_does(window) -> None:
    window.show_error(LONG_ERROR)
    window.update_status(SessionStatus.IDLE, "Devices refreshed (3 outputs ready)")
    assert window.error_card.isVisible()
    assert window.status_label.text() == "Devices refreshed (3 outputs ready)"

    window.update_status(SessionStatus.PREPARING, "Preparing")
    assert not window.error_card.isVisible()


def test_the_app_sends_its_errors_to_the_box() -> None:
    tray = _make_tray()
    tray._on_error_ui(LONG_ERROR)

    tray._window.show_error.assert_called_once_with(LONG_ERROR)
    status, line = tray._window.update_status.call_args.args
    assert status == SessionStatus.ERROR
    assert "\n" not in line


def test_trying_the_download_again_clears_the_last_error(monkeypatch) -> None:
    from traductor.ui import tray_app

    tray = _make_tray()
    tray._model_manager = tray._bridge
    monkeypatch.setattr(tray, "_active_status", lambda: SessionStatus.IDLE)
    monkeypatch.setattr(tray, "_active_voice_id", lambda: "es_ES-davefx-medium")
    monkeypatch.setattr(tray_app.threading, "Thread", lambda **_kw: tray._bridge)
    tray._start_preload_models()

    tray._window.clear_error.assert_called_once_with()


def test_the_models_line_is_short_enough_to_sit_beside_its_button(tmp_path) -> None:
    from traductor.application.model_manager import LocalModelManager

    assert LocalModelManager(tmp_path).inspect_cache_health() == (False, "Not downloaded yet (~650 MB)")
