"""The Qt application, and how the system asks it to close or to show its window."""

from __future__ import annotations

import signal
import socket
from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, QSocketNotifier, QTimer
from PySide6.QtWidgets import QApplication


class TraductorApplication(QApplication):
    """Closes for good when the system asks it to quit (Cmd+Q, the end of the session).

    Qt answers such a request by closing the windows, and Traductor's only hides when it is closed:
    the request was refused, and on macOS that also stops the Mac from shutting down.
    """

    def __init__(self, arguments: Sequence[str]) -> None:
        super().__init__(list(arguments))
        self._close: Callable[[], None] | None = None

    def when_asked_to_quit(self, close: Callable[[], None]) -> None:
        self._close = close

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Quit and self._close is not None:
            close, self._close = self._close, None
            close()
        return super().event(event)


def listen_to_signals(quit: Callable[[], None], show: Callable[[], None]) -> QSocketNotifier:
    """Take the signals that ask to close (Ctrl+C, SIGTERM) or to show the window (SIGUSR1).

    Python notices a signal only when some of its code runs, and Qt's loop runs none while nothing
    happens: the signal is also written to a socket Qt watches. Keep the notifier returned.
    """
    ours, pythons = socket.socketpair()
    ours.setblocking(False)
    pythons.setblocking(False)
    signal.set_wakeup_fd(pythons.fileno(), warn_on_full_buffer=False)
    notifier = QSocketNotifier(ours.fileno(), QSocketNotifier.Type.Read)
    notifier.activated.connect(lambda *_: ours.recv(64))
    notifier.sockets = (ours, pythons)  # kept open as long as the notifier is

    asked = {"SIGINT": quit, "SIGTERM": quit, "SIGUSR1": show}  # Windows has no SIGUSR1
    for name, action in asked.items():
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_, act=action: QTimer.singleShot(0, act))
    return notifier
