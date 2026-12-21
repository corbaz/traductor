"""Factory and virtual audio driver setup assistant for Windows (VB-Cable) and macOS (BlackHole)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from traductor.adapters.audio.macos_router import MacOsAudioRouter
from traductor.adapters.audio.windows_router import WindowsAudioRouter
from traductor.domain.ports import OsAudioRouterPort

VBCABLE_ZIP_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip"


class NoOpAudioRouter:
    def supports_auto_routing(self) -> bool:
        return False

    def get_default_output_device_id(self) -> str | None:
        return None

    def get_default_output_device_name(self) -> str | None:
        return None

    def set_default_output_device(self, device_id_or_name: str) -> bool:
        return False

    def is_default_output_silenced(self) -> bool | None:
        return None

    def unsilence_default_output(self, wanted_level: float = 0.0) -> bool:
        return False


def create_os_audio_router() -> OsAudioRouterPort:
    if sys.platform == "win32":
        return WindowsAudioRouter()
    if sys.platform == "darwin":
        return MacOsAudioRouter()
    return NoOpAudioRouter()


def install_virtual_audio_driver() -> tuple[bool, str]:
    """Download and launch the platform virtual audio cable installer with user consent."""
    if sys.platform == "win32":
        target_dir = Path(tempfile.mkdtemp(prefix="traductor_vbcable_"))
        zip_path = target_dir / "VBCABLE_Driver_Pack45.zip"
        try:
            urllib.request.urlretrieve(VBCABLE_ZIP_URL, zip_path)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(target_dir)
            installer = target_dir / "VBCABLE_Setup_x64.exe"
            if not installer.exists():
                installer = target_dir / "VBCABLE_Setup.exe"
            if not installer.exists():
                return False, "VB-Cable installer executable was not found in downloaded archive."
            # Trigger Windows UAC elevation prompt for driver installation
            ps_cmd = (
                f"Start-Process -FilePath '{installer}' -Verb RunAs -Wait"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                return (
                    True,
                    "VB-Cable installer finished. Click 'Refresh Devices' to select CABLE Input.",
                )
            return False, f"VB-Cable installer exited with status {res.returncode}."
        except Exception as exc:
            return False, f"Failed to download or launch VB-Cable installer: {exc}"

    if sys.platform == "darwin":
        brew = shutil.which("brew")
        if not brew:
            return (
                False,
                "Homebrew was not found. Install BlackHole 2ch from existential.audio/blackhole "
                "or run: brew install --cask blackhole-2ch",
            )
        try:
            res = subprocess.run(
                [brew, "install", "--cask", "blackhole-2ch"],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                return True, "BlackHole 2ch installed via Homebrew. Click 'Refresh Devices'."
            return False, f"Homebrew install failed: {res.stderr.strip() or res.stdout.strip()}"
        except Exception as exc:
            return False, f"Failed to run Homebrew: {exc}"

    return False, "Automatic virtual driver setup is supported on Windows and macOS only."
