"""System Tray (Windows) and Menu Bar (macOS) application controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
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
from traductor.adapters.youtube.speed_bridge import AudioWish, YoutubeSpeedBridgeServer
from traductor.adapters.youtube.transcript_fetcher import YoutubeTranscriptFetcher
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.headset_matcher import (
    detect_newly_connected_profile,
    discover_capture_sinks,
    is_headset,
    match_headset_profiles,
)
from traductor.application.model_manager import (
    LocalModelManager,
    get_voices_for_language,
    pick_voice_for_gender,
    voice_menu_label,
    resolve_voice_profile,
)
from traductor.application.session_orchestrator import LiveTranslationOrchestrator
from traductor.application.youtube_prebuffer_orchestrator import (
    START_BUFFER_SEC,
    DubStopped,
    YoutubePreBufferOrchestrator,
)
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    SessionStatus,
    SpanishVoiceProfile,
    TranslationDirection,
    TranslationEvent,
)
from traductor.ui.control_panel import ControlPanelWindow
from traductor.ui.floating_subtitles import FloatingSubtitleOverlay
from traductor.ui.icons import build_app_icon, build_tray_icon


def _is_youtube_caption_unavailable_error(exc: Exception) -> bool:
    if isinstance(exc, DubStopped):
        return False  # stopped on purpose: there is nothing to fall back from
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


def _direction_tag(direction: str) -> str:
    return {"es_to_en": "ES → EN", "es_to_es": "ES → ES"}.get(direction, "EN → ES")


def voice_engine_text(profile: SpanishVoiceProfile, engine: str, reason: str) -> str:
    """What the Doctor says about who is speaking: the online voice, or the local one."""
    if not profile.online_voice:
        return f"Voice: {profile.persona_name} (offline, on this computer)"
    backup = resolve_voice_profile(profile.fallback_voice_id, target_lang=profile.language).persona_name
    if engine == "fallback":
        why = f": {reason}" if reason else ""
        return f"Voice: {backup} (offline backup; {profile.persona_name} is not reachable{why})"
    return f"Voice: {profile.persona_name} (online, Microsoft; offline backup: {backup})"


def tray_toggle_text(direction: str, status: SessionStatus) -> str:
    """Text of the tray start/stop entry: it always names the current direction."""
    if status == SessionStatus.ACTIVE:
        return "Stop & Restore Original Audio"
    if status == SessionStatus.PREPARING:
        return "Loading Local AI Models..."
    return f"Start Live Translation ({_direction_tag(direction)})"


def tray_tooltip(direction: str, status: SessionStatus) -> str:
    tag = _direction_tag(direction)
    if status == SessionStatus.ACTIVE:
        source = "English" if direction == "en_to_es" else "Spanish"
        target = "English" if direction == "es_to_en" else "Spanish"
        return f"Traductor — LIVE ({tag}: {source} muted → {target} in headset)"
    if status == SessionStatus.PREPARING:
        return f"Traductor — Loading local models ({tag})..."
    return f"Traductor — Idle ({tag}) — click to open"


def pick_capture_sink(sinks: list[CaptureSink], config: AppConfig) -> CaptureSink | None:
    """Sink remembered in the config (by name, then id); otherwise the first one found."""
    if not sinks:
        return None
    chosen = 0
    matched_by_name = False
    for idx, sink in enumerate(sinks):
        if config.sink_output_name and sink.sink_output_name == config.sink_output_name:
            chosen = idx
            matched_by_name = True
        elif not matched_by_name and sink.sink_output_id == config.sink_output_id:
            chosen = idx
    return sinks[chosen]


class _UiBridge(QObject):
    status_changed = Signal(object)
    translation_ready = Signal(object)
    info_message = Signal(str)
    error_message = Signal(str)
    driver_install_done = Signal(bool, str)
    shutdown_requested = Signal()
    speaker_gender_detected = Signal(str)
    hud_command = Signal(str, str)


class TraductorTrayApp:
    """Owns the toolbar tray icon, headset menus, and live translation lifecycle."""

    _closed = False
    _output_silenced_told: bool | None = None  # what the pill was last told of the system's own silence
    _voice_backup_told: str | None = None  # who the pill was last told speaks for the chosen voice

    def __init__(self, app: QApplication, show_panel_on_start: bool = True) -> None:
        self._app = app
        self._app.setQuitOnLastWindowClosed(False)

        self._bridge = _UiBridge()
        self._bridge.status_changed.connect(self._on_status_changed_ui)
        self._bridge.translation_ready.connect(self._on_translation_ui)
        self._bridge.info_message.connect(self._on_info_ui)
        self._bridge.error_message.connect(self._on_error_ui)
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
        self._selected_sink: CaptureSink | None = None
        self._tray_status: SessionStatus = SessionStatus.IDLE

        self._orchestrator = LiveTranslationOrchestrator(
            route_guard=self._route_guard,
            capture_stream=self._capture_stream,
            playback_stream=self._playback_stream,
            vad_factory=self._model_manager.create_vad,
            asr_provider=lambda: self._model_manager.get_asr(
                self._config.whisper_model,
                source_lang="es" if self._config.direction == "es_to_en" else "en",
            ),
            mt_provider=lambda: self._model_manager.get_mt(),
            tts_provider=lambda: self._model_manager.get_tts(self._active_voice_id()),
            media_transport=self._media_transport,
            on_status=self._bridge.status_changed.emit,
            on_translation=self._bridge.translation_ready.emit,
            on_error=self._bridge.error_message.emit,
            on_info=self._bridge.info_message.emit,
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
            mt_provider=lambda: self._model_manager.get_mt(),
            tts_provider=lambda: self._model_manager.get_tts(self._active_voice_id()),
            speed_bridge=self._speed_bridge,
            audio_transcriber=self._yt_audio_transcriber,
            asr_provider=lambda: self._model_manager.get_asr(
                self._config.whisper_model,
                source_lang=self._dub_source_lang(),
            ),
            initial_buffer_seconds=START_BUFFER_SEC,
            lookahead_buffer_seconds=45.0,
            on_status=self._bridge.status_changed.emit,
            on_translation=self._bridge.translation_ready.emit,
            on_error=self._bridge.error_message.emit,
            on_info=self._bridge.info_message.emit,
            speaker_voice=self._voice_for_speaker,
        )

        self._window = ControlPanelWindow(
            on_refresh_devices=lambda: self.refresh_devices(force_rescan=True),
            on_install_virtual_cable=self._start_virtual_cable_install,
            on_selection_changed=self._on_output_chosen_by_hand,
            on_quit_app=self.quit_application,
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
        self._tray.setToolTip(tray_tooltip(self._shown_direction(), self._tray_status))
        self._tray_menu = QMenu()
        self._toggle_action = QAction(
            tray_toggle_text(self._shown_direction(), self._tray_status),
            self._tray_menu,
        )
        self._toggle_action.triggered.connect(self.toggle_translation)
        self._subtitles_action = QAction("Floating On-Screen Subtitles", self._tray_menu)
        self._subtitles_action.setCheckable(True)
        self._subtitles_action.setChecked(self._config.show_floating_subtitles)
        self._subtitles_action.triggered.connect(self._on_tray_subtitles_toggled)
        self._auto_pause_action = QAction("Auto-Pause Video (Live Audio)", self._tray_menu)
        self._auto_pause_action.setCheckable(True)
        self._auto_pause_action.setChecked(self._config.auto_pause_media)
        self._auto_pause_action.triggered.connect(self._on_tray_auto_pause_toggled)
        self._headset_menu = QMenu("Audio Output", self._tray_menu)
        self._open_action = QAction("Open Doctor...", self._tray_menu)
        self._open_action.triggered.connect(self.show_control_panel)
        self._quit_action = QAction("Quit Traductor", self._tray_menu)
        self._quit_action.triggered.connect(self.quit_application)

        self._tray_menu.addAction(self._toggle_action)
        self._tray_menu.addAction(self._subtitles_action)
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

        # Every 450 ms: the bridge status shown in the window, and following the video's own audio track
        self._telemetry_timer = QTimer(self._app)
        self._telemetry_timer.setInterval(450)
        self._telemetry_timer.timeout.connect(self._refresh_bridge_telemetry)
        self._telemetry_timer.start()

        # Every 1.5 s: whether Windows itself is silenced, for the pill's volume bar to say so
        # (one reading takes about 30 ms, too long for the faster timer above).
        self._output_silence_timer = QTimer(self._app)
        self._output_silence_timer.setInterval(1500)
        self._output_silence_timer.timeout.connect(self._follow_output_silence)
        self._output_silence_timer.start()
        self._follow_output_silence()
        self._refresh_bridge_telemetry()
        self._refresh_doctor_panel()
        self._warm_models()

        if show_panel_on_start:
            self.show_control_panel()

    def _warm_models(self) -> threading.Thread:
        """Load, in the background, the models this machine already has.

        The first dub then does not wait for them. Nothing is downloaded, and a load that fails
        changes nothing: a dub loads what it lacks when it starts.
        """
        whisper_model = self._config.whisper_model
        source_lang = self._dub_source_lang()
        voice_id = self._active_voice_id()

        def _worker() -> None:
            try:
                self._model_manager.load_what_is_here(
                    whisper_model, source_lang=source_lang, voice_id=voice_id
                )
            except Exception:
                pass

        thread = threading.Thread(target=_worker, name="traductor-warm-models", daemon=True)
        thread.start()
        return thread

    def show_control_panel(self) -> None:
        if self._window.isMinimized():
            self._window.showNormal()
        else:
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
                "label": voice_menu_label(vp),
            }
            for vp in get_voices_for_language(active_lang)
        ]
        st = self._active_status()
        if st == SessionStatus.ACTIVE:
            session_state = "active"
        elif st == SessionStatus.PREPARING or self._start_pending is not None or self._launch_alive():
            # Also between a stop and the start that follows it: the tab must not read a restart
            # as the app giving up.
            session_state = "preparing"
        else:
            session_state = "idle"
        self._speed_bridge.set_hud_state(
            direction=self._config.direction,
            voice_id=active_profile.voice_id,
            voice_name=active_profile.persona_name,
            gender=active_profile.gender,
            voices=voices_payload,
            session_state=session_state,
            outputs=[{"id": p.profile_id, "name": p.output_device_name} for p in self._profiles],
            output_id=self._config.selected_profile_id or "",
        )

    def _run_doctor_clicked(self) -> None:
        """Triggered explicitly when user clicks 'Run Check' in the Doctor window."""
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
        sink = self._selected_sink
        models_ok, models_msg = self._model_manager.inspect_cache_health()
        voice_id = self._active_voice_id()
        voice_lang = "en" if self._config.direction == "es_to_en" else "es"
        engine, engine_reason = self._model_manager.voice_engine_state(voice_id)
        voice_msg = voice_engine_text(
            resolve_voice_profile(voice_id, target_lang=voice_lang), engine, engine_reason
        )
        models_msg = f"{models_msg} · {voice_msg}"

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
            # It reloads itself for a newer app: one that stays behind is not the one in the app's folder.
            bridge_msg = f"Outdated (v{ext_ver} vs v{APP_VERSION}) — added from another folder: connect it again"
        elif bridge_ok:
            ver_tag = f"v{ext_ver}" if ext_ver else f"{int(round(self._speed_bridge.last_reported_rate * 100))}% speed"
            bridge_msg = f"Connected ({ver_tag})"
        else:
            bridge_msg = "Not connected — click 'Connect Browser'"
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
        self._window.clear_error()
        self._on_info_ui("Checking and preloading offline AI & voice...")

        def _worker() -> None:
            try:
                self._model_manager.get_mt()
                self._model_manager.get_tts(voice_id)
                self._bridge.info_message.emit("All offline models & selected voice verified!")
            except Exception as exc:
                self._bridge.error_message.emit(f"Model check failed: {exc}")

        threading.Thread(target=_worker, name="traductor-doctor-preload", daemon=True).start()

    def _refresh_bridge_telemetry(self) -> None:
        self._follow_audio_wish()
        self._follow_voice_backup()
        self._window.set_speed_bridge_status(
            connected=self._speed_bridge.is_connected,
            controlling=self._speed_bridge.is_controlling,
        )
        self._refresh_doctor_panel()

    def _follow_voice_backup(self) -> None:
        """Tell the pill who speaks while the chosen online voice cannot be reached: one local voice
        stands in for several of them, and they would sound the same with nothing to say why."""
        voice_id = self._active_voice_id()
        engine, _why = self._model_manager.voice_engine_state(voice_id)
        backup = ""
        if engine == "fallback":
            profile = resolve_voice_profile(voice_id)
            backup = resolve_voice_profile(profile.fallback_voice_id, target_lang=profile.language).persona_name
        if backup != self._voice_backup_told:
            self._voice_backup_told = backup
            self._speed_bridge.set_hud_state(voice_backup=backup)

    def _follow_output_silence(self) -> None:
        """Tell the pill when the system's own output is silenced: its bar would show a volume nobody hears."""
        silenced = self._router.is_default_output_silenced() is True  # not known: told as sounding
        if silenced != self._output_silenced_told:
            self._output_silenced_told = silenced
            self._speed_bridge.set_hud_state(output_silenced=silenced)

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
        if newly_connected and not is_headset(newly_connected) and self._headset_in_use():
            newly_connected = None  # a screen that is turned on does not take the headset's place
        picked = newly_connected
        if not prev_profiles:
            # The app is starting: a headset may have connected while it was closed.
            picked = self._headset_the_system_plays_on()
        if picked is not None:
            self._set_config(
                selected_profile_id=picked.profile_id,
                headset_output_id=picked.output_device_id,
                headset_output_name=picked.output_device_name,
                headset_mic_id=picked.mic_device_id,
                headset_mic_name=picked.mic_device_name,
            )

        chosen_headset = self._resolve_selected_headset()
        excluded_id = chosen_headset.output_device_id if chosen_headset else None
        excluded_name = chosen_headset.output_device_name if chosen_headset else None
        self._sinks = discover_capture_sinks(
            endpoints,
            excluded_output_id=excluded_id,
            excluded_output_name=excluded_name,
        )

        self._window.populate_devices(self._profiles, self._config)
        self._selected_sink = pick_capture_sink(self._sinks, self._config)
        self._sync_selection_from_window()
        self._rebuild_tray_headset_submenu()

        if newly_connected is not None:
            self._on_info_ui(f"New headset connected & selected: {newly_connected.display_name}")
            if is_headset(newly_connected):
                self._give_system_sound_to(newly_connected)
        elif force_rescan:
            self._on_info_ui(f"Devices refreshed ({len(self._profiles)} outputs ready)")

    def _headset_in_use(self) -> bool:
        chosen = self._config.selected_profile_id
        return any(p.profile_id == chosen and is_headset(p) for p in self._profiles)

    def _headset_the_system_plays_on(self) -> HeadsetProfile | None:
        """The system's own output when it is a headset; an output chosen by hand is the system's too."""
        name = str(self._router.get_default_output_device_name() or "").strip()
        return next(
            (p for p in self._profiles if p.output_device_name.strip() == name and is_headset(p)),
            None,
        )

    def _active_status(self) -> SessionStatus:
        if self._yt_orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
            return self._yt_orchestrator.status
        return self._orchestrator.status

    # How the video on screen would be dubbed, as its tab says: en_to_es, es_to_en or es_to_es.
    _video_direction = ""
    # The direction of the dub that is running, or was last started.
    _dub_direction = ""
    # The last choice of the tab that was acted on: (video, what is heard, direction).
    _wish_key: tuple[str, str, str] | None = None
    # The thread that starts a dub, and whether that start was called off before it finished.
    _launch_thread: threading.Thread | None = None
    _launch_seq = 0
    _abandoned_seq = 0
    # The choice a start is waiting for (the dub before it is still stopping), or None.
    _start_pending: tuple[str, str, str] | None = None
    # The audio track fetched ahead: (video, language) asked for, the last one fetched, who fetches.
    _track_ahead_wanted: tuple[str, str] | None = None
    _track_ahead_done: tuple[str, str] | None = None
    _track_ahead_thread: threading.Thread | None = None
    _track_ahead_lock = threading.Lock()
    # How long a start waits for the one called off before it: tries, 120 ms apart.
    _START_WAIT_TRIES = 500
    _config_lock = threading.RLock()
    # True from the start of a dub until it turns out the video's own text cannot be had and the
    # sound is listened to instead.
    _dub_on_youtube = False

    def _set_config(self, **changes: object) -> None:
        """Change the config; whole, so a change made from the dub's thread is not lost."""
        with self._config_lock:
            self._config = replace(self._config, **changes)  # type: ignore[arg-type]

    def _change_config(self, **changes: object) -> None:
        """Change the config and save it."""
        with self._config_lock:
            self._set_config(**changes)
            self._config_store.save_config(self._config)

    def _shown_direction(self) -> str:
        return self._video_direction or self._config.direction

    def _dub_source_lang(self) -> str:
        return "en" if self._shown_direction() == "en_to_es" else "es"

    def _set_video_direction(self, direction: str) -> None:
        """Take the direction of the video on screen; the voices offered are those of its target."""
        self._video_direction = direction
        voices_of = "es_to_en" if direction == "es_to_en" else "en_to_es"
        if voices_of != self._config.direction:
            self._change_config(direction=voices_of)
        self._refresh_tray_texts()
        self._sync_hud_bridge_state()

    def _launch_alive(self) -> bool:
        """A dub is being started and that start has not been called off."""
        thread = self._launch_thread
        return (
            thread is not None
            and thread.is_alive()
            and self._abandoned_seq < self._launch_seq
        )

    def _is_dubbing(self) -> bool:
        return self._launch_alive() or self._active_status() in (
            SessionStatus.ACTIVE,
            SessionStatus.PREPARING,
        )

    def toggle_translation(self) -> None:
        """The tray's own start and stop; the tab takes it as the choice for its video."""
        if self._start_pending is not None:
            self._drop_pending_start()
            return
        if self._stop_dubbing():
            return
        self._start_when_stopped(None, {})

    def _stop_dubbing(self) -> bool:
        """Stops whichever session is running or being started; False when none was."""
        was_launching = self._launch_alive()
        self._abandoned_seq = self._launch_seq  # the start under way, if any, is called off
        if self._yt_orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
            self._yt_orchestrator.stop()
            return True
        if self._orchestrator.status in (SessionStatus.ACTIVE, SessionStatus.PREPARING):
            self._speed_bridge.set_transport_listener(None)
            self._speed_bridge.release_control()
            self._orchestrator.stop()
            return True
        return was_launching

    def _drop_pending_start(self) -> None:
        self._start_pending = None
        self._sync_hud_bridge_state()

    def _start_when_stopped(
        self,
        key: tuple[str, str, str] | None,
        start: dict[str, object],
        tries: int | None = None,
    ) -> None:
        """Start a dub once the start called off before it, if any, has come to its end.

        Two starts never run at once: the one called off would undo what the new one does. While
        waiting, the tab is told the dub is on its way. ``key`` is the tab's choice this start
        answers; the wait ends without a start if the viewer chooses something else meanwhile.
        """
        thread = self._launch_thread
        waiting = thread is not None and thread.is_alive()
        left = self._START_WAIT_TRIES if tries is None else tries
        if not waiting:
            self._start_pending = None
            self._start_dubbing(**start)  # type: ignore[arg-type]
            return
        if left <= 0:
            self._start_pending = None
            self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None, session_state="idle")
            self._window.update_status(
                SessionStatus.IDLE,
                "The dub before this one is still stopping; choose our voices again in a moment.",
            )
            return
        pending = key or ("", "tray", "")
        if self._start_pending != pending:
            self._start_pending = pending
            self._sync_hud_bridge_state()

        def _again() -> None:
            if self._start_pending == pending:  # nothing else was chosen meanwhile
                self._start_when_stopped(key, start, left - 1)

        QTimer.singleShot(120, _again)

    def _youtube_track_note(self) -> str | None:
        wish = self._speed_bridge.audio_wish
        if isinstance(wish, AudioWish) and wish.audio == "youtube":
            detail = f": {wish.track_name}" if wish.track_name else ""
            return f"Playing YouTube's own audio track{detail}"
        return None

    def _follow_audio_wish(self) -> None:
        """Start or stop the dub when what the tab wants to hear changes.

        Only a change is acted on: a start or stop made from the tray is not undone by the tab
        repeating its choice, and the tab then takes what the app does as the choice.
        """
        wish = self._speed_bridge.audio_wish
        if not isinstance(wish, AudioWish):
            return
        key = (wish.video_id, wish.audio, wish.direction)
        if key == self._wish_key:
            return
        self._wish_key = key
        if wish.direction and wish.audio != "ours":
            # A video our voices can dub: have its track at hand before our voice is asked for.
            self._fetch_track_ahead(wish.video_id, "en" if wish.direction == "en_to_es" else "es")
        if wish.by == "app":
            return  # the tab only followed what the app was already doing
        if self._start_pending is not None and self._start_pending != key:
            self._drop_pending_start()  # the viewer chose something else meanwhile
        dubbing = self._is_dubbing()
        if wish.audio != "ours":
            if dubbing:
                self._stop_dubbing()
            note = self._youtube_track_note()
            if note:
                self._window.update_status(SessionStatus.IDLE, note)
            return
        if not wish.direction:
            return  # a video our voices cannot dub
        start: dict[str, object] = {
            "automatic": wish.by != "hand",
            "direction": wish.direction,
            "start_at": wish.start_at,
        }
        if not dubbing:
            self._start_when_stopped(key, start)
        elif wish.direction != self._dub_direction:
            # Another direction: stop, and start again once that stop has been heard. The tab is
            # told "preparing" all along, so it does not take the stop for the app giving up.
            self._start_pending = key
            self._stop_dubbing()
            self._sync_hud_bridge_state()
            QTimer.singleShot(
                120, lambda: self._start_pending == key and self._start_when_stopped(key, start)
            )
        # Same direction on another video: the running dub moves on to it by itself.

    def _fetch_track_ahead(self, video_id: str, source_lang: str) -> None:
        """Fetch a video's audio track in the background, before a dub of it is asked for.

        One fetch at a time; of the videos shown while one is fetched, only the last is fetched
        next. A fetch that fails changes nothing: a dub fetches its track itself when it starts,
        and a start that comes while the track downloads waits for that same download.
        """
        wanted = (video_id, source_lang)
        if not video_id:
            return
        with self._track_ahead_lock:
            if wanted in (self._track_ahead_done, self._track_ahead_wanted):
                return
            self._track_ahead_wanted = wanted
            if self._track_ahead_thread is not None:
                return  # the one fetching takes it next
            thread = threading.Thread(
                target=self._fetch_tracks_ahead, name="traductor-track-ahead", daemon=True
            )
            self._track_ahead_thread = thread
        thread.start()

    def _fetch_tracks_ahead(self) -> None:
        while True:
            with self._track_ahead_lock:
                wanted = self._track_ahead_wanted
                if wanted is None or wanted == self._track_ahead_done:
                    self._track_ahead_wanted = None
                    self._track_ahead_thread = None
                    return
            try:
                self._yt_audio_transcriber.fetch_metadata_and_audio(
                    f"https://www.youtube.com/watch?v={wanted[0]}", source_lang=wanted[1]
                )
            except Exception:
                pass
            with self._track_ahead_lock:
                self._track_ahead_done = wanted

    def _start_refused(self, automatic: bool, title: str, text: str) -> None:
        """A dub cannot start: say why; in a dialog only when the viewer asked for it by hand."""
        self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None, session_state="idle")
        if automatic:
            self._window.update_status(SessionStatus.IDLE, text)
            return
        QMessageBox.warning(self._window, title, text)
        self.show_control_panel()

    def _start_dubbing(
        self,
        automatic: bool = False,
        direction: str | None = None,
        start_at: float = 0.0,
    ) -> None:
        """Dub the video on screen from ``start_at``; ``automatic`` when nobody asked by hand."""
        headset = self._window.selected_headset()
        sink = self._selected_sink
        if headset is None:
            self._start_refused(
                automatic,
                "Headset Required",
                "Please connect and select a headset before starting translation.",
            )
            return

        if sink is None:
            self._start_refused(
                automatic,
                "Silent Capture Bridge Required",
                "To mute the original English audio without muting your headset, "
                "click 'Install Driver' (VB-Cable / BlackHole 2ch) in the Doctor window.",
            )
            return

        if direction and direction != self._shown_direction():
            self._set_video_direction(direction)
        direction = self._shown_direction()
        self._dub_direction = direction
        self._dub_on_youtube = True
        self._launch_seq += 1
        launch = self._launch_seq

        def _called_off() -> bool:
            return self._abandoned_seq >= launch

        # Use the active voice profile's calibrated natural conversational scale
        target_lang = "en" if self._config.direction == "es_to_en" else "es"
        voice_profile = resolve_voice_profile(self._active_voice_id(), target_lang=target_lang)
        effective_scale = voice_profile.natural_length_scale

        def _launch_worker() -> None:
            if _called_off():
                self._bridge.status_changed.emit(SessionStatus.IDLE)
                return
            # STRICT ZERO-LEAK: hold the browser frozen & muted where the dub starts, before any work!
            self._speed_bridge.set_hud_state(
                busy_message="Preparando nuestra voz...",
                hold_paused_at=start_at,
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
                    self._speed_bridge.set_hud_state(
                        busy_message="Cargando el video...",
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
                elif event_name == "pause" or not is_playing:
                    self._orchestrator.set_paused(True)
                elif event_name == "play" or is_playing:
                    self._orchestrator.set_paused(False)

            def _start_live_whisper() -> None:
                if _called_off():
                    return
                self._dub_on_youtube = False
                self._speed_bridge.set_mute_original(False)  # this sound is listened to: it must reach the cable
                self._route_guard.activate_silent_sink(headset=headset, sink=sink)
                self._speed_bridge.set_hud_state(
                    busy_message="Cargando los modelos...",
                    hold_paused_at=start_at,
                    session_state="preparing",
                )
                self._window_status_message("Loading 100% local AI models (offline Whisper)...")
                self._model_manager.ensure_all_loaded(
                    whisper_model=self._config.whisper_model,
                    spanish_voice=self._active_voice_id(),
                    on_progress=self._bridge.info_message.emit,
                )
                self._orchestrator.start(
                    headset=headset,
                    sink=sink,
                    base_length_scale=effective_scale,
                    auto_pause_media=self._config.auto_pause_media,
                    direction=direction,
                )
                # ONLY NOW — once Whisper is 100% listening & audio muted — release the freeze & Play!
                self._speed_bridge.set_transport_listener(_on_whisper_bridge_transport)
                self._speed_bridge.set_hud_state(
                    busy_message="",
                    hold_paused_at=None,
                    session_state="active",
                )
                self._speed_bridge.queue_seek(start_at)
                self._speed_bridge.queue_action("play")

            try:
                # The orchestrator resolves the live URL from the browser bridge itself.
                run_with_youtube_caption_fallback(
                    start_youtube=lambda: self._yt_orchestrator.start(
                        youtube_url="",
                        headset=headset,
                        sink=sink,
                        base_length_scale=effective_scale,
                        direction=direction,
                        voice_gender=voice_profile.gender,
                        suppress_start_error_callback=True,
                        keep_frozen_on_error=True,
                        start_at_sec=start_at,
                        called_off=_called_off,
                    ),
                    stop_youtube=lambda: self._yt_orchestrator.stop(preserve_freeze=True),
                    start_live_whisper=_start_live_whisper,
                    on_info=self._bridge.info_message.emit,
                )
                if _called_off():
                    # Called off too early for the session to hear it: stop what got through.
                    self._yt_orchestrator.stop()
                    self._orchestrator.stop()
                    self._speed_bridge.release_control()
                    self._bridge.status_changed.emit(SessionStatus.IDLE)
            except Exception as exc:
                self._speed_bridge.set_transport_listener(None)
                self._speed_bridge.release_control()
                self._route_guard.restore_previous_output()
                if isinstance(exc, DubStopped) or _called_off():
                    # Stopped on purpose while it was still preparing: nothing failed.
                    self._bridge.status_changed.emit(SessionStatus.IDLE)
                    return
                self._bridge.error_message.emit(str(exc))
                self._bridge.status_changed.emit(SessionStatus.ERROR)

        self._on_status_changed_ui(SessionStatus.PREPARING)
        self._launch_thread = threading.Thread(
            target=_launch_worker, name="traductor-launcher", daemon=True
        )
        self._launch_thread.start()

    def quit_application(self) -> None:
        self.close_everything()
        self._app.quit()

    def close_everything(self) -> None:
        """Stop what runs, give the system's sound back and close the windows; once.

        One that fails to stop is told in the log and keeps none of the others open.
        """
        if self._closed:
            return
        self._closed = True
        for close in (
            self._hotplug_timer.stop,
            self._telemetry_timer.stop,
            self._yt_orchestrator.stop,
            self._orchestrator.stop,
            self._speed_bridge.stop,
            self._subtitle_overlay.close,
            self._tray.hide,
            self._window.force_close,
        ):
            try:
                close()
            except Exception:
                traceback.print_exc()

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
        """Take the headset chosen in the window; the sink is derived from it."""
        headset = self._window.selected_headset()

        # Recompute sinks if user switched headset so the chosen headset is excluded from sinks
        if headset is not None and headset.output_device_id != self._config.headset_output_id:
            endpoints = self._catalog.list_endpoints()
            self._sinks = discover_capture_sinks(
                endpoints,
                excluded_output_id=headset.output_device_id,
                excluded_output_name=headset.output_device_name,
            )
        sink = pick_capture_sink(self._sinks, self._config)
        self._selected_sink = sink

        self._change_config(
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
        )

        # Keep YouTube on-video HUD pill synced with current direction, voice & filtered voice catalog
        self._sync_hud_bridge_state()
        if headset is not None:
            # A dub that is running goes on through the output just chosen, wherever it was chosen.
            self._yt_orchestrator.set_output_device(headset.output_device_id)

        if self._active_status() == SessionStatus.IDLE:
            self._window.update_status(SessionStatus.IDLE)
        self._free_stranded_default_output()
        self._refresh_doctor_panel()
        self._rebuild_tray_headset_submenu()

    def _on_output_chosen_by_hand(self) -> None:
        """An output picked in the window, in the tray or on the pill: ours, and the system's too."""
        self._sync_selection_from_window()
        headset = self._window.selected_headset()
        if headset is not None:
            self._give_system_sound_to(headset)

    def _give_system_sound_to(self, headset: HeadsetProfile) -> None:
        try:
            # The video's own sound is played by the browser on the system's default output.
            followed = self._route_guard.give_system_sound_to(headset)
        except Exception:
            followed = False  # our voice has moved already: the system's sound stays where it is
        if not followed:
            self._on_info_ui(
                f"Our voice moved to {headset.output_device_name}, but the system's default output "
                "could not be changed: a video's own sound stays where it was."
            )

    def _free_stranded_default_output(self) -> None:
        """With nothing running, the system's sound is never left on the silent cable."""
        if self._active_status() != SessionStatus.IDLE:
            return
        headset = self._window.selected_headset()
        sink = self._selected_sink
        if headset is None or sink is None:
            return
        try:
            self._route_guard.leave_silent_sink_if_stranded(headset=headset, sink=sink)
        except Exception:
            pass  # the sound stays where it is: nothing here may stop the app

    def _on_tray_auto_pause_toggled(self, checked: bool) -> None:
        self._change_config(auto_pause_media=bool(checked))
        self._orchestrator.set_auto_pause_media(self._config.auto_pause_media)
        state_str = "ON (pauses video per phrase)" if checked else "OFF (continuous video)"
        self._on_info_ui(f"Auto-Pause Sync Mode {state_str}")

    def _on_tray_subtitles_toggled(self, checked: bool) -> None:
        self._set_floating_subtitles(bool(checked))

    def _set_floating_subtitles(self, want_subtitles: bool) -> None:
        prev_subtitles = self._config.show_floating_subtitles
        self._change_config(show_floating_subtitles=want_subtitles)
        self._subtitles_action.setChecked(want_subtitles)

        if not want_subtitles:
            self._subtitle_overlay.hide()
        elif not prev_subtitles:
            self._subtitle_overlay.place_on_screen(
                self._config.subtitle_pos_x,
                self._config.subtitle_pos_y,
            )
            if self._orchestrator.status == SessionStatus.ACTIVE:
                self._subtitle_overlay.show_listening_state(
                    self._config.auto_pause_media,
                )
            elif self._orchestrator.status == SessionStatus.PREPARING:
                self._subtitle_overlay.show_preparing_state()
            else:
                self._subtitle_overlay.show_preview_state()
            self._subtitle_overlay.show()

    def _on_subtitle_position_changed(self, x: int, y: int) -> None:
        self._change_config(subtitle_pos_x=x, subtitle_pos_y=y)

    def _on_subtitle_hidden_by_user(self) -> None:
        self._set_floating_subtitles(False)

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
            already_shown = index == self._window.headset_combo.currentIndex()
            self._window.headset_combo.setCurrentIndex(index)
            if already_shown:
                # Picked again: the list announces only a change, and the system's sound may
                # have gone elsewhere since this output was chosen.
                self._on_output_chosen_by_hand()
            self.refresh_devices(force_rescan=False)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self.toggle_translation()
        elif reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self._window.isVisible() and not self._window.isMinimized():
                self._window.hide()
            else:
                self.show_control_panel()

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
        self._tray_status = status
        self._refresh_tray_texts()
        if status == SessionStatus.ACTIVE:
            if self._floating_subtitles_wanted():
                self._subtitle_overlay.place_on_screen(
                    self._config.subtitle_pos_x,
                    self._config.subtitle_pos_y,
                )
                self._subtitle_overlay.show_listening_state(
                    self._config.auto_pause_media,
                )
                self._subtitle_overlay.show()
            else:
                self._subtitle_overlay.hide()
        elif status == SessionStatus.PREPARING:
            if self._floating_subtitles_wanted():
                self._subtitle_overlay.place_on_screen(
                    self._config.subtitle_pos_x,
                    self._config.subtitle_pos_y,
                )
                self._subtitle_overlay.show_preparing_state()
                self._subtitle_overlay.show()
            else:
                self._subtitle_overlay.hide()
        else:
            self._subtitle_overlay.hide()
            self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None)
        if status == SessionStatus.IDLE:
            self._free_stranded_default_output()
        note = self._youtube_track_note() if status == SessionStatus.IDLE else None
        if note:
            self._window.update_status(status, note)
        else:
            self._window.update_status(status)
        self._sync_hud_bridge_state()

    def _floating_subtitles_wanted(self) -> bool:
        """Our own subtitles, for sound that has none: a YouTube video shows YouTube's own."""
        return bool(self._config.show_floating_subtitles) and not self._dub_on_youtube

    def _refresh_tray_texts(self) -> None:
        self._toggle_action.setText(tray_toggle_text(self._shown_direction(), self._tray_status))
        self._tray.setToolTip(tray_tooltip(self._shown_direction(), self._tray_status))

    def _on_translation_ui(self, event: TranslationEvent) -> None:
        self._window.update_translation_preview(event, self._config.direction)
        if self._floating_subtitles_wanted():
            self._subtitle_overlay.update_subtitles(
                event,
                auto_pause=self._config.auto_pause_media,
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

    # The video for which the viewer chose the voice by hand: its speaker is not followed.
    _voice_chosen_video = ""

    def _voice_lang(self) -> str:
        return "en" if self._config.direction == "es_to_en" else "es"

    def _video_on_screen(self) -> str:
        wish = self._speed_bridge.audio_wish
        return wish.video_id if isinstance(wish, AudioWish) else ""

    def _voice_of_gender(self, gender: str, lang: str) -> SpanishVoiceProfile:
        """The voice for a man or a woman: the one in use if it is one, else the viewer's own."""
        want = "Female" if str(gender).lower().startswith("f") else "Male"
        current = resolve_voice_profile(self._active_voice_id(), target_lang=lang)
        if current.language == lang and current.gender == want:
            return current
        remembered = self._config.voice_by_gender
        own = remembered.get(f"{lang}:{want}") if isinstance(remembered, dict) else None
        for voice in get_voices_for_language(lang):
            if voice.voice_id == own and voice.gender == want:
                return voice
        return pick_voice_for_gender(want, target_lang=lang, current_voice_id=current.voice_id)

    def _use_voice(self, voice_id: str, lang: str) -> None:
        self._change_config(**{"english_voice" if lang == "en" else "spanish_voice": voice_id})

    def _voice_for_speaker(self, gender: str, video_id: str) -> float | None:
        """Pick the voice after who speaks in the video; its length scale, None to keep the voice.

        Called by the dub, off the UI thread, before a video's first sentence is spoken. A voice
        the viewer chose by hand for that video is kept.
        """
        if video_id and video_id == self._voice_chosen_video:
            return None
        lang = self._voice_lang()
        voice = self._voice_of_gender(gender, lang)
        if voice.voice_id == self._active_voice_id():
            return None
        self._use_voice(voice.voice_id, lang)
        self._sync_hud_bridge_state()
        self._bridge.info_message.emit(
            f"Voice follows the speaker: {voice.persona_name} ({voice.gender})"
        )
        return voice.natural_length_scale

    def _on_speaker_gender_detected_ui(self, requested_gender: str) -> None:
        """The viewer asked for a man's or a woman's voice in the pill on the video."""
        target_lang = self._voice_lang()
        current_vid = self._active_voice_id()
        self._voice_chosen_video = self._video_on_screen()
        matched = self._voice_of_gender(requested_gender, target_lang)
        self._speed_bridge.set_voice_state(gender=matched.gender)
        if matched.voice_id == current_vid:
            self._speed_bridge.set_voice_state(busy_message="")
            return

        self._use_voice(matched.voice_id, target_lang)

        if self._active_status() == SessionStatus.ACTIVE:
            self._apply_live_voice_switch(matched.voice_id, manual=True)
        else:
            self._speed_bridge.set_voice_state(busy_message="")
            self._on_info_ui(f"Voice selected from YouTube: {matched.persona_name} ({matched.gender})")
        self._sync_hud_bridge_state()

    def _on_hud_command_ui(self, kind: str, value: str) -> None:
        """Handle what the pill tells: video_direction, voice_select, output_select, output_sound_on, restart_video."""
        if kind == "output_sound_on":
            try:
                wanted_level = float(value) / 100.0  # the pill's bar, 0 to 100
            except ValueError:
                wanted_level = 0.0
            self._router.unsilence_default_output(wanted_level)
            self._follow_output_silence()  # the pill is told now, not at the next reading
            self._on_info_ui("Windows' sound given back from YouTube")
            return

        if kind == "output_select":
            chosen = next((p for p in self._profiles if p.profile_id == value), None)
            if chosen is None:
                return  # unplugged meanwhile: the next device refresh takes it off the pill's list
            self._window.select_headset(chosen.profile_id)
            self._on_output_chosen_by_hand()  # the same road as a choice made in the window
            self._on_info_ui(f"Output selected from YouTube: {chosen.output_device_name}")
            return

        if kind == "video_direction" and value in ("en_to_es", "es_to_en", "es_to_es"):
            if value != self._shown_direction():
                self._set_video_direction(value)
            return

        if kind == "voice_select" and value:
            target_lang = self._voice_lang()
            profile = resolve_voice_profile(value, target_lang=target_lang)
            # Chosen by hand: kept for this video, and from now on the viewer's voice of its kind.
            self._voice_chosen_video = self._video_on_screen()
            own = dict(self._config.voice_by_gender)
            own[f"{target_lang}:{profile.gender}"] = profile.voice_id
            self._change_config(
                voice_by_gender=own,
                **{"english_voice" if target_lang == "en" else "spanish_voice": profile.voice_id},
            )
            self._sync_hud_bridge_state()
            if self._active_status() == SessionStatus.ACTIVE:
                self._apply_live_voice_switch(profile.voice_id, manual=True)
            else:
                self._speed_bridge.set_hud_state(busy_message="")
                self._on_info_ui(f"Voice selected from YouTube: {profile.persona_name} ({profile.gender})")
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

    def _on_info_ui(self, message: str) -> None:
        cur = self._active_status()
        self._window.update_status(cur, message)
        if cur == SessionStatus.PREPARING and self._floating_subtitles_wanted():
            self._subtitle_overlay.show_preparing_state(f"EN: {message}")

    def tell_a_problem(self, message: str) -> None:
        """Show something that went wrong and keeps nothing from working."""
        self._window.show_error(message)

    def _on_error_ui(self, message: str) -> None:
        self._window.update_status(SessionStatus.ERROR, "Something failed — see the error details below")
        self._window.show_error(message)
        self._tray.showMessage(
            "Traductor Warning",
            message,
            QSystemTrayIcon.MessageIcon.Warning,
            4000,
        )
