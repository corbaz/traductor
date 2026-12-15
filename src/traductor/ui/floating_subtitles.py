"""Always-on-top, multi-monitor draggable floating subtitle overlay (EN top / ES bottom)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from traductor.domain.models import TranslationEvent

DEFAULT_OVERLAY_WIDTH = 720
DEFAULT_OVERLAY_MIN_HEIGHT = 118


def clamp_point_to_screens(
    x: int,
    y: int,
    width: int,
    height: int,
    screen_rects: list[QRect],
) -> tuple[int, int]:
    """Keep overlay inside whichever connected monitor it sits on, or rescue to primary screen."""
    if not screen_rects:
        return x, y

    probe_rect = QRect(x, y, max(40, width), max(40, height))
    best_screen: QRect | None = None
    best_area = 0

    for rect in screen_rects:
        inter = rect.intersected(probe_rect)
        if not inter.isEmpty():
            area = inter.width() * inter.height()
            if area > best_area:
                best_area = area
                best_screen = rect

    if best_screen is None:
        primary = screen_rects[0]
        cx = primary.x() + max(10, (primary.width() - width) // 2)
        cy = primary.y() + max(10, primary.height() - height - 72)
        return cx, cy

    max_x = best_screen.x() + max(0, best_screen.width() - width)
    max_y = best_screen.y() + max(0, best_screen.height() - height)
    clamped_x = max(best_screen.x(), min(x, max_x))
    clamped_y = max(best_screen.y(), min(y, max_y))
    return clamped_x, clamped_y


class FloatingSubtitleOverlay(QWidget):
    """Frameless always-on-top dual-line subtitle bar draggable across any monitor."""

    def __init__(
        self,
        on_position_changed: Callable[[int, int], None] | None = None,
        on_user_hide: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._on_position_changed = on_position_changed
        self._on_user_hide = on_user_hide
        self._drag_offset: QPoint | None = None

        self.setWindowTitle("Traductor — Live Subtitles")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(DEFAULT_OVERLAY_WIDTH)
        self.setMinimumHeight(DEFAULT_OVERLAY_MIN_HEIGHT)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self._build_ui()
        self._apply_styles()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        self.backdrop = QFrame()
        self.backdrop.setObjectName("HudCard")
        card_layout = QVBoxLayout(self.backdrop)
        card_layout.setContentsMargins(16, 10, 16, 12)
        card_layout.setSpacing(5)

        # Header strip: drag hint + live mode badge + hide button
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.badge_label = QLabel("⠿  ● LIVE SUBTITLES — Drag anywhere to any screen")
        self.badge_label.setObjectName("HudBadge")

        self.hide_btn = QPushButton("×")
        self.hide_btn.setObjectName("HudCloseButton")
        self.hide_btn.setFixedSize(22, 22)
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.setToolTip("Hide floating subtitles")
        self.hide_btn.clicked.connect(self._handle_hide_clicked)

        hdr.addWidget(self.badge_label)
        hdr.addStretch()
        hdr.addWidget(self.hide_btn)
        card_layout.addLayout(hdr)

        # Top line: Received English
        self.en_label = QLabel("EN: Listening for English audio...")
        self.en_label.setObjectName("HudEnglishLine")
        self.en_label.setWordWrap(True)
        self.en_label.setMinimumHeight(22)
        card_layout.addWidget(self.en_label)

        # Bottom line: Translated Spanish
        self.es_label = QLabel("ES: La traducción en español aparecerá aquí...")
        self.es_label.setObjectName("HudSpanishLine")
        self.es_label.setWordWrap(True)
        self.es_label.setMinimumHeight(26)
        card_layout.addWidget(self.es_label)

        outer.addWidget(self.backdrop)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            #HudCard {
                background-color: rgba(15, 23, 42, 236);
                border: 1px solid #38BDF8;
                border-radius: 12px;
            }
            #HudBadge {
                color: #94A3B8;
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
                font-size: 11px;
                font-weight: 600;
                background: transparent;
            }
            #HudEnglishLine {
                color: #E2E8F0;
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
                font-size: 14px;
                font-weight: 500;
                background: transparent;
            }
            #HudSpanishLine {
                color: #34D399;
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
                font-size: 17px;
                font-weight: 700;
                background: transparent;
            }
            #HudCloseButton {
                background-color: rgba(51, 65, 85, 190);
                color: #E2E8F0;
                border: none;
                border-radius: 11px;
                font-size: 14px;
                font-weight: 700;
            }
            #HudCloseButton:hover {
                background-color: #EF4444;
                color: #FFFFFF;
            }
            """
        )

    def place_on_screen(self, saved_x: int | None, saved_y: int | None) -> None:
        screens = [s.availableGeometry() for s in QGuiApplication.screens()]
        if not screens:
            return
        self.adjustSize()
        w = self.width()
        h = max(DEFAULT_OVERLAY_MIN_HEIGHT, self.height())

        if saved_x is None or saved_y is None:
            primary = (
                QGuiApplication.primaryScreen().availableGeometry()
                if QGuiApplication.primaryScreen()
                else screens[0]
            )
            tx = primary.x() + max(10, (primary.width() - w) // 2)
            ty = primary.y() + max(10, primary.height() - h - 72)
        else:
            tx, ty = clamp_point_to_screens(saved_x, saved_y, w, h, screens)

        self.move(tx, ty)

    def show_preview_state(self) -> None:
        self.badge_label.setText("⠿  ● SUBTITLE PREVIEW — Drag this bar to any screen")
        self.en_label.setText("EN: (English audio you play will appear on this top line)")
        self.es_label.setText("ES: (La traducción al español aparecerá aquí abajo)")
        self.adjustSize()

    def show_preparing_state(self, detail: str | None = None) -> None:
        self.badge_label.setText("⠿  ● PREPARING LOCAL DUBBING...")
        self.en_label.setText(detail or "EN: Warming up local models on CPU...")
        self.es_label.setText("ES: Preparando audio en español...")
        self.adjustSize()

    def show_listening_state(
        self,
        music_mode: bool = False,
        auto_pause: bool = False,
    ) -> None:
        mode_tag = "MUSIC MODE" if music_mode else "SPOKEN VIDEO"
        if auto_pause:
            mode_tag += " · SYNC AUTO-PAUSE"
        self.badge_label.setText(f"⠿  ● LIVE ({mode_tag}) — Listening for audio...")
        self.en_label.setText("EN: Listening for English audio...")
        self.es_label.setText("ES: Esperando primera frase...")
        self.adjustSize()

    def update_subtitles(
        self,
        event: TranslationEvent,
        music_mode: bool = False,
        auto_pause: bool = False,
        video_speed_pct: int | None = None,
        direction: str = "en_to_es",
    ) -> None:
        src_tag = "ES" if direction == "es_to_en" else "EN"
        tgt_tag = "EN" if direction == "es_to_en" else "ES"
        mode_tag = "MUSIC MODE" if music_mode else f"LIVE {src_tag}→{tgt_tag}"
        if auto_pause:
            mode_tag += " · SYNC PAUSED"
        if video_speed_pct is not None:
            mode_tag += f" · Video {video_speed_pct}%"
        self.badge_label.setText(f"⠿  ● {mode_tag} — Drag anywhere")
        self.en_label.setText(f"{src_tag}: {event.source_text}")
        self.es_label.setText(f"{tgt_tag}: {event.translated_text}")
        self.adjustSize()

    def _handle_hide_clicked(self) -> None:
        self.hide()
        if self._on_user_hide:
            self._on_user_hide()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            target = event.globalPosition().toPoint() - self._drag_offset
            self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self._on_position_changed:
                self._on_position_changed(self.x(), self.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)
