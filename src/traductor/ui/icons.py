"""Graphic HiDPI 'YT' vector icons for App Window, Taskbar, System Tray, and Menu Bar."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

from traductor.domain.models import SessionStatus
from traductor.ui.fonts import UI_FONT

_STATUS_DOT_COLORS: dict[SessionStatus, str] = {
    SessionStatus.IDLE: "#38BDF8",       # Sky blue ready dot
    SessionStatus.PREPARING: "#F59E0B",  # Amber buffering dot
    SessionStatus.ACTIVE: "#10B981",     # Emerald live dubbing dot
    SessionStatus.ERROR: "#F43F5E",      # Rose alert dot
}


def render_yt_pixmap(
    size: int = 128,
    status: SessionStatus | None = None,
) -> QPixmap:
    """Render a crisp graphic 'YT' badge with play-card gradient and optional live status dot."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    # Outer dark-slate squircle frame for contrast on both dark and light taskbars
    pad = size * 0.05
    outer_rect = QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
    outer_radius = size * 0.24
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#0F172A"))
    p.drawRoundedRect(outer_rect, outer_radius, outer_radius)

    # Inner YouTube-inspired crimson/coral graphic rounded play-card
    inner_x = size * 0.10
    inner_y = size * 0.16
    inner_w = size * 0.80
    inner_h = size * 0.68
    card_rect = QRectF(inner_x, inner_y, inner_w, inner_h)
    grad = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
    if status == SessionStatus.ACTIVE:
        grad.setColorAt(0.0, QColor("#10B981"))
        grad.setColorAt(1.0, QColor("#047857"))
    else:
        grad.setColorAt(0.0, QColor("#FF3B30"))
        grad.setColorAt(1.0, QColor("#C81E1E"))

    p.setBrush(grad)
    p.drawRoundedRect(card_rect, size * 0.18, size * 0.18)

    # Subtle glossy top highlight bevel
    gloss = QLinearGradient(card_rect.topLeft(), QPointF(card_rect.left(), card_rect.center().y()))
    gloss.setColorAt(0.0, QColor(255, 255, 255, 65))
    gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(gloss)
    p.drawRoundedRect(
        QRectF(inner_x + size * 0.02, inner_y + size * 0.02, inner_w - size * 0.04, inner_h * 0.45),
        size * 0.14,
        size * 0.14,
    )

    # Subtle play-triangle watermark on the right edge behind bold graphic "YT" letters
    tri = QPainterPath()
    tx = card_rect.right() - size * 0.20
    ty = card_rect.center().y()
    ts = size * 0.11
    tri.moveTo(tx, ty - ts)
    tri.lineTo(tx + ts * 1.15, ty)
    tri.lineTo(tx, ty + ts)
    tri.closeSubpath()
    p.setBrush(QColor(255, 255, 255, 55))
    p.drawPath(tri)

    # Bold geometric "YT" graphic monogram
    font = QFont(UI_FONT, max(8, int(size * 0.34)), QFont.Weight.Black)
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 94.0)
    p.setFont(font)

    # Crisp drop shadow
    p.setPen(QColor(0, 0, 0, 95))
    text_rect = QRectF(card_rect.x(), card_rect.y() + size * 0.01, card_rect.width(), card_rect.height())
    p.drawText(
        text_rect.translated(0.0, max(1.0, size * 0.025)),
        Qt.AlignmentFlag.AlignCenter,
        "YT",
    )

    # Pure white foreground monogram
    p.setPen(QColor("#FFFFFF"))
    p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "YT")

    # Optional status indicator dot in bottom-right corner for System Tray / Menu Bar
    if status is not None:
        dot_size = size * 0.27
        dot_rect = QRectF(
            size - dot_size - size * 0.05,
            size - dot_size - size * 0.05,
            dot_size,
            dot_size,
        )
        p.setPen(QPen(QColor("#0F172A"), max(1.5, size * 0.04)))
        p.setBrush(QColor(_STATUS_DOT_COLORS.get(status, "#38BDF8")))
        p.drawEllipse(dot_rect)

    p.end()
    return pixmap


def build_app_icon() -> QIcon:
    """Multi-resolution graphic 'YT' application icon for title bar and OS taskbar/dock."""
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_yt_pixmap(size=sz, status=None))
    return icon


def build_tray_icon(status: SessionStatus) -> QIcon:
    """HiDPI graphic 'YT' icon with live status badge for Windows System Tray / macOS Menu Bar."""
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64):
        icon.addPixmap(render_yt_pixmap(size=sz, status=status))
    return icon
