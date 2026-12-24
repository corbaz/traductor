"""A headset that connects is where the sound comes out: listed, chosen and the system's output too."""

from __future__ import annotations

from unittest.mock import MagicMock

from PySide6.QtWidgets import QMenu

from tests.test_doctor_window_and_tray_state import _make_tray, _make_window
from traductor.domain.models import AppConfig, AudioEndpoint, SessionStatus


def _output(index: int, name: str) -> AudioEndpoint:
    return AudioEndpoint(f"sd:{index}", name, "Core Audio", False, True, 48000, 2)


def _microphone(index: int, name: str) -> AudioEndpoint:
    return AudioEndpoint(f"sd:{index}", name, "Core Audio", True, False, 16000, 1)


SPEAKERS = [_output(1, "MacBook Pro Speakers"), _microphone(0, "MacBook Pro Microphone")]
MINISO = [_output(5, "MINISO X15PRO"), _microphone(4, "MINISO X15PRO")]
TV = [_output(7, "LG TV")]


class _Machine:
    """The outputs plugged in, and the one the system plays on."""

    def __init__(self, *plugged: list[AudioEndpoint], saved: str, system: str) -> None:
        self.tray = _make_tray(AppConfig(selected_profile_id=saved))
        self.tray._window = _make_window()
        self.tray._playback_stream = MagicMock()
        self.tray._refresh_doctor_panel = MagicMock()
        self.tray._headset_menu = QMenu()
        self.tray._route_guard.give_system_sound_to.return_value = True
        self.tray._router.get_default_output_device_name.return_value = system
        self.tray._catalog = MagicMock()
        self._set(plugged)
        self.tray.refresh_devices(force_rescan=False)  # as the app does when it starts

    def _set(self, plugged) -> None:
        endpoints = [endpoint for device in plugged for endpoint in device]
        self.tray._catalog.list_endpoints.return_value = endpoints
        self.tray._catalog.get_os_hotplug_fingerprint.return_value = frozenset(e.id for e in endpoints)

    def plugged_is_now(self, *plugged: list[AudioEndpoint]) -> None:
        self._set(plugged)
        self.tray._poll_audio_hotplug()

    @property
    def chosen(self) -> str:
        return self.tray._config.selected_profile_id

    @property
    def told_to_the_pill(self) -> tuple[list[str], str]:
        told = self.tray._speed_bridge.set_hud_state.call_args.kwargs
        return [o["id"] for o in told["outputs"]], told["output_id"]

    @property
    def given_the_systems_sound(self) -> list[str]:
        calls = self.tray._route_guard.give_system_sound_to.call_args_list
        return [call.args[0].profile_id for call in calls]


def test_a_headset_that_connects_is_listed_chosen_and_the_systems_output() -> None:
    machine = _Machine(SPEAKERS, saved="macbook-pro-speakers", system="MacBook Pro Speakers")
    assert machine.chosen == "macbook-pro-speakers"
    assert machine.given_the_systems_sound == []  # starting the app changes nothing in the system

    machine.plugged_is_now(SPEAKERS, MINISO)

    assert machine.chosen == "miniso-x15pro"
    assert machine.told_to_the_pill == (["miniso-x15pro", "macbook-pro-speakers"], "miniso-x15pro")
    assert machine.given_the_systems_sound == ["miniso-x15pro"]


def test_a_headset_that_leaves_gives_its_place_back_and_takes_it_again_when_it_returns() -> None:
    machine = _Machine(SPEAKERS, MINISO, saved="miniso-x15pro", system="MINISO X15PRO")
    machine.plugged_is_now(SPEAKERS)
    assert machine.told_to_the_pill == (["macbook-pro-speakers"], "macbook-pro-speakers")
    machine.plugged_is_now(SPEAKERS, MINISO)
    assert machine.chosen == "miniso-x15pro"


def test_a_screen_that_connects_does_not_take_the_sound_from_the_headset() -> None:
    machine = _Machine(SPEAKERS, MINISO, saved="miniso-x15pro", system="MINISO X15PRO")
    machine.plugged_is_now(SPEAKERS, MINISO, TV)
    outputs, in_use = machine.told_to_the_pill
    assert "lg-tv" in outputs and in_use == "miniso-x15pro"
    assert machine.given_the_systems_sound == []


def test_with_no_headset_a_screen_that_connects_is_chosen_as_before_and_the_system_is_left_alone() -> None:
    machine = _Machine(SPEAKERS, saved="macbook-pro-speakers", system="MacBook Pro Speakers")
    machine.plugged_is_now(SPEAKERS, TV)
    assert machine.chosen == "lg-tv"
    assert machine.given_the_systems_sound == []


def test_a_headset_connected_before_the_app_starts_is_the_one_the_system_already_plays_on() -> None:
    machine = _Machine(SPEAKERS, MINISO, saved="macbook-pro-speakers", system="MINISO X15PRO")
    assert machine.chosen == "miniso-x15pro"
    assert machine.given_the_systems_sound == []


def test_a_screen_chosen_by_hand_is_still_the_output_when_the_app_starts_again() -> None:
    machine = _Machine(SPEAKERS, MINISO, TV, saved="lg-tv", system="LG TV")
    assert machine.chosen == "lg-tv"


def test_a_headset_the_system_cannot_be_moved_to_is_said() -> None:
    machine = _Machine(SPEAKERS, saved="macbook-pro-speakers", system="MacBook Pro Speakers")
    machine.tray._route_guard.give_system_sound_to.return_value = False
    said: list[str] = []
    machine.tray._on_info_ui = said.append
    machine.plugged_is_now(SPEAKERS, MINISO)
    assert machine.chosen == "miniso-x15pro"
    assert "could not be changed" in said[-1]


def test_a_headset_that_connects_during_a_dub_is_taken_when_the_dub_ends() -> None:
    machine = _Machine(SPEAKERS, saved="macbook-pro-speakers", system="MacBook Pro Speakers")
    machine.tray._yt_orchestrator.status = SessionStatus.ACTIVE
    machine.plugged_is_now(SPEAKERS, MINISO)
    assert machine.chosen == "macbook-pro-speakers"
    machine.tray._yt_orchestrator.status = SessionStatus.IDLE
    machine.plugged_is_now(SPEAKERS, MINISO)
    assert machine.chosen == "miniso-x15pro"
