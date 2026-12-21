"""Windows default playback endpoint switcher via native IPolicyConfig COM."""

from __future__ import annotations

import sys

if sys.platform == "win32":
    from ctypes import wintypes

    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
    from pycaw.pycaw import AudioUtilities

    _CLSID_POLICY_CONFIG = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")

    class _IPolicyConfig(IUnknown):
        _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "GetMixFormat",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["out"], comtypes.POINTER(comtypes.c_void_p), "ppFormat"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetDeviceFormat",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], wintypes.INT, "bDefault"),
                (["out"], comtypes.POINTER(comtypes.c_void_p), "ppFormat"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "ResetDeviceFormat",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetDeviceFormat",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], comtypes.c_void_p, "pEndpointFormat"),
                (["in"], comtypes.c_void_p, "pMixFormat"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetProcessingPeriod",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], wintypes.INT, "bDefault"),
                (["out"], comtypes.POINTER(comtypes.c_longlong), "pmftDefaultPeriod"),
                (["out"], comtypes.POINTER(comtypes.c_longlong), "pmftMinimumPeriod"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetProcessingPeriod",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], comtypes.POINTER(comtypes.c_longlong), "pmftPeriod"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetShareMode",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["out"], comtypes.c_void_p, "pMode"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetShareMode",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], comtypes.c_void_p, "mode"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetPropertyValue",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], comtypes.c_void_p, "key"),
                (["out"], comtypes.c_void_p, "pv"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetPropertyValue",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], comtypes.c_void_p, "key"),
                (["in"], comtypes.c_void_p, "pv"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetDefaultEndpoint",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], wintypes.UINT, "role"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetEndpointVisibility",
                (["in"], wintypes.LPCWSTR, "pwstrDeviceId"),
                (["in"], wintypes.INT, "bVisible"),
            ),
        ]


# Below this, Windows' volume plays nothing: the same to the ear as its mute.
_SILENT_LEVEL = 0.005
# The least volume given to a Windows that had none, when what was asked for is less.
_LEAST_LEVEL_GIVEN_BACK = 0.1


class WindowsAudioRouter:
    """Switches default Windows playback device across Console, Multimedia, and Communications."""

    def supports_auto_routing(self) -> bool:
        return sys.platform == "win32"

    def get_default_output_device_id(self) -> str | None:
        if sys.platform != "win32":
            return None
        try:
            comtypes.CoInitialize()
            speakers = AudioUtilities.GetSpeakers()
            dev_id = getattr(speakers, "id", None)
            if dev_id:
                return str(dev_id)
            if hasattr(speakers, "GetId"):
                return str(speakers.GetId())
            return None
        except Exception:
            return None

    def get_default_output_device_name(self) -> str | None:
        if sys.platform != "win32":
            return None
        try:
            comtypes.CoInitialize()
            speakers = AudioUtilities.GetSpeakers()
            friendly = getattr(speakers, "FriendlyName", None)
            if friendly:
                return str(friendly)
        except Exception:
            pass
        default_id = self.get_default_output_device_id()
        if not default_id:
            return None
        try:
            comtypes.CoInitialize()
            for dev in AudioUtilities.GetAllDevices():
                if dev.id == default_id:
                    return dev.FriendlyName
        except Exception:
            pass
        return None

    def set_default_output_device(self, device_id_or_name: str) -> bool:
        if sys.platform != "win32" or not device_id_or_name:
            return False
        try:
            comtypes.CoInitialize()
            resolved_id = self._resolve_render_device_id(device_id_or_name)
            if not resolved_id:
                return False
            policy = comtypes.CoCreateInstance(_CLSID_POLICY_CONFIG, interface=_IPolicyConfig)
            # Switch eConsole (0), eMultimedia (1), and eCommunications (2)
            for role in (0, 1, 2):
                policy.SetDefaultEndpoint(resolved_id, role)
            return True
        except Exception:
            return False

    def _default_endpoint_volume(self):  # noqa: ANN202 - a COM pointer (IAudioEndpointVolume)
        """Windows' volume control of the output in use by default; None where there is none."""
        if sys.platform != "win32":
            return None
        comtypes.CoInitialize()
        return AudioUtilities.GetSpeakers().EndpointVolume

    def is_default_output_silenced(self) -> bool | None:
        """Whether Windows itself plays nothing (muted, or its volume at nothing); None if unknown."""
        try:
            endpoint = self._default_endpoint_volume()
            if endpoint is None:
                return None
            return bool(endpoint.GetMute()) or float(endpoint.GetMasterVolumeLevelScalar()) < _SILENT_LEVEL
        except Exception:
            return None

    def unsilence_default_output(self, wanted_level: float = 0.0) -> bool:
        """Take Windows' mute off. Its volume is left as it was, unless it was at nothing."""
        try:
            endpoint = self._default_endpoint_volume()
            if endpoint is None:
                return False
            if endpoint.GetMute():
                endpoint.SetMute(0, None)
            if float(endpoint.GetMasterVolumeLevelScalar()) < _SILENT_LEVEL:
                level = min(1.0, max(_LEAST_LEVEL_GIVEN_BACK, float(wanted_level)))
                endpoint.SetMasterVolumeLevelScalar(level, None)
            return True
        except Exception:
            return False

    def _resolve_render_device_id(self, device_id_or_name: str) -> str | None:
        candidate = device_id_or_name.strip()
        if candidate.startswith("{0.0.0."):
            return candidate

        lowered = candidate.lower()
        for dev in AudioUtilities.GetAllDevices():
            if not dev.id.startswith("{0.0.0.") or "Active" not in str(dev.state):
                continue
            if dev.FriendlyName and dev.FriendlyName.strip().lower() == lowered:
                return dev.id
        for dev in AudioUtilities.GetAllDevices():
            if not dev.id.startswith("{0.0.0.") or "Active" not in str(dev.state):
                continue
            if dev.FriendlyName and lowered in dev.FriendlyName.strip().lower():
                return dev.id
        return None
