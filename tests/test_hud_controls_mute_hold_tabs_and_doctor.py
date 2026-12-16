"""Tests for S24: sleek on-video HUD controls, mute+pause-hold on start, CC preservation, tab handoff, & Doctor UI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
import urllib.request

import numpy as np

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import (
    AppConfig,
    CaptureSink,
    HeadsetProfile,
    MediaClockSnapshot,
    SessionStatus,
)


def _post_json(url: str, payload: dict[str, object]) -> dict[str, object]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_speed_bridge_exposes_direction_voices_hold_pause_and_dispatches_hud_commands() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.start() is True
    commands: list[tuple[str, str]] = []
    bridge.set_hud_command_listener(lambda kind, val: commands.append((kind, val)))

    try:
        bridge.set_hud_state(
            direction="en_to_es",
            voice_id="es_ES-davefx-medium",
            voice_name="David",
            gender="Male",
            voices=[
                {"id": "es_ES-davefx-medium", "name": "David", "gender": "Male"},
                {"id": "es_MX-claude-high", "name": "Claudia HD", "gender": "Female"},
            ],
            hold_paused_at=0.0,
        )
        sync_url = f"http://127.0.0.1:{bridge.port}/sync"
        r1 = _post_json(
            sync_url,
            {
                "event": "direction_switch",
                "direction_switch": "es_to_en",
                "tab_id": 10,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=EEE55555555",
                "title": "Demo - YouTube",
                "currentTime": 1.0,
                "duration": 60.0,
                "paused": False,
                "playbackRate": 1.0,
            },
        )
        assert r1["direction"] == "en_to_es"
        assert r1["voice_id"] == "es_ES-davefx-medium"
        assert r1["voice_name"] == "David"
        assert r1["hold_paused_at"] == 0.0
        assert len(r1["voices"]) == 2
        assert ("direction_switch", "es_to_en") in commands

        _post_json(
            sync_url,
            {
                "event": "voice_select",
                "voice_select": "es_MX-claude-high",
                "tab_id": 10,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=EEE55555555",
                "title": "Demo - YouTube",
                "currentTime": 1.0,
                "duration": 60.0,
                "paused": False,
                "playbackRate": 1.0,
            },
        )
        assert ("voice_select", "es_MX-claude-high") in commands

        _post_json(
            sync_url,
            {
                "event": "restart_video",
                "tab_id": 10,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=EEE55555555",
                "title": "Demo - YouTube",
                "currentTime": 12.0,
                "duration": 60.0,
                "paused": False,
                "playbackRate": 1.0,
            },
        )
        assert ("restart_video", "") in commands

        _post_json(
            sync_url,
            {
                "event": "toggle_power",
                "power_action": "start",
                "ext_version": "2026.1216.0800",
                "tab_id": 10,
                "visible": True,
                "url": "https://www.youtube.com/watch?v=EEE55555555",
                "title": "Demo - YouTube",
                "currentTime": 0.0,
                "duration": 60.0,
                "paused": True,
                "playbackRate": 1.0,
            },
        )
        assert ("toggle_power", "start") in commands
        assert bridge.last_ext_version == "2026.1216.0800"
    finally:
        bridge.stop()


def test_orchestrator_mutes_and_holds_paused_at_zero_before_fetching_captions(tmp_path: Path) -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.start() is True
    order: list[str] = []

    class _TrackingRouter:
        def supports_auto_routing(self) -> bool:
            return True

        def get_default_output_device_id(self) -> str:
            return "headset_out"

        def set_default_output_device(self, dev_id: str) -> bool:
            if dev_id == "sink_out":
                order.append("mute_activated")
            return True

    class _TrackingFetcher:
        def fetch_cues(self, *_a: object, **_k: object) -> list[RawSubtitleCue]:
            order.append("fetch_cues")
            # While fetching captions, bridge must enforce hold_paused_at == 0.0!
            assert bridge.hold_paused_at == 0.0
            return [
                RawSubtitleCue(0.2, 3.0, "First sentence from zero."),
                RawSubtitleCue(3.2, 6.0, "Second sentence."),
            ]

    class _DummyPlayback:
        def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
            del output_device_id, should_abort
            time.sleep(0.05)
            return samples.shape[0] / float(sample_rate)

        def stop(self) -> None:
            return None

    class _DummyTransport:
        def pause_media(self) -> bool:
            return True

        def resume_media(self) -> bool:
            return True

        def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
            del include_url
            return None

    class _DummyMt:
        def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return f"ES: {text}"

    class _DummyTts:
        def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
            del text, length_scale
            return np.full(16000, 0.2, dtype=np.float32), 16000

    stop_sim = threading.Event()

    def _sim_tab() -> None:
        sync_url = f"http://127.0.0.1:{bridge.port}/sync"
        while not stop_sim.is_set():
            try:
                _post_json(
                    sync_url,
                    {
                        "event": "tick",
                        "tab_id": 77,
                        "visible": True,
                        "url": "https://www.youtube.com/watch?v=FFF66666666",
                        "title": "Test - YouTube",
                        "currentTime": 0.0,
                        "duration": 60.0,
                        "paused": True,
                        "playbackRate": 1.0,
                    },
                )
            except Exception:
                pass
            time.sleep(0.04)

    t = threading.Thread(target=_sim_tab, daemon=True)
    t.start()
    time.sleep(0.12)

    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_TrackingRouter(), JsonConfigStore(tmp_path)),
        playback_stream=_DummyPlayback(),
        media_transport=_DummyTransport(),
        transcript_fetcher=_TrackingFetcher(),
        mt_provider=lambda: _DummyMt(),
        tts_provider=lambda: _DummyTts(),
        speed_bridge=bridge,
        initial_buffer_seconds=12.0,
    )
    try:
        orch.start(
            youtube_url="https://www.youtube.com/watch?v=FFF66666666",
            headset=HeadsetProfile("h1", "G432", "headset_out", "Out", "mic", "Mic", "headset_out"),
            sink=CaptureSink("sink_out", "CABLE", "in", "In", "virtual_cable", "sink_out"),
        )
        assert order.index("mute_activated") < order.index("fetch_cues")
        # Once ready & active, hold_paused_at is released!
        assert bridge.hold_paused_at is None
    finally:
        orch.stop()
        stop_sim.set()
        t.join(timeout=1.0)
        bridge.stop()


def test_caption_sniffer_never_disables_real_youtube_subtitles_and_content_pauses_on_tab_leave() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "youtube_speed_bridge"
    sniffer = (ext_dir / "caption_sniffer.js").read_text(encoding="utf-8")
    # Must NEVER turn off the user's real YouTube CC overlay!
    assert 'setOption("captions", "track", {})' not in sniffer

    content = (ext_dir / "content.js").read_text(encoding="utf-8")
    assert "direction_switch" in content
    assert "voice_select" in content
    assert "restart_video" in content
    assert "hold_paused_at" in content
    assert 'document.visibilityState === "hidden"' in content


def test_doctor_shows_check_timestamp_and_auto_pause_switch_remains_editable() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from traductor.ui.control_panel import ControlPanelWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
    )
    panel.populate_devices(
        [HeadsetProfile("h1", "G432", "o1", "Out", "m1", "Mic")],
        [CaptureSink("s1", "CABLE", "i1", "In", "virtual_cable")],
        AppConfig(youtube_prebuffer_mode=True),
    )
    panel.update_status(SessionStatus.IDLE)
    # Bottom Auto-Pause switch must remain editable even when YouTube Sync Mode is ON
    assert panel.auto_pause_checkbox.isEnabled() is True

    panel.set_doctor_results(
        headset_ok=True,
        headset_msg="G432",
        cable_ok=True,
        cable_msg="Ready",
        bridge_ok=True,
        bridge_msg="Connected",
        models_ok=True,
        models_msg="All local models cached",
        checked_at="07:35:00",
    )
    assert "07:35:00" in panel.doctor_summary_label.text()
    panel.force_close()
