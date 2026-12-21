"""Windows itself silenced: the pill is told, and gives the sound back when asked."""

from __future__ import annotations

from unittest.mock import MagicMock

from tests.test_audio_wish_follow import _sync, bridge  # noqa: F401 - `bridge` is the fixture
from tests.test_output_choice import _tray_with_outputs
from traductor.adapters.audio.macos_router import MacOsAudioRouter
from traductor.adapters.audio.router_factory import NoOpAudioRouter
from traductor.adapters.audio.windows_router import WindowsAudioRouter


class _Endpoint:
    """Windows' volume control of one output, as the app uses it."""

    def __init__(self, muted: bool, level: float) -> None:
        self.muted = muted
        self.level = level
        self.calls: list[tuple[str, object]] = []

    def GetMute(self) -> int:  # noqa: N802 - the name Windows gives it
        return 1 if self.muted else 0

    def GetMasterVolumeLevelScalar(self) -> float:  # noqa: N802
        return self.level

    def SetMute(self, mute: int, _context: object) -> None:  # noqa: N802
        self.muted = bool(mute)
        self.calls.append(("mute", bool(mute)))

    def SetMasterVolumeLevelScalar(self, level: float, _context: object) -> None:  # noqa: N802
        self.level = level
        self.calls.append(("level", round(level, 2)))


def _windows(endpoint: _Endpoint | None) -> WindowsAudioRouter:
    router = WindowsAudioRouter()
    router._default_endpoint_volume = lambda: endpoint
    return router


# --- What Windows says --------------------------------------------------------------------------


def test_a_muted_windows_is_silenced_whatever_its_volume() -> None:
    assert _windows(_Endpoint(muted=True, level=0.7)).is_default_output_silenced() is True


def test_a_windows_with_its_volume_at_nothing_is_silenced() -> None:
    assert _windows(_Endpoint(muted=False, level=0.0)).is_default_output_silenced() is True


def test_a_windows_that_sounds_is_not_silenced() -> None:
    assert _windows(_Endpoint(muted=False, level=0.07)).is_default_output_silenced() is False


def test_a_windows_that_cannot_be_read_is_not_known() -> None:
    assert _windows(None).is_default_output_silenced() is None
    broken = WindowsAudioRouter()
    broken._default_endpoint_volume = MagicMock(side_effect=OSError("no audio service"))
    assert broken.is_default_output_silenced() is None
    assert broken.unsilence_default_output(0.4) is False


def test_the_sound_given_back_to_a_muted_windows_keeps_its_volume() -> None:
    endpoint = _Endpoint(muted=True, level=0.7)
    assert _windows(endpoint).unsilence_default_output(0.4) is True
    assert endpoint.muted is False
    assert endpoint.calls == [("mute", False)]  # its volume was fine: it is left as it was


def test_the_sound_given_back_to_a_windows_at_nothing_is_the_volume_asked_for() -> None:
    endpoint = _Endpoint(muted=True, level=0.0)
    assert _windows(endpoint).unsilence_default_output(0.4) is True
    assert endpoint.calls == [("mute", False), ("level", 0.4)]
    barely = _Endpoint(muted=False, level=0.0)
    _windows(barely).unsilence_default_output(0.0)
    assert barely.calls == [("level", 0.1)]  # asked for nothing: still something to hear
    loud = _Endpoint(muted=False, level=0.0)
    _windows(loud).unsilence_default_output(7.0)
    assert loud.calls == [("level", 1.0)]


def test_a_windows_that_sounds_is_left_alone() -> None:
    endpoint = _Endpoint(muted=False, level=0.5)
    assert _windows(endpoint).unsilence_default_output(0.9) is True
    assert endpoint.calls == []


def test_where_the_systems_silence_is_not_read_nothing_is_said_or_done() -> None:
    for router in (NoOpAudioRouter(), MacOsAudioRouter()):
        assert router.is_default_output_silenced() is None
        assert router.unsilence_default_output(0.4) is False


# --- Between the app and the pill ---------------------------------------------------------------


def test_the_pill_is_told_when_windows_is_silenced(bridge) -> None:
    assert _sync(bridge)["output_silenced"] is False
    bridge.set_hud_state(output_silenced=True)
    assert _sync(bridge)["output_silenced"] is True
    background = _sync(bridge, tab_id=8, tab_active=False, visible=False, paused=True)
    assert background["owner"] is False and background["output_silenced"] is True  # any tab shows it
    bridge.set_hud_state(output_silenced=False)
    assert _sync(bridge)["output_silenced"] is False


def test_the_sound_asked_back_on_the_pill_reaches_the_app(bridge) -> None:
    told: list[tuple[str, str]] = []
    bridge.set_hud_command_listener(lambda kind, value: told.append((kind, value)))
    _sync(bridge, event="output_sound_on", output_sound_on="40")
    assert told == [("output_sound_on", "40")]
    _sync(bridge)
    assert told == [("output_sound_on", "40")]  # once: a tick that asks nothing tells nothing


# --- In the app ---------------------------------------------------------------------------------


def test_the_app_tells_the_pill_when_windows_goes_silent_and_when_it_sounds_again() -> None:
    tray = _tray_with_outputs()
    tray._router.is_default_output_silenced.return_value = True
    tray._follow_output_silence()
    tray._speed_bridge.set_hud_state.assert_called_once_with(output_silenced=True)
    tray._follow_output_silence()
    tray._speed_bridge.set_hud_state.assert_called_once()  # told when it changes, not each time it is read
    tray._router.is_default_output_silenced.return_value = False
    tray._follow_output_silence()
    tray._speed_bridge.set_hud_state.assert_called_with(output_silenced=False)


def test_a_windows_that_cannot_be_read_is_told_as_one_that_sounds() -> None:
    tray = _tray_with_outputs()
    tray._router.is_default_output_silenced.return_value = None
    tray._follow_output_silence()
    tray._speed_bridge.set_hud_state.assert_called_once_with(output_silenced=False)


def test_the_sound_asked_back_on_the_pill_is_given_back_and_the_pill_is_told_at_once() -> None:
    tray = _tray_with_outputs()
    tray._router.is_default_output_silenced.return_value = True
    tray._follow_output_silence()

    def give_it_back(_level: float) -> bool:
        tray._router.is_default_output_silenced.return_value = False
        return True

    tray._router.unsilence_default_output.side_effect = give_it_back
    tray._on_hud_command_ui("output_sound_on", "40")

    tray._router.unsilence_default_output.assert_called_once_with(0.4)
    tray._speed_bridge.set_hud_state.assert_called_with(output_silenced=False)


def test_a_sound_asked_back_with_no_volume_named_still_gives_it_back() -> None:
    tray = _tray_with_outputs()
    tray._on_hud_command_ui("output_sound_on", "nonsense")
    tray._router.unsilence_default_output.assert_called_once_with(0.0)
