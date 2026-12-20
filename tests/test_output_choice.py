"""Where our voice comes out: any of the machine's enabled outputs, chosen on the pill or in the window."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

from tests.test_audio_wish_follow import (  # noqa: F401 - `bridge` is the fixture
    HEADSET,
    SINK,
    _Fetcher,
    _Mt,
    _Router,
    _sync,
    _Transport,
    _Tts,
    bridge,
)
from PySide6.QtWidgets import QMenu

from tests.test_doctor_window_and_tray_state import _make_tray, _make_window, _qt_app
from tests.test_late_sentence import _playing_tab, _until
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import AppConfig, HeadsetProfile

G432 = HeadsetProfile("g432-gaming-headset", "G432 Gaming Headset", "sd:19", "Altavoces (G432 Gaming Headset)", "sd:3", "Mic (G432)")
TV = HeadsetProfile("beyond-tv", "Beyond TV", "sd:21", "Beyond TV (High Definition Audio Device)")
OUTPUTS = [
    {"id": "g432-gaming-headset", "name": "Altavoces (G432 Gaming Headset)"},
    {"id": "beyond-tv", "name": "Beyond TV (High Definition Audio Device)"},
]


# --- Between the app and the pill -------------------------------------------------------------


def test_the_pill_is_told_the_outputs_and_the_one_in_use(bridge) -> None:
    assert _sync(bridge)["outputs"] == []
    bridge.set_hud_state(outputs=OUTPUTS, output_id="beyond-tv")
    reply = _sync(bridge)
    assert reply["outputs"] == OUTPUTS
    assert reply["output_id"] == "beyond-tv"
    background = _sync(bridge, tab_id=8, tab_active=False, visible=False, paused=True)
    assert background["owner"] is False and background["outputs"] == OUTPUTS  # any tab may show the list


def test_an_output_chosen_on_the_pill_reaches_the_app(bridge) -> None:
    told: list[tuple[str, str]] = []
    bridge.set_hud_command_listener(lambda kind, value: told.append((kind, value)))
    _sync(bridge, event="output_select", output_select="beyond-tv")
    assert told == [("output_select", "beyond-tv")]
    _sync(bridge)
    assert told == [("output_select", "beyond-tv")]  # once: a tick that asks nothing tells nothing


# --- In the app -------------------------------------------------------------------------------


def _tray_with_outputs():
    tray = _make_tray(AppConfig(selected_profile_id=G432.profile_id, headset_output_id=G432.output_device_id))
    tray._profiles = [G432, TV]
    tray._catalog = MagicMock()
    tray._catalog.list_endpoints.return_value = []
    tray._sinks = []
    tray._selected_sink = None
    tray._refresh_doctor_panel = MagicMock()  # the readiness panel is not what is tested here
    tray._headset_menu = QMenu()
    return tray


def test_the_app_tells_the_pill_every_output_it_can_play_on() -> None:
    tray = _tray_with_outputs()
    tray._sync_hud_bridge_state()
    told = tray._speed_bridge.set_hud_state.call_args.kwargs
    assert told["outputs"] == OUTPUTS
    assert told["output_id"] == G432.profile_id


def test_an_output_chosen_on_the_pill_becomes_the_apps_output_and_the_running_dub_moves_to_it() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV  # what the window shows once the app selects it

    tray._on_hud_command_ui("output_select", TV.profile_id)

    tray._window.select_headset.assert_called_once_with(TV.profile_id)
    assert tray._config.selected_profile_id == TV.profile_id
    assert tray._config.headset_output_id == "sd:21"
    assert tray._config.headset_output_name == "Beyond TV (High Definition Audio Device)"
    assert tray._config.headset_mic_id is None  # this output has no microphone of its own
    tray._config_store.save_config.assert_called_with(tray._config)
    tray._yt_orchestrator.set_output_device.assert_called_once_with("sd:21")
    assert tray._speed_bridge.set_hud_state.call_args.kwargs["output_id"] == TV.profile_id
    ticked = [a.text() for a in tray._headset_menu.actions() if a.isChecked()]
    assert ticked == ["Beyond TV"]  # the tray's own menu follows


def test_an_output_that_is_no_longer_there_changes_nothing() -> None:
    tray = _tray_with_outputs()
    before = tray._config
    tray._on_hud_command_ui("output_select", "unplugged-speakers")
    assert tray._config == before
    tray._window.select_headset.assert_not_called()
    tray._yt_orchestrator.set_output_device.assert_not_called()


def test_the_window_selects_an_output_without_announcing_a_change_of_its_own() -> None:
    _qt_app()
    window = _make_window()
    changes: list[str] = []
    window._on_selection_changed = lambda: changes.append("changed")
    window.populate_devices([G432, TV], AppConfig(selected_profile_id=G432.profile_id))
    assert window.selected_headset() == G432

    assert window.select_headset(TV.profile_id) is True
    assert window.selected_headset() == TV
    assert window.select_headset("unplugged-speakers") is False
    assert window.selected_headset() == TV
    assert changes == []  # whoever asked for it carries on from here


# --- The dub itself -----------------------------------------------------------------------------

CUES = [
    RawSubtitleCue(0.2, 1.6, "Primera frase."),
    RawSubtitleCue(6.0, 7.4, "Segunda frase."),
    RawSubtitleCue(8.0, 9.4, "Tercera frase."),
]


class _Speaker:
    def __init__(self) -> None:
        self.devices: list[str] = []

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del should_abort
        self.devices.append(output_device_id)
        time.sleep(0.05)
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


def test_a_dub_that_is_running_goes_on_through_the_output_chosen_meanwhile(bridge, tmp_path: Path) -> None:
    stop, seen, speaker = threading.Event(), [], _Speaker()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url="https://www.youtube.com/watch?v=FFF66666666", headset=HEADSET, sink=SINK)
        assert _until(lambda: len(speaker.devices) == 1, timeout=8.0)
        orch.set_output_device("sd:21")
        assert _until(lambda: len(speaker.devices) == 3, timeout=15.0)
        assert speaker.devices == [HEADSET.output_device_id, "sd:21", "sd:21"]
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


class _GatedFetcher(_Fetcher):
    """Holds the dub in its preparation until the gate opens."""

    def __init__(self, bridge, cues, gate: threading.Event) -> None:
        super().__init__(bridge, cues)
        self._gate = gate

    def fetch_cues(self, *args, **kwargs):
        self._gate.wait(10)
        return super().fetch_cues(*args, **kwargs)


def test_an_output_chosen_while_the_dub_is_being_prepared_is_the_one_it_starts_on(bridge, tmp_path: Path) -> None:
    stop, seen, speaker, gate = threading.Event(), [], _Speaker(), threading.Event()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_GatedFetcher(bridge, CUES, gate),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    starting = threading.Thread(
        target=lambda: orch.start(youtube_url="https://www.youtube.com/watch?v=HHH88888888", headset=HEADSET, sink=SINK),
        daemon=True,
    )
    try:
        starting.start()
        assert _until(lambda: orch.status.name == "PREPARING", timeout=5.0)
        orch.set_output_device("sd:21")
        gate.set()
        assert _until(lambda: len(speaker.devices) >= 1, timeout=10.0)
        assert speaker.devices[0] == "sd:21"
    finally:
        gate.set()
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)
        starting.join(timeout=2.0)


class _SlowSpeaker:
    """Takes a second and a half over a sentence, and stops when told to, saying how much was heard."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        self.calls.append((output_device_id, int(samples.shape[0])))
        whole = samples.shape[0] / float(sample_rate)
        for step in range(150):
            if should_abort is not None and should_abort():
                return whole * step / 150.0
            time.sleep(0.01)
        return whole

    def stop(self) -> None:
        return None


