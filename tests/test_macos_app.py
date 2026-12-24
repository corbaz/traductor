"""Traductor as a macOS app: what the setup leaves on the Desktop, and what opening it does.

On a Mac everything is real but Traductor itself, which is stood in for. On another system, with
`TRADUCTOR_TEST_BASH` naming a shell, the Mac's own tools are stood in for too.
"""

from __future__ import annotations

import ctypes
import os
import plistlib
import shutil
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_installer import REPO_ROOT, _bash

ON_A_MAC = sys.platform == "darwin"
ICON = REPO_ROOT / "assets" / "traductor.icns"
OLD_LAUNCHER = '#!/bin/bash\ncd "/Users/ana/Traductor"\nexec uv run traductor\n'

pytestmark = pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS setup")
needs_a_mac = pytest.mark.skipif(not ON_A_MAC, reason="needs macOS itself")

STAYS_OPEN = '#!/bin/bash\necho "$$|$*|$PWD|$PATH" > "{seen}"\nexec sleep 60\n'
FAILS = '#!/bin/bash\necho "No module named traductor" >&2\nexit 1\n'


class Home:
    """A Mac user's home with Traductor's files in it, before its setup is run."""

    def __init__(self, tmp_path: Path, traductor: str = STAYS_OPEN) -> None:
        self.path = tmp_path / "home"
        self.folder = self.path / "Ana's Traductor"
        self.seen = tmp_path / "seen.txt"
        self.opened = tmp_path / "opened.txt"
        self.app = self.path / "Applications" / "Traductor.app"
        self.desktop = self.path / "Desktop"
        self._tools = tmp_path / "tools"
        for directory in (self.folder / "installer", self.folder / "assets", self.desktop, self._tools):
            directory.mkdir(parents=True)
        for name in ("install-macos.command", "installer/make-macos-app.sh", "assets/traductor.icns"):
            shutil.copy(REPO_ROOT / name, self.folder / name)
        self._write(self.folder / ".venv" / "bin" / "python", traductor.replace("{seen}", self.seen.as_posix()))
        # The setup's own steps: Python's environment, BlackHole and the launch are not run here.
        self._tool("uv", "exit 0")
        self._tool("brew", "exit 0")
        self._tool("open", f'echo "$*" > "{self.opened.as_posix()}"')
        if not ON_A_MAC:
            self._tool(
                "osacompile",
                'while [ "$1" != -o ]; do shift; done\n'
                'mkdir -p "$2/Contents/Resources" "$2/Contents/MacOS"; echo made > "$2/Contents/Info.plist"',
            )
            self._tool("plutil", "exit 0")
            self._tool("codesign", "exit 0")

    @staticmethod
    def _write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, newline="\n")
        path.chmod(0o755)

    def _tool(self, name: str, body: str) -> None:
        self._write(self._tools / name, f"#!/bin/bash\n{body}\n")

    def run(self, script: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["TEST_HOME"], env["TEST_TOOLS"] = self.path.as_posix(), self._tools.as_posix()
        start = (
            'if command -v cygpath >/dev/null; then TEST_TOOLS="$(cygpath -u "$TEST_TOOLS")"; '
            'TEST_HOME="$(cygpath -u "$TEST_HOME")"; fi; '
            'export HOME="$TEST_HOME" TMPDIR="$TEST_HOME" PATH="$TEST_TOOLS:$PATH"; exec bash "$0" "$@"'
        )
        bash = _bash()
        assert bash is not None
        return subprocess.run(
            [bash, "-c", start, script.as_posix(), *arguments], capture_output=True, text=True, timeout=60, env=env
        )

    def set_up(self) -> subprocess.CompletedProcess[str]:
        return self.run(self.folder / "install-macos.command")

    @property
    def launcher(self) -> Path:
        return self.app / "Contents" / "Resources" / "launch.sh"

    def stop_traductor(self) -> None:
        if self.seen.exists():
            bash = _bash()
            assert bash is not None
            subprocess.run([bash, "-c", f"kill {self.seen.read_text().split('|')[0]}"], capture_output=True)


@pytest.fixture
def home(tmp_path):
    made = Home(tmp_path)
    yield made
    made.stop_traductor()


def _wait(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.2)
    return bool(condition())


def test_the_setup_leaves_the_app_and_its_link_on_the_desktop_and_opens_it(home):
    result = home.set_up()

    assert result.returncode == 0, result.stdout + result.stderr
    assert home.launcher.exists()
    assert (home.desktop / "Traductor.app" / "Contents" / "Resources" / "launch.sh").exists()
    assert home.opened.read_text().strip().endswith("/Applications/Traductor.app")


def test_the_setup_run_again_leaves_one_app_that_works(home):
    assert home.set_up().returncode == 0

    result = home.set_up()

    assert result.returncode == 0, result.stdout + result.stderr
    assert [entry.name for entry in home.app.parent.iterdir()] == ["Traductor.app"]
    assert [entry.name for entry in home.desktop.iterdir()] == ["Traductor.app"]
    assert not (home.app / "Traductor.app").exists()


def test_the_launcher_of_earlier_versions_goes(home):
    (home.desktop / "Traductor.command").write_text(OLD_LAUNCHER, newline="\n")

    assert home.set_up().returncode == 0

    assert not (home.desktop / "Traductor.command").exists()


def test_a_file_of_the_users_with_the_launchers_name_stays(home):
    (home.desktop / "Traductor.command").write_text("my notes\n")

    assert home.set_up().returncode == 0

    assert (home.desktop / "Traductor.command").read_text() == "my notes\n"


def test_another_app_with_the_same_name_is_left_alone(home):
    other = home.app / "Contents" / "Info.plist"
    other.parent.mkdir(parents=True)
    other.write_text("someone else's")

    result = home.set_up()

    assert result.returncode != 0
    assert other.read_text() == "someone else's"
    assert "not made by Traductor" in result.stderr


def test_opening_the_app_starts_traductor_from_its_folder(home):
    assert home.set_up().returncode == 0
    assert home.run(home.launcher, "running").returncode != 0

    result = home.run(home.launcher)

    assert result.returncode == 0, result.stdout + result.stderr
    _, arguments, folder, path = home.seen.read_text().strip().split("|")
    assert arguments == "-m traductor"
    assert folder.endswith("/home/Ana's Traductor")
    # Opened from the Finder there is no Terminal's PATH: ffmpeg and brew are looked for in Homebrew.
    assert path.startswith("/opt/homebrew/bin:/usr/local/bin:")
    assert home.run(home.launcher, "running").returncode == 0
    home.stop_traductor()
    assert _wait(lambda: home.run(home.launcher, "running").returncode != 0, 10)


def test_a_traductor_that_does_not_start_says_why(tmp_path):
    home = Home(tmp_path, FAILS)
    assert home.set_up().returncode == 0

    result = home.run(home.launcher)

    assert result.returncode != 0
    assert "No module named traductor" in result.stderr


def test_an_app_whose_folder_is_gone_says_so(home):
    assert home.set_up().returncode == 0
    shutil.rmtree(home.folder)

    result = home.run(home.launcher)

    assert result.returncode != 0
    assert "Run its installer again" in result.stderr


def test_the_icon_holds_every_size_a_mac_shows():
    data = ICON.read_bytes()
    assert data[:4] == b"icns"
    assert struct.unpack(">I", data[4:8])[0] == len(data)
    sizes, at = {}, 8
    while at < len(data):
        kind, length = data[at : at + 4].decode(), struct.unpack(">I", data[at + 4 : at + 8])[0]
        assert data[at + 8 : at + 16] == b"\x89PNG\r\n\x1a\n"
        sizes[kind] = struct.unpack(">II", data[at + 24 : at + 32])
        at += length
    assert {kind: size[0] for kind, size in sizes.items()} == {
        "ic11": 32, "ic12": 64, "ic07": 128, "ic13": 256, "ic08": 256, "ic14": 512, "ic09": 512, "ic10": 1024
    }
    assert all(width == height for width, height in sizes.values())


@needs_a_mac
def test_the_mac_takes_it_as_an_app_of_its_own(home):
    assert home.set_up().returncode == 0

    info = plistlib.loads((home.app / "Contents" / "Info.plist").read_bytes())

    assert info["CFBundleName"] == "Traductor"
    assert info["LSUIElement"] is True
    assert "CFBundleIconName" not in info
    assert "Traductor" in info["NSMicrophoneUsageDescription"]
    assert "Traductor" in info["NSAppleEventsUsageDescription"]
    icon = home.app / "Contents" / "Resources" / f"{info['CFBundleIconFile'].removesuffix('.icns')}.icns"
    assert icon.read_bytes() == ICON.read_bytes()
    checked = subprocess.run(["codesign", "--verify", "--strict", str(home.app)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr


@needs_a_mac
def test_an_update_that_changes_nothing_keeps_the_same_app(home):
    # macOS knows an app like this one by its exact contents: another one is asked its permissions again.
    assert home.set_up().returncode == 0
    before = home.app.stat().st_ino

    assert home.set_up().returncode == 0

    assert home.app.stat().st_ino == before


@needs_a_mac
def test_double_clicked_it_opens_traductor_and_leaves_with_it(home):
    assert home.set_up().returncode == 0
    executable = str(next((home.app / "Contents" / "MacOS").iterdir()))

    def app_pids() -> list[int]:
        found = subprocess.run(["pgrep", "-f", executable], capture_output=True, text=True).stdout
        return [int(pid) for pid in found.split()]

    try:
        subprocess.run(["/usr/bin/open", str(home.desktop / "Traductor.app")], check=True, timeout=30)
        assert _wait(home.seen.exists, 30), "Traductor was not started"
        first = int(home.seen.read_text().split("|")[0])
        assert len(app_pids()) == 1

        # The permissions Traductor needs (Chrome, the microphone) are asked in the app's name.
        responsible = getattr(ctypes.CDLL(None), "responsibility_get_pid_responsible_for_pid", None)
        if responsible is not None:
            assert responsible(first) == app_pids()[0]

        # Opened again, Traductor is started again: it takes the place of the one that was open.
        home.seen.unlink()
        subprocess.run(["/usr/bin/open", str(home.desktop / "Traductor.app")], check=True, timeout=30)
        assert _wait(home.seen.exists, 30), "Traductor was not started again"
        assert len(app_pids()) == 1
        os.kill(first, signal.SIGTERM)

        home.stop_traductor()
        assert _wait(lambda: not app_pids(), 30), "the app stayed open without Traductor"
    finally:
        for pid in app_pids():
            os.kill(pid, signal.SIGKILL)
