"""Cross-platform audio endpoint discovery across Windows WASAPI and macOS CoreAudio."""

from __future__ import annotations

import sys
import threading

import sounddevice as sd

from traductor.adapters.audio.macos_router import MacOsAudioRouter
from traductor.application.headset_matcher import is_virtual_audio_device
from traductor.domain.models import AudioEndpoint

_PORTAUDIO_RESCAN_LOCK = threading.Lock()


def _preferred_host_api_name() -> str | None:
    if sys.platform == "win32":
        return "Windows WASAPI"
    if sys.platform == "darwin":
        return "Core Audio"
    return None


def _load_windows_system_device_map() -> tuple[dict[str, str], dict[str, str]]:
    """Return (render_name_to_guid, capture_name_to_guid) on Windows via pycaw."""
    render_map: dict[str, str] = {}
    capture_map: dict[str, str] = {}
    if sys.platform != "win32":
        return render_map, capture_map

    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities

        comtypes.CoInitialize()
        for dev in AudioUtilities.GetAllDevices():
            if not dev.FriendlyName or "Active" not in str(dev.state):
                continue
            key = dev.FriendlyName.strip().lower()
            if dev.id.startswith("{0.0.0."):
                render_map[key] = dev.id
            elif dev.id.startswith("{0.0.1."):
                capture_map[key] = dev.id
    except Exception:
        pass
    return render_map, capture_map


class SystemAudioDeviceCatalog:
    """Discovers clean native OS audio endpoints and Windows WASAPI Loopback sources."""

    _core_audio: MacOsAudioRouter | None = None  # macOS only, opened when first needed

    def get_os_hotplug_fingerprint(self) -> frozenset[str]:
        """Lightweight non-cached OS endpoint fingerprint (<2ms) to detect Bluetooth hot-plugs."""
        if sys.platform == "win32":
            render_guids, capture_guids = _load_windows_system_device_map()
            return frozenset(render_guids.values()) | frozenset(capture_guids.values())
        if sys.platform == "darwin":
            if self._core_audio is None:
                self._core_audio = MacOsAudioRouter()
            return frozenset(f"ca:{dev_id}" for dev_id in self._core_audio.list_device_ids())
        return frozenset()

    @staticmethod
    def _reinitialize_portaudio() -> None:
        """Force PortAudio to discard its startup device snapshot and rescan OS hardware."""
        with _PORTAUDIO_RESCAN_LOCK:
            try:
                sd._terminate()
            except Exception:
                pass
            try:
                sd._initialize()
            except Exception:
                pass

    def list_endpoints(self, force_rescan: bool = False) -> list[AudioEndpoint]:
        if force_rescan:
            self._reinitialize_portaudio()

        preferred_api = _preferred_host_api_name()
        render_guids, capture_guids = _load_windows_system_device_map()

        raw_devices = sd.query_devices()
        host_apis = sd.query_hostapis()

        def _api_name(idx: int) -> str:
            try:
                return str(host_apis[idx]["name"])
            except Exception:
                return "Unknown"

        filtered_indices: list[int] = []
        for idx, info in enumerate(raw_devices):
            api = _api_name(int(info["hostapi"]))
            if preferred_api is None or api == preferred_api:
                filtered_indices.append(idx)

        if not filtered_indices:
            filtered_indices = list(range(len(raw_devices)))

        endpoints: list[AudioEndpoint] = []
        for idx in filtered_indices:
            info = raw_devices[idx]
            name = str(info["name"]).strip()
            api = _api_name(int(info["hostapi"]))
            max_in = int(info["max_input_channels"])
            max_out = int(info["max_output_channels"])
            rate = int(round(float(info["default_samplerate"])))

            if max_out > 0:
                sys_id = render_guids.get(name.lower())
                probe = AudioEndpoint(
                    id=f"sd:{idx}",
                    name=name,
                    host_api=api,
                    is_input=False,
                    is_output=True,
                    default_sample_rate=rate,
                    channels=max_out,
                    system_device_id=sys_id,
                )
                endpoints.append(
                    AudioEndpoint(
                        id=probe.id,
                        name=probe.name,
                        host_api=probe.host_api,
                        is_input=False,
                        is_output=True,
                        default_sample_rate=probe.default_sample_rate,
                        channels=probe.channels,
                        is_virtual_sink=is_virtual_audio_device(probe),
                        system_device_id=sys_id,
                    )
                )

            if max_in > 0:
                sys_id = capture_guids.get(name.lower())
                probe_in = AudioEndpoint(
                    id=f"sd:{idx}",
                    name=name,
                    host_api=api,
                    is_input=True,
                    is_output=False,
                    default_sample_rate=rate,
                    channels=max_in,
                    system_device_id=sys_id,
                )
                endpoints.append(
                    AudioEndpoint(
                        id=probe_in.id,
                        name=probe_in.name,
                        host_api=probe_in.host_api,
                        is_input=True,
                        is_output=False,
                        default_sample_rate=probe_in.default_sample_rate,
                        channels=probe_in.channels,
                        is_virtual_sink=is_virtual_audio_device(probe_in),
                        system_device_id=sys_id,
                    )
                )

        if sys.platform == "win32":
            endpoints.extend(self._list_windows_loopback_endpoints())

        return endpoints

    def _list_windows_loopback_endpoints(self) -> list[AudioEndpoint]:
        loopbacks: list[AudioEndpoint] = []
        try:
            import pyaudiowpatch as pyaudio

            pa = pyaudio.PyAudio()
            try:
                for info in pa.get_loopback_device_info_generator():
                    idx = int(info["index"])
                    name = str(info["name"]).strip()
                    rate = int(round(float(info["defaultSampleRate"])))
                    channels = max(1, int(info["maxInputChannels"]))
                    loopbacks.append(
                        AudioEndpoint(
                            id=f"wpatch:{idx}",
                            name=name,
                            host_api="Windows WASAPI",
                            is_input=True,
                            is_output=False,
                            default_sample_rate=rate,
                            channels=channels,
                            is_loopback=True,
                        )
                    )
            finally:
                pa.terminate()
        except Exception:
            pass
        return loopbacks
