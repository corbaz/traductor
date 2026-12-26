"""Brings an installed Traductor up to date when it is opened.

The newer version is downloaded, opened and tried in a folder of its own, and only then handed to
the installer it brings (`installer/`), which replaces this one, puts it back if anything fails, and
opens the new one. Only a copy the installer made is updated: a Git checkout is its owner's.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from traductor._version import APP_VERSION

LATEST_VERSION = "https://raw.githubusercontent.com/corbaz/traductor/main/src/traductor/_version.py"
LATEST_APP = "https://github.com/corbaz/traductor/archive/refs/heads/main.zip"

_STAMP = re.compile(r'^APP_VERSION\s*=\s*"(\d\d\.\d{4}\.\d{4})"', re.MULTILINE)  # each as long as the next
_NOT_TRADUCTOR = "What was downloaded is not Traductor. Something on this network may be blocking it."
_NO_CONSOLE = 0x08000000  # CREATE_NO_WINDOW, of Windows
# All that is imported when Traductor opens, from the version being tried.
_TRIAL = (
    "import traductor, traductor.__main__, traductor.ui.tray_app, traductor.ui.update_window;"
    "print(traductor.__file__)"
)


class UpdateError(Exception):
    """Why there was no update, in words for the user."""


@dataclass(frozen=True)
class NewVersion:
    version: str
    root: Path  # the app, opened
    download: Path  # the file it came in, which its installer takes


def installed_folder(own_file: Path = Path(__file__)) -> Path | None:
    """The folder the installer put this Traductor in; none for any other copy."""
    for folder in own_file.resolve().parents:
        if (folder / "pyproject.toml").is_file():
            installed = (folder / ".traductor-install").is_file() and not (folder / ".git").exists()
            return folder if installed else None
    return None


_UNDER_WAY = "Local\\TraductorUpdate"  # held by installer/install.ps1 while it works


def another_under_way() -> bool:
    """Whether an installer is at work on Traductor, on Windows, where opening it again is one click away.

    On macOS the click goes to the Traductor.app that is open.
    """
    if sys.platform != "win32":
        return False
    import ctypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenMutexW.restype = ctypes.c_void_p
    held = kernel.OpenMutexW(0x00100000, False, _UNDER_WAY)
    if not held:
        return False
    kernel.CloseHandle(ctypes.c_void_p(held))
    return True


def newer_version() -> str | None:
    """The version published, if it is later than this one. None too when that cannot be known."""
    try:
        with _open_address("_version.py", LATEST_VERSION, timeout=4.0) as answer:
            found = _version_in(answer.read(4096).decode("utf-8", "replace"))
    except Exception:
        return None
    return found if found and found > APP_VERSION else None


class Search:
    """Looks for a newer version while Traductor goes on opening; nobody waits for it for long."""

    def __init__(self, patience_sec: float = 4.0) -> None:
        self._until = time.monotonic() + patience_sec
        self._found: str | None = None
        self._thread = threading.Thread(target=self._look, name="traductor-update-search", daemon=True)
        self._thread.start()

    def _look(self) -> None:
        self._found = newer_version()

    def result(self) -> str | None:
        self._thread.join(max(0.0, self._until - time.monotonic()))
        return self._found


def prepare(folder: Path, workshop: Path, cancelled: Callable[[], bool]) -> NewVersion | None:
    """Download the newer version into `workshop`, open it and see that it starts.

    Nothing in `folder`, where Traductor is, is touched. None if it is no newer after all (the two
    addresses are not brought up to date at the same instant). Raises UpdateError.
    """
    shutil.rmtree(workshop, ignore_errors=True)
    workshop.mkdir(parents=True, exist_ok=True)
    download = workshop / "traductor.zip"
    _download(download, cancelled)
    root = _opened(download, workshop / "tree")
    version = _version_in((root / "src" / "traductor" / "_version.py").read_text(encoding="utf-8"))
    if version is None or version <= APP_VERSION:
        return None
    environment = Path(sys.prefix)
    if not _same_libraries(root, folder):
        environment = workshop / "environment"
        _bring_libraries(root, environment, cancelled)
    _try(root, environment, cancelled)
    return NewVersion(version, root, download)


def hand_over(new: NewVersion, folder: Path, log: Path, platform: str = sys.platform) -> subprocess.Popen[bytes]:
    """Run the new version's installer, which goes on by itself. What it says is left in `log`.

    On Windows it closes this Traductor, whose files could not be replaced otherwise; on macOS it
    does not, and ends when the new one is open. If it fails, the version that was there is back.
    """
    log.parent.mkdir(parents=True, exist_ok=True)
    if platform == "win32":
        system = os.environ.get("SystemRoot", r"C:\Windows")
        command = [
            os.path.join(system, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
            *("-NoProfile", "-ExecutionPolicy", "Bypass"),
            *("-File", str(new.root / "installer" / "install.ps1")),
            *("-InstallDir", str(folder), "-Source", str(new.download), "-Update"),
        ]
        how = {"creationflags": _NO_CONSOLE}
    else:
        command = ["/bin/bash", str(new.root / "installer" / "install.sh")]
        settings = {"TRADUCTOR_DIR": str(folder), "TRADUCTOR_SOURCE": str(new.download), "TRADUCTOR_UPDATE": "1"}
        how = {"env": {**os.environ, **settings}, "start_new_session": True}
    with open(log, "wb") as record:
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=record, stderr=subprocess.STDOUT, **how)


def why_it_failed(log: Path) -> str:
    """The last error an installer left in its record."""
    try:
        said = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    errors = [line.removeprefix("ERROR: ").strip() for line in said if line.startswith("ERROR: ")]
    return errors[-1] if errors else ""


def _version_in(text: str) -> str | None:
    found = _STAMP.search(text)
    return found.group(1) if found else None


def _open_address(name: str, address: str, timeout: float):
    # TRADUCTOR_UPDATE_FROM: an address that holds both files, to try an update that is not published.
    elsewhere = os.environ.get("TRADUCTOR_UPDATE_FROM")
    return urllib.request.urlopen(f"{elsewhere.rstrip('/')}/{name}" if elsewhere else address, timeout=timeout)


def _download(target: Path, cancelled: Callable[[], bool]) -> None:
    try:
        with _open_address("main.zip", LATEST_APP, timeout=15.0) as answer, open(target, "wb") as file:
            while block := answer.read(1 << 16):
                if cancelled():
                    raise UpdateError("It was sent away.")
                file.write(block)
    except OSError as exc:
        raise UpdateError(f"The new version could not be downloaded ({exc}).") from exc


def _opened(download: Path, tree: Path) -> Path:
    try:
        with zipfile.ZipFile(download) as archive:
            archive.extractall(tree)
    except zipfile.BadZipFile as exc:
        raise UpdateError(_NOT_TRADUCTOR) from exc
    for project in tree.glob("*/pyproject.toml"):
        if re.search(r'^name\s*=\s*"traductor"', project.read_text(encoding="utf-8"), re.MULTILINE):
            return project.parent
    raise UpdateError(_NOT_TRADUCTOR)


def _same_libraries(root: Path, folder: Path) -> bool:
    try:
        return all((root / name).read_text() == (folder / name).read_text() for name in ("uv.lock", ".python-version"))
    except OSError:
        return False


def _uv() -> str | None:
    own = Path.home() / ".local" / "bin" / ("uv.exe" if sys.platform == "win32" else "uv")
    return shutil.which("uv") or (str(own) if own.is_file() else None)


def _bring_libraries(root: Path, environment: Path, cancelled: Callable[[], bool]) -> None:
    """Bring what the new version needs into an environment of its own, which takes long, with this one whole.

    The setup then finds everything on this computer.
    """
    uv = _uv()
    if uv is None:
        raise UpdateError("The new version needs new libraries and uv was not found: run the installer once more.")
    env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    env["UV_PROJECT_ENVIRONMENT"] = str(environment)
    code, said = _run([uv, "sync", "--python", "3.12"], root, env, cancelled)
    if code != 0:
        raise UpdateError(f"What the new version needs could not be downloaded ({_last_line(said)}).")


def _try(root: Path, environment: Path, cancelled: Callable[[], bool]) -> None:
    python = environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    code, said = _run([str(python), "-c", _TRIAL], root, env, cancelled)
    if code != 0:
        raise UpdateError(f"The new version does not start on this computer ({_last_line(said)}).")
    if not Path(_last_line(said)).resolve().is_relative_to(root.resolve()):
        raise UpdateError("The new version could not be tried on this computer.")


def _last_line(said: str) -> str:
    return next((line.strip() for line in reversed(said.splitlines()) if line.strip()), "no reason given")


def _run(
    command: list[str], cwd: Path, env: dict[str, str], cancelled: Callable[[], bool]
) -> tuple[int, str]:
    """Run it with no window to its end, or until it is `cancelled`. Its code, and what it said."""
    flags = _NO_CONSOLE if sys.platform == "win32" else 0
    with tempfile.TemporaryFile() as record:
        try:
            running = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=record, stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        except OSError as exc:
            return 1, str(exc)
        while running.poll() is None:
            if cancelled():
                running.kill()
                running.wait()
                raise UpdateError("It was sent away.")
            time.sleep(0.05)
        record.seek(0)
        return running.returncode, record.read().decode("utf-8", "replace")
