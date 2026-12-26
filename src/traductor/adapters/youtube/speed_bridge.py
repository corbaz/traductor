"""Local 127.0.0.1 HTTP bridge between the app and the YouTube tab: video clock, on-video controls, commands."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import math
import os
from pathlib import Path
import socket
import socketserver
import sys
import threading
import time
import urllib.request

from traductor._version import APP_VERSION
from traductor.adapters.youtube.transcript_fetcher import (
    RawSubtitleCue,
    extract_youtube_video_id,
)
from traductor.domain.models import MediaClockSnapshot

DEFAULT_BRIDGE_PORT = 18765
_CONNECTION_TTL_SEC = 2.8
# How long a tab the viewer acted in keeps the app with nothing started for it yet.
_CLAIM_SEC = 8.0
_UNSET = object()
_AUDIO_CHOICES = ("original", "youtube", "ours")
_DUB_DIRECTIONS = ("en_to_es", "es_to_en", "es_to_es")


@dataclass(frozen=True)
class AudioWish:
    """What the viewer hears on the followed tab's video, as that tab reports it.

    ``audio``      ``original`` (the video as it is), ``youtube`` (YouTube's own track in the
                   viewer's language) or ``ours`` (the app's voices)
    ``by``         ``auto`` (the tab's own rule), ``hand`` (the viewer chose it) or ``app`` (the tab
                   followed what the app was doing)
    ``direction``  how this video would be dubbed (``en_to_es``, ``es_to_en``, ``es_to_es``); empty
                   when it cannot be
    ``start_at``   where in the video a dub asked for now starts, in seconds
    """

    video_id: str
    audio: str
    by: str
    direction: str
    start_at: float
    track_name: str


class _ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    # Critical on Windows: SO_REUSEADDR allows multiple stale processes to co-bind the same port
    # while routing traffic to the oldest zombie process. Enforce exclusive ownership on win32!
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Not HTTPServer's own: it asks the network for this machine's name, which nobody uses here.
        # On macOS that takes seconds, and asks the user to let "Python" look into the local network.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def request_previous_bridge_shutdown(
    host: str = "127.0.0.1",
    port: int = DEFAULT_BRIDGE_PORT,
    timeout_sec: float = 1.2,
) -> bool:
    """Ask any older running Traductor instance on localhost to shut down cleanly."""
    req = urllib.request.Request(
        f"http://{host}:{port}/shutdown",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return resp.status == 200
    except Exception:
        return False


class YoutubeSpeedBridgeServer:
    """Lightweight 127.0.0.1 JSON server talking to the local YouTube Speed Bridge extension."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = DEFAULT_BRIDGE_PORT,
        on_shutdown_requested: Callable[[], None] | None = None,
    ) -> None:
        self._host = host
        self._requested_port = int(port)
        self._actual_port = int(port)
        self._on_shutdown_requested = on_shutdown_requested
        self._transport_listener: Callable[[bool, float, str], None] | None = None
        self._gender_switch_listener: Callable[[str], None] | None = None
        self._hud_command_listener: Callable[[str, str], None] | None = None

        self._lock = threading.Lock()
        self._caption_cond = threading.Condition(self._lock)
        self._controlling = False
        self._session_state = "idle"
        self._audio_wish: AudioWish | None = None
        self._video_direction = ""
        self._direction = "en_to_es"
        self._voice_id = "es_ES-davefx-medium"
        self._voice_name = "David"
        self._voice_backup = ""  # who speaks for the chosen online voice while its service does not answer
        self._voice_gender = "Male"
        self._voices: list[dict[str, str]] = []
        # Where our voice can come out, and where it does: the pill offers the choice.
        self._outputs: list[dict[str, str]] = []
        self._output_id = ""
        self._output_silenced = False  # the system's own output muted or at no volume
        self._busy_message = ""
        self._hold_paused_at: float | None = None
        self._pending_action = "none"
        self._pending_seek_sec: float | None = None
        # The video's own sound during our dub: a tab that can mute itself is told to.
        self._tab_can_mute = False
        # How loud the player's own volume bar is set in the tab followed, 0.0 (muted) to 1.0.
        self._voice_volume = 1.0
        self._mute_original = False

        self._active_tab_id: int | None = None
        self._active_tab_priority: int = 0
        # Whether the window of the tab that has the app is the one in use, as its last tick said.
        self._active_tab_focused: bool = True
        self._active_tab_wall: float = 0.0
        self._claim_wall: float = 0.0  # when the viewer last acted in the tab followed
        self._last_ext_version: str = ""
        self._browser_captions: dict[tuple[str, str], list[RawSubtitleCue]] = {}
        # What the viewer reads: YouTube's subtitles in a language, its translations included.
        self._shown_subtitles: dict[tuple[str, str], list[RawSubtitleCue]] = {}
        self._subtitles_on = False
        self._ad_showing = False
        # What the tab is asked for: a video, a language, and whether as it is shown there.
        self._caption_request: tuple[str, str, bool] | None = None

        self._last_tick_wall = 0.0
        self._last_url = ""
        self._last_video_id: str | None = None
        self._last_title = ""
        self._last_pos_sec = 0.0
        self._last_dur_sec = 0.0
        self._last_paused = True
        self._last_reported_rate = 1.0

        self._server: _ExclusiveThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._actual_port

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return (time.monotonic() - self._last_tick_wall) <= _CONNECTION_TTL_SEC

    @property
    def tab_can_mute(self) -> bool:
        """Whether the tab followed, still reporting, silences its own sound when told to."""
        with self._lock:
            return self._tab_can_mute and (time.monotonic() - self._last_tick_wall) <= _CONNECTION_TTL_SEC

    @property
    def voice_volume(self) -> float:
        """How loud our voice is to be: what the volume bar of the tab followed says."""
        with self._lock:
            return self._voice_volume

    def set_mute_original(self, muted: bool) -> None:
        """Tell the tab followed to silence the video's own sound (our dub replaces it), or not."""
        with self._lock:
            self._mute_original = bool(muted)

    @property
    def is_controlling(self) -> bool:
        with self._lock:
            return self._controlling

    @property
    def audio_wish(self) -> AudioWish | None:
        """What is to be heard on the followed tab; None when no tab says, or not decided yet."""
        with self._lock:
            if (time.monotonic() - self._last_tick_wall) > _CONNECTION_TTL_SEC:
                return None
            return self._audio_wish

    @property
    def last_reported_rate(self) -> float:
        with self._lock:
            return self._last_reported_rate

    @property
    def hold_paused_at(self) -> float | None:
        with self._lock:
            return self._hold_paused_at

    @property
    def last_ext_version(self) -> str:
        with self._lock:
            return self._last_ext_version

    @property
    def setup_url(self) -> str:
        return f"http://{self._host}:{self._actual_port}/setup"

    def start(self) -> bool:
        with self._lock:
            if self._server is not None:
                return True

        bridge = self

        class _BridgeHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                del format, args

            def _send_json(self, status: int, payload: dict[str, object]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()
                self.wfile.write(raw)

            def _send_html(self, status: int, html_body: str) -> None:
                raw = html_body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._send_json(200, {"ok": True})

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/health"):
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "version": APP_VERSION,
                            "pid": os.getpid(),
                            "connected": bridge.is_connected,
                            "controlling": bridge.is_controlling,
                            "reported_rate": bridge.last_reported_rate,
                        },
                    )
                    return
                if self.path.startswith("/setup"):
                    self._send_html(200, bridge._build_setup_html())
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path.startswith("/shutdown"):
                    length = int(self.headers.get("Content-Length", "0"))
                    if length > 0:
                        _ = self.rfile.read(min(length, 4096))
                    self._send_json(200, {"ok": True, "shutting_down": True})
                    if bridge._on_shutdown_requested is not None:
                        threading.Timer(0.05, bridge._on_shutdown_requested).start()
                    return
                if self.path.startswith("/captions"):
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        body = self.rfile.read(max(0, min(length, 4 * 1024 * 1024)))
                        data = json.loads(body.decode("utf-8")) if body else {}
                        count = bridge._handle_captions_upload(data)
                        self._send_json(200, {"ok": True, "count": count})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return
                if not self.path.startswith("/sync"):
                    self._send_json(404, {"error": "not_found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(max(0, min(length, 32768)))
                    data = json.loads(body.decode("utf-8")) if body else {}
                    reply = bridge._handle_sync_tick(data)
                    self._send_json(200, reply)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})

        try:
            srv = _ExclusiveThreadingHTTPServer((self._host, self._requested_port), _BridgeHandler)
        except OSError:
            return False

        self._actual_port = int(srv.server_address[1])
        self._server = srv
        self._thread = threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.15},
            name="traductor-yt-speed-bridge",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self.release_control()
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def set_controlling(self, controlling: bool) -> None:
        """Tells the browser tab whether its video is being dubbed. Its speed is the viewer's own."""
        with self._lock:
            self._controlling = bool(controlling)

    def release_control(self) -> None:
        with self._lock:
            self._controlling = False
            self._busy_message = ""
            self._hold_paused_at = None
            self._pending_action = "none"
            self._pending_seek_sec = None

    def set_voice_state(
        self,
        gender: str | None = None,
        busy_message: str | None = None,
    ) -> None:
        with self._lock:
            if gender is not None:
                self._voice_gender = "Female" if str(gender).lower().startswith("f") else "Male"
            if busy_message is not None:
                self._busy_message = str(busy_message)

    def set_hud_state(
        self,
        direction: str | None = None,
        voice_id: str | None = None,
        voice_name: str | None = None,
        voice_backup: str | None = None,
        gender: str | None = None,
        voices: list[dict[str, str]] | None = None,
        busy_message: str | None = None,
        hold_paused_at: float | None | object = _UNSET,
        session_state: str | None = None,
        outputs: list[dict[str, str]] | None = None,
        output_id: str | None = None,
        output_silenced: bool | None = None,
    ) -> None:
        with self._lock:
            if output_silenced is not None:
                self._output_silenced = bool(output_silenced)
            if outputs is not None:
                self._outputs = [dict(o) for o in outputs]
            if output_id is not None:
                self._output_id = str(output_id)
            if direction is not None:
                self._direction = "es_to_en" if direction == "es_to_en" else "en_to_es"
            if voice_id is not None:
                self._voice_id = str(voice_id)
            if voice_name is not None:
                self._voice_name = str(voice_name)
            if voice_backup is not None:
                self._voice_backup = str(voice_backup)
            if gender is not None:
                self._voice_gender = "Female" if str(gender).lower().startswith("f") else "Male"
            if voices is not None:
                self._voices = [dict(v) for v in voices]
            if busy_message is not None:
                self._busy_message = str(busy_message)
            if hold_paused_at is not _UNSET:
                self._hold_paused_at = (
                    None if hold_paused_at is None else max(0.0, float(hold_paused_at))  # type: ignore[arg-type]
                )
            if session_state in ("idle", "preparing", "active"):
                self._session_state = session_state

    def set_hud_command_listener(
        self,
        listener: Callable[[str, str], None] | None,
    ) -> None:
        """Register callback invoked on the pill's commands (video_direction, voice_select, output_select, output_sound_on, restart_video)."""
        with self._lock:
            self._hud_command_listener = listener

    def set_gender_switch_listener(
        self,
        listener: Callable[[str], None] | None,
    ) -> None:
        """Register callback invoked when the user clicks Male/Female on YouTube's video HUD."""
        with self._lock:
            self._gender_switch_listener = listener

    def set_transport_listener(
        self,
        listener: Callable[[bool, float, str], None] | None,
    ) -> None:
        """Register an instant callback invoked on pause, play, seek, or video change events."""
        with self._lock:
            self._transport_listener = listener

    def queue_action(self, action: str) -> None:
        if action in ("pause", "play", "none"):
            with self._lock:
                self._pending_action = action

    def queue_seek(self, seconds: float) -> None:
        with self._lock:
            self._pending_seek_sec = max(0.0, float(seconds))

    def queue_seek_and_pause(self, seconds: float = 0.0) -> None:
        with self._lock:
            self._pending_seek_sec = max(0.0, float(seconds))
            self._pending_action = "pause"

    def get_live_clock(self) -> MediaClockSnapshot | None:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_tick_wall
            if elapsed > _CONNECTION_TTL_SEC:
                return None

            pos = self._last_pos_sec
            if not self._last_paused and elapsed > 0.0:
                pos += elapsed * self._last_reported_rate
            if self._last_dur_sec > 0.0:
                pos = min(self._last_dur_sec, pos)

            return MediaClockSnapshot(
                app_id="YouTubeSpeedBridge",
                title=self._last_title,
                artist="YouTube",
                position_sec=max(0.0, pos),
                duration_sec=max(0.0, self._last_dur_sec),
                is_playing=not self._last_paused,
                source_url=self._last_url or None,
            )

    @property
    def subtitles_on(self) -> bool:
        """Whether the viewer reads subtitles on the video, or is about to."""
        with self._lock:
            return self._subtitles_on

    @property
    def ad_showing(self) -> bool:
        """Whether an advertisement plays where the video goes: the video is told as stopped.
        Not known any more once its tab has gone quiet (it was closed)."""
        with self._lock:
            return self._ad_showing and (time.monotonic() - self._last_tick_wall) <= _CONNECTION_TTL_SEC

    def shown_subtitles(self, video_id: str, lang: str = "es") -> list[RawSubtitleCue] | None:
        """The subtitles in a language the viewer reads, or has read, on a video."""
        with self._lock:
            return self._shown_subtitles.get((video_id, lang))

    def request_shown_subtitles(
        self,
        video_id: str,
        lang: str = "es",
        timeout_sec: float = 4.0,
    ) -> list[RawSubtitleCue] | None:
        """The same, waiting for YouTube to load them: a page just opened has not shown any yet."""
        return self._ask_the_tab(self._shown_subtitles, video_id, lang, True, timeout_sec)

    def get_cached_browser_captions(
        self,
        video_id: str,
        lang: str = "en",
    ) -> list[RawSubtitleCue] | None:
        norm_lang = "es" if str(lang).lower().startswith("es") else "en"
        with self._lock:
            cached = self._browser_captions.get((video_id, norm_lang))
            return list(cached) if cached else None

    def request_browser_captions(
        self,
        video_id: str,
        lang: str = "en",
        timeout_sec: float = 2.6,
    ) -> list[RawSubtitleCue] | None:
        """Ask the active logged-in YouTube tab to push authenticated captions via POST /captions."""
        norm_lang = "es" if str(lang).lower().startswith("es") else "en"
        found = self._ask_the_tab(self._browser_captions, video_id, norm_lang, False, timeout_sec)
        return list(found) if found else None

    def _ask_the_tab(
        self,
        kept: dict[tuple[str, str], list[RawSubtitleCue]],
        video_id: str,
        lang: str,
        shown: bool,
        timeout_sec: float,
    ) -> list[RawSubtitleCue] | None:
        key = (video_id, lang)
        request = (video_id, lang, shown)
        with self._caption_cond:
            if kept.get(key):
                return kept[key]
            if (time.monotonic() - self._last_tick_wall) > _CONNECTION_TTL_SEC:
                return None
            self._caption_request = request
            deadline = time.monotonic() + max(0.2, float(timeout_sec))
            while key not in kept:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._caption_cond.wait(timeout=min(0.15, remaining))
            if self._caption_request == request:
                self._caption_request = None
            return kept.get(key)

    def _handle_captions_upload(self, data: dict[str, object]) -> int:
        video_id = str(data.get("video_id") or "").strip()
        raw_lang = str(data.get("lang") or "en").strip().lower()
        translated = data.get("translated") is True
        norm_lang = raw_lang.split("-")[0]
        raw_cues = data.get("cues")
        if not video_id or norm_lang not in ("es", "en") or not isinstance(raw_cues, list):
            return 0
        parsed: list[RawSubtitleCue] = []
        for item in raw_cues:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or "").split()).strip()
            if not text:
                continue
            start_sec = max(0.0, float(item.get("start_sec") or 0.0))
            end_sec = max(start_sec + 0.2, float(item.get("end_sec") or (start_sec + 2.0)))
            parsed.append(RawSubtitleCue(start_sec=start_sec, end_sec=end_sec, text=text))

        key = (video_id, norm_lang)
        with self._caption_cond:
            if parsed:
                # A translation is only what is read; the captions themselves can be both.
                for kept in (self._shown_subtitles,) if translated else (self._shown_subtitles, self._browser_captions):
                    if key not in kept and len(kept) >= 32:
                        kept.pop(next(iter(kept)))
                    kept[key] = parsed
            self._caption_cond.notify_all()
        return len(parsed)

    def _handle_sync_tick(self, data: dict[str, object]) -> dict[str, object]:
        now = time.monotonic()
        listener: Callable[[bool, float, str], None] | None = None
        gender_listener: Callable[[str], None] | None = None
        hud_listener: Callable[[str, str], None] | None = None
        requested_gender: str | None = None
        hud_commands: list[tuple[str, str]] = []
        should_notify = False
        event_name = str(data.get("event") or "tick").strip().lower()
        raw_gender_req = str(data.get("gender_switch") or "").strip()
        if raw_gender_req:
            requested_gender = "Female" if raw_gender_req.lower().startswith("f") else "Male"
        raw_voice_req = str(data.get("voice_select") or "").strip()
        if raw_voice_req:
            hud_commands.append(("voice_select", raw_voice_req))
        raw_output_req = str(data.get("output_select") or "").strip()
        if raw_output_req:
            hud_commands.append(("output_select", raw_output_req[:120]))
        raw_sound_req = str(data.get("output_sound_on") or "").strip()
        if raw_sound_req:
            hud_commands.append(("output_sound_on", raw_sound_req[:8]))
        if event_name == "restart_video":
            hud_commands.append(("restart_video", ""))
        wish_audio = str(data.get("audio_wish") or "").strip().lower()
        wish_by = str(data.get("wish_by") or "").strip().lower()
        wish_direction = str(data.get("dub_direction") or "").strip().lower()
        if wish_direction not in _DUB_DIRECTIONS:
            wish_direction = ""
        try:
            wish_start = max(0.0, float(data.get("dub_from") or 0.0))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            wish_start = 0.0
        ext_ver = str(data.get("ext_version") or "").strip()

        raw_tab_id = data.get("tab_id")
        try:
            tab_id = int(raw_tab_id) if raw_tab_id is not None else 0  # type: ignore[arg-type]
        except Exception:
            tab_id = 0
        visible = bool(data.get("visible", True))
        tab_active = bool(data.get("tab_active", visible))
        new_paused = bool(data.get("paused", False))
        is_foreground = visible or tab_active
        # The window in use. An extension from before this field does not say: taken as in use.
        focused = bool(data.get("focused", True))
        has_explicit_hud_click = (
            requested_gender is not None or bool(hud_commands) or event_name == "audio_choice"
        )
        # Play, a seek or another video count as something the viewer did only in the window in
        # use: in any other window the video did it by itself (autoplay, the next video).
        if has_explicit_hud_click or (
            is_foreground and focused and event_name in ("play", "seeking", "seeked", "video_changed")
        ):
            incoming_priority = 4
        elif is_foreground and not new_paused:
            incoming_priority = 3
        elif is_foreground:
            incoming_priority = 2
        elif not new_paused:
            incoming_priority = 1
        else:
            incoming_priority = 0

        with self._lock:
            if ext_ver:
                self._last_ext_version = ext_ver
            is_owner = (
                tab_id <= 0
                or self._active_tab_id is None
                or (now - self._active_tab_wall) > 1.6
                or tab_id == self._active_tab_id
                or incoming_priority > self._active_tab_priority
                # Something done in another tab (its pill, play, a seek) takes the app at once.
                or (incoming_priority == 4 and self._active_tab_priority == 4)
                # Of two tabs that only play in front of their windows, the one whose window the
                # viewer moved to gets the app; otherwise the one that has it keeps it.
                or (
                    incoming_priority == 3
                    and self._active_tab_priority == 3
                    and focused
                    and not self._active_tab_focused
                )
            )
            if not is_owner:
                return {
                    "app_version": APP_VERSION,
                    "session_state": self._session_state,
                    "controlling": False,
                    "owner": False,
                    "direction": self._direction,
                    "voice_id": self._voice_id,
                    "voice_name": self._voice_name,
                    "voice_backup": self._voice_backup,
                    "voice_gender": self._voice_gender,
                    "voices": list(self._voices),
                    "outputs": list(self._outputs),
                    "output_id": self._output_id,
                    "output_silenced": self._output_silenced,
                    "busy_message": "",
                    "hold_paused_at": None,
                    "action": "none",
                    "seek_to": None,
                    "need_captions": None,
                    "mute_original": False,
                }

            if tab_id > 0:
                if incoming_priority == 4:
                    self._claim_wall = now
                elif tab_id != self._active_tab_id:
                    self._claim_wall = 0.0
                # The tab the viewer acted in keeps the app while it stays in front and the app
                # works for it: another tab that merely plays does not take it away.
                claimed = self._claim_wall > 0 and (
                    self._session_state != "idle" or (now - self._claim_wall) <= _CLAIM_SEC
                )
                self._active_tab_id = tab_id
                self._active_tab_focused = focused
                self._active_tab_priority = 4 if (claimed and is_foreground) else incoming_priority
                self._active_tab_wall = now
            self._tab_can_mute = bool(data.get("mutes_tab"))
            self._subtitles_on = data.get("subtitles_on") is True
            self._ad_showing = data.get("ad") is True
            volume = data.get("volume")
            if isinstance(volume, (int, float)) and not isinstance(volume, bool) and math.isfinite(volume):
                self._voice_volume = min(1.0, max(0.0, float(volume)))

            if wish_direction and wish_direction != self._video_direction:
                # Told before a voice asked for in the same tick, so that voice is looked for in
                # the language this video is dubbed into.
                self._video_direction = wish_direction
                hud_commands.insert(0, ("video_direction", wish_direction))
            if requested_gender is not None:
                gender_listener = self._gender_switch_listener
            if hud_commands:
                hud_listener = self._hud_command_listener
            prev_paused = self._last_paused
            prev_pos = self._last_pos_sec
            prev_wall = self._last_tick_wall
            prev_vid = self._last_video_id

            self._last_tick_wall = now
            new_url = str(data.get("url") or "").strip()
            self._last_url = new_url
            new_vid = extract_youtube_video_id(new_url)
            if new_vid is not None:
                self._last_video_id = new_vid
            raw_title = str(data.get("title") or "").strip()
            self._last_title = raw_title.removesuffix(" - YouTube").strip()
            new_pos = max(0.0, float(data.get("currentTime") or 0.0))  # type: ignore[arg-type]
            self._last_pos_sec = new_pos
            self._last_dur_sec = max(0.0, float(data.get("duration") or 0.0))  # type: ignore[arg-type]
            self._last_paused = new_paused
            reported_rate = float(data.get("playbackRate") or 1.0)  # type: ignore[arg-type]
            self._last_reported_rate = max(0.25, min(4.0, reported_rate))
            self._audio_wish = (
                AudioWish(
                    video_id=new_vid,
                    audio=wish_audio,
                    by=wish_by if wish_by in ("auto", "hand", "app") else "auto",
                    direction=wish_direction,
                    start_at=wish_start,
                    track_name=str(data.get("audio_track_name") or "").strip()[:80],
                )
                if new_vid is not None and wish_audio in _AUDIO_CHOICES
                else None
            )

            video_changed = (
                prev_vid is not None
                and new_vid is not None
                and new_vid != prev_vid
            )
            expected_pos = (
                prev_pos + (now - prev_wall) * self._last_reported_rate
                if (prev_wall > 0 and not prev_paused)
                else prev_pos
            )
            seek_jump = prev_wall > 0 and abs(new_pos - expected_pos) > 1.6
            if (
                video_changed
                or event_name in ("pause", "play", "seeking", "seeked", "video_changed")
                or new_paused != prev_paused
                or seek_jump
            ):
                listener = self._transport_listener
                should_notify = listener is not None
                if video_changed:
                    event_name = "video_changed"
                elif seek_jump and event_name == "tick":
                    event_name = "seeking"

            action = self._pending_action
            self._pending_action = "none"
            seek_to = self._pending_seek_sec
            self._pending_seek_sec = None
            need_cap: dict[str, object] | None = None
            if self._caption_request is not None:
                req_vid, req_lang, req_shown = self._caption_request
                if new_vid is None or req_vid == new_vid:
                    need_cap = {"video_id": req_vid, "lang": req_lang}
                    if req_shown:
                        need_cap["shown"] = True

            reply = {
                "app_version": APP_VERSION,
                "session_state": self._session_state,
                "controlling": self._controlling,
                "owner": True,
                "direction": self._direction,
                "voice_id": self._voice_id,
                "voice_name": self._voice_name,
                "voice_backup": self._voice_backup,
                "voice_gender": self._voice_gender,
                "voices": list(self._voices),
                "outputs": list(self._outputs),
                "output_id": self._output_id,
                "output_silenced": self._output_silenced,
                "busy_message": self._busy_message,
                "hold_paused_at": self._hold_paused_at,
                "action": action,
                "seek_to": seek_to,
                "need_captions": need_cap,
                "mute_original": self._mute_original,
            }

        direction_told = bool(hud_commands) and hud_commands[0][0] == "video_direction"
        if direction_told and hud_listener is not None:
            try:
                hud_listener(*hud_commands[0])
            except Exception:
                pass

        if requested_gender is not None and gender_listener is not None:
            try:
                gender_listener(requested_gender)
            except Exception:
                pass

        if hud_listener is not None:
            for cmd_kind, cmd_val in hud_commands[1:] if direction_told else hud_commands:
                try:
                    hud_listener(cmd_kind, cmd_val)
                except Exception:
                    pass

        if should_notify and listener is not None:
            try:
                listener(not new_paused, new_pos, event_name)
            except Exception:
                pass
        return reply

    def _build_setup_html(self) -> str:
        ext_dir = str(Path(__file__).resolve().parents[4] / "youtube_speed_bridge")
        safe_dir = html.escape(ext_dir)
        js_dir = json.dumps(ext_dir)
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Traductor — Activate YouTube Speed Bridge</title>
  <style>
    body {{
      margin: 0; padding: 36px 20px; background: #0F172A; color: #F8FAFC;
      font-family: 'Segoe UI', -apple-system, sans-serif; display: flex; justify-content: center;
    }}
    .wrap {{ max-width: 640px; width: 100%; }}
    .card {{
      background: #1E293B; border: 1px solid #334155; border-radius: 12px;
      padding: 22px 24px; margin-bottom: 16px;
    }}
    h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
    .radar {{
      display: flex; align-items: center; gap: 12px; padding: 14px 16px;
      border-radius: 10px; background: #0F172A; border: 1px solid #F59E0B;
      font-weight: 700; font-size: 15px; color: #FBBF24; margin-bottom: 16px;
    }}
    .radar.ok {{ border-color: #10B981; color: #34D399; background: #052E16; }}
    .dot {{
      width: 12px; height: 12px; border-radius: 50%; background: #F59E0B;
      box-shadow: 0 0 10px #F59E0B;
    }}
    .radar.ok .dot {{ background: #10B981; box-shadow: 0 0 12px #10B981; }}
    .step {{ margin: 14px 0; line-height: 1.55; color: #E2E8F0; }}
    code {{
      background: #0F172A; border: 1px solid #475569; padding: 4px 8px;
      border-radius: 6px; color: #38BDF8; font-size: 13px;
    }}
    .btn {{
      background: #334155; color: #F8FAFC; border: 1px solid #475569;
      padding: 7px 14px; border-radius: 6px; cursor: pointer; font-weight: 600;
      margin-left: 8px;
    }}
    .btn:hover {{ background: #475569; }}
    .btn.primary {{ background: #10B981; color: #052E16; border: none; padding: 10px 18px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>Traductor — Local YouTube Speed Bridge</h1>
      <p style="color:#94A3B8;margin-top:0;">
        Connects YouTube directly to Traductor on <code>127.0.0.1:{self._actual_port}</code> so the dub follows the video's own clock, at whatever speed you watch it.
      </p>
      <div id="radarBox" class="radar">
        <span class="dot"></span>
        <span id="radarText">Waiting for extension + open YouTube video tab...</span>
      </div>

      <div class="step">
        <strong>Step 1:</strong> Open a new browser tab, paste <code>chrome://extensions</code> (or <code>edge://extensions</code>), and enable <strong>Developer mode</strong> (top-right).
        <button class="btn" onclick="navigator.clipboard.writeText('chrome://extensions')">Copy chrome://extensions</button>
      </div>
      <div class="step">
        <strong>Step 2:</strong> Drag the highlighted <code>youtube_speed_bridge</code> folder from the Windows Explorer window we just opened directly onto <code>chrome://extensions</code> (or click <strong>Load unpacked</strong> and paste):<br/>
        <div style="margin-top:8px;">
          <code>{safe_dir}</code>
          <button class="btn" onclick='navigator.clipboard.writeText({js_dir})'>Copy Folder Path</button>
        </div>
      </div>
      <div class="step">
        <strong>Step 3:</strong> Once loaded, it <strong>auto-starts immediately</strong> on your open YouTube tab (you will see a green <strong>Traductor Sync</strong> badge in the top-right corner of the YouTube player!).
        <div style="margin-top:12px;">
          <a href="https://www.youtube.com" target="_blank"><button class="btn primary">Open YouTube Now</button></a>
        </div>
      </div>
    </div>
  </div>
  <script>
    async function pollHealth() {{
      try {{
        const r = await fetch('/health');
        const d = await r.json();
        const box = document.getElementById('radarBox');
        const txt = document.getElementById('radarText');
        if (d.connected) {{
          box.className = 'radar ok';
          const pct = Math.round((d.reported_rate || 1.0) * 100);
          txt.textContent = 'CONNECTED & ACTIVE! Extension is live on YouTube (Video speed: ' + pct + '%). You can close this setup tab.';
        }} else {{
          box.className = 'radar';
          txt.textContent = 'Waiting for extension + open YouTube video tab...';
        }}
      }} catch (_e) {{}}
    }}
    setInterval(pollHealth, 600);
    pollHealth();
  </script>
</body>
</html>"""