def test_the_sentence_being_said_moves_to_the_chosen_output_at_once(bridge, tmp_path: Path) -> None:
    stop, seen, speaker = threading.Event(), [], _SlowSpeaker()
    tab = _playing_tab(bridge, stop, seen)
    time.sleep(0.12)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=speaker,
        media_transport=_Transport(),
        transcript_fetcher=_Fetcher(bridge, CUES),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
        speed_bridge=bridge,
        initial_buffer_seconds=5.0,
    )
    try:
        orch.start(youtube_url="https://www.youtube.com/watch?v=GGG77777777", headset=HEADSET, sink=SINK)
        assert _until(lambda: len(speaker.calls) == 1, timeout=8.0)
        time.sleep(0.3)
        orch.set_output_device("sd:21")
        # The next sentence is seconds away: a second call this soon is the rest of this one.
        assert _until(lambda: len(speaker.calls) >= 2, timeout=1.0)
        (first_device, whole), (second_device, rest) = speaker.calls[:2]
        assert (first_device, second_device) == (HEADSET.output_device_id, "sd:21")
        assert 0 < rest < whole  # what was left of the sentence, not the sentence again
    finally:
        orch.stop()
        stop.set()
        tab.join(timeout=1.0)


def test_an_output_chosen_while_nothing_plays_is_not_kept_for_the_next_dub(tmp_path: Path) -> None:
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Speaker(),
        media_transport=_Transport(),
        transcript_fetcher=MagicMock(),
        mt_provider=lambda: _Mt(),
        tts_provider=lambda: _Tts(),
    )
    orch.set_output_device("sd:21")  # no dub: the next start is told its own output
    assert orch._output_device_id is None


def test_an_app_with_nothing_running_does_not_leave_the_default_output_on_the_silent_cable(monkeypatch) -> None:
    from tests.test_doctor_window_and_tray_state import SINK
    from traductor.domain.models import SessionStatus
    from traductor.ui import tray_app

    monkeypatch.setattr(tray_app, "pick_capture_sink", lambda sinks, config: SINK)
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV

    tray._sync_selection_from_window()  # at start, and whenever an output is chosen
    tray._route_guard.leave_silent_sink_if_stranded.assert_called_once_with(headset=TV, sink=SINK)

    tray._route_guard.reset_mock()
    tray._on_status_changed_ui(SessionStatus.IDLE)  # and when a dub or a listening ends
    tray._route_guard.leave_silent_sink_if_stranded.assert_called_once_with(headset=TV, sink=SINK)

    tray._route_guard.reset_mock()
    tray._yt_orchestrator.status = SessionStatus.ACTIVE
    tray._sync_selection_from_window()  # never while something runs
    tray._route_guard.leave_silent_sink_if_stranded.assert_not_called()


