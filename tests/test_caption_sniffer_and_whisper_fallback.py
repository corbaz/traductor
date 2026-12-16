"""Tests for S23: passive MAIN-world YouTube caption sniffer & automatic Whisper fallback on 429."""

from __future__ import annotations

import json
from pathlib import Path

from traductor.ui.tray_app import run_with_youtube_caption_fallback


def test_extension_registers_main_world_passive_timedtext_caption_sniffer() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "youtube_speed_bridge"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    scripts = manifest.get("content_scripts", [])
    main_entries = [
        entry
        for entry in scripts
        if entry.get("world") == "MAIN"
        and entry.get("run_at") == "document_start"
        and "caption_sniffer.js" in (entry.get("js") or [])
    ]
    assert main_entries, "manifest.json must register caption_sniffer.js in MAIN world at document_start"

    sniffer = (ext_dir / "caption_sniffer.js").read_text(encoding="utf-8")
    assert "/api/timedtext" in sniffer
    assert "TRADUCTOR_CAPTIONS_CAPTURED" in sniffer
    assert "TRADUCTOR_TRIGGER_CAPTIONS" in sniffer
    assert "arraybuffer" in sniffer
    assert "player.setOption(" not in sniffer

    content = (ext_dir / "content.js").read_text(encoding="utf-8")
    assert "TRADUCTOR_CAPTIONS_CAPTURED" in content
    assert "TRADUCTOR_TRIGGER_CAPTIONS" in content
    assert "traductor_yt_captions" in content


def test_youtube_429_error_automatically_falls_back_to_offline_whisper_instead_of_stopping() -> None:
    events: list[str] = []
    infos: list[str] = []

    def _start_yt() -> None:
        events.append("yt_start")
        raise RuntimeError("ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests")

    def _stop_yt() -> None:
        events.append("yt_stop")

    def _start_live_whisper() -> None:
        events.append("whisper_start")

    used_fallback = run_with_youtube_caption_fallback(
        start_youtube=_start_yt,
        stop_youtube=_stop_yt,
        start_live_whisper=_start_live_whisper,
        on_info=infos.append,
    )

    assert used_fallback is True
    assert events == ["yt_start", "yt_stop", "whisper_start"]
    assert any("Whisper" in m or "Live Audio" in m for m in infos)
