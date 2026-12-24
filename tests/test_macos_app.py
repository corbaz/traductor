"""Traductor as a macOS app: what the setup leaves on the Desktop, and what opening it does.

On a Mac everything is real but Traductor itself, which is stood in for. On another system, with
`TRADUCTOR_TEST_BASH` naming a shell, the Mac's own tools are stood in for too.
"""

from __future__ import annotations

import ctypes
import os
import plistlib
import re
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.test_installer import REPO_ROOT, _bash

ON_A_MAC = sys.platform == "darwin"
ICON = REPO_ROOT / "assets" / "traductor.icns"
OLD_LAUNCHER = '#!/bin/bash\ncd "/Users/ana/Traductor"\nexec uv run traductor\n'

pytestmark = pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS setup")
needs_a_mac = pytest.mark.skipif(not ON_A_MAC, reason="needs macOS itself")

# Stands in for Traductor: notes each request to show its window, and closes when asked to.
# In Perl: a shell cannot listen to a signal it was started without, as Python can.
STAYS_OPEN = """#!/usr/bin/perl
use Cwd;
sub note { open(my $file, ">>", $_[0]); print $file $_[1]; close($file); }
$SIG{USR1} = sub { note("{seen}.shown", "shown\\n") };
$SIG{TERM} = sub { note("{seen}.closed", "closed\\n"); exit 0 };
unlink "{seen}";
note("{seen}", "$$|@ARGV|" . getcwd() . "|$ENV{PATH}|$ENV{TRADUCTOR_APP}\\n");
select(undef, undef, undef, 0.1) for 1 .. 600;
"""
NOT_LISTENING_YET = """#!/bin/bash
echo "$$|$*|$PWD|$PATH|" > "{seen}"
exec sleep 60
"""
DOES_NOT_CLOSE = """#!/bin/bash
echo "$$|$*|$PWD|$PATH|" > "{seen}"
trap '' TERM
for _ in $(seq 600); do sleep 0.1; done
"""
FAILS = '#!/bin/bash\necho "No module named traductor" >&2\nexit 1\n'
FAILS_LATER = '#!/bin/bash\nsleep 3\necho "No audio device" >&2\nexit 1\n'
KILLED_BY_THE_SYSTEM = '#!/bin/bash\nkill -9 $$\n'
CLOSED_BY_THE_USER = '#!/bin/bash\nsleep 3\nexit 0\n'


class Home:
    """A Mac user's home with Traductor's files in it, before its setup is run."""

    def __init__(self, tmp_path: Path, traductor: str = STAYS_OPEN) -> None:
        self.path = tmp_path / "home"
        self.folder = self.path / "Ana's Traductor"
        self.seen = tmp_path / "seen.txt"
        self.opened = tmp_path / "opened.txt"
        self.applications = self.path / "Shared Applications"
        self.app = self.applications / "Traductor.app"
        self.own_applications = self.path / "Applications"
        self.desktop = self.path / "Desktop"
        self._tools = tmp_path / "tools"
        for directory in (self.folder / "installer", self.folder / "assets", self.desktop, self.applications, self._tools):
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
        env.pop("TRADUCTOR_APP", None)
        start = (
            'if command -v cygpath >/dev/null; then TEST_TOOLS="$(cygpath -u "$TEST_TOOLS")"; '
            'TEST_HOME="$(cygpath -u "$TEST_HOME")"; fi; '
            'export HOME="$TEST_HOME" TMPDIR="$TEST_HOME" PATH="$TEST_TOOLS:$PATH"; '
            'export TRADUCTOR_APPLICATIONS="$HOME/Shared Applications"; exec bash "$0" "$@"'
        )
        bash = _bash()
        assert bash is not None
        return subprocess.run(
            [bash, "-c", start, script.as_posix(), *arguments], capture_output=True, text=True, timeout=60, env=env
        )

    def set_up(self) -> subprocess.CompletedProcess[str]:
        return self.run(self.folder / "install-macos.command")

    def still_open(self) -> subprocess.CompletedProcess[str]:
        """What the app asks every few seconds while it is open."""
        return self.run(self.launcher, "running")

    def show(self) -> subprocess.CompletedProcess[str]:
        """What a click on the app's icon in the Dock asks for."""
        return self.run(self.launcher, "show")

    def quit(self) -> subprocess.CompletedProcess[str]:
        """What closing the app from the Dock asks for."""
        return self.run(self.launcher, "quit")

    def noted(self, what: str) -> list[str]:
        note = Path(f"{self.seen}.{what}")
        return note.read_text().split() if note.exists() else []

    def double_click(self) -> int:
        """Open the Desktop's link as the Finder does; the process id of the Traductor it started."""
        self.seen.unlink(missing_ok=True)
        subprocess.run(["/usr/bin/open", str(self.desktop / "Traductor.app")], check=True, timeout=30)
        assert _wait(lambda: self.seen.exists() and self.seen.read_text().strip(), 30), "Traductor was not started"
        return int(self.seen.read_text().split("|")[0])

    def app_pids(self) -> list[int]:
        inside = str(self.app / "Contents" / "MacOS")
        found = subprocess.run(["pgrep", "-f", inside], capture_output=True, text=True).stdout
        return [int(pid) for pid in found.split()]

    @property
    def launcher(self) -> Path:
        return self.app / "Contents" / "Resources" / "launch.sh"

    def stop_traductor(self, how: str = "TERM") -> None:
        if self.seen.exists():
            bash = _bash()
            assert bash is not None
            subprocess.run([bash, "-c", f"kill -{how} {self.seen.read_text().split('|')[0]}"], capture_output=True)