# --- The video's own sound goes where the chosen output is ----------------------------------------


def test_an_output_chosen_on_the_pill_is_given_the_systems_sound_too() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV

    tray._on_hud_command_ui("output_select", TV.profile_id)

    tray._route_guard.give_system_sound_to.assert_called_once_with(TV)


def test_an_output_chosen_in_the_window_or_the_tray_is_given_the_systems_sound_too() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV

    tray._on_output_chosen_by_hand()  # what the window calls when its list is changed by hand

    assert tray._config.selected_profile_id == TV.profile_id
    tray._route_guard.give_system_sound_to.assert_called_once_with(TV)


def test_outputs_that_only_refresh_do_not_move_the_systems_sound() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV

    tray._sync_selection_from_window()  # at start and when a device is plugged in: nobody chose

    tray._route_guard.give_system_sound_to.assert_not_called()


def test_a_system_that_refuses_the_change_does_not_stop_the_choice() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV
    tray._route_guard.give_system_sound_to.side_effect = OSError("no audio service")

    tray._on_hud_command_ui("output_select", TV.profile_id)

    assert tray._config.selected_profile_id == TV.profile_id  # our voice still moves


def test_the_window_tells_the_app_of_an_output_chosen_by_hand() -> None:
    from traductor.ui import tray_app
    import inspect

    wiring = inspect.getsource(tray_app)
    assert "on_selection_changed=self._on_output_chosen_by_hand" in wiring


def test_the_output_already_shown_picked_again_in_the_window_is_announced_too() -> None:
    _qt_app()
    window = _make_window()
    changes: list[str] = []
    window._on_selection_changed = lambda: changes.append("changed")
    window.populate_devices([G432, TV], AppConfig(selected_profile_id=TV.profile_id))
    shown = window.headset_combo.currentIndex()

    window.headset_combo.activated.emit(shown)  # the viewer opens the list and picks the same one
    assert changes == ["changed"]  # the system's sound may have gone elsewhere meanwhile

    other = 1 - shown
    window.headset_combo.setCurrentIndex(other)  # a change by hand: the list says so itself...
    window.headset_combo.activated.emit(other)  # ...and the pick that made it is not told twice
    assert changes == ["changed", "changed"]


def test_the_output_already_ticked_picked_again_in_the_tray_is_given_the_systems_sound() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV
    tray._window.headset_combo = MagicMock()  # the window's list, built with the window
    tray._window.headset_combo.count.return_value = 2
    tray._window.headset_combo.currentIndex.return_value = 1
    tray.refresh_devices = MagicMock()

    tray._select_headset_index(1)

    tray._route_guard.give_system_sound_to.assert_called_once_with(TV)

    tray._route_guard.reset_mock()
    tray._select_headset_index(0)  # another one: the window's list announces the change itself
    tray._window.headset_combo.setCurrentIndex.assert_called_with(0)
    tray._route_guard.give_system_sound_to.assert_not_called()


def test_a_window_that_only_lists_its_outputs_again_announces_no_choice() -> None:
    _qt_app()
    window = _make_window()
    changes: list[str] = []
    window._on_selection_changed = lambda: changes.append("changed")  # listening from the start
    window.populate_devices([G432, TV], AppConfig(selected_profile_id=G432.profile_id))
    window.populate_devices([G432, TV], AppConfig(selected_profile_id=TV.profile_id))  # a refresh
    window.populate_devices([TV], AppConfig(selected_profile_id=TV.profile_id))  # one unplugged
    assert window.selected_headset() == TV
    assert changes == []  # nobody chose: the system's sound is not moved


def test_the_viewer_is_told_when_the_systems_sound_could_not_follow_the_choice() -> None:
    tray = _tray_with_outputs()
    tray._window.selected_headset.return_value = TV
    tray._on_info_ui = MagicMock()

    tray._route_guard.give_system_sound_to.return_value = False  # the system would not take it
    tray._on_output_chosen_by_hand()
    assert "Beyond TV" in tray._on_info_ui.call_args.args[0]
    assert "system" in tray._on_info_ui.call_args.args[0].lower()

    tray._on_info_ui.reset_mock()
    tray._route_guard.give_system_sound_to.side_effect = OSError("no audio service")
    tray._on_output_chosen_by_hand()
    assert "Beyond TV" in tray._on_info_ui.call_args.args[0]

    tray._on_info_ui.reset_mock()
    tray._route_guard.give_system_sound_to.side_effect = None
    tray._route_guard.give_system_sound_to.return_value = True
    tray._on_output_chosen_by_hand()
    tray._on_info_ui.assert_not_called()  # nothing to tell when it went well
