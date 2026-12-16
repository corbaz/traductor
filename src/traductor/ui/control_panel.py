"""Consumer-simple 2-tab Control Panel (Start + Config & Doctor) with EN<->ES & version stamp."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from traductor._version import APP_VERSION
from traductor.application.model_manager import (
    AVAILABLE_TRANSLATION_MODELS,
    AVAILABLE_WHISPER_MODELS,
    TRANSLATION_MODEL_LABELS,
    get_voices_for_language,
)
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    SessionStatus,
    TranslationDirection,
    TranslationEvent,
)


def _clamp_preview_line(prefix: str, text: str, max_chars: int = 78) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return f"{prefix}: {cleaned}"
    return f"{prefix}: {cleaned[: max_chars - 1].rstrip()}…"


class ControlPanelWindow(QWidget):
    """Simple 2-tab desktop UI: Tab 1 'Start' (non-technical) and Tab 2 'Config & Doctor'."""

    def __init__(
        self,
        on_toggle_translation: Callable[[], None],
        on_refresh_devices: Callable[[], None],
        on_install_virtual_cable: Callable[[], None],
        on_selection_changed: Callable[[], None],
        on_quit_app: Callable[[], None],
        on_reset_subtitles: Callable[[], None] | None = None,
        on_preview_voice: Callable[[str], None] | None = None,
        on_setup_speed_bridge: Callable[[], None] | None = None,
        on_run_doctor: Callable[[], None] | None = None,
        on_preload_models: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._on_toggle = on_toggle_translation
        self._on_refresh = on_refresh_devices
        self._on_install_cable = on_install_virtual_cable
        self._on_selection_changed = on_selection_changed
        self._on_quit = on_quit_app
        self._on_reset_subtitles = on_reset_subtitles
        self._on_preview_voice = on_preview_voice
        self._on_setup_speed_bridge = on_setup_speed_bridge
        self._on_run_doctor = on_run_doctor
        self._on_preload_models = on_preload_models

        self._updating_combos = False
        self._allow_close = False
        self._direction: TranslationDirection = "en_to_es"
        self._saved_es_voice = "es_ES-davefx-medium"
        self._saved_en_voice = "en_US-ryan-high"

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
        subtitle = QLabel("Real-time offline voice dubbing for your headset.")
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

        # Two clean tabs: 1) Start  2) Config & Doctor
        self.tabs = QTabWidget()
        self.tabs.setObjectName("MainTabs")
        self.start_tab = QWidget()
        self.config_tab = QWidget()
        self._build_start_tab()
        self._build_config_tab()
        self.tabs.addTab(self.start_tab, "Start")
        self.tabs.addTab(self.config_tab, "Config && Doctor")
        root.addWidget(self.tabs, 1)

        # Footer Row with Printed Version (`version: yyyy.mmdd.hhss`) + Quit
        footer = QHBoxLayout()
        self.version_label = QLabel(f"version: {APP_VERSION}")
        self.version_label.setObjectName("VersionLabel")
        tray_note = QLabel("  •  Minimizes to system tray on close")
        tray_note.setObjectName("DetailLabel")
        quit_btn = self._make_secondary_button("Quit App", self._on_quit)
        footer.addWidget(self.version_label)
        footer.addWidget(tray_note)
        footer.addStretch()
        footer.addWidget(quit_btn)
        root.addLayout(footer)

    def _build_start_tab(self) -> None:
        layout = QVBoxLayout(self.start_tab)
        layout.setContentsMargins(6, 12, 6, 8)
        layout.setSpacing(10)

        # 1. Language Direction Card (EN -> ES  /  ES -> EN)
        dir_card = QFrame()
        dir_card.setObjectName("Card")
        dir_layout = QVBoxLayout(dir_card)
        dir_layout.setContentsMargins(12, 10, 12, 10)
        dir_layout.setSpacing(8)

        dir_hdr = QLabel("Translation Direction")
        dir_hdr.setObjectName("SectionHeader")
        dir_layout.addWidget(dir_hdr)

        dir_btns = QHBoxLayout()
        dir_btns.setSpacing(8)
        self.dir_en_es_btn = QPushButton("English  →  Spanish")
        self.dir_en_es_btn.setCheckable(True)
        self.dir_en_es_btn.setChecked(True)
        self.dir_en_es_btn.setFixedHeight(34)
        self.dir_en_es_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dir_en_es_btn.setObjectName("DirectionButton")
        self.dir_en_es_btn.clicked.connect(lambda: self._on_direction_clicked("en_to_es"))

        self.dir_es_en_btn = QPushButton("Spanish  →  English")
        self.dir_es_en_btn.setCheckable(True)
        self.dir_es_en_btn.setChecked(False)
        self.dir_es_en_btn.setFixedHeight(34)
        self.dir_es_en_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dir_es_en_btn.setObjectName("DirectionButton")
        self.dir_es_en_btn.clicked.connect(lambda: self._on_direction_clicked("es_to_en"))

        dir_btns.addWidget(self.dir_en_es_btn, 1)
        dir_btns.addWidget(self.dir_es_en_btn, 1)
        dir_layout.addLayout(dir_btns)
        layout.addWidget(dir_card)

        # 2. Headset & Voice Card (Simple, non-technical)
        setup_card = QFrame()
        setup_card.setObjectName("Card")
        sc_layout = QVBoxLayout(setup_card)
        sc_layout.setContentsMargins(12, 10, 12, 10)
        sc_layout.setSpacing(8)

        hs_row = QHBoxLayout()
        hs_row.setSpacing(8)
        hs_lbl = QLabel("Headset:")
        hs_lbl.setObjectName("FieldLabel")
        hs_lbl.setFixedWidth(64)
        self.headset_combo = QComboBox()
        self.headset_combo.setMinimumHeight(30)
        self.headset_combo.currentIndexChanged.connect(self._emit_selection_changed)
        self.refresh_btn = self._make_secondary_button("Refresh", self._on_refresh)
        hs_row.addWidget(hs_lbl)
        hs_row.addWidget(self.headset_combo, 1)
        hs_row.addWidget(self.refresh_btn)
        sc_layout.addLayout(hs_row)

        voice_row = QHBoxLayout()
        voice_row.setSpacing(8)
        voice_lbl = QLabel("Voice:")
        voice_lbl.setObjectName("FieldLabel")
        voice_lbl.setFixedWidth(64)
        self.voice_combo = QComboBox()
        self.voice_combo.setMinimumHeight(30)
        self.voice_combo.currentIndexChanged.connect(self._on_voice_combo_changed)
        self.preview_voice_btn = self._make_secondary_button(
            "Test Voice",
            self._handle_preview_voice,
        )
        voice_row.addWidget(voice_lbl)
        voice_row.addWidget(self.voice_combo, 1)
        voice_row.addWidget(self.preview_voice_btn)
        sc_layout.addLayout(voice_row)
        layout.addWidget(setup_card)

        # 3. Quick Options Card (YouTube Sync + On-Screen Subtitles)
        opt_card = QFrame()
        opt_card.setObjectName("Card")
        opt_layout = QVBoxLayout(opt_card)
        opt_layout.setContentsMargins(12, 10, 12, 10)
        opt_layout.setSpacing(8)

        yt_top = QHBoxLayout()
        yt_top.setSpacing(8)
        self.youtube_prebuffer_checkbox = QCheckBox("YouTube Sync Mode (recommended)")
        self.youtube_prebuffer_checkbox.setObjectName("ModeSwitch")
        self.youtube_prebuffer_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.youtube_prebuffer_checkbox.toggled.connect(self._on_youtube_mode_toggled)
        self.setup_bridge_btn = self._make_secondary_button(
            "Connect Browser",
            self._handle_setup_speed_bridge,
        )
        yt_top.addWidget(self.youtube_prebuffer_checkbox, 1)
        yt_top.addWidget(self.setup_bridge_btn)
        opt_layout.addLayout(yt_top)

        self.bridge_status_label = QLabel(
            "○ Browser Sync Off — click 'Connect Browser' once for smooth video pacing"
        )
        self.bridge_status_label.setObjectName("BridgePendingLabel")
        self.bridge_status_label.setWordWrap(True)
        opt_layout.addWidget(self.bridge_status_label)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(8)
        self.floating_subtitles_checkbox = QCheckBox("Show Subtitles on Screen")
        self.floating_subtitles_checkbox.setObjectName("ModeSwitch")
        self.floating_subtitles_checkbox.setChecked(True)
        self.floating_subtitles_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.floating_subtitles_checkbox.toggled.connect(self._emit_selection_changed)
        self.reset_subtitles_btn = self._make_secondary_button(
            "Center / Show",
            self._handle_reset_subtitles,
        )
        sub_row.addWidget(self.floating_subtitles_checkbox, 1)
        sub_row.addWidget(self.reset_subtitles_btn)
        opt_layout.addLayout(sub_row)
        layout.addWidget(opt_card)

        # 4. Giant Primary Action Button
        self.toggle_btn = QPushButton("▶  START TRANSLATION (EN → ES)")
        self.toggle_btn.setObjectName("PrimaryStartButton")
        self.toggle_btn.setFixedHeight(48)
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self._on_toggle)
        layout.addWidget(self.toggle_btn)

        # 5. Fixed-Height Live Status & Preview Card (never resizes or crushes buttons!)
        monitor_card = QFrame()
        monitor_card.setObjectName("Card")
        monitor_card.setFixedHeight(84)
        mc_layout = QVBoxLayout(monitor_card)
        mc_layout.setContentsMargins(12, 8, 12, 8)
        mc_layout.setSpacing(3)

        self.status_label = QLabel("Ready — choose your headset and press Start")
        self.status_label.setObjectName("StatusLabel")
        self.en_preview_label = QLabel("EN: (waiting for audio...)")
        self.en_preview_label.setObjectName("TranscriptEnLabel")
        self.en_preview_label.setWordWrap(False)
        self.es_preview_label = QLabel("ES: (translated voice plays directly in your headset)")
        self.es_preview_label.setObjectName("TranscriptEsLabel")
        self.es_preview_label.setWordWrap(False)

        mc_layout.addWidget(self.status_label)
        mc_layout.addWidget(self.en_preview_label)
        mc_layout.addWidget(self.es_preview_label)
        layout.addWidget(monitor_card)

    def _build_config_tab(self) -> None:
        layout = QVBoxLayout(self.config_tab)
        layout.setContentsMargins(6, 12, 6, 8)
        layout.setSpacing(10)

        # 1. Interactive System Doctor Card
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

        # Row 1: Headset
        r1 = QHBoxLayout()
        self.doctor_headset_status = QLabel("• Headset: Checking...")
        self.doctor_headset_status.setObjectName("DoctorLabel")
        doc_refresh_btn = self._make_secondary_button("Refresh", self._on_refresh)
        r1.addWidget(self.doctor_headset_status, 1)
        r1.addWidget(doc_refresh_btn)
        doc_layout.addLayout(r1)

        # Row 2: Silent Audio Cable (VB-Cable / BlackHole)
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

        # Row 3: Browser Extension
        r3 = QHBoxLayout()
        self.doctor_bridge_status = QLabel("• Browser Speed Extension: Checking...")
        self.doctor_bridge_status.setObjectName("DoctorLabel")
        doc_bridge_btn = self._make_secondary_button(
            "Setup Extension",
            self._handle_setup_speed_bridge,
        )
        r3.addWidget(self.doctor_bridge_status, 1)
        r3.addWidget(doc_bridge_btn)
        doc_layout.addLayout(r3)

        # Row 4: Local Offline AI & Voices
        r4 = QHBoxLayout()
        self.doctor_models_status = QLabel("• Local Offline AI & Voices: Checking...")
        self.doctor_models_status.setObjectName("DoctorLabel")
        self.preload_models_btn = self._make_secondary_button(
            "Verify / Download",
            self._handle_preload_models,
        )
        r4.addWidget(self.doctor_models_status, 1)
        r4.addWidget(self.preload_models_btn)
        doc_layout.addLayout(r4)
        layout.addWidget(doc_card)

        # 2. Advanced Settings Card
        adv_card = QFrame()
        adv_card.setObjectName("Card")
        adv_layout = QVBoxLayout(adv_card)
        adv_layout.setContentsMargins(12, 10, 12, 10)
        adv_layout.setSpacing(8)

        adv_hdr = QLabel("Advanced Audio & AI Settings")
        adv_hdr.setObjectName("SectionHeader")
        adv_layout.addWidget(adv_hdr)

        sink_row = QHBoxLayout()
        sink_row.setSpacing(8)
        sink_lbl = QLabel("Mute Bridge:")
        sink_lbl.setObjectName("DetailLabel")
        sink_lbl.setFixedWidth(82)
        self.sink_combo = QComboBox()
        self.sink_combo.setMinimumHeight(28)
        self.sink_combo.currentIndexChanged.connect(self._emit_selection_changed)
        sink_row.addWidget(sink_lbl)
        sink_row.addWidget(self.sink_combo, 1)
        adv_layout.addLayout(sink_row)

        self.sink_hint_label = QLabel("Dedicated silent virtual cable ready.")
        self.sink_hint_label.setObjectName("DetailLabel")
        self.sink_hint_label.setWordWrap(True)
        adv_layout.addWidget(self.sink_hint_label)

        yt_url_row = QHBoxLayout()
        yt_url_row.setSpacing(8)
        yt_lbl = QLabel("YouTube URL:")
        yt_lbl.setObjectName("DetailLabel")
        yt_lbl.setFixedWidth(82)
        self.youtube_url_input = QLineEdit()
        self.youtube_url_input.setMinimumHeight(28)
        self.youtube_url_input.setPlaceholderText("Auto-detected from active tab (optional override)")
        self.youtube_url_input.editingFinished.connect(self._emit_selection_changed)
        self.paste_yt_btn = self._make_secondary_button(
            "Paste URL",
            self._paste_youtube_from_clipboard,
        )
        yt_url_row.addWidget(yt_lbl)
        yt_url_row.addWidget(self.youtube_url_input, 1)
        yt_url_row.addWidget(self.paste_yt_btn)
        adv_layout.addLayout(yt_url_row)

        ai_row = QHBoxLayout()
        ai_row.setSpacing(8)
        asr_lbl = QLabel("Speech AI:")
        asr_lbl.setObjectName("DetailLabel")
        self.whisper_combo = QComboBox()
        self.whisper_combo.setMinimumHeight(28)
        for m in AVAILABLE_WHISPER_MODELS:
            self.whisper_combo.addItem(m, m)
        self.whisper_combo.currentIndexChanged.connect(self._emit_selection_changed)

        mt_lbl = QLabel("Translator:")
        mt_lbl.setObjectName("DetailLabel")
        self.translator_combo = QComboBox()
        self.translator_combo.setMinimumHeight(28)
        for t_id in AVAILABLE_TRANSLATION_MODELS:
            self.translator_combo.addItem(TRANSLATION_MODEL_LABELS.get(t_id, t_id), t_id)
        self.translator_combo.currentIndexChanged.connect(self._emit_selection_changed)

        ai_row.addWidget(asr_lbl)
        ai_row.addWidget(self.whisper_combo, 1)
        ai_row.addWidget(mt_lbl)
        ai_row.addWidget(self.translator_combo, 2)
        adv_layout.addLayout(ai_row)

        self.auto_pause_checkbox = QCheckBox(
            "Auto-Pause Video (Live Audio Mode when YouTube captions are off)"
        )
        self.auto_pause_checkbox.setObjectName("ModeSwitch")
        self.auto_pause_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto_pause_checkbox.toggled.connect(self._emit_selection_changed)
        adv_layout.addWidget(self.auto_pause_checkbox)

        self.headset_detail_label = QLabel("Speakers: —  •  Mic: —")
        self.headset_detail_label.setObjectName("DetailLabel")
        self.headset_detail_label.setWordWrap(True)
        adv_layout.addWidget(self.headset_detail_label)
        layout.addWidget(adv_card)
        layout.addStretch()

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background-color: #0B1120;
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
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
                font-family: 'Consolas', 'SF Mono', monospace;
                font-size: 11.5px;
                font-weight: 600;
            }
            QTabWidget::pane {
                border: 1px solid #243247;
                border-radius: 10px;
                background-color: #0F172A;
                top: -1px;
            }
            QTabBar::tab {
                background-color: #151F32;
                color: #94A3B8;
                border: 1px solid #243247;
                border-bottom: none;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                padding: 7px 20px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background-color: #0F172A;
                color: #34D399;
                border-color: #334155;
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
                color: #FBBF24;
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
            #BridgeConnectedLabel {
                color: #34D399;
                font-weight: 600;
                font-size: 12px;
                background: transparent;
            }
            #BridgeStandbyLabel {
                color: #38BDF8;
                font-weight: 600;
                font-size: 12px;
                background: transparent;
            }
            #BridgePendingLabel {
                color: #FBBF24;
                font-size: 12px;
                background: transparent;
            }
            #DirectionButton {
                background-color: #0B1120;
                color: #94A3B8;
                border: 1px solid #334155;
                border-radius: 7px;
                font-weight: 600;
                font-size: 13px;
            }
            #DirectionButton:checked {
                background-color: #064E3B;
                color: #34D399;
                border: 1px solid #10B981;
                font-weight: 700;
            }
            QComboBox, QLineEdit {
                background-color: #0B1120;
                border: 1px solid #3E506B;
                border-radius: 6px;
                padding: 4px 10px;
                min-height: 22px;
                color: #F8FAFC;
            }
            #PrimaryStartButton {
                background-color: #10B981;
                color: #052E16;
                font-weight: 800;
                font-size: 14px;
                border-radius: 9px;
                border: none;
            }
            #PrimaryStartButton:hover {
                background-color: #34D399;
            }
            #PrimaryStopButton {
                background-color: #EF4444;
                color: #FFFFFF;
                font-weight: 800;
                font-size: 14px;
                border-radius: 9px;
                border: none;
            }
            #PrimaryStopButton:hover {
                background-color: #F87171;
            }
            #PrimaryPreparingButton {
                background-color: #F59E0B;
                color: #1E293B;
                font-weight: 800;
                font-size: 14px;
                border-radius: 9px;
                border: none;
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
            #ModeSwitch {
                font-weight: 600;
                color: #F8FAFC;
                spacing: 8px;
                background: transparent;
            }
            QCheckBox::indicator {
                width: 34px;
                height: 18px;
                border-radius: 9px;
                border: 1px solid #475569;
                background-color: #0B1120;
            }
            QCheckBox::indicator:checked {
                background-color: #10B981;
                border: 1px solid #059669;
            }
            """
        )

    def _populate_voices_for_direction(self, target_voice_id: str | None = None) -> None:
        target_lang = "en" if self._direction == "es_to_en" else "es"
        voices = get_voices_for_language(target_lang)
        desired_id = target_voice_id or (
            self._saved_en_voice if target_lang == "en" else self._saved_es_voice
        )
        prev_guard = self._updating_combos
        self._updating_combos = True
        try:
            self.voice_combo.clear()
            for vp in voices:
                self.voice_combo.addItem(vp.display_label, vp.voice_id)
            idx = self.voice_combo.findData(desired_id)
            if idx >= 0:
                self.voice_combo.setCurrentIndex(idx)
            elif self.voice_combo.count() > 0:
                self.voice_combo.setCurrentIndex(0)
        finally:
            self._updating_combos = prev_guard

    def _on_direction_clicked(self, direction: TranslationDirection) -> None:
        self.set_direction(direction)
        self._emit_selection_changed()

    def set_direction(self, direction: TranslationDirection) -> None:
        self._direction = "es_to_en" if direction == "es_to_en" else "en_to_es"
        self.dir_en_es_btn.setChecked(self._direction == "en_to_es")
        self.dir_es_en_btn.setChecked(self._direction == "es_to_en")
        self._populate_voices_for_direction()

    def selected_direction(self) -> TranslationDirection:
        return self._direction

    def _on_voice_combo_changed(self) -> None:
        if self._updating_combos:
            return
        vid = str(self.voice_combo.currentData() or "")
        if vid:
            if self._direction == "es_to_en":
                self._saved_en_voice = vid
            else:
                self._saved_es_voice = vid
        self._emit_selection_changed()

    def populate_devices(
        self,
        profiles: list[HeadsetProfile],
        sinks: list[CaptureSink],
        config: AppConfig,
    ) -> None:
        self._updating_combos = True
        try:
            self._saved_es_voice = config.spanish_voice or "es_ES-davefx-medium"
            self._saved_en_voice = config.english_voice or "en_US-ryan-high"
            self._direction = "es_to_en" if config.direction == "es_to_en" else "en_to_es"
            self.dir_en_es_btn.setChecked(self._direction == "en_to_es")
            self.dir_es_en_btn.setChecked(self._direction == "es_to_en")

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

            self.sink_combo.clear()
            selected_s_idx = 0
            matched_sink_by_name = False
            for idx, sink in enumerate(sinks):
                self.sink_combo.addItem(sink.display_label, sink)
                if config.sink_output_name and sink.sink_output_name == config.sink_output_name:
                    selected_s_idx = idx
                    matched_sink_by_name = True
                elif not matched_sink_by_name and sink.sink_output_id == config.sink_output_id:
                    selected_s_idx = idx
            if sinks:
                self.sink_combo.setCurrentIndex(selected_s_idx)

            w_idx = self.whisper_combo.findData(config.whisper_model)
            if w_idx >= 0:
                self.whisper_combo.setCurrentIndex(w_idx)

            t_idx = self.translator_combo.findData(config.translation_model)
            if t_idx >= 0:
                self.translator_combo.setCurrentIndex(t_idx)

            self._populate_voices_for_direction()

            self.auto_pause_checkbox.setChecked(bool(config.auto_pause_media))
            self.youtube_prebuffer_checkbox.setChecked(bool(config.youtube_prebuffer_mode))
            self.youtube_url_input.setText(config.last_youtube_url or "")
            self.floating_subtitles_checkbox.setChecked(bool(config.show_floating_subtitles))
            self._sync_youtube_controls_visibility()

            self._refresh_detail_labels()
        finally:
            self._updating_combos = False

    def selected_headset(self) -> HeadsetProfile | None:
        data = self.headset_combo.currentData()
        return data if isinstance(data, HeadsetProfile) else None

    def selected_sink(self) -> CaptureSink | None:
        data = self.sink_combo.currentData()
        return data if isinstance(data, CaptureSink) else None

    def selected_whisper_model(self) -> str:
        return str(self.whisper_combo.currentData() or "distil-medium.en")

    def selected_translation_model(self) -> str:
        return str(self.translator_combo.currentData() or "nllb-600m")

    def selected_active_voice(self) -> str:
        fallback = "en_US-ryan-high" if self._direction == "es_to_en" else "es_ES-davefx-medium"
        return str(self.voice_combo.currentData() or fallback)

    def selected_spanish_voice(self) -> str:
        if self._direction == "en_to_es":
            return self.selected_active_voice()
        return self._saved_es_voice

    def selected_english_voice(self) -> str:
        if self._direction == "es_to_en":
            return self.selected_active_voice()
        return self._saved_en_voice

    def selected_auto_pause_media(self) -> bool:
        return bool(self.auto_pause_checkbox.isChecked())

    def set_auto_pause_checked(self, enabled: bool) -> None:
        self._updating_combos = True
        try:
            self.auto_pause_checkbox.setChecked(bool(enabled))
        finally:
            self._updating_combos = False

    def selected_youtube_prebuffer_mode(self) -> bool:
        return bool(self.youtube_prebuffer_checkbox.isChecked())

    def set_youtube_prebuffer_checked(self, enabled: bool) -> None:
        self._updating_combos = True
        try:
            self.youtube_prebuffer_checkbox.setChecked(bool(enabled))
            self._sync_youtube_controls_visibility()
        finally:
            self._updating_combos = False

    def youtube_url_text(self) -> str:
        return self.youtube_url_input.text().strip()

    def set_youtube_url_text(self, url: str) -> None:
        self._updating_combos = True
        try:
            self.youtube_url_input.setText(url.strip())
        finally:
            self._updating_combos = False

    def _on_youtube_mode_toggled(self, _checked: bool) -> None:
        self._sync_youtube_controls_visibility()
        self._emit_selection_changed()

    def _sync_youtube_controls_visibility(self) -> None:
        yt_on = self.youtube_prebuffer_checkbox.isChecked()
        self.bridge_status_label.setVisible(yt_on)
        self.setup_bridge_btn.setVisible(yt_on)
        self.adjustSize()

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
            (self.doctor_headset_status, headset_ok, f"Headset: {headset_msg}"),
            (self.doctor_cable_status, cable_ok, f"Silent Audio Bridge: {cable_msg}"),
            (self.doctor_bridge_status, bridge_ok, f"Browser Extension: {bridge_msg}"),
            (self.doctor_models_status, models_ok, f"Offline AI & Voices: {models_msg}"),
        ]
        warn_count = 0
        for lbl, ok, text in items:
            if not ok:
                warn_count += 1
            prefix = "✓" if ok else "!"
            lbl.setText(f"{prefix}  {text}")
            lbl.setObjectName("DoctorOk" if ok else "DoctorWarn")
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)

        ts_suffix = f" (checked at {checked_at})" if checked_at else ""
        if warn_count == 0:
            self.doctor_summary_label.setText(f"✓ All systems ready{ts_suffix}")
            self.doctor_summary_label.setObjectName("DoctorOk")
        else:
            self.doctor_summary_label.setText(
                f"! {warn_count} item(s) need attention{ts_suffix}"
            )
            self.doctor_summary_label.setObjectName("DoctorWarn")
        self.doctor_summary_label.style().unpolish(self.doctor_summary_label)
        self.doctor_summary_label.style().polish(self.doctor_summary_label)

    def set_speed_bridge_status(
        self,
        connected: bool,
        current_rate: float = 1.0,
        controlling: bool = False,
    ) -> None:
        pct = int(round(current_rate * 100))
        if connected and controlling:
            self.bridge_status_label.setText(
                f"● Browser Synced — Video {pct}% • Natural Voice Active"
            )
            self.bridge_status_label.setObjectName("BridgeConnectedLabel")
            self.header_bridge_pill.setText(f"● Video: {pct}%")
            self.header_bridge_pill.setObjectName("HeaderPillActive")
            self.setup_bridge_btn.setText("Bridge Status")
        elif connected:
            self.bridge_status_label.setText(
                f"● Browser Synced & Ready ({pct}% speed) — instant pause & seek active"
            )
            self.bridge_status_label.setObjectName("BridgeStandbyLabel")
            self.header_bridge_pill.setText("● Browser Ready")
            self.header_bridge_pill.setObjectName("HeaderPillReady")
            self.setup_bridge_btn.setText("Bridge Status")
        else:
            self.bridge_status_label.setText(
                "○ Browser Sync Off — click 'Connect Browser' once for smooth video pacing"
            )
            self.bridge_status_label.setObjectName("BridgePendingLabel")
            self.header_bridge_pill.setText("○ Browser Sync: Off")
            self.header_bridge_pill.setObjectName("HeaderPillPending")
            self.setup_bridge_btn.setText("Connect Browser")

        for w in (self.bridge_status_label, self.header_bridge_pill):
            w.style().unpolish(w)
            w.style().polish(w)

    def _paste_youtube_from_clipboard(self) -> None:
        clip = QGuiApplication.clipboard()
        if clip is not None:
            text = clip.text().strip()
            if text:
                self.youtube_url_input.setText(text)
                self._emit_selection_changed()

    def select_voice_silently(self, voice_id: str) -> None:
        """Programmatically select a voice in the dropdown (e.g. auto-gender) without manual trigger."""
        self._updating_combos = True
        try:
            idx = self.voice_combo.findData(voice_id)
            if idx >= 0:
                self.voice_combo.setCurrentIndex(idx)
                if self._direction == "es_to_en":
                    self._saved_en_voice = voice_id
                else:
                    self._saved_es_voice = voice_id
        finally:
            self._updating_combos = False

    def selected_floating_subtitles(self) -> bool:
        return bool(self.floating_subtitles_checkbox.isChecked())

    def set_floating_subtitles_checked(self, enabled: bool) -> None:
        self._updating_combos = True
        try:
            self.floating_subtitles_checkbox.setChecked(bool(enabled))
        finally:
            self._updating_combos = False

    def _handle_reset_subtitles(self) -> None:
        if self._on_reset_subtitles is not None:
            self._on_reset_subtitles()

    def _handle_preview_voice(self) -> None:
        if self._on_preview_voice is not None:
            self._on_preview_voice(self.selected_active_voice())

    def _handle_setup_speed_bridge(self) -> None:
        if self._on_setup_speed_bridge is not None:
            self._on_setup_speed_bridge()

    def _handle_run_doctor(self) -> None:
        if self._on_run_doctor is not None:
            self._on_run_doctor()

    def _handle_preload_models(self) -> None:
        if self._on_preload_models is not None:
            self._on_preload_models()

    def update_status(self, status: SessionStatus, message: str | None = None) -> None:
        controls_enabled = status in (SessionStatus.IDLE, SessionStatus.ERROR)
        yt_on = self.youtube_prebuffer_checkbox.isChecked()
        dir_tag = "ES → EN" if self._direction == "es_to_en" else "EN → ES"

        self.dir_en_es_btn.setEnabled(controls_enabled)
        self.dir_es_en_btn.setEnabled(controls_enabled)
        self.headset_combo.setEnabled(controls_enabled)
        self.sink_combo.setEnabled(controls_enabled)
        self.whisper_combo.setEnabled(controls_enabled and not yt_on)
        self.translator_combo.setEnabled(controls_enabled)
        # Keep voice selector LIVE even while ACTIVE (red STOP button)!
        self.voice_combo.setEnabled(status != SessionStatus.PREPARING)
        self.preview_voice_btn.setEnabled(controls_enabled)
        self.refresh_btn.setEnabled(controls_enabled)
        self.youtube_prebuffer_checkbox.setEnabled(controls_enabled)
        self.youtube_url_input.setEnabled(controls_enabled)
        self.paste_yt_btn.setEnabled(controls_enabled)
        self.setup_bridge_btn.setEnabled(True)
        self.auto_pause_checkbox.setEnabled(status != SessionStatus.PREPARING)
        self.floating_subtitles_checkbox.setEnabled(True)

        if status == SessionStatus.ACTIVE:
            self.toggle_btn.setEnabled(True)
            self.toggle_btn.setText("■  STOP && RESTORE ORIGINAL AUDIO")
            self.toggle_btn.setObjectName("PrimaryStopButton")
        elif status == SessionStatus.PREPARING:
            self.toggle_btn.setEnabled(False)
            self.toggle_btn.setText(
                "PREPARING YOUTUBE SYNC..." if yt_on else "PREPARING LOCAL AUDIO..."
            )
            self.toggle_btn.setObjectName("PrimaryPreparingButton")
        else:
            self.toggle_btn.setEnabled(True)
            self.toggle_btn.setText(
                f"▶  START YOUTUBE DUBBING ({dir_tag})"
                if yt_on
                else f"▶  START LIVE TRANSLATION ({dir_tag})"
            )
            self.toggle_btn.setObjectName("PrimaryStartButton")

        self.toggle_btn.style().unpolish(self.toggle_btn)
        self.toggle_btn.style().polish(self.toggle_btn)

        if message:
            self.status_label.setText(message)
        else:
            self.status_label.setText(f"Status: {status.value.capitalize()}")

    def update_translation_preview(self, event: TranslationEvent) -> None:
        src_tag = "ES" if self._direction == "es_to_en" else "EN"
        tgt_tag = "EN" if self._direction == "es_to_en" else "ES"
        self.en_preview_label.setText(_clamp_preview_line(src_tag, event.source_text))
        self.es_preview_label.setText(_clamp_preview_line(tgt_tag, event.translated_text))
        self.status_label.setText(f"Translating live ({src_tag} → {tgt_tag})")

    def _refresh_detail_labels(self) -> None:
        profile = self.selected_headset()
        if profile is None:
            self.headset_detail_label.setText("No physical headset detected.")
        else:
            mic_text = profile.mic_device_name if profile.mic_device_name else "Output only"
            self.headset_detail_label.setText(
                f"Output: {profile.output_device_name}  •  Mic: {mic_text}"
            )

        sink = self.selected_sink()
        if sink is None:
            self.sink_hint_label.setText(
                "No silent bridge detected — click 'Install Driver' in System Doctor above."
            )
        elif sink.mode == "virtual_cable":
            self.sink_hint_label.setText(
                f"Silent virtual cable ready ({sink.capture_input_name})."
            )
        else:
            self.sink_hint_label.setText(
                f"Secondary silent sink ({sink.capture_input_name})."
            )
        self.adjustSize()

    def _emit_selection_changed(self) -> None:
        if self._updating_combos:
            return
        self._refresh_detail_labels()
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