@pytest.fixture
def home(tmp_path):
    made = Home(tmp_path)
    yield made
    made.stop_traductor("KILL")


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
    assert home.opened.read_text().strip().endswith("/Shared Applications/Traductor.app")
    assert not home.own_applications.exists()


def test_the_app_goes_among_the_macs_own_applications(home):
    # The Apps menu and the Finder's Applications list that folder, not the one in the user's home.
    script = (REPO_ROOT / "installer" / "make-macos-app.sh").read_text(encoding="utf-8")

    assert 'shared="${TRADUCTOR_APPLICATIONS:-/Applications}"' in script


def test_a_user_who_cannot_write_there_gets_it_in_their_own(home):
    home.applications.rmdir()

    result = home.set_up()

    assert result.returncode == 0, result.stdout + result.stderr
    assert (home.own_applications / "Traductor.app" / "Contents" / "Resources" / "launch.sh").exists()
    assert (home.desktop / "Traductor.app" / "Contents" / "Resources" / "launch.sh").exists()
    assert home.opened.read_text().strip().endswith("/home/Applications/Traductor.app")


def test_the_app_of_earlier_versions_moves_with_its_link(home):
    home.applications.rmdir()
    assert home.set_up().returncode == 0
    home.applications.mkdir()

    result = home.set_up()

    assert result.returncode == 0, result.stdout + result.stderr
    assert home.launcher.exists()
    assert not (home.own_applications / "Traductor.app").exists()
    assert [entry.name for entry in home.desktop.iterdir()] == ["Traductor.app"]
    if ON_A_MAC:  # The shell of Windows copies where it is told to link.
        assert (home.desktop / "Traductor.app").readlink() == home.app
        assert "was left as it is" not in result.stdout


def test_another_app_in_the_users_own_applications_stays(home):
    other = home.own_applications / "Traductor.app" / "notes.txt"
    other.parent.mkdir(parents=True)
    other.write_text("someone else's")

    assert home.set_up().returncode == 0

    assert home.launcher.exists()
    assert other.read_text() == "someone else's"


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

    # As when the folder cannot be written in: Traductor goes to the user's own.
    assert result.returncode == 0, result.stdout + result.stderr
    assert other.read_text() == "someone else's"
    assert (home.own_applications / "Traductor.app" / "Contents" / "Resources" / "launch.sh").exists()
    assert home.opened.read_text().strip().endswith("/home/Applications/Traductor.app")


def test_with_another_app_of_that_name_in_both_places_nothing_is_touched(home):
    others = [folder / "Traductor.app" / "Contents" / "Info.plist" for folder in (home.applications, home.own_applications)]
    for other in others:
        other.parent.mkdir(parents=True)
        other.write_text("someone else's")

    result = home.set_up()

    assert result.returncode != 0
    assert [other.read_text() for other in others] == ["someone else's"] * 2
    assert "not made by Traductor" in result.stderr


def test_another_app_that_also_has_a_launch_script_is_left_alone(home):
    other = home.app / "Contents" / "Resources" / "launch.sh"
    other.parent.mkdir(parents=True)
    other.write_text("someone else's")

    assert home.set_up().returncode == 0

    assert other.read_text() == "someone else's"


