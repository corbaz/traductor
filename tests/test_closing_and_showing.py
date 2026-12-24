"""Closing Traductor from the system, and showing its window again."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.test_doctor_window_and_tray_state import _make_tray, _make_window, _qt_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_app(body: str) -> list[str]:
    """Run a Qt application of its own: quitting one ends the tests' own."""
    setup = """
    import os, signal, sys
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from traductor.ui.application import TraductorApplication
    from tests.test_doctor_window_and_tray_state import _make_window
    app = TraductorApplication(["traductor"])
    app.setQuitOnLastWindowClosed(False)
    window = _make_window()
    window.show()
    QTimer.singleShot(8000, lambda: (print("still open", flush=True), os._exit(3)))
    """
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": os.pathsep.join([str(REPO_ROOT), str(REPO_ROOT / "src")])}
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(setup) + textwrap.dedent(body)],
        capture_output=True, text=True, timeout=60, env=env, cwd=REPO_ROOT,
    )
    assert done.returncode in (0, 3), done.stderr
    return done.stdout.split("\n")[:-1]


def test_asked_to_quit_by_the_system_it_closes_and_does_not_only_hide() -> None:
    # Cmd+Q, the end of the session: the window, which hides when it is closed, refused them.
    said = _run_app("""
    app.when_asked_to_quit(lambda: (print("closing", flush=True), window.force_close()))
    QTimer.singleShot(0, lambda: QCoreApplication.sendEvent(app, QEvent(QEvent.Type.Quit)))
    print("ended", app.exec(), flush=True)
    """)

    assert said == ["closing", "ended 0"]


def test_closing_the_window_still_only_hides_it() -> None:
    said = _run_app("""
    app.when_asked_to_quit(lambda: print("closing", flush=True))
    QTimer.singleShot(0, window.close)
    QTimer.singleShot(400, lambda: (print("visible", window.isVisible(), flush=True), os._exit(0)))
    app.exec()
    """)

    assert said == ["visible False"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [("SIGINT", "quit"), ("SIGTERM", "quit"), pytest.param("SIGUSR1", "show", marks=pytest.mark.skipif(
        not hasattr(signal, "SIGUSR1"), reason="this system has no such signal"))],
)
def test_a_signal_asks_it_to_close_or_to_show_its_window(name: str, expected: str) -> None:
    said = _run_app(f"""
    from traductor.ui.application import listen_to_signals
    keep = listen_to_signals(quit=lambda: (print("quit", flush=True), os._exit(0)),
                             show=lambda: (print("show", flush=True), os._exit(0)))
    QTimer.singleShot(0, lambda: signal.raise_signal(signal.{name}))
    app.exec()
    """)

    assert said == [expected]


def test_the_local_server_does_not_ask_the_network_for_a_name(monkeypatch) -> None:
    # On macOS that asked the user to let "Python" look for devices in the local network, and took
    # seconds in which there was no window yet.
    import socket

    from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer

    asked: list[object] = []
    monkeypatch.setattr(socket, "getfqdn", lambda *name: asked.append(name) or "somewhere")
    bridge = YoutubeSpeedBridgeServer(port=0)

    assert bridge.start() and bridge.port > 0
    bridge.stop()
    assert asked == []


@pytest.mark.skipif(sys.platform != "darwin", reason="about macOS's own fonts")
def test_the_window_asks_for_fonts_the_mac_has() -> None:
    said = _run_app("""
    from PySide6.QtGui import QFontInfo
    from traductor.ui.fonts import UI_FONT
    print(UI_FONT, "Segoe" in app.styleSheet() + window.styleSheet(), flush=True)
    os._exit(0)
    """)

    assert said == [".AppleSystemUIFont False"]


def test_quitting_twice_closes_everything_once() -> None:
    tray = _make_tray()
    tray._app = MagicMock()
    for part in ("_hotplug_timer", "_telemetry_timer", "_yt_orchestrator", "_orchestrator"):
        setattr(tray, part, MagicMock())

    tray.close_everything()
    tray.quit_application()

    tray._orchestrator.stop.assert_called_once_with()
    tray._window.force_close.assert_called_once_with()
    tray._app.quit.assert_called_once_with()


def test_a_part_that_fails_to_stop_leaves_nothing_else_open(capsys) -> None:
    # Its icon and window were gone, and Traductor went on running with no way to close it.
    tray = _make_tray()
    tray._app = MagicMock()
    for part in ("_hotplug_timer", "_telemetry_timer", "_yt_orchestrator", "_orchestrator", "_speed_bridge"):
        setattr(tray, part, MagicMock())
    tray._yt_orchestrator.stop.side_effect = RuntimeError("the sound device is gone")

    tray.quit_application()

    tray._orchestrator.stop.assert_called_once_with()
    tray._speed_bridge.stop.assert_called_once_with()
    tray._window.force_close.assert_called_once_with()
    tray._app.quit.assert_called_once_with()
    assert "the sound device is gone" in capsys.readouterr().err


def test_a_minimized_window_comes_back_when_it_is_asked_for() -> None:
    _qt_app()
    window = _make_window()
    tray = _make_tray()
    tray._window = window
    window.showMinimized()

    tray.show_control_panel()

    assert window.isVisible()
    assert not window.isMinimized()
    window.force_close()


def test_a_click_on_the_tray_brings_a_minimized_window_back_and_then_hides_it() -> None:
    from PySide6.QtWidgets import QSystemTrayIcon

    _qt_app()
    window = _make_window()
    tray = _make_tray()
    tray._window = window
    window.showMinimized()

    tray._on_tray_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert window.isVisible() and not window.isMinimized()

    tray._on_tray_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert not window.isVisible()
    window.force_close()
