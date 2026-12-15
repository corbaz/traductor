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

