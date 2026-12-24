import sys
from types import SimpleNamespace

import pytest
import sounddevice as sd

from traductor.adapters.audio import device_catalog, macos_router
from traductor.application import headset_matcher
from traductor.application.headset_matcher import (
    discover_capture_sinks,
    match_headset_profiles,
)
from traductor.domain.models import AudioEndpoint, HeadsetProfile


def test_pairs_spanish_windows_g432_headset_output_and_mic() -> None:
    endpoints = [
        AudioEndpoint(
            id="win-out-g432",
            name="Altavoces (G432 Gaming Headset)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
        ),
        AudioEndpoint(
            id="win-in-g432",
            name="Micrófono (G432 Gaming Headset)",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=1,
        ),
        AudioEndpoint(
            id="win-out-tv",
            name="Beyond TV (3- High Definition Audio Device)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
        ),
    ]

    profiles = match_headset_profiles(endpoints)
    g432 = next((p for p in profiles if "G432" in p.display_name), None)

    assert g432 is not None
    assert g432.output_device_id == "win-out-g432"
    assert g432.mic_device_id == "win-in-g432"
    assert g432.has_paired_microphone is True


def test_pairs_macos_airpods_and_excludes_virtual_cables_from_headsets() -> None:
    endpoints = [
        AudioEndpoint(
            id="mac-out-airpods",
            name="AirPods Pro",
            host_api="Core Audio",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
        ),
        AudioEndpoint(
            id="mac-in-airpods",
            name="AirPods Pro",
            host_api="Core Audio",
            is_input=True,
            is_output=False,
            default_sample_rate=24000,
            channels=1,
        ),
        AudioEndpoint(
            id="mac-bh-out",
            name="BlackHole 2ch",
            host_api="Core Audio",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
        AudioEndpoint(
            id="mac-bh-in",
            name="BlackHole 2ch",
            host_api="Core Audio",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
    ]

    profiles = match_headset_profiles(endpoints)
    names = [p.display_name for p in profiles]

    assert "AirPods Pro" in names
    assert all("BlackHole" not in name for name in names)

    sinks = discover_capture_sinks(endpoints, excluded_output_id="mac-out-airpods")
    assert len(sinks) == 1
    assert sinks[0].mode == "virtual_cable"
    assert sinks[0].sink_output_id == "mac-bh-out"
    assert sinks[0].capture_input_id == "mac-bh-in"


def test_discovers_vb_cable_and_secondary_wasapi_loopback_sinks_excluding_headset() -> None:
    endpoints = [
        AudioEndpoint(
            id="out-g432",
            name="Altavoces (G432 Gaming Headset)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
        ),
        AudioEndpoint(
            id="loop-g432",
            name="Altavoces (G432 Gaming Headset) [Loopback]",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=2,
            is_loopback=True,
        ),
        AudioEndpoint(
            id="out-vbcable",
            name="CABLE Input (VB-Audio Virtual Cable)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
        AudioEndpoint(
            id="in-vbcable",
            name="CABLE Output (VB-Audio Virtual Cable)",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
        AudioEndpoint(
            id="out-tv",
            name="Beyond TV (3- High Definition Audio Device)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
        ),
        AudioEndpoint(
            id="loop-tv",
            name="Beyond TV (3- High Definition Audio Device) [Loopback]",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=2,
            is_loopback=True,
        ),
    ]

    sinks = discover_capture_sinks(endpoints, excluded_output_id="out-g432")
    sink_ids = [s.sink_output_id for s in sinks]

    assert "out-vbcable" in sink_ids
    assert "out-tv" in sink_ids
    assert "out-g432" not in sink_ids
    # Virtual cables must rank ahead of fallback hardware WASAPI loopback sinks
    assert sinks[0].sink_output_id == "out-vbcable"
    assert sinks[0].mode == "virtual_cable"


# --- macOS: a device plugged in while the app runs is noticed ----------------------------------


class _FakeCoreAudio:
    """CoreAudio's list of devices, written where the real one writes it."""

    def __init__(self, device_ids: list[int]) -> None:
        self.device_ids = device_ids

    def AudioObjectGetPropertyDataSize(self, _obj, _addr, _qsize, _q, size) -> int:
        size._obj.value = 4 * len(self.device_ids)
        return 0

    def AudioObjectGetPropertyData(self, _obj, _addr, _qsize, _q, _size, out) -> int:
        for position, device_id in enumerate(self.device_ids):
            out._obj[position] = device_id
        return 0


def test_on_a_mac_a_device_plugged_in_changes_the_fingerprint(monkeypatch) -> None:
    core_audio = _FakeCoreAudio([41, 52])
    monkeypatch.setattr(device_catalog, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(macos_router.ctypes.cdll, "LoadLibrary", lambda _path: core_audio)
    monkeypatch.setattr(macos_router, "sys", SimpleNamespace(platform="darwin"))
    catalog = device_catalog.SystemAudioDeviceCatalog()

    before = catalog.get_os_hotplug_fingerprint()
    assert before and before == catalog.get_os_hotplug_fingerprint()

    core_audio.device_ids = [41, 52, 77]  # the headset connects
    connected = catalog.get_os_hotplug_fingerprint()
    assert connected > before

    core_audio.device_ids = [41, 52]
    assert catalog.get_os_hotplug_fingerprint() == before


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the Mac's own CoreAudio")
def test_the_macs_own_devices_are_in_the_fingerprint() -> None:
    known = len(sd.query_devices())
    if not known:
        pytest.skip("this Mac has no audio device")
    assert len(device_catalog.SystemAudioDeviceCatalog().get_os_hotplug_fingerprint()) >= known


@pytest.mark.parametrize(
    ("output", "has_mic", "expected"),
    [
        ("MINISO X15PRO", True, True),  # macOS gives the bare name: its microphone tells
        ("Auriculares (MINISO  X15PRO)", False, True),
        ("Altavoces (G432 Gaming Headset)", True, True),
        ("External Headphones", False, True),
        ("MacBook Pro Speakers", False, False),
        ("Altavoces (Realtek(R) Audio)", True, False),
        ("Beyond TV (High Definition Audio Device)", False, False),
    ],
)
def test_a_headset_is_told_from_speakers_and_screens(output: str, has_mic: bool, expected: bool) -> None:
    profile = HeadsetProfile(
        "id", headset_matcher.extract_hardware_token(output), "sd:1", output, "sd:2" if has_mic else None
    )
    assert headset_matcher.is_headset(profile) is expected
