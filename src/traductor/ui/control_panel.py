"""Desktop window: a single System Doctor page with the headset selector and a version stamp."""

from __future__ import annotations

import platform
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QGuiApplication, QShowEvent, QTextOption
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from traductor._version import APP_VERSION
from traductor.domain.models import (
    AppConfig,
    HeadsetProfile,
    SessionStatus,
    TranslationDirection,
    TranslationEvent,
)
from traductor.ui.fonts import ON_A_MAC, with_fonts


def _clamp_preview_line(prefix: str, text: str, max_chars: int = 78) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return f"{prefix}: {cleaned}"
    return f"{prefix}: {cleaned[: max_chars - 1].rstrip()}…"


class ControlPanelWindow(QWidget):
    """Doctor-only desktop window; every live control lives on the on-video pill in the browser."""

    def __init__(
        self,
        on_refresh_devices: Callable[[], None],
        on_install_virtual_cable: Callable[[], None],
        on_selection_changed: Callable[[], None],
        on_quit_app: Callable[[], None],
        on_setup_speed_bridge: Callable[[], None] | None = None,
        on_run_doctor: Callable[[], None] | None = None,
        on_preload_models: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._on_refresh = on_refresh_devices
        self._on_install_cable = on_install_virtual_cable
        self._on_selection_changed = on_selection_changed
        self._on_quit = on_quit_app
        self._on_setup_speed_bridge = on_setup_speed_bridge
        self._on_run_doctor = on_run_doctor
        self._on_preload_models = on_preload_models

        self._updating_combos = False
        self._change_just_announced = False  # a pick that changed the list has been told already
        self._allow_close = False

        self.setWindowTitle(f"Traductor — Live Audio Dubbing (v{APP_VERSION})")
        self.setMinimumWidth(610)
        self.setMaximumWidth(680)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self._build_ui()
        self._apply_styles()

    @staticmethod
    def _make_secondary_button(label: str, slot: Callable[[], None]) -> QPushButton:
        btn = QPushButton(label)
        btn.setObjectName("SecondaryButton")
        btn.setFixedHeight(30)
        btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(slot)
        return btn

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Top Header Bar
        top_bar = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title = QLabel("Traductor")
        title.setObjectName("TitleLabel")
        subtitle = QLabel("System Doctor & Headset Setup — live controls run directly on YouTube.")
        subtitle.setObjectName("SubtitleLabel")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)

        self.header_bridge_pill = QLabel("○ Browser Sync: Off")
        self.header_bridge_pill.setObjectName("HeaderPillPending")
        self.header_bridge_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.header_bridge_pill.setFixedHeight(26)

        top_bar.addLayout(title_col, 1)
        top_bar.addWidget(self.header_bridge_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top_bar)

        # 1. Compact Headset Selector Card
        hs_card = QFrame()
        hs_card.setObjectName("Card")
        hs_layout = QVBoxLayout(hs_card)
        hs_layout.setContentsMargins(12, 10, 12, 10)
        hs_layout.setSpacing(6)

        hs_row = QHBoxLayout()
        hs_row.setSpacing(8)
        hs_lbl = QLabel("Output:")
        hs_lbl.setObjectName("FieldLabel")
        hs_lbl.setFixedWidth(64)
        self.headset_combo = QComboBox()
        self.headset_combo.setMinimumHeight(30)
        self.headset_combo.currentIndexChanged.connect(self._emit_selection_changed)
        self.headset_combo.activated.connect(self._on_headset_picked)
        self.refresh_btn = self._make_secondary_button("Refresh", self._on_refresh)
        hs_row.addWidget(hs_lbl)
        hs_row.addWidget(self.headset_combo, 1)
        hs_row.addWidget(self.refresh_btn)
        hs_layout.addLayout(hs_row)

        self.headset_detail_label = QLabel("Output: —  •  Mic: —")
        self.headset_detail_label.setObjectName("DetailLabel")
        self.headset_detail_label.setWordWrap(True)
        hs_layout.addWidget(self.headset_detail_label)
        root.addWidget(hs_card)

        # 2. System Doctor (Readiness Check) Card — primary desktop interface
        doc_card = QFrame()
        doc_card.setObjectName("Card")
        doc_layout = QVBoxLayout(doc_card)
        doc_layout.setContentsMargins(12, 10, 12, 10)
        doc_layout.setSpacing(8)

        doc_hdr_row = QHBoxLayout()
        doc_hdr = QLabel("System Doctor (Readiness Check)")
        doc_hdr.setObjectName("SectionHeader")
        self.run_doctor_btn = self._make_secondary_button("Run Check", self._handle_run_doctor)
        doc_hdr_row.addWidget(doc_hdr)
        doc_hdr_row.addStretch()
        doc_hdr_row.addWidget(self.run_doctor_btn)
        doc_layout.addLayout(doc_hdr_row)

        self.doctor_summary_label = QLabel("Click 'Run Check' to inspect audio, browser bridge, and local AI.")
        self.doctor_summary_label.setObjectName("DetailLabel")
        doc_layout.addWidget(self.doctor_summary_label)

        r1 = QHBoxLayout()
        self.doctor_headset_status = QLabel("• Headset: Checking...")
        self.doctor_headset_status.setObjectName("DoctorLabel")
        self.doctor_refresh_btn = self._make_secondary_button("Refresh", self._on_refresh)
        self.doctor_refresh_btn.setEnabled(False)
        r1.addWidget(self.doctor_headset_status, 1)
        r1.addWidget(self.doctor_refresh_btn)
        doc_layout.addLayout(r1)

        r2 = QHBoxLayout()
        self.doctor_cable_status = QLabel("• Silent Audio Bridge: Checking...")
        self.doctor_cable_status.setObjectName("DoctorLabel")
        self.install_cable_btn = self._make_secondary_button(
            "Install Driver",
            self._confirm_install_cable,
        )
        r2.addWidget(self.doctor_cable_status, 1)
        r2.addWidget(self.install_cable_btn)
        doc_layout.addLayout(r2)

        r3 = QHBoxLayout()
        self.doctor_bridge_status = QLabel("• Browser Extension: Checking...")
        self.doctor_bridge_status.setObjectName("DoctorLabel")
        self.setup_bridge_btn = self._make_secondary_button(
            "Setup Extension",
            self._handle_setup_speed_bridge,
        )
        r3.addWidget(self.doctor_bridge_status, 1)
        r3.addWidget(self.setup_bridge_btn)
        doc_layout.addLayout(r3)

        r4 = QHBoxLayout()
        self.doctor_models_status = QLabel("• Offline AI & Voices: Checking...")
        self.doctor_models_status.setObjectName("DoctorLabel")
        self.preload_models_btn = self._make_secondary_button(
            "Verify / Download",
            self._handle_preload_models,
        )
        r4.addWidget(self.doctor_models_status, 1)
        r4.addWidget(self.preload_models_btn)
        doc_layout.addLayout(r4)
        for said in (
            self.doctor_headset_status, self.doctor_cable_status, self.doctor_bridge_status, self.doctor_models_status
        ):
            said.setWordWrap(True)
        for fix_btn in (
            self.run_doctor_btn, self.doctor_refresh_btn, self.install_cable_btn, self.setup_bridge_btn, self.preload_models_btn
        ):
            fix_btn.setMinimumWidth(132)  # one column, as wide as the longest of them
        root.addWidget(doc_card)

        # 3. Compact Browser Controls Guide + Live Status Card
        monitor_card = QFrame()
        monitor_card.setObjectName("Card")
        monitor_card.setMinimumHeight(88)
        mc_layout = QVBoxLayout(monitor_card)
        mc_layout.setContentsMargins(12, 8, 12, 8)
        mc_layout.setSpacing(3)

        self.status_label = QLabel(
            "Ready — choose the sound, the voice and the direction in the bar on the YouTube video"
        )
        self.status_label.setObjectName("StatusLabel")
        self.status_label.setWordWrap(True)
        self.en_preview_label = QLabel("EN: (controlled directly from your YouTube video)")
        self.en_preview_label.setObjectName("TranscriptEnLabel")
        self.en_preview_label.setWordWrap(False)
        self.es_preview_label = QLabel("ES: (translated voice plays directly in your headset)")
        self.es_preview_label.setObjectName("TranscriptEsLabel")
        self.es_preview_label.setWordWrap(False)
        for line in (self.en_preview_label, self.es_preview_label):
            line.setMinimumWidth(1)  # a long line does not make the card ask for more than the window
        mc_layout.addWidget(self.status_label)
        mc_layout.addWidget(self.en_preview_label)
        mc_layout.addWidget(self.es_preview_label)
        root.addWidget(monitor_card)
        root.addWidget(self._build_error_card())

        # Footer row: the build version (`v: yy.mmdd.hhmm`, Buenos Aires time) + Quit
        footer = QHBoxLayout()
        self.version_label = QLabel(f"v: {APP_VERSION}")
        self.version_label.setObjectName("VersionLabel")
        tray_note = QLabel(f"  •  Closing it leaves Traductor in the {'menu bar' if ON_A_MAC else 'system tray'}")
        tray_note.setObjectName("DetailLabel")
        quit_btn = self._make_secondary_button("Quit App", self._on_quit)
        footer.addWidget(self.version_label)
        footer.addWidget(tray_note)
        footer.addStretch()
        footer.addWidget(quit_btn)
        root.addLayout(footer)

    def _build_error_card(self) -> QFrame:
        """The last error, whole and ready to copy; out of the way until something fails."""
        self.error_card = QFrame()
        self.error_card.setObjectName("ErrorCard")
        layout = QVBoxLayout(self.error_card)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title = QLabel("Error details")
        title.setObjectName("DoctorWarn")
        self.copy_error_btn = self._make_secondary_button("Copy", self._copy_error)
        self.copy_error_btn.setMinimumWidth(80)  # the same with "Copied"
        self.close_error_btn = self._make_secondary_button("Close", self.clear_error)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.copy_error_btn)
        header.addWidget(self.close_error_btn)
        layout.addLayout(header)

        self.error_text = QPlainTextEdit()
        self.error_text.setObjectName("ErrorText")
        self.error_text.setReadOnly(True)
        # An address has no spaces to break at: it is broken anywhere rather than cut.
        self.error_text.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.error_text.setFixedHeight(120)
        layout.addWidget(self.error_text)
        self.error_card.hide()
        return self.error_card

    def _apply_styles(self) -> None:
        self.setStyleSheet(with_fonts(
            """
            QWidget {
                background-color: #0B1120;
                color: #F8FAFC;
                font-family: @ui-font;
                font-size: 13px;
            }
            #TitleLabel {
                font-size: 19px;
                font-weight: 800;
                color: #F8FAFC;
            }
            #SubtitleLabel {
                color: #94A3B8;
                font-size: 12px;
            }
            #VersionLabel {
                color: #64748B;
                font-family: @fixed-font;
                font-size: 11.5px;
                font-weight: 600;
            }
            #HeaderPillActive {
                background-color: #064E3B;
                color: #34D399;
                border: 1px solid #10B981;
                border-radius: 13px;
                padding: 3px 12px;
                font-size: 12px;
                font-weight: 700;
            }
            #HeaderPillReady {
                background-color: #0C4A6E;
                color: #38BDF8;
                border: 1px solid #0284C7;
                border-radius: 13px;
                padding: 3px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            #HeaderPillPending {
                background-color: #1E293B;
                color: #FBBF24;
                border: 1px solid #475569;
                border-radius: 13px;
                padding: 3px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            #Card {
                background-color: #151F32;
                border: 1px solid #2A3950;
                border-radius: 10px;
            }
            #ErrorCard {
                background-color: #2A1620;
                border: 1px solid #7F1D1D;
                border-radius: 10px;
            }
            #ErrorText {
                background-color: #0B1120;
                color: #FECACA;
                border: 1px solid #7F1D1D;
                border-radius: 6px;
                padding: 4px;
                font-size: 12px;
            }
            #SectionHeader {
                font-weight: 700;
                font-size: 12.5px;
                color: #E2E8F0;
                background: transparent;
            }
            #FieldLabel {
                font-weight: 600;
                color: #CBD5E1;
                background: transparent;
            }
            #DetailLabel {
                color: #94A3B8;
                font-size: 11.5px;
                background: transparent;
            }
            #DoctorLabel {
                color: #E2E8F0;
                font-size: 12.5px;
                font-weight: 500;
                background: transparent;
            }
            #DoctorOk {
                color: #34D399;
                font-size: 12.5px;
                font-weight: 600;
                background: transparent;
            }
            #DoctorWarn {
                color: #F87171;
                font-size: 12.5px;
                font-weight: 600;
                background: transparent;
            }
            #StatusLabel {
                font-weight: 700;
                font-size: 12.5px;
                color: #38BDF8;
                background: transparent;
            }
            #TranscriptEnLabel {
                color: #CBD5E1;
                font-size: 11.5px;
                background: transparent;
            }
            #TranscriptEsLabel {
                color: #34D399;
                font-weight: 600;
                font-size: 12px;
                background: transparent;
            }
            QComboBox {
                background-color: #0B1120;
                border: 1px solid #3E506B;
                border-radius: 6px;
                padding: 4px 10px;
                min-height: 22px;
                color: #F8FAFC;
            }
            #SecondaryButton {
                background-color: #26354D;
                color: #F1F5F9;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 2px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            #SecondaryButton:hover {
                background-color: #334155;
            }
            #SecondaryButton:disabled {
                background-color: #1A2436;
                color: #64748B;
                border: 1px solid #334155;
            }
            """
        ))

    def populate_devices(self, profiles: list[HeadsetProfile], config: AppConfig) -> None:
        self._updating_combos = True
        try:
            self.headset_combo.clear()
            selected_h_idx = 0
            matched_by_slug = False
            for idx, profile in enumerate(profiles):
                self.headset_combo.addItem(profile.display_name, profile)
                if config.selected_profile_id and profile.profile_id == config.selected_profile_id:
                    selected_h_idx = idx
                    matched_by_slug = True
                elif (
                    not matched_by_slug
                    and config.headset_output_name
                    and profile.output_device_name == config.headset_output_name
                ):
                    selected_h_idx = idx
            if profiles:
                self.headset_combo.setCurrentIndex(selected_h_idx)

            self._refresh_detail_labels()
        finally:
            self._updating_combos = False

    def select_headset(self, profile_id: str) -> bool:
        """Show this output as the chosen one, without announcing a change: the caller carries on."""
        for idx in range(self.headset_combo.count()):
            profile = self.headset_combo.itemData(idx)
            if isinstance(profile, HeadsetProfile) and profile.profile_id == profile_id:
                self._updating_combos = True
                try:
                    self.headset_combo.setCurrentIndex(idx)
                    self._refresh_detail_labels()
                finally:
                    self._updating_combos = False
                return True
        return False

    def selected_headset(self) -> HeadsetProfile | None:
        data = self.headset_combo.currentData()
        return data if isinstance(data, HeadsetProfile) else None

    def set_doctor_results(
        self,
        headset_ok: bool,
        headset_msg: str,
        cable_ok: bool,
        cable_msg: str,
        bridge_ok: bool,
        bridge_msg: str,
        models_ok: bool,
        models_msg: str,
        checked_at: str | None = None,
    ) -> None:
        items = [
            (self.doctor_headset_status, self.doctor_refresh_btn, headset_ok, f"Headset: {headset_msg}"),
            (self.doctor_cable_status, self.install_cable_btn, cable_ok, f"Silent Audio Bridge: {cable_msg}"),
            (self.doctor_bridge_status, self.setup_bridge_btn, bridge_ok, f"Browser Extension: {bridge_msg}"),
            (self.doctor_models_status, self.preload_models_btn, models_ok, f"Offline AI & Voices: {models_msg}"),
        ]
        said = [lbl.text() for lbl, *_ in items]
        warn_count = 0
        for lbl, fix_btn, ok, text in items:
            if not ok:
                warn_count += 1
            prefix = "\u2713" if ok else "\u2717"
            lbl.setText(f"{prefix}  {text}")
            lbl.setObjectName("DoctorOk" if ok else "DoctorWarn")
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)
            fix_btn.setEnabled(not ok)

        ts_suffix = f" (checked at {checked_at})" if checked_at else ""
        if warn_count == 0:
            self.doctor_summary_label.setText(f"\u2713  All systems ready{ts_suffix}")
            self.doctor_summary_label.setObjectName("DoctorOk")
        else:
            self.doctor_summary_label.setText(
                f"\u2717  {warn_count} item(s) need attention{ts_suffix}"
            )
            self.doctor_summary_label.setObjectName("DoctorWarn")
        self.doctor_summary_label.style().unpolish(self.doctor_summary_label)
        self.doctor_summary_label.style().polish(self.doctor_summary_label)
        if said != [lbl.text() for lbl, *_ in items]:
            QTimer.singleShot(0, self._fit_height)  # once the card has taken the new text in

    def set_speed_bridge_status(
        self,
        connected: bool,
        controlling: bool = False,
    ) -> None:
        if connected and controlling:
            self.header_bridge_pill.setText("● Dubbing")
            self.header_bridge_pill.setObjectName("HeaderPillActive")
            self.setup_bridge_btn.setText("Bridge Status")
        elif connected:
            self.header_bridge_pill.setText("● Browser Ready")
            self.header_bridge_pill.setObjectName("HeaderPillReady")
            self.setup_bridge_btn.setText("Bridge Status")
        else:
            self.header_bridge_pill.setText("○ Browser Sync: Off")
            self.header_bridge_pill.setObjectName("HeaderPillPending")
            self.setup_bridge_btn.setText("Connect Browser")

        self.header_bridge_pill.style().unpolish(self.header_bridge_pill)
        self.header_bridge_pill.style().polish(self.header_bridge_pill)

    def _handle_setup_speed_bridge(self) -> None:
        if self._on_setup_speed_bridge is not None:
            self._on_setup_speed_bridge()

    def _handle_run_doctor(self) -> None:
        if self._on_run_doctor is not None:
            self._on_run_doctor()

    def _handle_preload_models(self) -> None:
        if self._on_preload_models is not None:
            self._on_preload_models()

    def show_error(self, message: str) -> None:
        """Show an error whole; it stays until it is closed or something new is started."""
        self.error_text.setPlainText(message)
        self.copy_error_btn.setText("Copy")
        self.error_card.show()
        self._fit_height()

    def clear_error(self) -> None:
        if self.error_card.isHidden():
            return
        self.error_card.hide()
        self._fit_height()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._fit_height()  # until it is shown, the lines its texts take are not known

    def _fit_height(self) -> None:
        """Give or take the room its contents need, leaving the window's width as it is."""
        layout = self.layout()
        if layout is not None:
            layout.activate()
            tall = layout.hasHeightForWidth()  # text that goes on in a second line takes more
            self.resize(self.width(), layout.totalHeightForWidth(self.width()) if tall else layout.sizeHint().height())

    def _copy_error(self) -> None:
        QGuiApplication.clipboard().setText(
            f"Traductor v{APP_VERSION} on {platform.platform()}\n{self.error_text.toPlainText()}"
        )
        self.copy_error_btn.setText("Copied")

    def _say(self, text: str) -> None:
        """Show what is going on, whole: a text that takes other lines changes the window's height."""
        label = self.status_label
        before = label.heightForWidth(label.width())
        label.setText(text)
        if label.heightForWidth(label.width()) != before:
            QTimer.singleShot(0, self._fit_height)  # once the card has taken the new text in

    def update_status(self, status: SessionStatus, message: str | None = None) -> None:
        controls_enabled = status in (SessionStatus.IDLE, SessionStatus.ERROR)
        self.headset_combo.setEnabled(controls_enabled)
        self.refresh_btn.setEnabled(controls_enabled)
        if status == SessionStatus.PREPARING:
            self.clear_error()  # a new start: the last error is no longer what is going on

        if message:
            self._say(message)
        else:
            self._say(f"Status: {status.value.capitalize()}")

    def update_translation_preview(
        self,
        event: TranslationEvent,
        direction: TranslationDirection = "en_to_es",
    ) -> None:
        src_tag = "ES" if direction == "es_to_en" else "EN"
        tgt_tag = "EN" if direction == "es_to_en" else "ES"
        self.en_preview_label.setText(_clamp_preview_line(src_tag, event.source_text))
        self.es_preview_label.setText(_clamp_preview_line(tgt_tag, event.translated_text))
        self._say(f"Translating live ({src_tag} → {tgt_tag})")

    def _refresh_detail_labels(self) -> None:
        profile = self.selected_headset()
        if profile is None:
            self.headset_detail_label.setText("No physical headset detected.")
        else:
            mic_text = profile.mic_device_name if profile.mic_device_name else "Output only"
            self.headset_detail_label.setText(
                f"Output: {profile.output_device_name}  •  Mic: {mic_text}"
            )
        self.adjustSize()

    def _emit_selection_changed(self) -> None:
        if self._updating_combos:
            return
        # The pick that made this change follows at once (`activated`): it is not told twice.
        self._change_just_announced = True
        QTimer.singleShot(0, self._forget_announced_change)
        self._refresh_detail_labels()
        self._on_selection_changed()

    def _forget_announced_change(self) -> None:
        self._change_just_announced = False

    def _on_headset_picked(self, _index: int) -> None:
        """The output already shown, picked again by hand, is a choice too: it is announced."""
        announced, self._change_just_announced = self._change_just_announced, False
        if announced or self._updating_combos:
            return
        self._on_selection_changed()

    def _confirm_install_cable(self) -> None:
        reply = QMessageBox.question(
            self,
            "Install Silent Virtual Audio Driver",
            "This will install the official silent virtual audio driver "
            "(VB-Cable on Windows / BlackHole 2ch via Homebrew on macOS) so original video "
            "audio is muted cleanly.\n\nProceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._on_install_cable()

    def force_close(self) -> None:
        self._allow_close = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_close:
            event.accept()
            return
        event.ignore()
        self.hide()
