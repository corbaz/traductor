from pathlib import Path

import numpy as np
import pytest

from traductor.adapters.audio.dsp import normalize_to_mono_16k
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.audio_route_guard import AudioRouteGuard, AudioRoutingError
from traductor.domain.models import CaptureSink, HeadsetProfile


class FakeOsAudioRouter:
    def __init__(self, initial_default: str = "sys-g432") -> None:
        self.current_default = initial_default
        self.current_name = "Altavoces (G432 Gaming Headset)"
        self.switch_calls: list[str] = []

    def supports_auto_routing(self) -> bool:
        return True

    def get_default_output_device_id(self) -> str | None:
        return self.current_default

    def get_default_output_device_name(self) -> str | None:
        return self.current_name

    def set_default_output_device(self, device_id_or_name: str) -> bool:
        self.switch_calls.append(device_id_or_name)
        self.current_default = device_id_or_name
        return True


def test_normalize_to_mono_16k_downmixes_stereo_48k_to_mono_16k() -> None:
    # 0.1 seconds of 48 kHz stereo sine wave (4800 frames, 2 channels)
    t = np.linspace(0.0, 0.1, 4800, endpoint=False, dtype=np.float32)
    left = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
    right = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
    stereo = np.column_stack([left, right]).astype(np.float32)

    mono_16k = normalize_to_mono_16k(stereo, source_rate=48000)

    assert mono_16k.ndim == 1
    assert mono_16k.dtype == np.float32
    assert 1580 <= mono_16k.shape[0] <= 1620
    assert float(np.max(np.abs(mono_16k))) > 0.3


def test_audio_route_guard_switches_to_sink_and_restores_headset(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    router = FakeOsAudioRouter(initial_default="sys-g432")
    guard = AudioRouteGuard(router=router, config_store=store)

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432 Gaming Headset",
        output_device_id="sd:1",
        output_device_name="Altavoces (G432 Gaming Headset)",
        mic_device_id="sd:2",
        mic_device_name="Micrófono (G432 Gaming Headset)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:5",
        sink_output_name="CABLE Input (VB-Audio Virtual Cable)",
        capture_input_id="sd:6",
        capture_input_name="CABLE Output (VB-Audio Virtual Cable)",
        mode="virtual_cable",
        system_sink_output_id="sys-vbcable",
    )

    guard.activate_silent_sink(headset=headset, sink=sink)
    assert router.current_default == "sys-vbcable"
    assert store.load_recovery_state() is not None

    guard.restore_previous_output()
    assert router.current_default == "sys-g432"
    assert store.load_recovery_state() is None


def test_audio_route_guard_recovers_after_unclean_shutdown(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    router = FakeOsAudioRouter(initial_default="sys-g432")
    guard = AudioRouteGuard(router=router, config_store=store)

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432 Gaming Headset",
        output_device_id="sd:1",
        output_device_name="Altavoces (G432 Gaming Headset)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:5",
        sink_output_name="CABLE Input (VB-Audio Virtual Cable)",
        capture_input_id="sd:6",
        capture_input_name="CABLE Output (VB-Audio Virtual Cable)",
        mode="virtual_cable",
        system_sink_output_id="sys-vbcable",
    )

    guard.activate_silent_sink(headset=headset, sink=sink)
    assert router.current_default == "sys-vbcable"

    # Simulate fresh process startup after crash while OS audio was still on sys-vbcable
    fresh_guard = AudioRouteGuard(router=router, config_store=store)
    recovered = fresh_guard.recover_if_needed()

    assert recovered is True
    assert router.current_default == "sys-g432"
    assert store.load_recovery_state() is None


def test_audio_route_guard_rejects_routing_headset_into_itself(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    router = FakeOsAudioRouter(initial_default="sys-g432")
    guard = AudioRouteGuard(router=router, config_store=store)

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432 Gaming Headset",
        output_device_id="sd:1",
        output_device_name="Altavoces (G432 Gaming Headset)",
        system_output_device_id="sys-g432",
    )
    bad_sink = CaptureSink(
        sink_output_id="sd:1",
        sink_output_name="Altavoces (G432 Gaming Headset)",
        capture_input_id="loop:1",
        capture_input_name="Altavoces (G432 Gaming Headset) [Loopback]",
        mode="wasapi_loopback",
        system_sink_output_id="sys-g432",
    )

    with pytest.raises(AudioRoutingError):
        guard.activate_silent_sink(headset=headset, sink=bad_sink)


def test_windows_audio_router_reads_live_default_output_when_on_win32() -> None:
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows-only live COM endpoint test")

    from traductor.adapters.audio.windows_router import WindowsAudioRouter

    router = WindowsAudioRouter()
    assert router.supports_auto_routing() is True
    dev_id = router.get_default_output_device_id()
    dev_name = router.get_default_output_device_name()
    assert dev_id is not None and dev_id.startswith("{0.0.0.")
    assert dev_name is not None and len(dev_name) > 0


# --- Windows' default output left on the silent cable with nobody listening to it ------------

_TV = HeadsetProfile(
    profile_id="tv",
    display_name="Beyond TV",
    output_device_id="sd:17",
    output_device_name="Beyond TV (High Definition Audio Device)",
    system_output_device_id="sys-tv",
)
_CABLE = CaptureSink(
    sink_output_id="sd:5",
    sink_output_name="CABLE Input (VB-Audio Virtual Cable)",
    capture_input_id="sd:6",
    capture_input_name="CABLE Output (VB-Audio Virtual Cable)",
    mode="virtual_cable",
    system_sink_output_id="sys-vbcable",
)