def test_closing_the_app_while_traductor_is_still_starting_closes_it(home):
    home.set_up()
    starting = threading.Thread(target=home.run, args=(home.launcher, "start"))
    starting.start()
    assert _wait(home.seen.exists, 10)
    time.sleep(0.3)

    home.quit()
    starting.join()

    assert home.noted("closed") == ["closed"]
    assert home.still_open().stdout.strip() == ""


def test_an_app_whose_traductor_is_gone_does_not_take_another_program_for_it(home):
    home.set_up()
    home.run(home.launcher, "start")
    note = home.path / "traductor-app.pid"
    left_behind = note.read_text()
    home.quit()
    # The Mac was turned off with Traductor open: its note stayed, and its number is another's now.
    another = Home(home.path.parent / "another")
    another.set_up()
    another.run(another.launcher, "start")
    number = (another.path / "traductor-app.pid").read_text()
    assert left_behind.split()[0] != number.split()[0]
    note.write_text(number)
    shutil.rmtree(home.folder / ".venv")

    try:
        assert home.run(home.launcher, "start").returncode != 0
        assert home.still_open().stdout.strip() == ""
        home.quit()
        assert another.noted("closed") == []
    finally:
        another.stop_traductor("KILL")


def test_a_launcher_the_user_changed_stays(home):
    changed = OLD_LAUNCHER.replace("exec", "say hello\nexec")
    (home.desktop / "Traductor.command").write_text(changed, newline="\n")

    assert home.set_up().returncode == 0

    assert (home.desktop / "Traductor.command").read_text() == changed


def test_something_else_on_the_desktop_with_the_apps_name_stays_and_is_told(home):
    theirs = home.desktop / "Traductor.app"
    theirs.mkdir()
    (theirs / "notes.txt").write_text("mine")

    result = home.set_up()

    assert result.returncode == 0, result.stderr
    assert [entry.name for entry in theirs.iterdir()] == ["notes.txt"]
    assert "was left as it is" in result.stdout


def test_an_update_cut_short_can_be_run_again(home):
    assert home.set_up().returncode == 0
    (home.folder / "assets" / "traductor.icns").write_bytes(b"a new icon")
    # A deletion of the app stopped half way: part of it is gone, the rest is there.
    home._tool(
        "rm",
        'for last; do :; done\n'
        'case "$last" in */Applications/Traductor.app) /bin/rm -f "$last/Contents/Resources/launch.sh"; exit 1;; esac\n'
        'exec /bin/rm "$@"',
    )
    home.set_up()

    result = home.set_up()

    assert result.returncode == 0, result.stdout + result.stderr
    assert home.launcher.exists()
    assert (home.app / "Contents" / "Resources" / "traductor.icns").read_bytes() == b"a new icon"


def test_opening_the_app_starts_traductor_from_its_folder(home):
    assert home.set_up().returncode == 0
    assert home.still_open().stdout == ""

    result = home.run(home.launcher)

    assert result.returncode == 0, result.stdout + result.stderr
    _, arguments, folder, path, in_the_app = home.seen.read_text().strip().split("|")
    assert arguments == "-m traductor"
    assert folder.endswith("/home/Ana's Traductor")
    # Told that an app stands in the Dock for it, Traductor keeps its own icon (Python's) out of it.
    assert in_the_app == "1"
    # Opened from the Finder there is no Terminal's PATH: ffmpeg and brew are looked for in Homebrew.
    assert path.startswith("/opt/homebrew/bin:/usr/local/bin:")
    assert home.still_open().stdout.strip() == "yes"
    home.stop_traductor()
    assert _wait(lambda: home.still_open().stdout == "", 10)
    # Stopped from outside (its installer does that before an update) is not a failure to tell.
    assert home.still_open().returncode == 0


def test_its_icon_in_the_dock_shows_the_window_of_the_traductor_that_is_open(home):
    assert home.set_up().returncode == 0
    assert home.run(home.launcher).returncode == 0
    opened = home.seen.read_text()

    result = home.show()

    assert result.returncode == 0, result.stdout + result.stderr
    assert _wait(lambda: home.noted("shown") == ["shown"], 5)
    # The same Traductor goes on: what it was dubbing is not cut.
    assert home.seen.read_text() == opened
    assert home.still_open().stdout.strip() == "yes"


