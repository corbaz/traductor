from traductor.application.headset_matcher import (
    discover_capture_sinks,
    match_headset_profiles,
)
from traductor.domain.models import AudioEndpoint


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