def _router_on(default_id: str, name: str) -> FakeOsAudioRouter:
    router = FakeOsAudioRouter(initial_default=default_id)
    router.current_name = name
    return router


def test_a_default_output_left_on_the_silent_cable_goes_to_the_chosen_output(tmp_path: Path) -> None:
    router = _router_on("sys-vbcable", _CABLE.sink_output_name)
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))

    assert guard.leave_silent_sink_if_stranded(headset=_TV, sink=_CABLE) is True

    assert router.current_default == "sys-tv"  # the video is heard again, where our voice is
    assert router.switch_calls == ["sys-tv"]


def test_a_cable_known_only_by_its_name_is_left_too(tmp_path: Path) -> None:
    router = _router_on("{0.0.0.00000000}.{c662}", _CABLE.sink_output_name)
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))
    cable = CaptureSink("sd:5", _CABLE.sink_output_name, "sd:6", _CABLE.capture_input_name, "virtual_cable")

    assert guard.leave_silent_sink_if_stranded(headset=_TV, sink=cable) is True
    assert router.current_default == "sys-tv"


def test_the_silent_cable_is_kept_while_the_app_listens_to_it(tmp_path: Path) -> None:
    router = _router_on("sys-g432", "Altavoces (G432 Gaming Headset)")
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))
    guard.activate_silent_sink(headset=_TV, sink=_CABLE)
    router.current_name = _CABLE.sink_output_name
    router.switch_calls.clear()

    assert guard.leave_silent_sink_if_stranded(headset=_TV, sink=_CABLE) is False
    assert router.switch_calls == []

    # Nor when another run of the app left its own note to give the output back.
    later = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))
    assert later.leave_silent_sink_if_stranded(headset=_TV, sink=_CABLE) is False
    assert router.switch_calls == []


def test_a_default_output_that_is_a_real_device_is_left_alone(tmp_path: Path) -> None:
    router = _router_on("sys-g432", "Altavoces (G432 Gaming Headset)")
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))

    assert guard.leave_silent_sink_if_stranded(headset=_TV, sink=_CABLE) is False
    assert router.switch_calls == []


def test_a_second_real_device_used_as_the_silent_one_is_left_alone(tmp_path: Path) -> None:
    speakers = CaptureSink("sd:8", "Speakers (Realtek)", "sd:9", "Stereo Mix (Realtek)", "wasapi_loopback", "sys-realtek")
    router = _router_on("sys-realtek", "Speakers (Realtek)")
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))

    assert guard.leave_silent_sink_if_stranded(headset=_TV, sink=speakers) is False
    assert router.switch_calls == []  # it may well be the viewer's own choice


# --- The output chosen by hand is the system's too ------------------------------------------------


def test_an_output_chosen_by_hand_becomes_the_systems_default_output(tmp_path: Path) -> None:
    router = _router_on("sys-g432", "Altavoces (G432 Gaming Headset)")
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))

    assert guard.give_system_sound_to(_TV) is True

    assert router.current_default == "sys-tv"  # the video's own sound is heard where our voice is
    assert router.switch_calls == ["sys-tv"]


def test_an_output_that_is_the_systems_already_is_not_set_again(tmp_path: Path) -> None:
    router = _router_on("sys-tv", _TV.output_device_name)
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))

    assert guard.give_system_sound_to(_TV) is True
    assert router.switch_calls == []


def test_an_output_known_only_by_its_name_becomes_the_systems_too(tmp_path: Path) -> None:
    router = _router_on("sys-g432", "Altavoces (G432 Gaming Headset)")
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))
    tv = HeadsetProfile("beyond-tv", "Beyond TV", "sd:21", _TV.output_device_name)

    assert guard.give_system_sound_to(tv) is True
    assert router.switch_calls == [_TV.output_device_name]

    router.current_name = _TV.output_device_name
    router.switch_calls.clear()
    assert guard.give_system_sound_to(tv) is True
    assert router.switch_calls == []  # already there


def test_an_output_chosen_while_the_sound_is_on_the_silent_sink_is_where_it_goes_back_to(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    router = _router_on("sys-g432", "Altavoces (G432 Gaming Headset)")
    guard = AudioRouteGuard(router=router, config_store=store)
    g432 = HeadsetProfile("g432", "G432", "sd:1", "Altavoces (G432 Gaming Headset)", None, None, "sys-g432")
    guard.activate_silent_sink(headset=g432, sink=_CABLE)
    router.switch_calls.clear()

    assert guard.give_system_sound_to(_TV) is True

    assert router.switch_calls == []  # what the app listens to stays on the silent sink
    assert router.current_default == "sys-vbcable"
    note = store.load_recovery_state()
    assert note is not None and note.active_sink_output_id == "sys-vbcable"
    guard.restore_previous_output()
    assert router.current_default == "sys-tv"  # and comes back to the output chosen last
    assert store.load_recovery_state() is None


def test_a_system_whose_default_output_cannot_be_set_is_left_alone(tmp_path: Path) -> None:
    router = _router_on("sys-g432", "Altavoces (G432 Gaming Headset)")
    router.supports_auto_routing = lambda: False  # type: ignore[method-assign]
    guard = AudioRouteGuard(router=router, config_store=JsonConfigStore(config_dir=tmp_path))

    assert guard.give_system_sound_to(_TV) is False
    assert router.switch_calls == []
