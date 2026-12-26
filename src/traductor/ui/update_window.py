"""The small window that says Traductor is being updated, before Traductor itself opens.

On Windows the installer closes this program to replace its files and goes on with a window that
looks the same (`installer/updating-window.ps1`): what changes in one changes in the other.
"""

from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_cache_dir
from PySide6.QtCore import QEventLoop, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QColor, QGuiApplication, QPainter, QPaintEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

from traductor._version import APP_VERSION
from traductor.application.self_update import (
    NewVersion,
    UpdateError,
    hand_over,
    installed_folder,
    prepare,
    why_it_failed,
)
from traductor.ui.fonts import with_fonts
from traductor.ui.icons import build_app_icon

WORKSHOP = Path(user_cache_dir("traductor", appauthor=False)) / "update"
LOG = WORKSHOP.with_name("update.log")
TICK_MS = 200
WIDTH = 372  # of what is inside the margins


@dataclass(frozen=True)
class Outcome:
    ends_here: bool = False  # the new version takes over, or Traductor was asked to quit meanwhile
    problem: str = ""  # why this version goes on although there is a newer one


class _BusyBar(QWidget):
    """Something is going on, and how long it takes is not known."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(WIDTH, 4)
        self._at = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._move)
        self._timer.start(16)

    def _move(self) -> None:
        self._at = (self._at + 16 / 1800) % 1.0
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#1E293B"))
        chunk = WIDTH / 4
        painter.fillRect(QRectF(self._at * (WIDTH + chunk) - chunk, 0, chunk, 4), QColor("#38BDF8"))


class UpdateWindow(QWidget):
    sent_away = Signal()

    def __init__(self, version: str) -> None:
        super().__init__()
        self.setWindowTitle("Traductor")
        self.setWindowIcon(build_app_icon())
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)

        icon = QLabel()
        icon.setPixmap(build_app_icon().pixmap(40, 40))
        title = QLabel("Updating Traductor")
        title.setObjectName("Title")
        versions = QLabel(f"{APP_VERSION}  \u2192  {version}")
        self.step = QLabel("Getting the new version ready...")
        self.not_now = QPushButton("Not now")
        self.not_now.setToolTip(f"Open Traductor {APP_VERSION}; it is updated the next time")
        self.not_now.clicked.connect(self.close)

        names = QVBoxLayout()
        names.setSpacing(2)
        names.addWidget(title)
        names.addWidget(versions)
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(icon)
        head.addLayout(names, 1)
        foot = QHBoxLayout()
        foot.addWidget(self.step, 1)
        foot.addWidget(self.not_now)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 20)
        layout.setSpacing(0)
        layout.addLayout(head)
        layout.addSpacing(20)
        layout.addWidget(_BusyBar())
        layout.addSpacing(16)
        layout.addLayout(foot)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        self.setStyleSheet(with_fonts(
            """
            QWidget { background-color: #0B1120; color: #94A3B8; font-family: @ui-font; font-size: 12px; }
            #Title { color: #F8FAFC; font-size: 17px; font-weight: 700; }
            QPushButton {
                background-color: #26354D; color: #F1F5F9; border: 1px solid #475569; border-radius: 6px;
                min-height: 26px; padding: 0 12px; font-weight: 600;
            }
            QPushButton:hover { background-color: #334155; }
            QToolTip { color: #F1F5F9; border: 1px solid #475569; }
            """
        ))

    def show_in_the_middle(self) -> None:
        """Where the installer's own window is, so that one takes over from the other unnoticed."""
        middle = QGuiApplication.primaryScreen().availableGeometry().center()
        self.adjustSize()
        self.move(middle - self.rect().center())
        self.show()
        frame = self.frameGeometry()  # with the borders the system gave it, known only now
        frame.moveCenter(middle)
        self.move(frame.topLeft())
        self.raise_()
        self.activateWindow()

    def installing(self) -> None:
        """From here on it goes on by itself, whatever becomes of this window."""
        self.step.setText("Traductor opens by itself when it is ready.")
        policy = self.not_now.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.not_now.setSizePolicy(policy)
        self.not_now.hide()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.sent_away.emit()
        super().closeEvent(event)


class _Work(QObject):
    prepared = Signal(object)


def could_not_update(reason: str, version: str = "the new version") -> str:
    return (
        f"Traductor could not be updated to {version} and goes on with {APP_VERSION}. "
        f"It tries again the next time it is opened.\n\n{reason or 'No reason was given.'}"
    )


def update_before_opening(app: QApplication, version: str | None) -> Outcome:
    """With a newer `version`, show that it is being put in place and see it through."""
    folder = installed_folder()
    if folder is None:
        return Outcome()
    if version is None:
        _tidy_up_later()
        return Outcome()

    app.setQuitOnLastWindowClosed(False)
    window = UpdateWindow(version)
    loop, work, sent_away = QEventLoop(), _Work(), threading.Event()
    ended: list[Outcome] = []
    installer: list = []

    def _end(outcome: Outcome) -> None:
        if not ended:
            ended.append(outcome)
            loop.quit()

    def _prepare() -> None:
        try:
            result: object = prepare(folder, WORKSHOP, sent_away.is_set)
        except Exception as exc:
            result = exc
        work.prepared.emit(result)

    def _on_prepared(result: object) -> None:
        if ended:
            return
        if result is None:
            _end(Outcome())
        elif not isinstance(result, NewVersion):
            reason = str(result) if isinstance(result, UpdateError) else f"{type(result).__name__}: {result}"
            _end(Outcome(problem=could_not_update(reason, version)))
        else:
            window.installing()
            try:
                installer.append(hand_over(result, folder, LOG))
            except OSError as exc:
                _end(Outcome(problem=could_not_update(str(exc), version)))
                return
            watch.start(TICK_MS)

    def _look_at_the_installer() -> None:
        code = installer[0].poll()
        if code is not None:
            watch.stop()
            _end(Outcome(ends_here=True) if code == 0 else Outcome(problem=could_not_update(why_it_failed(LOG), version)))

    def _on_sent_away() -> None:
        sent_away.set()
        # Once it is being installed there is no going back: this one ends, and the new one opens.
        _end(Outcome(ends_here=bool(installer)))

    watch = QTimer()
    watch.timeout.connect(_look_at_the_installer)
    work.prepared.connect(_on_prepared, Qt.ConnectionType.QueuedConnection)
    window.sent_away.connect(_on_sent_away)
    window.show_in_the_middle()
    threading.Thread(target=_prepare, name="traductor-update", daemon=True).start()
    loop.exec()

    outcome = ended[0] if ended else Outcome(ends_here=True)  # asked to quit
    ended.append(outcome)
    sent_away.set()
    window.hide()
    window.deleteLater()
    return outcome


def _tidy_up_later() -> None:
    """What the last update left behind goes once Traductor is open."""
    if WORKSHOP.exists():
        tidy = threading.Timer(30.0, shutil.rmtree, args=(WORKSHOP,), kwargs={"ignore_errors": True})
        tidy.daemon = True
        tidy.start()
