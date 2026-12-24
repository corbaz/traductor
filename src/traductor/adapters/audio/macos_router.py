"""macOS CoreAudio default playback switcher with native ctypes and SwitchAudioSource fallback."""

from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys

_K_AUDIO_OBJECT_SYSTEM_OBJECT = 1
_K_AUDIO_HARDWARE_PROPERTY_DEVICES = 0x64657623  # 'dev#'
_K_AUDIO_HARDWARE_PROPERTY_DEFAULT_OUTPUT = 0x644F7574  # 'dOut'
_K_AUDIO_OBJECT_PROPERTY_NAME = 0x6C6E616D  # 'lnam'
_K_AUDIO_DEVICE_PROPERTY_STREAMS = 0x73746D23  # 'stm#'
_K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL = 0x676C6F62  # 'glob'
_K_AUDIO_OBJECT_PROPERTY_SCOPE_OUTPUT = 0x6F757470  # 'outp'
_K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN = 0


class _AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


class MacOsAudioRouter:
    """Switches default macOS output device using CoreAudio framework or SwitchAudioSource."""

    def __init__(self) -> None:
        self._core_audio = None
        self._core_foundation = None
        if sys.platform == "darwin":
            try:
                self._core_audio = ctypes.cdll.LoadLibrary(
                    "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
                )
                self._core_foundation = ctypes.cdll.LoadLibrary(
                    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
                )
            except Exception:
                self._core_audio = None

    def supports_auto_routing(self) -> bool:
        return sys.platform == "darwin" and (
            self._core_audio is not None or shutil.which("SwitchAudioSource") is not None
        )

    def get_default_output_device_id(self) -> str | None:
        if sys.platform != "darwin":
            return None
        if self._core_audio is not None:
            dev_id = self._ca_get_default_output_id()
            if dev_id is not None:
                return f"ca:{dev_id}"
        return self.get_default_output_device_name()

    def get_default_output_device_name(self) -> str | None:
        if sys.platform != "darwin":
            return None
        if self._core_audio is not None:
            dev_id = self._ca_get_default_output_id()
            if dev_id is not None:
                name = self._ca_get_device_name(dev_id)
                if name:
                    return name
        cli = shutil.which("SwitchAudioSource")
        if cli:
            res = subprocess.run([cli, "-c", "-t", "output"], capture_output=True, text=True)
            if res.returncode == 0:
                return res.stdout.strip() or None
        return None

    def set_default_output_device(self, device_id_or_name: str) -> bool:
        if sys.platform != "darwin" or not device_id_or_name:
            return False

        if self._core_audio is not None:
            target_id: int | None = None
            if device_id_or_name.startswith("ca:"):
                try:
                    target_id = int(device_id_or_name.split(":", 1)[1])
                except ValueError:
                    target_id = None
            if target_id is None:
                target_id = self._ca_find_output_device_by_name(device_id_or_name)
            if target_id is not None and self._ca_set_default_output_id(target_id):
                return True

        cli = shutil.which("SwitchAudioSource")
        if cli:
            res = subprocess.run(
                [cli, "-s", device_id_or_name, "-t", "output"],
                capture_output=True,
                text=True,
            )
            return res.returncode == 0
        return False

    def _ca_get_default_output_id(self) -> int | None:
        if self._core_audio is None:
            return None
        addr = _AudioObjectPropertyAddress(
            _K_AUDIO_HARDWARE_PROPERTY_DEFAULT_OUTPUT,
            _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
            _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
        )
        device_id = ctypes.c_uint32(0)
        size = ctypes.c_uint32(ctypes.sizeof(device_id))
        status = self._core_audio.AudioObjectGetPropertyData(
            ctypes.c_uint32(_K_AUDIO_OBJECT_SYSTEM_OBJECT),
            ctypes.byref(addr),
            ctypes.c_uint32(0),
            None,
            ctypes.byref(size),
            ctypes.byref(device_id),
        )
        return int(device_id.value) if status == 0 and device_id.value != 0 else None

    def _ca_set_default_output_id(self, device_id: int) -> bool:
        if self._core_audio is None:
            return False
        addr = _AudioObjectPropertyAddress(
            _K_AUDIO_HARDWARE_PROPERTY_DEFAULT_OUTPUT,
            _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
            _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
        )
        val = ctypes.c_uint32(device_id)
        status = self._core_audio.AudioObjectSetPropertyData(
            ctypes.c_uint32(_K_AUDIO_OBJECT_SYSTEM_OBJECT),
            ctypes.byref(addr),
            ctypes.c_uint32(0),
            None,
            ctypes.c_uint32(ctypes.sizeof(val)),
            ctypes.byref(val),
        )
        return status == 0

    def _ca_get_device_name(self, device_id: int) -> str | None:
        if self._core_audio is None or self._core_foundation is None:
            return None
        addr = _AudioObjectPropertyAddress(
            _K_AUDIO_OBJECT_PROPERTY_NAME,
            _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
            _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
        )
        cf_str = ctypes.c_void_p()
        size = ctypes.c_uint32(ctypes.sizeof(cf_str))
        status = self._core_audio.AudioObjectGetPropertyData(
            ctypes.c_uint32(device_id),
            ctypes.byref(addr),
            ctypes.c_uint32(0),
            None,
            ctypes.byref(size),
            ctypes.byref(cf_str),
        )
        if status != 0 or not cf_str.value:
            return None
        try:
            buf = ctypes.create_string_buffer(512)
            self._core_foundation.CFStringGetCString.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_long,
                ctypes.c_uint32,
            ]
            self._core_foundation.CFStringGetCString.restype = ctypes.c_bool
            ok = self._core_foundation.CFStringGetCString(
                cf_str,
                buf,
                512,
                0x08000100,  # kCFStringEncodingUTF8
            )
            return buf.value.decode("utf-8") if ok else None
        finally:
            self._core_foundation.CFRelease(cf_str)

    def _ca_has_output_streams(self, device_id: int) -> bool:
        if self._core_audio is None:
            return False
        addr = _AudioObjectPropertyAddress(
            _K_AUDIO_DEVICE_PROPERTY_STREAMS,
            _K_AUDIO_OBJECT_PROPERTY_SCOPE_OUTPUT,
            _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
        )
        size = ctypes.c_uint32(0)
        status = self._core_audio.AudioObjectGetPropertyDataSize(
            ctypes.c_uint32(device_id),
            ctypes.byref(addr),
            ctypes.c_uint32(0),
            None,
            ctypes.byref(size),
        )
        return status == 0 and size.value > 0

    def list_device_ids(self) -> list[int]:
        """Every audio device macOS has at this moment, by CoreAudio's own number."""
        if self._core_audio is None:
            return []
        addr = _AudioObjectPropertyAddress(
            _K_AUDIO_HARDWARE_PROPERTY_DEVICES,
            _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
            _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
        )
        size = ctypes.c_uint32(0)
        if (
            self._core_audio.AudioObjectGetPropertyDataSize(
                ctypes.c_uint32(_K_AUDIO_OBJECT_SYSTEM_OBJECT),
                ctypes.byref(addr),
                ctypes.c_uint32(0),
                None,
                ctypes.byref(size),
            )
            != 0
            or size.value == 0
        ):
            return []

        count = size.value // ctypes.sizeof(ctypes.c_uint32)
        arr = (ctypes.c_uint32 * count)()
        if (
            self._core_audio.AudioObjectGetPropertyData(
                ctypes.c_uint32(_K_AUDIO_OBJECT_SYSTEM_OBJECT),
                ctypes.byref(addr),
                ctypes.c_uint32(0),
                None,
                ctypes.byref(size),
                ctypes.byref(arr),
            )
            != 0
        ):
            return []
        # The list may have become shorter between the two calls: `size` says what was written.
        return [int(dev_id) for dev_id in arr[: size.value // ctypes.sizeof(ctypes.c_uint32)]]

    def _ca_find_output_device_by_name(self, name: str) -> int | None:
        device_ids = self.list_device_ids()
        target = name.strip().lower()
        for dev_id in device_ids:
            if not self._ca_has_output_streams(dev_id):
                continue
            dev_name = self._ca_get_device_name(dev_id)
            if dev_name and dev_name.strip().lower() == target:
                return dev_id
        for dev_id in device_ids:
            if not self._ca_has_output_streams(dev_id):
                continue
            dev_name = self._ca_get_device_name(dev_id)
            if dev_name and target in dev_name.strip().lower():
                return dev_id
        return None

    def is_default_output_silenced(self) -> bool | None:
        return None  # the system's own mute is not read on macOS: the pill shows the player's volume

    def unsilence_default_output(self, wanted_level: float = 0.0) -> bool:
        return False
