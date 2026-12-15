from unittest.mock import patch

from traductor.adapters.audio.device_catalog import SystemAudioDeviceCatalog
from traductor.application.headset_matcher import (
    detect_newly_connected_profile,
    discover_capture_sinks,
    match_headset_profiles,
)
from traductor.domain.models import AudioEndpoint, HeadsetProfile


def test_matches_miniso_x15pro_bluetooth_with_double_spaces_and_handsfree_mic() -> None:
    endpoints = [
        AudioEndpoint(
            id="sd:20",
            name="Auriculares (MINISO  X15PRO)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=44100,
            channels=2,
        ),
        AudioEndpoint(
            id="sd:25",
            name="Auriculares con micrófono (MINISO X15PRO)",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=16000,
            channels=1,
        ),
        AudioEndpoint(
            id="sd:24",
            name="Altavoces (G432 Gaming Headset)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
        ),
        AudioEndpoint(
            id="sd:27",
            name="Micrófono (G432 Gaming Headset)",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=1,
        ),
    ]

    profiles = match_headset_profiles(endpoints)
    miniso = next((p for p in profiles if "miniso" in p.profile_id), None)

    assert miniso is not None
    assert miniso.display_name == "MINISO X15PRO"
    assert miniso.output_device_id == "sd:20"
    assert miniso.mic_device_id == "sd:25"
    assert miniso.has_paired_microphone is True


def test_ranks_standard_cable_input_ahead_of_16ch_vb_cable() -> None:
    endpoints = [
        AudioEndpoint(
            id="sd:21",
            name="CABLE In 16ch (VB-Audio Virtual Cable)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
        AudioEndpoint(
            id="sd:23",
            name="CABLE Input (VB-Audio Virtual Cable)",
            host_api="Windows WASAPI",
            is_input=False,
            is_output=True,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
        AudioEndpoint(
            id="sd:26",
            name="CABLE Output (VB-Audio Virtual Cable)",
            host_api="Windows WASAPI",
            is_input=True,
            is_output=False,
            default_sample_rate=48000,
            channels=2,
            is_virtual_sink=True,
        ),
    ]

    sinks = discover_capture_sinks(endpoints)
    assert len(sinks) >= 2
    assert sinks[0].sink_output_name == "CABLE Input (VB-Audio Virtual Cable)"


def test_device_catalog_force_rescan_reinitializes_portaudio() -> None:
    catalog = SystemAudioDeviceCatalog()
    with (
        patch("traductor.adapters.audio.device_catalog.sd._terminate") as mock_term,
        patch("traductor.adapters.audio.device_catalog.sd._initialize") as mock_init,
    ):
        _ = catalog.list_endpoints(force_rescan=True)
        assert mock_term.call_count == 1
        assert mock_init.call_count == 1


def test_detect_newly_connected_profile_identifies_hotplugged_bluetooth_headset() -> None:
    g432 = HeadsetProfile(
        profile_id="g432-gaming-headset",
        display_name="G432 Gaming Headset",
        output_device_id="sd:11",
        output_device_name="Altavoces (G432 Gaming Headset)",
    )
    miniso = HeadsetProfile(
        profile_id="miniso-x15pro",
        display_name="MINISO X15PRO",
        output_device_id="sd:20",
        output_device_name="Auriculares (MINISO  X15PRO)",
    )

    newly = detect_newly_connected_profile(previous=[g432], current=[g432, miniso])
    assert newly == miniso
    assert detect_newly_connected_profile(previous=[g432, miniso], current=[g432, miniso]) is None
