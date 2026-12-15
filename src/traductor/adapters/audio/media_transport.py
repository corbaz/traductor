"""Cross-platform active media player Pause / Play transport control (Windows WinRT & macOS)."""

from __future__ import annotations

import asyncio
import ctypes
from datetime import datetime, timezone
import shutil
import subprocess
import sys
import threading
import time

from traductor.adapters.youtube.browser_detector import detect_active_browser_youtube_url
from traductor.domain.models import MediaClockSnapshot
from traductor.domain.ports import MediaTransportPort

_BROWSER_HINTS: tuple[str, ...] = (
    "chrome",
    "msedge",
    "edge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "arc",
    "zen",
)


def _send_windows_media_play_pause_key() -> bool:
    if sys.platform != "win32":
        return False
    try:
        vk_media_play_pause = 0xB3
        keyeventf_keyup = 0x0002
        ctypes.windll.user32.keybd_event(vk_media_play_pause, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk_media_play_pause, 0, keyeventf_keyup, 0)
        return True
    except Exception:
        return False


class WindowsMediaTransport:
    """Pauses and resumes only the currently PLAYING Windows media session (e.g. YouTube)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused_app_id: str | None = None
        self._used_key_fallback = False
        self._cached_title = ""
        self._cached_artist = ""
        self._cached_meta_ts = 0.0

    def pause_media(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            app_id, has_any_sessions = self._run_winrt_pause()
            if app_id is not None:
                self._paused_app_id = app_id
                self._used_key_fallback = False
                return True
            # Only fire blind media-key fallback if NO WinRT sessions were registered at all.
            # If WinRT sessions exist (e.g. Chrome + Spotify both PAUSED), never blind-toggle!
            if not has_any_sessions and _send_windows_media_play_pause_key():
                self._paused_app_id = None
                self._used_key_fallback = True
                return True
            return False

    def resume_media(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            target_app = self._paused_app_id
            used_fallback = self._used_key_fallback
            self._paused_app_id = None
            self._used_key_fallback = False

            if target_app is not None:
                return self._run_winrt_resume(target_app)
            if used_fallback:
                return _send_windows_media_play_pause_key()
            return False

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
        if sys.platform != "win32":
            return None
        preferred_app = self._paused_app_id
        snap: MediaClockSnapshot | None = None

        def _worker() -> None:
            nonlocal snap
            try:
                from winrt.windows.media.control import (
                    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
                    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
                )

                async def _coro() -> MediaClockSnapshot | None:
                    mgr = await SessionManager.request_async()
                    sessions = list(mgr.get_sessions())
                    if not sessions:
                        return None

                    chosen = None
                    if preferred_app:
                        chosen = next(
                            (
                                s
                                for s in sessions
                                if str(s.source_app_user_model_id) == preferred_app
                            ),
                            None,
                        )
                    if chosen is None:
                        browser_playing = [
                            s
                            for s in sessions
                            if s.get_playback_info().playback_status == PlaybackStatus.PLAYING
                            and any(
                                h in (s.source_app_user_model_id or "").lower()
                                for h in _BROWSER_HINTS
                            )
                        ]
                        if browser_playing:
                            chosen = browser_playing[0]
                    if chosen is None:
                        any_playing = [
                            s
                            for s in sessions
                            if s.get_playback_info().playback_status == PlaybackStatus.PLAYING
                        ]
                        if any_playing:
                            chosen = any_playing[0]
                    if chosen is None:
                        browsers = [
                            s
                            for s in sessions
                            if any(
                                h in (s.source_app_user_model_id or "").lower()
                                for h in _BROWSER_HINTS
                            )
                        ]
                        chosen = browsers[0] if browsers else sessions[0]

                    info = chosen.get_playback_info()
                    is_playing = info.playback_status == PlaybackStatus.PLAYING
                    tl = chosen.get_timeline_properties()
                    base_pos = max(0.0, float(tl.position.total_seconds()))
                    dur = max(0.0, float(tl.end_time.total_seconds()))

                    pos = base_pos
                    if is_playing and tl.last_updated_time is not None:
                        elapsed = (datetime.now(timezone.utc) - tl.last_updated_time).total_seconds()
                        if 0.0 <= elapsed <= 600.0:
                            pos = base_pos + elapsed
                            if dur > 0.0:
                                pos = min(pos, dur)

                    now_mono = time.monotonic()
                    if include_url or (now_mono - self._cached_meta_ts) >= 2.5 or not self._cached_title:
                        props = await chosen.try_get_media_properties_async()
                        self._cached_title = str(getattr(props, "title", "") or "").strip()
                        self._cached_artist = str(getattr(props, "artist", "") or "").strip()
                        self._cached_meta_ts = now_mono

                    title = self._cached_title
                    artist = self._cached_artist
                    live_url = (
                        detect_active_browser_youtube_url(expected_title=title)
                        if include_url
                        else None
                    )
                    return MediaClockSnapshot(
                        app_id=str(chosen.source_app_user_model_id or ""),
                        title=title,
                        artist=artist,
                        position_sec=pos,
                        duration_sec=dur,
                        is_playing=is_playing,
                        source_url=live_url,
                    )

                snap = asyncio.run(_coro())
            except Exception:
                snap = None

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=1.2)
        return snap

    @staticmethod
    def _run_winrt_pause() -> tuple[str | None, bool]:
        result: tuple[str | None, bool] = (None, False)

        def _worker() -> None:
            nonlocal result
            try:
                from winrt.windows.media.control import (
                    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
                    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
                )

                async def _coro() -> tuple[str | None, bool]:
                    mgr = await SessionManager.request_async()
                    sessions = list(mgr.get_sessions())
                    if not sessions:
                        return None, False

                    playing_sessions = [
                        s
                        for s in sessions
                        if s.get_playback_info().playback_status == PlaybackStatus.PLAYING
                    ]
                    if not playing_sessions:
                        return None, True

                    # Prefer active browser sessions (YouTube / web video) over background players
                    chosen = next(
                        (
                            s
                            for s in playing_sessions
                            if any(
                                h in (s.source_app_user_model_id or "").lower()
                                for h in _BROWSER_HINTS
                            )
                        ),
                        playing_sessions[0],
                    )
                    ok = await chosen.try_pause_async()
                    if ok:
                        return str(chosen.source_app_user_model_id), True
                    return None, True

                result = asyncio.run(_coro())
            except Exception:
                result = (None, False)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=1.5)
        return result

    @staticmethod
    def _run_winrt_resume(target_app_id: str) -> bool:
        resumed = False

        def _worker() -> None:
            nonlocal resumed
            try:
                from winrt.windows.media.control import (
                    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
                    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
                )

                async def _coro() -> bool:
                    mgr = await SessionManager.request_async()
                    sessions = list(mgr.get_sessions())
                    target = next(
                        (
                            s
                            for s in sessions
                            if str(s.source_app_user_model_id) == target_app_id
                        ),
                        None,
                    )
                    if target is None:
                        return False
                    if target.get_playback_info().playback_status == PlaybackStatus.PLAYING:
                        return True
                    return bool(await target.try_play_async())

                resumed = asyncio.run(_coro())
            except Exception:
                resumed = False

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=1.5)
        return resumed


class MacOsMediaTransport:
    """Pauses and resumes active browser/player playback on macOS via AppleScript or media keys."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused_target: str | None = None

    def pause_media(self) -> bool:
        if sys.platform != "darwin":
            return False
        with self._lock:
            osascript = shutil.which("osascript")
            if not osascript:
                return False
            # Try pausing active HTML5 video in Chrome or Safari cleanly via JavaScript/AppleScript
            for browser, script in (
                (
                    "Google Chrome",
                    'tell application "Google Chrome" to if it is running then '
                    'execute active tab of front window javascript '
                    '"(() => { const v = document.querySelector(\'video\'); '
                    'if (v && !v.paused) { v.pause(); return \'PAUSED\'; } return \'\'; })()"',
                ),
                (
                    "Safari",
                    'tell application "Safari" to if it is running then '
                    'do JavaScript "(() => { const v = document.querySelector(\'video\'); '
                    'if (v && !v.paused) { v.pause(); return \'PAUSED\'; } return \'\'; })()" '
                    'in current tab of front window',
                ),
            ):
                try:
                    res = subprocess.run([osascript, "-e", script], capture_output=True, text=True, timeout=1.2)
                    if res.returncode == 0 and "PAUSED" in res.stdout:
                        self._paused_target = browser
                        return True
                except Exception:
                    continue
            return False

    def resume_media(self) -> bool:
        if sys.platform != "darwin":
            return False
        with self._lock:
            target = self._paused_target
            self._paused_target = None
            osascript = shutil.which("osascript")
            if not target or not osascript:
                return False
            if target == "Google Chrome":
                script = (
                    'tell application "Google Chrome" to if it is running then '
                    'execute active tab of front window javascript '
                    '"(() => { const v = document.querySelector(\'video\'); '
                    'if (v && v.paused) { v.play(); return \'PLAYING\'; } return \'\'; })()"'
                )
            else:
                script = (
                    'tell application "Safari" to if it is running then '
                    'do JavaScript "(() => { const v = document.querySelector(\'video\'); '
                    'if (v && v.paused) { v.play(); return \'PLAYING\'; } return \'\'; })()" '
                    'in current tab of front window'
                )
            try:
                res = subprocess.run([osascript, "-e", script], capture_output=True, text=True, timeout=1.2)
                return res.returncode == 0
            except Exception:
                return False

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
        del include_url
        if sys.platform != "darwin":
            return None
        osascript = shutil.which("osascript")
        if not osascript:
            return None
        js = (
            "(() => { const v = document.querySelector('video'); "
            "if (!v) return ''; "
            "return [v.currentTime || 0, v.duration || 0, !v.paused, document.title, location.href].join('|'); })()"
        )
        script = (
            'tell application "Google Chrome" to if it is running then '
            f'execute active tab of front window javascript "{js}"'
        )
        try:
            res = subprocess.run([osascript, "-e", script], capture_output=True, text=True, timeout=1.0)
            if res.returncode == 0 and "|" in res.stdout:
                parts = res.stdout.strip().split("|", 4)
                return MediaClockSnapshot(
                    app_id="Google Chrome",
                    title=parts[3],
                    artist="",
                    position_sec=float(parts[0]),
                    duration_sec=float(parts[1]),
                    is_playing=(parts[2].lower() == "true"),
                    source_url=parts[4] if len(parts) > 4 else None,
                )
        except Exception:
            pass
        return None


class NoOpMediaTransport:
    def pause_media(self) -> bool:
        return False

    def resume_media(self) -> bool:
        return False

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
        del include_url
        return None


def create_media_transport() -> MediaTransportPort:
    if sys.platform == "win32":
        return WindowsMediaTransport()
    if sys.platform == "darwin":
        return MacOsMediaTransport()
    return NoOpMediaTransport()