def test_its_icon_in_the_dock_opens_a_traductor_that_was_closed(home):
    assert home.set_up().returncode == 0
    assert home.run(home.launcher).returncode == 0
    first = home.seen.read_text()
    assert home.quit().returncode == 0

    assert home.show().returncode == 0

    assert home.seen.read_text() != first
    assert home.still_open().stdout.strip() == "yes"


def test_a_click_while_traductor_is_starting_does_not_end_it(tmp_path):
    home = Home(tmp_path, NOT_LISTENING_YET)
    assert home.set_up().returncode == 0
    assert home.run(home.launcher).returncode == 0

    assert home.show().returncode == 0
    time.sleep(0.5)

    assert home.still_open().stdout.strip() == "yes"
    home.stop_traductor("KILL")


def test_closing_the_app_closes_traductor(home):
    assert home.set_up().returncode == 0
    assert home.run(home.launcher).returncode == 0

    result = home.quit()

    assert result.returncode == 0, result.stdout + result.stderr
    # Asked, not cut: it gives the system's sound back as it was.
    assert home.noted("closed") == ["closed"]
    assert home.still_open().stdout == ""
    assert home.still_open().returncode == 0
    assert not list(home.path.glob("traductor-app*")), "something was left behind"
    assert home.quit().returncode == 0


def test_a_traductor_that_does_not_close_is_ended(tmp_path):
    home = Home(tmp_path, DOES_NOT_CLOSE)
    assert home.set_up().returncode == 0
    launcher = home.launcher.read_text(encoding="utf-8")
    home.launcher.write_text(launcher.replace("patience=50", "patience=3"), encoding="utf-8", newline="\n")
    assert home.run(home.launcher).returncode == 0

    assert home.quit().returncode == 0

    assert home.still_open().stdout == ""
    assert home.still_open().returncode == 0


def test_a_number_noted_before_a_restart_is_not_taken_for_traductor(tmp_path):
    # The Mac may have given that number to another program since: it must not be asked to close.
    home = Home(tmp_path, FAILS)
    assert home.set_up().returncode == 0
    bash = _bash()
    assert bash is not None
    another = subprocess.Popen([bash, "-c", "echo $$; exec sleep 60"], stdout=subprocess.PIPE, text=True)
    try:
        assert another.stdout is not None
        number = another.stdout.readline().strip()
        (home.path / "traductor-app.pid").write_text(f"{number} 1 {number}\n", newline="\n")
        assert home.run(home.launcher).returncode != 0

        assert home.still_open().stdout == ""
        assert home.quit().returncode == 0
        assert another.poll() is None
    finally:
        another.kill()


def test_a_traductor_that_does_not_start_says_why(tmp_path):
    home = Home(tmp_path, FAILS)
    assert home.set_up().returncode == 0

    result = home.run(home.launcher)

    assert result.returncode != 0
    assert "No module named traductor" in result.stderr


def test_a_traductor_that_fails_once_open_says_why_and_only_once(tmp_path):
    home = Home(tmp_path, FAILS_LATER)
    assert home.set_up().returncode == 0
    assert home.run(home.launcher).returncode == 0

    seen = []
    assert _wait(lambda: seen.append(home.still_open()) or seen[-1].stdout == "", 15)

    assert seen[-1].returncode != 0
    assert "No audio device" in seen[-1].stderr
    assert home.still_open().returncode == 0


def test_a_traductor_the_system_kills_is_told_too(tmp_path):
    # Out of memory, or a library Apple silicon refuses: nothing is written down when that happens.
    home = Home(tmp_path, KILLED_BY_THE_SYSTEM)
    assert home.set_up().returncode == 0

    result = home.run(home.launcher)

    assert result.returncode != 0
    assert "137" in result.stderr


def test_a_traductor_closed_by_the_user_says_nothing(tmp_path):
    home = Home(tmp_path, CLOSED_BY_THE_USER)
    assert home.set_up().returncode == 0
    assert home.run(home.launcher).returncode == 0

    seen = []
    assert _wait(lambda: seen.append(home.still_open()) or seen[-1].stdout == "", 15)

    assert seen[-1].returncode == 0, seen[-1].stderr


