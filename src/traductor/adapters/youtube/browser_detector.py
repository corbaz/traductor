"""Detects the live active YouTube URL directly from open browser windows (Windows & macOS)."""

from __future__ import annotations

import shutil
import subprocess
import sys

from traductor.adapters.youtube.transcript_fetcher import extract_youtube_video_id

_WIN_BROWSER_CLASSES: frozenset[str] = frozenset(
    {
        "Chrome_WidgetWin_1",  # Google Chrome, Microsoft Edge, Brave, Opera, Vivaldi, Arc
        "MozillaWindowClass",  # Mozilla Firefox, Zen
    }
)


def normalize_youtube_url(raw_url: str) -> str | None:
    vid = extract_youtube_video_id(raw_url)
    if not vid:
        return None
    return f"https://www.youtube.com/watch?v={vid}"


def detect_active_browser_youtube_url(expected_title: str | None = None) -> str | None:
    """Read the exact YouTube URL from the active browser window without extensions or clipboard."""
    if sys.platform == "win32":
        return _detect_windows_uia_youtube_url(expected_title)
    if sys.platform == "darwin":
        return _detect_macos_browser_youtube_url()
    return None


def _detect_windows_uia_youtube_url(expected_title: str | None = None) -> str | None:
    try:
        import ctypes
        from ctypes import wintypes

        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        user32 = ctypes.windll.user32

        candidates: list[tuple[int, int, str]] = []
        norm_expected = (expected_title or "").strip().lower()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True

            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            if cls_buf.value not in _WIN_BROWSER_CLASSES:
                return True

            title_buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title_buf, length + 1)
            win_title = title_buf.value
            low_title = win_title.lower()

            # Score lower = higher priority
            if norm_expected and norm_expected[:24] in low_title:
                priority = 0
            elif "youtube" in low_title:
                priority = 1
            else:
                priority = 2

            candidates.append((priority, int(hwnd), win_title))
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not candidates:
            return None

        candidates.sort(key=lambda item: item[0])

        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.CoCreateInstance(
            uia_mod.CUIAutomation._reg_clsid_,
            interface=uia_mod.IUIAutomation,
        )
        # UIA_ControlTypePropertyId (30003) == UIA_EditControlTypeId (50004)
        edit_cond = uia.CreatePropertyCondition(30003, 50004)

        for _prio, hwnd, _title in candidates[:6]:
            try:
                root_el = uia.ElementFromHandle(hwnd)
                edits = root_el.FindAll(4, edit_cond)  # TreeScope_Descendants = 4
                for idx in range(min(edits.Length, 12)):
                    ed = edits.GetElement(idx)
                    try:
                        pattern = ed.GetCurrentPattern(10002)  # UIA_ValuePatternId
                        if not pattern:
                            continue
                        val_pat = pattern.QueryInterface(uia_mod.IUIAutomationValuePattern)
                        raw_val = str(val_pat.CurrentValue or "").strip()
                        normalized = normalize_youtube_url(raw_val)
                        if normalized:
                            return normalized
                    except Exception:
                        continue
            except Exception:
                continue
    except Exception:
        return None
    return None


def _detect_macos_browser_youtube_url() -> str | None:
    osascript = shutil.which("osascript")
    if not osascript:
        return None
    scripts = (
        'tell application "Google Chrome" to if it is running then return URL of active tab of front window',
        'tell application "Brave Browser" to if it is running then return URL of active tab of front window',
        'tell application "Safari" to if it is running then return URL of current tab of front window',
    )
    for script in scripts:
        try:
            res = subprocess.run(
                [osascript, "-e", script],
                capture_output=True,
                text=True,
                timeout=1.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                normalized = normalize_youtube_url(res.stdout.strip())
                if normalized:
                    return normalized
        except Exception:
            continue
    return None
