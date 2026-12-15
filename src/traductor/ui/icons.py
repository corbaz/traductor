"""Programmatic HiDPI vector icons for Windows System Tray and macOS Menu Bar."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap

from traductor.domain.models import SessionStatus

_BADGE_COLORS: dict[SessionStatus, str] = {
    SessionStatus.IDLE: "#64748B",       # Slate gray
    SessionStatus.PREPARING: "#F59E0B",  # Amber
    SessionStatus.ACTIVE: "#10B981",     # Emerald green
    SessionStatus.ERROR: "#EF4444",      # Red
}


def build_tray_icon(status: SessionStatus) -> QIcon:
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # Dark rounded background badge for clear visibility on light & dark taskbars
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0F172A"))
    painter.drawRoundedRect(QRectF(4, 4, 56, 56), 14, 14)

    # Headphone arch
    arch_pen = QPen(QColor("#F8FAFC"), 5.0)
    arch_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(arch_pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(15, 14, 34, 32), 0 * 16, 180 * 16)

    # Earcups
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#F8FAFC"))
    painter.drawRoundedRect(QRectF(12, 28, 9, 18), 4, 4)
    painter.drawRoundedRect(QRectF(43, 28, 9, 18), 4, 4)

    # Status indicator pill in bottom-right corner
    badge_color = QColor(_BADGE_COLORS.get(status, "#64748B"))
    painter.setPen(QPen(QColor("#0F172A"), 2.5))
    painter.setBrush(badge_color)
    painter.drawEllipse(QRectF(38, 38, 20, 20))

    if status == SessionStatus.ACTIVE:
        painter.setPen(QColor("#052E16"))
        font = QFont("Segoe UI", 7, QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(QRectF(38, 38, 20, 20), Qt.AlignmentFlag.AlignCenter, "ES")

    painter.end()
    return QIcon(pixmap)