def test_opening_it_again_keeps_the_record_of_the_time_before(tmp_path):
    home = Home(tmp_path, FAILS)
    assert home.set_up().returncode == 0
    home.run(home.launcher)

    home.run(home.launcher)

    logs = home.path / "Library" / "Logs"
    assert "No module named traductor" in (logs / "Traductor.log").read_text()
    assert "No module named traductor" in (logs / "Traductor.previous.log").read_text()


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
    # An app with an icon of its own in the Dock, among the videos' ones in the Apps menu.
    assert not info.get("LSUIElement")
    assert info["LSApplicationCategoryType"] == "public.app-category.video"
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


@pytest.fixture
def open_home(home):
    yield home
    for pid in home.app_pids():
        os.kill(pid, signal.SIGKILL)


@needs_a_mac
def test_double_clicked_it_opens_traductor_and_leaves_with_it(open_home):
    home = open_home
    assert home.set_up().returncode == 0

    first = home.double_click()

    assert len(home.app_pids()) == 1
    # The permissions Traductor needs (Chrome, the microphone) are asked in the app's name.
    responsible = getattr(ctypes.CDLL(None), "responsibility_get_pid_responsible_for_pid", None)
    if responsible is not None:
        assert responsible(first) == home.app_pids()[0]

    # In the Dock it is the app that shows, and with Traductor's own icon.
    assert _shown_as()[home.app_pids()[0]] == "Foreground"

    # Opened again, or its icon in the Dock clicked, the window of the same Traductor is shown.
    subprocess.run(["/usr/bin/open", str(home.app)], check=True, timeout=30)
    assert _wait(lambda: home.noted("shown") == ["shown"], 20)
    assert len(home.app_pids()) == 1
    assert int(home.seen.read_text().split("|")[0]) == first

    home.stop_traductor()
    assert _wait(lambda: not home.app_pids(), 30), "the app stayed open without Traductor"


@needs_a_mac
def test_closed_from_the_dock_traductor_closes_too(open_home):
    home = open_home
    assert home.set_up().returncode == 0
    home.double_click()
    time.sleep(3)

    subprocess.run(
        ["osascript", "-e", f'tell application "{home.app}" to quit'], check=True, capture_output=True, timeout=60
    )

    assert _wait(lambda: home.noted("closed") == ["closed"], 20)
    assert _wait(lambda: not home.app_pids(), 20)


WINDOW = """
import sys, time
from traductor.ui.macos_dock import leave_the_dock_to_the_app
from PySide6.QtWidgets import QApplication, QLabel
with leave_the_dock_to_the_app():
    app = QApplication(sys.argv)
label = QLabel("Traductor")
label.resize(300, 200)
label.show()
label.raise_()
print("shown", flush=True)
app.exec()
"""


@needs_a_mac
@pytest.mark.parametrize("in_the_app", [True, False])
def test_python_has_no_icon_in_the_dock_when_the_app_opened_it(in_the_app):
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    env.pop("QT_QPA_PLATFORM", None)
    env.pop("TRADUCTOR_APP", None)
    if in_the_app:
        env["TRADUCTOR_APP"] = "1"
    window = subprocess.Popen([sys.executable, "-c", WINDOW], stdout=subprocess.PIPE, text=True, env=env)
    try:
        # Watched from its first moment: the Dock keeps, among the recent ones, an icon seen only once.
        seen = []
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            kind = _shown_as().get(window.pid)
            if kind and kind not in seen:
                seen.append(kind)
        assert window.poll() is None, "the window did not stay open"
        assert seen, "the system knows nothing of the window's program"
        assert ("Foreground" in seen) is not in_the_app, seen
    finally:
        window.kill()


def _shown_as() -> dict[int, str]:
    """How the Mac shows each program: `Foreground` has an icon in the Dock, `UIElement` has none."""
    listed = subprocess.run(["lsappinfo", "list"], capture_output=True, text=True, timeout=20).stdout
    return {int(pid): kind for pid, kind in re.findall(r'pid = (\d+).*?type="(\w+)"', listed)}


@needs_a_mac
def test_updated_while_it_is_open_the_new_one_opens(open_home):
    home = open_home
    assert home.set_up().returncode == 0
    before = home.double_click()
    old_app = home.app_pids()
    (home.folder / "assets" / "traductor.icns").write_bytes(b"a new icon")

    result = home.set_up()

    assert result.returncode == 0, result.stdout + result.stderr
    assert home.app_pids() == []
    assert (home.app / "Contents" / "Resources" / "traductor.icns").read_bytes() == b"a new icon"
    os.kill(before, signal.SIGTERM)
    home.double_click()
    assert len(home.app_pids()) == 1
    assert home.app_pids() != old_app
