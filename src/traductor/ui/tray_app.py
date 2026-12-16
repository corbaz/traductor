"""System Tray (Windows) and Menu Bar (macOS) application controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import threading
import time
import webbrowser

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from traductor._version import APP_VERSION
from traductor.adapters.audio.device_catalog import SystemAudioDeviceCatalog
from traductor.adapters.audio.media_transport import create_media_transport
from traductor.adapters.audio.router_factory import (
    create_os_audio_router,
    install_virtual_audio_driver,
)
from traductor.adapters.audio.streams import (
    DirectHeadsetPlaybackStream,
    UnifiedAudioCaptureStream,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.audio_track_transcriber import YoutubeAudioTrackTranscriber
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.transcript_fetcher import (
    YoutubeTranscriptFetcher,
    extract_youtube_video_id,
)
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.headset_matcher import (
    detect_newly_connected_profile,
    discover_capture_sinks,
    match_headset_profiles,
)
from traductor.application.model_manager import (
    LocalModelManager,
    get_voices_for_language,
    pick_voice_for_gender,
    resolve_voice_profile,
)
from traductor.application.session_orchestrator import LiveTranslationOrchestrator
from traductor.application.youtube_prebuffer_orchestrator import (
    YoutubePreBufferOrchestrator,
)
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    SessionStatus,
    TranslationEvent,
)
from traductor.ui.control_panel import ControlPanelWindow
from traductor.ui.floating_subtitles import FloatingSubtitleOverlay
from traductor.ui.icons import build_app_icon, build_tray_icon


def _is_youtube_caption_unavailable_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "429",
            "too many requests",
            "ipblocked",
            "requestblocked",
            "subtitles",
            "captions",
            "no youtube url",
            "no readable subtitle",
            "could not locate youtube",
            "audio track",
            "ffmpeg",
        )
    )


def run_with_youtube_caption_fallback(
    start_youtube: Callable[[], None],
    stop_youtube: Callable[[], None],
    start_live_whisper: Callable[[], None],
    on_info: Callable[[str], None] | None = None,
) -> bool:
    """Start YouTube Pre-Buffer mode; if YouTube captions are blocked/missing, switch seamlessly to offline Whisper."""
    try:
        start_youtube()
        return False
    except Exception as exc:
        if not _is_youtube_caption_unavailable_error(exc):
            raise
        try:
            stop_youtube()
        except Exception:
            pass
        if on_info is not None:
            on_info(
                "YouTube captions unavailable/rate-limited — running 100% offline Live Audio Mode (Whisper)..."
            )
        start_live_whisper()
        return True


class _UiBridge(QObject):
    status_changed = Signal(object)
    translation_ready = Signal(object)
    info_message = Signal(str)
    error_message = Signal(str)
    detected_youtube_source = Signal(str)
    driver_install_done = Signal(bool, str)
    shutdown_requested = Signal()
    speaker_gender_detected = Signal(str)
    hud_command = Signal(str, str)


class TraductorTrayApp:
    """Owns the toolbar tray icon, headset menus, and live translation lifecycle."""

    def __init__(self, app: QApplication, show_panel_on_start: bool = True) -> None:
        self._app = app
        self._app.setQuitOnLastWindowClosed(False)

        self._bridge = _UiBridge()
        self._bridge.status_changed.connect(self._on_status_changed_ui)
        self._bridge.translation_ready.connect(self._on_translation_ui)
        self._bridge.info_message.connect(self._on_info_ui)
        self._bridge.error_message.connect(self._on_error_ui)
        self._bridge.detected_youtube_source.connect(self._on_detected_youtube_source_ui)
        self._bridge.driver_install_done.connect(self._on_driver_install_done_ui)
        self._bridge.shutdown_requested.connect(self.quit_application)
        self._bridge.speaker_gender_detected.connect(self._on_speaker_gender_detected_ui)
        self._bridge.hud_command.connect(self._on_hud_command_ui)

        self._config_store = JsonConfigStore()
        self._catalog = SystemAudioDeviceCatalog()
        self._router = create_os_audio_router()
        self._route_guard = AudioRouteGuard(router=self._router, config_store=self._config_store)
        self._route_guard.recover_if_needed()

        self._model_manager = LocalModelManager()
        self._capture_stream = UnifiedAudioCaptureStream()
        self._playback_stream = DirectHeadsetPlaybackStream()
        self._media_transport = create_media_transport()

        self._config: AppConfig = self._config_store.load_config()
        self._profiles: list[HeadsetProfile] = []
        self._sinks: list[CaptureSink] = []
        self._preview_busy = False

        self._orchestrator = LiveTranslationOrchestrator(
            route_guard=self._route_guard,
            capture_stream=self._capture_stream,
            playback_stream=self._playback_stream,
            vad_factory=self._model_manager.create_vad,
            asr_provider=lambda: self._model_manager.get_asr(
                self._config.whisper_model,
                source_lang="es" if self._config.direction == "es_to_en" else "en",
            ),
            mt_provider=lambda: self._model_manager.get_mt(self._config.translation_model),
            tts_provider=lambda: self._model_manager.get_tts(self._active_voice_id()),
            media_transport=self._media_transport,
            on_status=self._bridge.status_changed.emit,
            on_translation=self._bridge.translation_ready.emit,
            on_error=self._bridge.error_message.emit,
            on_info=self._bridge.info_message.emit,
            on_speaker_gender_detected=self._bridge.speaker_gender_detected.emit,
        )

        self._yt_fetcher = YoutubeTranscriptFetcher()
        self._yt_audio_transcriber = YoutubeAudioTrackTranscriber()
        self._speed_bridge = YoutubeSpeedBridgeServer(
            on_shutdown_requested=self._bridge.shutdown_requested.emit,
        )
        self._speed_bridge.set_gender_switch_listener(
            self._bridge.speaker_gender_detected.emit,
        )
        self._speed_bridge.set_hud_command_listener(
            self._bridge.hud_command.emit,
        )
        self._speed_bridge.start()
        self._yt_orchestrator = YoutubePreBufferOrchestrator(
            route_guard=self._route_guard,
            playback_stream=self._playback_stream,
            media_transport=self._media_transport,
            transcript_fetcher=self._yt_fetcher,
            mt_provider=lambda: self._model_manager.get_mt(self._config.translation_model),
            tts_provider=lambda: self._model_manager.get_tts(self._active_voice_id()),
            speed_bridge=self._speed_bridge,
            audio_transcriber=self._yt_audio_transcriber,
            asr_provider=lambda: self._model_manager.get_asr(
                self._config.whisper_model,
                source_lang="es" if self._config.direction == "es_to_en" else "en",
            ),
            initial_buffer_seconds=12.0,
            lookahead_buffer_seconds=45.0,
            on_status=self._bridge.status_changed.emit,
            on_translation=self._bridge.translation_ready.emit,
            on_error=self._bridge.error_message.emit,
            on_info=self._bridge.info_message.emit,
            on_detected_source=self._bridge.detected_youtube_source.emit,
        )

        self._window = ControlPanelWindow(
            on_toggle_translation=self.toggle_translation,
            on_refresh_devices=lambda: self.refresh_devices(force_rescan=True),
            on_install_virtual_cable=self._start_virtual_cable_install,
            on_selection_changed=self._sync_selection_from_window,
            on_quit_app=self.quit_application,
            on_reset_subtitles=self._center_and_preview_subtitles,
            on_preview_voice=self._preview_selected_voice,
            on_setup_speed_bridge=self._show_speed_bridge_setup,
            on_run_doctor=self._run_doctor_clicked,
            on_preload_models=self._start_preload_models,
        )
        self._window.setWindowIcon(build_app_icon())

        self._subtitle_overlay = FloatingSubtitleOverlay(
            on_position_changed=self._on_subtitle_position_changed,
            on_user_hide=self._on_subtitle_hidden_by_user,
        )
        self._subtitle_overlay.place_on_screen(
            self._config.subtitle_pos_x,
            self._config.subtitle_pos_y,
        )

        self._tray = QSystemTrayIcon(build_tray_icon(SessionStatus.IDLE), self._app)
        self._tray.setToolTip("Traductor — Headset Live Audio (EN → ES)")
        self._tray_menu = QMenu()
        self._toggle_action = QAction("Start Live Translation (EN → ES)", self._tray_menu)
        self._toggle_action.triggered.connect(self.toggle_translation)
        self._subtitles_action = QAction("Floating On-Screen Subtitles", self._tray_menu)
        self._subtitles_action.setCheckable(True)
        self._subtitles_action.setChecked(self._config.show_floating_subtitles)
        self._subtitles_action.triggered.connect(self._on_tray_subtitles_toggled)
        self._yt_prebuffer_action = QAction("YouTube .SRT 20s Pre-Buffer Mode", self._tray_menu)
        self._yt_prebuffer_action.setCheckable(True)
        self._yt_prebuffer_action.setChecked(self._config.youtube_prebuffer_mode)
        self._yt_prebuffer_action.triggered.connect(self._on_tray_yt_prebuffer_toggled)
        self._auto_pause_action = QAction("Auto-Pause Video (Live Audio)", self._tray_menu)
        self._auto_pause_action.setCheckable(True)
        self._auto_pause_action.setChecked(self._config.auto_pause_media)
        self._auto_pause_action.triggered.connect(self._on_tray_auto_pause_toggled)
        self._headset_menu = QMenu("Select Headset", self._tray_menu)
        self._open_action = QAction("Open Control Panel...", self._tray_menu)
        self._open_action.triggered.connect(self.show_control_panel)
        self._quit_action = QAction("Quit Traductor", self._tray_menu)
        self._quit_action.triggered.connect(self.quit_application)

        self._tray_menu.addAction(self._toggle_action)
        self._tray_menu.addAction(self._subtitles_action)
        self._tray_menu.addAction(self._yt_prebuffer_action)
        self._tray_menu.addAction(self._auto_pause_action)
        self._tray_menu.addSeparator()
        self._tray_menu.addMenu(self._headset_menu)
        self._tray_menu.addAction(self._open_action)
        self._tray_menu.addSeparator()
        self._tray_menu.addAction(self._quit_action)

        self._tray.setContextMenu(self._tray_menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

        self._last_hotplug_fp: frozenset[str] = self._catalog.get_os_hotplug_fingerprint()
        self.refresh_devices(force_rescan=False)

        # Background hot-plug watcher (polls OS audio device table every 2.5s while IDLE)
        self._hotplug_timer = QTimer(self._app)
        self._hotplug_timer.setInterval(2500)
        self._hotplug_timer.timeout.connect(self._poll_audio_hotplug)
        self._hotplug_timer.start()

        # Fast 450ms telemetry timer for live YouTube Speed Bridge % display (active & idle)
        self._telemetry_timer = QTimer(self._app)
        self._telemetry_timer.setInterval(450)
        self._telemetry_timer.timeout.connect(self._refresh_bridge_telemetry)
        self._telemetry_timer.start()
        self._refresh_bridge_telemetry()
        self._refresh_doctor_panel()

        if show_panel_on_start:
            self.show_control_panel()

    def show_control_panel(self) -> None:
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def _active_voice_id(self) -> str:
        if self._config.direction == "es_to_en":
            return self._config.english_voice
        return self._config.spanish_voice

    def _sync_hud_bridge_state(self) -> None:
        active_lang = "en" if self._config.direction == "es_to_en" else "es"
        active_profile = resolve_voice_profile(self._active_voice_id(), target_lang=active_lang)
        voices_payload = [
            {
                "id": vp.voice_id,
                "name": vp.persona_name,
                "gender": vp.gender,
            }
            for vp in get_voices_for_language(active_lang)
        ]
        st = self._active_status()
        session_state = (
            "active"
            if st == SessionStatus.ACTIVE
            else ("preparing" if st == SessionStatus.PREPARING else "idle")
        )
        self._speed_bridge.set_hud_state(
            direction=self._config.direction,
            voice_id=active_profile.voice_id,
            voice_name=active_profile.persona_name,
            gender=active_profile.gender,
            voices=voices_payload,
            session_state=session_state,
        )

    def _run_doctor_clicked(self) -> None:
        """Triggered explicitly when user clicks 'Run Check' in Config & Doctor."""
        self._window.run_doctor_btn.setText("Checking...")
        self._window.run_doctor_btn.setEnabled(False)
        if self._active_status() in (SessionStatus.IDLE, SessionStatus.ERROR):
            self.refresh_devices(force_rescan=True)
        self._refresh_doctor_panel(explicit=True)
        self._window.run_doctor_btn.setText("✓ Checked")

        def _reset_btn() -> None:
            self._window.run_doctor_btn.setText("Run Check")
            self._window.run_doctor_btn.setEnabled(True)

        QTimer.singleShot(1400, _reset_btn)

    def _refresh_doctor_panel(self, explicit: bool = False) -> None:
        headset = self._window.selected_headset()
        sink = self._window.selected_sink()
        models_ok, models_msg = self._model_manager.inspect_cache_health()

        headset_ok = headset is not None
        headset_msg = headset.display_name if headset else "Not found — plug in & click Refresh"

        cable_ok = sink is not None and sink.mode == "virtual_cable"
        if cable_ok and sink is not None:
            short_sink = sink.sink_output_name.split("(")[0].strip() or sink.sink_output_name
            cable_msg = f"Ready ({short_sink})"
        elif sink is not None:
            cable_msg = f"Fallback ({sink.sink_output_name}) — virtual driver recommended"
        else:
            cable_msg = "Missing — click 'Install Driver' (VB-Cable / BlackHole)"

        bridge_ok = self._speed_bridge.is_connected
        ext_ver = self._speed_bridge.last_ext_version
        if bridge_ok and ext_ver and ext_ver < APP_VERSION:
            bridge_ok = False
            bridge_msg = f"Outdated (v{ext_ver} vs v{APP_VERSION}) — click Reload ↻ in chrome://extensions"
        elif bridge_ok:
            ver_tag = f"v{ext_ver}" if ext_ver else f"{int(round(self._speed_bridge.last_reported_rate * 100))}% speed"
            bridge_msg = f"Connected ({ver_tag})"
        else:
            bridge_msg = "Not connected — click 'Setup Extension'"
        checked_at = time.strftime("%H:%M:%S")
        self._window.set_doctor_results(
            headset_ok=headset_ok,
            headset_msg=headset_msg,
            cable_ok=cable_ok,
            cable_msg=cable_msg,
            bridge_ok=bridge_ok,
            bridge_msg=bridge_msg,
            models_ok=models_ok,
            models_msg=models_msg,
            checked_at=checked_at,
        )
        if explicit:
            self._on_info_ui(f"System Doctor verified at {checked_at}.")

    def _start_preload_models(self) -> None:
        if self._active_status() not in (SessionStatus.IDLE, SessionStatus.ERROR):
            return
        voice_id = self._active_voice_id()
        self._on_info_ui("Checking and preloading offline AI & voice...")

        def _worker() -> None:
            try:
                self._model_manager.get_mt(self._config.translation_model)
                self._model_manager.get_tts(voice_id)
                self._bridge.info_message.emit("All offline models & selected voice verified!")
            except Exception as exc:
                self._bridge.error_message.emit(f"Model check failed: {exc}")

        threading.Thread(target=_worker, name="traductor-doctor-preload", daemon=True).start()

    def _refresh_bridge_telemetry(self) -> None:
        connected = self._speed_bridge.is_connected
        controlling = self._speed_bridge.is_controlling
        rate = (
            self._speed_bridge.target_rate
            if controlling
            else self._speed_bridge.last_reported_rate
        )
        self._window.set_speed_bridge_status(
            connected=connected,
            current_rate=rate,
            controlling=controlling,
        )
        self._refresh_doctor_panel()

    def _poll_audio_hotplug(self) -> None:
        if self._active_status() not in (SessionStatus.IDLE, SessionStatus.ERROR):
            return
        current_fp = self._catalog.get_os_hotplug_fingerprint()
        if current_fp and current_fp != self._last_hotplug_fp:
            self._last_hotplug_fp = current_fp
            self.refresh_devices(force_rescan=True)

    def refresh_devices(self, force_rescan: bool = True) -> None:
        can_reinit_pa = force_rescan and self._active_status() in (
            SessionStatus.IDLE,
            SessionStatus.ERROR,
        )
        if can_reinit_pa:
            # Release any warm idle playback handle before PortAudio re-initializes
            self._playback_stream.stop()

        prev_profiles = list(self._profiles)
        endpoints = self._catalog.list_endpoints(force_rescan=can_reinit_pa)
        self._last_hotplug_fp = self._catalog.get_os_hotplug_fingerprint()
        self._profiles = match_headset_profiles(endpoints)

        # If a brand-new Bluetooth/USB headset just connected, auto-select it cleanly!
        newly_connected = detect_newly_connected_profile(prev_profiles, self._profiles)
        if newly_connected is not None:
            self._config = replace(
                self._config,
                selected_profile_id=newly_connected.profile_id,
                headset_output_id=newly_connected.output_device_id,
                headset_output_name=newly_connected.output_device_name,
                headset_mic_id=newly_connected.mic_device_id,
                headset_mic_name=newly_connected.mic_device_name,
            )

        chosen_headset = self._resolve_selected_headset()
        excluded_id = chosen_headset.output_device_id if chosen_headset else None
        excluded_name = chosen_headset.output_device_name if chosen_headset else None
        self._sinks = discover_capture_sinks(
            endpoints,
            excluded_output_id=excluded_id,
            excluded_output_name=excluded_name,
        )

        self._window.populate_devices(self._profiles, self._sinks, self._config)
        self._sync_selection_from_window()
        self._rebuild_tray_headset_submenu()

        if newly_connected is not None:
            self._on_info_ui(f"New headset connected & selected: {newly_connected.display_name}")
        elif force_rescan:
            self._on_info_ui(f"Devices refreshed ({len(self._profiles)} outputs ready)")

    def _active_status(self) -> SessionStatus:
        if self._yt_orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
            return self._yt_orchestrator.status
        return self._orchestrator.status

    def toggle_translation(self) -> None:
        if self._yt_orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
            self._yt_orchestrator.stop()
            return
        if self._orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
            self._speed_bridge.set_transport_listener(None)
            self._speed_bridge.reset_rate()
            self._orchestrator.stop()
            return

        headset = self._window.selected_headset()
        sink = self._window.selected_sink()
        if headset is None:
            QMessageBox.warning(
                self._window,
                "Headset Required",
                "Please connect and select a headset before starting translation.",
            )
            self.show_control_panel()
            return

        if sink is None:
            QMessageBox.warning(
                self._window,
                "Silent Capture Bridge Required",
                "To mute the original English audio without muting your headset, "
                "click 'Install Virtual Cable' (VB-Cable / BlackHole 2ch) in the Control Panel.",
            )
            self.show_control_panel()
            return

        # Auto-pick YouTube URL from clipboard if box is empty or stale when Pre-Buffer Mode is ON
        if self._window.selected_youtube_prebuffer_mode():
            clip = QGuiApplication.clipboard()
            clip_txt = clip.text().strip() if clip is not None else ""
            if clip_txt and extract_youtube_video_id(clip_txt) is not None:
                if not self._window.youtube_url_text():
                    self._window.set_youtube_url_text(clip_txt)

        self._sync_selection_from_window()
        yt_mode = self._config.youtube_prebuffer_mode
        yt_url = self._config.last_youtube_url

        # Use the active voice profile's calibrated natural conversational scale
        target_lang = "en" if self._config.direction == "es_to_en" else "es"
        voice_profile = resolve_voice_profile(self._active_voice_id(), target_lang=target_lang)
        effective_scale = voice_profile.natural_length_scale
        direction = self._config.direction

        def _launch_worker() -> None:
            # STRICT ZERO-LEAK: immediately hold browser frozen & muted at 0:00 before any work starts!
            self._speed_bridge.set_hud_state(
                busy_message="Preparing 0:00...",
                hold_paused_at=0.0,
                session_state="preparing",
            )

            def _on_whisper_bridge_transport(
                is_playing: bool,
                _pos: float,
                event_name: str,
            ) -> None:
                if self._orchestrator.status != SessionStatus.ACTIVE:
                    return
                if event_name == "video_changed":
                    self._orchestrator.flush_pending()
                    self._orchestrator.set_paused(False)
                    self._speed_bridge.set_subtitle("", "")
                    self._speed_bridge.set_hud_state(
                        busy_message="Switching video 0:00...",
                        hold_paused_at=0.0,
                    )

                    def _release_after_switch() -> None:
                        time.sleep(0.25)
                        if self._orchestrator.status == SessionStatus.ACTIVE:
                            self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None)
                            self._speed_bridge.queue_seek(0.0)
                            self._speed_bridge.queue_action("play")

                    threading.Thread(
                        target=_release_after_switch,
                        name="traductor-whisper-switch",
                        daemon=True,
                    ).start()
                elif event_name in ("seeking", "seeked"):
                    self._orchestrator.flush_pending()
                    self._speed_bridge.set_subtitle("", "")
                elif event_name == "pause" or not is_playing:
                    self._orchestrator.set_paused(True)
                elif event_name == "play" or is_playing:
                    self._orchestrator.set_paused(False)

            def _start_live_whisper() -> None:
                self._route_guard.activate_silent_sink(headset=headset, sink=sink)
                self._speed_bridge.set_hud_state(
                    busy_message="Loading offline AI...",
                    hold_paused_at=0.0,
                    session_state="preparing",
                )
                self._window_status_message("Loading 100% local AI models (offline Whisper)...")
                self._model_manager.ensure_all_loaded(
                    whisper_model=self._config.whisper_model,
                    translation_model=self._config.translation_model,
                    spanish_voice=self._active_voice_id(),
                    on_progress=self._bridge.info_message.emit,
                )
                self._orchestrator.start(
                    headset=headset,
                    sink=sink,
                    base_length_scale=effective_scale,
                    music_mode=False,
                    auto_pause_media=self._config.auto_pause_media,
                    direction=direction,
                    auto_gender_match=False,
                )
                # ONLY NOW — once Whisper is 100% listening & audio muted — release 0:00 freeze & Play!
                self._speed_bridge.set_transport_listener(_on_whisper_bridge_transport)
                self._speed_bridge.set_hud_state(
                    busy_message="",
                    hold_paused_at=None,
                    session_state="active",
                )
                self._speed_bridge.queue_seek(0.0)
                self._speed_bridge.queue_action("play")

            try:
                if yt_mode:
                    run_with_youtube_caption_fallback(
                        start_youtube=lambda: self._yt_orchestrator.start(
                            youtube_url=yt_url,
                            headset=headset,
                            sink=sink,
                            base_length_scale=effective_scale,
                            direction=direction,
                            auto_gender_match=False,
                            voice_gender=voice_profile.gender,
                            suppress_start_error_callback=True,
                            keep_frozen_on_error=True,
                        ),
                        stop_youtube=lambda: self._yt_orchestrator.stop(preserve_freeze=True),
                        start_live_whisper=_start_live_whisper,
                        on_info=self._bridge.info_message.emit,
                    )
                else:
                    _start_live_whisper()
            except Exception as exc:
                self._speed_bridge.set_transport_listener(None)
                self._speed_bridge.reset_rate()
                self._route_guard.restore_previous_output()
                self._bridge.error_message.emit(str(exc))
                self._bridge.status_changed.emit(SessionStatus.ERROR)

        self._on_status_changed_ui(SessionStatus.PREPARING)
        threading.Thread(target=_launch_worker, name="traductor-launcher", daemon=True).start()

    def quit_application(self) -> None:
        try:
            self._hotplug_timer.stop()
            self._telemetry_timer.stop()
            self._yt_orchestrator.stop()
            self._orchestrator.stop()
            self._speed_bridge.stop()
        finally:
            self._subtitle_overlay.close()
            self._tray.hide()
            self._window.force_close()
            self._app.quit()

    def _resolve_selected_headset(self) -> HeadsetProfile | None:
        if not self._profiles:
            return None
        for profile in self._profiles:
            if (
                profile.profile_id == self._config.selected_profile_id
                or profile.output_device_id == self._config.headset_output_id
            ):
                return profile
        return self._profiles[0]

    def _sync_selection_from_window(self) -> None:
        headset = self._window.selected_headset()
        sink = self._window.selected_sink()

        # Recompute sinks if user switched headset so the chosen headset is excluded from sinks
        if headset is not None and headset.output_device_id != self._config.headset_output_id:
            endpoints = self._catalog.list_endpoints()
            self._sinks = discover_capture_sinks(
                endpoints,
                excluded_output_id=headset.output_device_id,
                excluded_output_name=headset.output_device_name,
            )

        prev_subtitles = self._config.show_floating_subtitles
        prev_voice_id = self._active_voice_id()
        want_subtitles = self._window.selected_floating_subtitles()

        self._config = replace(
            self._config,
            selected_profile_id=headset.profile_id if headset else self._config.selected_profile_id,
            headset_output_id=(
                headset.output_device_id if headset else self._config.headset_output_id
            ),
            headset_output_name=(
                headset.output_device_name if headset else self._config.headset_output_name
            ),
            headset_mic_id=headset.mic_device_id if headset else self._config.headset_mic_id,
            headset_mic_name=headset.mic_device_name if headset else self._config.headset_mic_name,
            sink_output_id=sink.sink_output_id if sink else self._config.sink_output_id,
            sink_output_name=sink.sink_output_name if sink else self._config.sink_output_name,
            capture_input_id=sink.capture_input_id if sink else self._config.capture_input_id,
            sink_mode=sink.mode if sink else self._config.sink_mode,
            whisper_model=self._window.selected_whisper_model(),
            translation_model=self._window.selected_translation_model(),
            direction=self._window.selected_direction(),
            spanish_voice=self._window.selected_spanish_voice(),
            english_voice=self._window.selected_english_voice(),
            music_mode=False,
            auto_pause_media=self._window.selected_auto_pause_media(),
            youtube_prebuffer_mode=self._window.selected_youtube_prebuffer_mode(),
            last_youtube_url=self._window.youtube_url_text(),
            show_floating_subtitles=want_subtitles,
            auto_gender_match=False,
        )
        self._config_store.save_config(self._config)
        self._orchestrator.set_auto_pause_media(self._config.auto_pause_media)
        self._auto_pause_action.setChecked(self._config.auto_pause_media)
        self._yt_prebuffer_action.setChecked(self._config.youtube_prebuffer_mode)
        self._subtitles_action.setChecked(self._config.show_floating_subtitles)

        # Keep YouTube on-video HUD pill synced with current direction, voice & filtered voice catalog
        self._sync_hud_bridge_state()

        if self._active_status() == SessionStatus.IDLE:
            self._window.update_status(SessionStatus.IDLE)
        elif self._active_status() == SessionStatus.ACTIVE:
            new_voice_id = self._active_voice_id()
            if new_voice_id != prev_voice_id:
                self._apply_live_voice_switch(new_voice_id, manual=True)
        self._refresh_doctor_panel()

        if not want_subtitles:
            self._subtitle_overlay.hide()
        elif want_subtitles and not prev_subtitles:
            self._subtitle_overlay.place_on_screen(
                self._config.subtitle_pos_x,
                self._config.subtitle_pos_y,
            )
            if self._orchestrator.status == SessionStatus.ACTIVE:
                self._subtitle_overlay.show_listening_state(
                    self._config.music_mode,
                    self._config.auto_pause_media,
                )
            elif self._orchestrator.status == SessionStatus.PREPARING:
                self._subtitle_overlay.show_preparing_state()
            else:
                self._subtitle_overlay.show_preview_state()
            self._subtitle_overlay.show()

        self._rebuild_tray_headset_submenu()

    def _on_tray_auto_pause_toggled(self, checked: bool) -> None:
        self._window.set_auto_pause_checked(checked)
        self._sync_selection_from_window()
        state_str = "ON (pauses video per phrase)" if checked else "OFF (continuous video)"
        self._on_info_ui(f"Auto-Pause Sync Mode {state_str}")

    def _on_tray_yt_prebuffer_toggled(self, checked: bool) -> None:
        self._window.set_youtube_prebuffer_checked(checked)
        self._sync_selection_from_window()
        state_str = "ON (20s .SRT Lookahead Buffer)" if checked else "OFF (Live Audio Capture)"
        self._on_info_ui(f"YouTube Pre-Buffer Mode {state_str}")

    def _on_tray_subtitles_toggled(self, checked: bool) -> None:
        self._window.set_floating_subtitles_checked(checked)
        self._sync_selection_from_window()

    def _on_subtitle_position_changed(self, x: int, y: int) -> None:
        self._config = replace(self._config, subtitle_pos_x=x, subtitle_pos_y=y)
        self._config_store.save_config(self._config)

    def _on_subtitle_hidden_by_user(self) -> None:
        self._window.set_floating_subtitles_checked(False)
        self._sync_selection_from_window()

    def _center_and_preview_subtitles(self) -> None:
        self._window.set_floating_subtitles_checked(True)
        self._subtitle_overlay.place_on_screen(None, None)
        self._on_subtitle_position_changed(
            self._subtitle_overlay.x(),
            self._subtitle_overlay.y(),
        )
        self._sync_selection_from_window()
        if self._orchestrator.status == SessionStatus.IDLE:
            self._subtitle_overlay.show_preview_state()
        self._subtitle_overlay.show()
        self._subtitle_overlay.raise_()

    def _on_tray_music_mode_toggled(self, checked: bool) -> None:
        self._window.set_music_mode_checked(checked)
        self._sync_selection_from_window()
        mode_str = "ON (Song Lyrics Mode)" if checked else "OFF (Spoken Video Mode)"
        self._on_info_ui(f"Music Mode {mode_str}")

    def _rebuild_tray_headset_submenu(self) -> None:
        self._headset_menu.clear()
        group = QActionGroup(self._headset_menu)
        group.setExclusive(True)
        for idx, profile in enumerate(self._profiles):
            act = QAction(profile.display_name, self._headset_menu)
            act.setCheckable(True)
            act.setChecked(profile.profile_id == self._config.selected_profile_id)
            act.triggered.connect(lambda checked=False, i=idx: self._select_headset_index(i))
            group.addAction(act)
            self._headset_menu.addAction(act)

    def _select_headset_index(self, index: int) -> None:
        if 0 <= index < self._window.headset_combo.count():
            self._window.headset_combo.setCurrentIndex(index)
            self.refresh_devices(force_rescan=False)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self.toggle_translation()
        elif reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self._window.isVisible():
                self._window.hide()
            else:
                self.show_control_panel()

    def _preview_selected_voice(self, voice_id: str) -> None:
        if self._preview_busy or self._active_status() not in (
            SessionStatus.IDLE,
            SessionStatus.ERROR,
        ):
            return
        headset = self._window.selected_headset()
        if headset is None:
            QMessageBox.warning(
                self._window,
                "Headset Required",
                "Select a headset output first to test the Spanish voice.",
            )
            return

        target_lang = "en" if self._config.direction == "es_to_en" else "es"
        profile = resolve_voice_profile(voice_id, target_lang=target_lang)
        self._preview_busy = True
        self._on_info_ui(f"Preparing voice preview: {profile.persona_name} ({profile.gender})...")

        def _worker() -> None:
            try:
                tts = self._model_manager.get_tts(profile.voice_id)
                if profile.language == "en":
                    sample_phrase = (
                        f"Hello, I am {profile.persona_name}. "
                        "This is how live English dubbing will sound in your headset."
                    )
                else:
                    sample_phrase = (
                        f"Hola, soy {profile.persona_name}. "
                        "Así escucharás la traducción en tus auriculares con ritmo natural."
                    )
                pcm, sr = tts.synthesize_spanish(
                    sample_phrase,
                    length_scale=profile.natural_length_scale,
                )
                if pcm.size > 0:
                    self._playback_stream.play_pcm(
                        output_device_id=headset.output_device_id,
                        samples=pcm,
                        sample_rate=sr,
                    )
                self._bridge.info_message.emit(f"Voice ready: {profile.display_label}")
            except Exception as exc:
                self._bridge.error_message.emit(f"Voice preview failed: {exc}")
            finally:
                self._preview_busy = False

        threading.Thread(target=_worker, name="traductor-voice-preview", daemon=True).start()

    def _show_speed_bridge_setup(self) -> None:
        ext_folder = Path(__file__).resolve().parents[3] / "youtube_speed_bridge"
        folder_str = str(ext_folder)
        clip = QGuiApplication.clipboard()
        if clip is not None:
            clip.setText(folder_str)

        try:
            webbrowser.open(self._speed_bridge.setup_url)
        except Exception:
            pass

        if not self._speed_bridge.is_connected and ext_folder.exists():
            try:
                if sys.platform == "win32":
                    subprocess.Popen(["explorer.exe", f"/select,{folder_str}"])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-R", folder_str])
            except Exception:
                pass

        self._on_info_ui(
            "Opened live Speed Bridge radar in browser + highlighted folder in Explorer!"
        )

    def _start_virtual_cable_install(self) -> None:
        self._on_info_ui("Downloading and launching Virtual Audio Cable installer...")

        def _worker() -> None:
            ok, msg = install_virtual_audio_driver()
            self._bridge.driver_install_done.emit(ok, msg)

        threading.Thread(target=_worker, name="traductor-driver-setup", daemon=True).start()

    def _on_driver_install_done_ui(self, ok: bool, msg: str) -> None:
        self.refresh_devices()
        if ok:
            QMessageBox.information(self._window, "Virtual Cable Setup", msg)
        else:
            QMessageBox.warning(self._window, "Virtual Cable Setup", msg)
        self._on_info_ui(msg)

    def _window_status_message(self, text: str) -> None:
        self._bridge.info_message.emit(text)

    def _on_status_changed_ui(self, status: SessionStatus) -> None:
        self._tray.setIcon(build_tray_icon(status))
        if status == SessionStatus.ACTIVE:
            self._toggle_action.setText("Stop & Restore Original Audio")
            self._tray.setToolTip("Traductor — LIVE (English muted → Spanish in headset)")
            if self._config.show_floating_subtitles:
                self._subtitle_overlay.place_on_screen(
                    self._config.subtitle_pos_x,
                    self._config.subtitle_pos_y,
                )
                self._subtitle_overlay.show_listening_state(
                    self._config.music_mode,
                    self._config.auto_pause_media,
                )
                self._subtitle_overlay.show()
        elif status == SessionStatus.PREPARING:
            self._toggle_action.setText("Loading Local AI Models...")
            self._tray.setToolTip("Traductor — Loading local models...")
            if self._config.show_floating_subtitles:
                self._subtitle_overlay.place_on_screen(
                    self._config.subtitle_pos_x,
                    self._config.subtitle_pos_y,
                )
                self._subtitle_overlay.show_preparing_state()
                self._subtitle_overlay.show()
        else:
            self._toggle_action.setText("Start Live Translation (EN → ES)")
            self._tray.setToolTip("Traductor — Idle (Click to open)")
            self._subtitle_overlay.hide()
            self._speed_bridge.set_subtitle("", "")
            self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None)
        self._window.update_status(status)
        self._sync_hud_bridge_state()

    def _on_translation_ui(self, event: TranslationEvent) -> None:
        self._window.update_translation_preview(event)
        self._speed_bridge.set_subtitle(event.source_text, event.translated_text)
        if self._config.show_floating_subtitles:
            speed_pct = (
                int(round(self._speed_bridge.target_rate * 100))
                if (self._speed_bridge.is_connected and self._speed_bridge.is_controlling)
                else None
            )
            self._subtitle_overlay.update_subtitles(
                event,
                music_mode=False,
                auto_pause=self._config.auto_pause_media,
                video_speed_pct=speed_pct,
                direction=self._config.direction,
            )
            if not self._subtitle_overlay.isVisible():
                self._subtitle_overlay.show()

    def _apply_live_voice_switch(self, voice_id: str, manual: bool) -> None:
        target_lang = "en" if self._config.direction == "es_to_en" else "es"
        profile = resolve_voice_profile(voice_id, target_lang=target_lang)
        self._on_info_ui(f"Switching voice → {profile.persona_name} ({profile.gender})...")

        if self._yt_orchestrator.status == SessionStatus.ACTIVE:
            self._yt_orchestrator.switch_voice_live(
                new_base_length_scale=profile.natural_length_scale,
                manual=manual,
                voice_gender=profile.gender,
                voice_label=profile.persona_name,
            )
            return

        def _swap_worker() -> None:
            try:
                if self._orchestrator.status == SessionStatus.ACTIVE:
                    self._orchestrator.switch_voice_live(
                        new_base_length_scale=profile.natural_length_scale,
                        manual=manual,
                    )
                self._bridge.info_message.emit(
                    f"Voice active: {profile.persona_name} ({profile.gender})"
                )
            except Exception as exc:
                self._bridge.error_message.emit(f"Live voice switch failed: {exc}")

        threading.Thread(target=_swap_worker, name="traductor-voice-swap", daemon=True).start()

    def _on_speaker_gender_detected_ui(self, requested_gender: str) -> None:
        """Triggered immediately when the user clicks Male or Female directly on YouTube's video HUD."""
        target_lang = "en" if self._config.direction == "es_to_en" else "es"
        current_vid = self._active_voice_id()
        matched = pick_voice_for_gender(
            requested_gender,
            target_lang=target_lang,
            current_voice_id=current_vid,
        )
        self._speed_bridge.set_voice_state(gender=matched.gender)
        if matched.voice_id == current_vid:
            self._speed_bridge.set_voice_state(busy_message="")
            return

        if target_lang == "en":
            self._config = replace(self._config, english_voice=matched.voice_id)
        else:
            self._config = replace(self._config, spanish_voice=matched.voice_id)
        self._config_store.save_config(self._config)
        self._window.select_voice_silently(matched.voice_id)

        if self._active_status() == SessionStatus.ACTIVE:
            self._apply_live_voice_switch(matched.voice_id, manual=True)
        else:
            self._speed_bridge.set_voice_state(busy_message="")
            self._on_info_ui(f"Voice selected from YouTube: {matched.persona_name} ({matched.gender})")
        self._sync_hud_bridge_state()

    def _on_hud_command_ui(self, kind: str, value: str) -> None:
        """Handle sleek on-video YouTube HUD commands (toggle_power, voice_select, direction_switch, restart_video)."""
        if kind == "toggle_power":
            is_running = self._active_status() in (SessionStatus.ACTIVE, SessionStatus.PREPARING)
            if value == "start" and not is_running:
                self.toggle_translation()
            elif value == "stop" and is_running:
                self.toggle_translation()
                self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None, session_state="idle")
            elif value == "toggle":
                self.toggle_translation()
                if is_running:
                    self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None, session_state="idle")
            else:
                self._speed_bridge.set_hud_state(busy_message="")
            return

        if kind == "voice_select" and value:
            target_lang = "en" if self._config.direction == "es_to_en" else "es"
            profile = resolve_voice_profile(value, target_lang=target_lang)
            if target_lang == "en":
                self._config = replace(self._config, english_voice=profile.voice_id)
            else:
                self._config = replace(self._config, spanish_voice=profile.voice_id)
            self._config_store.save_config(self._config)
            self._window.select_voice_silently(profile.voice_id)
            self._sync_hud_bridge_state()
            if self._active_status() == SessionStatus.ACTIVE:
                self._apply_live_voice_switch(profile.voice_id, manual=True)
            else:
                self._speed_bridge.set_hud_state(busy_message="")
                self._on_info_ui(f"Voice selected from YouTube: {profile.persona_name} ({profile.gender})")
            return

        if kind == "direction_switch" and value in ("en_to_es", "es_to_en"):
            if value == self._config.direction:
                self._speed_bridge.set_hud_state(busy_message="")
                return
            was_active = self._active_status() == SessionStatus.ACTIVE
            self._window.set_direction(value)  # type: ignore[arg-type]
            self._config = replace(self._config, direction=value)  # type: ignore[arg-type]
            self._config_store.save_config(self._config)
            self._sync_hud_bridge_state()
            dir_label = "ES → EN" if value == "es_to_en" else "EN → ES"
            if was_active:
                self._speed_bridge.set_hud_state(busy_message=f"Switching to {dir_label}...")
                self._on_info_ui(f"Switching translation direction to {dir_label}...")
                # Stop current session cleanly and restart immediately in the new direction!
                if self._yt_orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
                    self._yt_orchestrator.stop()
                if self._orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
                    self._orchestrator.stop()
                QTimer.singleShot(120, self.toggle_translation)
            else:
                self._speed_bridge.set_hud_state(busy_message="")
                self._window.update_status(SessionStatus.IDLE, f"Direction set to {dir_label}")
            return

        if kind == "restart_video":
            if self._yt_orchestrator.status == SessionStatus.ACTIVE:
                self._yt_orchestrator.restart_from_zero()
            else:
                if self._orchestrator.status == SessionStatus.ACTIVE:
                    self._orchestrator.flush_pending()
                    self._orchestrator.set_paused(False)
                self._speed_bridge.set_hud_state(busy_message="")
                self._speed_bridge.queue_seek(0.0)

    def _on_detected_youtube_source_ui(self, source: str) -> None:
        self._window.set_youtube_url_text(source)

    def _on_info_ui(self, message: str) -> None:
        cur = self._active_status()
        self._window.update_status(cur, message)
        if cur == SessionStatus.PREPARING and self._config.show_floating_subtitles:
            self._subtitle_overlay.show_preparing_state(f"EN: {message}")

    def _on_error_ui(self, message: str) -> None:
        self._window.update_status(SessionStatus.ERROR, f"Error: {message}")
        self._tray.showMessage(
            "Traductor Warning",
            message,
            QSystemTrayIcon.MessageIcon.Warning,
            4000,
        )
