"""Tests for S27: persistent always-visible YouTube HUD across tab switches, autohide, and DOM rebuilds."""

from __future__ import annotations

from pathlib import Path


def test_background_js_re_ensures_hud_on_tab_activation_and_navigation() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "youtube_speed_bridge"
    bg = (ext_dir / "background.js").read_text(encoding="utf-8")
    assert "chrome.tabs.onActivated.addListener" in bg
    assert "chrome.tabs.onUpdated.addListener" in bg
    assert "traductor_tab_activated" in bg


def test_content_js_guards_against_autohide_dom_rebuild_inflight_stall_and_single_tick_flicker() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "youtube_speed_bridge"
    content = (ext_dir / "content.js").read_text(encoding="utf-8")
    # Must explicitly resist YouTube's .ytp-autohide hiding rule
    assert "ytp-autohide" in content
    # Must guard inFlight against service-worker restart deadlock
    assert "inFlightSince" in content
    # Must tolerate transient sync hiccups before hiding HUD
    assert "consecutiveErrors" in content
    # Must listen to YouTube SPA navigation & background tab-activation pings
    assert "yt-navigate-finish" in content
    assert "traductor_tab_activated" in content
