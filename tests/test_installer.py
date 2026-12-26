"""The installers that fetch Traductor from its repository, run for real against a made-up download."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WINDOWS_INSTALLER = REPO_ROOT / "installer" / "install.ps1"
MACOS_INSTALLER = REPO_ROOT / "installer" / "install.sh"
WINDOWS_ONE_FILE = REPO_ROOT / "installer" / "Traductor-Setup-Windows.bat"

# Windows' own PowerShell, by its full path: the name alone may find something else first.
WINDOWS_POWERSHELL = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
)

PROJECT_FILE = '[project]\nname = "traductor"\nversion = "0.1.0"\n'


def _make_download(path: Path, files: dict[str, str], top: str = "traductor-main") -> Path:
    """A zip shaped like the one GitHub serves: everything under one top folder."""
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(f"{top}/{name}", content)
    return path


def _app_files(marker: str) -> dict[str, str]:
    return {
        "pyproject.toml": PROJECT_FILE,
        "src/traductor/_version.py": f'APP_VERSION = "{marker}"\n',
        "youtube_speed_bridge/manifest.json": "{}\n",
        ".githooks/pre-commit": "#!/bin/sh\n",
    }


def _run_windows(
    install_dir: Path, source: Path, setup: bool = False, update: bool = False
) -> subprocess.CompletedProcess[str]:
    command = [
        WINDOWS_POWERSHELL,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(WINDOWS_INSTALLER),
        "-InstallDir",
        str(install_dir),
        "-Source",
        str(source),
    ]
    if not setup:
        command.append("-SkipSetup")
    if update:
        command.append("-Update")
    return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=120)


def _bash() -> str | None:
    """The shell the macOS installer is run with; on Windows only one named on purpose."""
    named = os.environ.get("TRADUCTOR_TEST_BASH")
    if named:
        return named
    return None if sys.platform == "win32" else shutil.which("bash")


def _run_macos(
    install_dir: Path, source: Path, tmp_path: Path, setup: bool = False, address: str = "http://127.0.0.1:9"
) -> subprocess.CompletedProcess[str]:
    bash = _bash()
    assert bash is not None
    env = dict(os.environ)
    env["TRADUCTOR_DIR"] = install_dir.as_posix()
    env["TRADUCTOR_SOURCE"] = source.as_posix()
    env["TRADUCTOR_SKIP_SETUP"] = "" if setup else "1"
    env["TRADUCTOR_ADDRESS"] = address  # never the Traductor open on the machine the tests run on
    has_unzip = subprocess.run([bash, "-c", "command -v unzip"], capture_output=True).returncode == 0
    if not has_unzip:
        # A Windows shell without unzip: stand in for it with the system's own tar, which reads zips.
        tools = tmp_path / "tools"
        tools.mkdir(exist_ok=True)
        (tools / "unzip").write_text(
            '#!/bin/bash\nexec /c/Windows/System32/tar.exe -xf "$2" -C "$4"\n', newline="\n"
        )
        env["TRADUCTOR_TEST_TOOLS"] = tools.as_posix()
    command = (
        'if [ -n "${TRADUCTOR_TEST_TOOLS:-}" ]; then PATH="$(cygpath -u "$TRADUCTOR_TEST_TOOLS"):$PATH"; fi; '
        'exec bash "$0"'
    )
    return subprocess.run(
        [bash, "-c", command, MACOS_INSTALLER.as_posix()],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


def _tree(folder: Path) -> dict[str, str]:
    """Every file and folder in it, with what the files say."""
    return {
        path.relative_to(folder).as_posix(): path.read_text() if path.is_file() else "folder"
        for path in folder.rglob("*")
    }


def _runners() -> list:
    windows = pytest.param(
        "windows", marks=pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
    )
    macos = pytest.param("macos", marks=pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer"))
    return [windows, macos]


@pytest.fixture(params=_runners())
def install(request, tmp_path):
    def run(install_dir: Path, source: Path, setup: bool = False) -> subprocess.CompletedProcess[str]:
        if request.param == "windows":
            return _run_windows(install_dir, source, setup)
        return _run_macos(install_dir, source, tmp_path, setup)

    return run


def test_a_first_install_puts_the_downloaded_app_in_the_folder(install, tmp_path):
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    target = tmp_path / "Traductor"

    result = install(target, source)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "pyproject.toml").read_text() == PROJECT_FILE
    assert (target / "youtube_speed_bridge" / "manifest.json").is_file()
    assert (target / ".githooks" / "pre-commit").is_file()
    assert not (target / "traductor-main").exists()
    assert "26.0101.0000" in result.stdout


def test_installing_again_brings_the_new_version_and_keeps_the_environment(install, tmp_path):
    target = tmp_path / "Traductor"
    first = _app_files("26.0101.0000")
    first["old_module.py"] = "gone in the next version\n"
    assert install(target, _make_download(tmp_path / "first.zip", first)).returncode == 0
    environment = target / ".venv" / "Scripts"
    environment.mkdir(parents=True)
    (environment / "pythonw.exe").write_text("the environment built by the first install")

    result = install(target, _make_download(tmp_path / "second.zip", _app_files("26.0202.0000")))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "26.0202.0000" in (target / "src" / "traductor" / "_version.py").read_text()
    assert not (target / "old_module.py").exists()
    assert (environment / "pythonw.exe").read_text() == "the environment built by the first install"


def test_a_folder_holding_something_else_is_left_alone(install, tmp_path):
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    target = tmp_path / "Documents"
    target.mkdir()
    (target / "thesis.txt").write_text("not ours")

    result = install(target, source)

    assert result.returncode != 0
    assert (target / "thesis.txt").read_text() == "not ours"
    assert sorted(p.name for p in target.iterdir()) == ["thesis.txt"]
    assert "not a Traductor install" in result.stdout + result.stderr


def test_a_developer_checkout_is_left_alone(install, tmp_path):
    source = _make_download(tmp_path / "download.zip", _app_files("26.0202.0000"))
    target = tmp_path / "checkout"
    (target / ".git").mkdir(parents=True)
    (target / "pyproject.toml").write_text(PROJECT_FILE)
    (target / "work_in_progress.py").write_text("not committed yet")

    result = install(target, source)

    assert result.returncode != 0
    assert (target / "work_in_progress.py").read_text() == "not committed yet"
    assert "git checkout" in result.stdout + result.stderr


def test_a_download_that_is_not_the_app_changes_nothing(install, tmp_path):
    target = tmp_path / "Traductor"
    assert install(target, _make_download(tmp_path / "good.zip", _app_files("26.0101.0000"))).returncode == 0
    wrong = _make_download(tmp_path / "wrong.zip", {"index.html": "<h1>Not Found</h1>"})

    result = install(target, wrong)

    assert result.returncode != 0
    assert "26.0101.0000" in (target / "src" / "traductor" / "_version.py").read_text()
    assert "not Traductor" in result.stdout + result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keeps an open file from being removed")
def test_windows_an_update_stopped_by_a_file_in_use_can_be_run_again(tmp_path):
    target = tmp_path / "Traductor"
    files = {**_app_files("26.0101.0000"), "uv.lock": "lock"}
    source = _make_download(tmp_path / "download.zip", files)
    assert _run_windows(target, source).returncode == 0
    (target / ".venv").mkdir()
    before = _tree(target)
    with open(target / "uv.lock"):
        stopped = _run_windows(target, source)
    assert stopped.returncode != 0
    assert "run the installer again" in stopped.stdout + stopped.stderr
    assert _tree(target) == before  # not half of each version

    result = _run_windows(target, source)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "pyproject.toml").is_file()
    assert (target / ".venv").is_dir()


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_an_update_whose_copy_fails_can_be_run_again(tmp_path, monkeypatch):
    target = tmp_path / "Traductor"
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    assert _run_macos(target, source, tmp_path).returncode == 0
    (target / ".venv").mkdir()
    before = _tree(target)
    full_disk = tmp_path / "full-disk"
    full_disk.mkdir()
    (full_disk / "cp").write_text(
        '#!/bin/bash\ncase "$2" in */.) echo "cp: No space left on device" >&2; exit 1;; esac\nexec /bin/cp "$@"\n',
        newline="\n",
    )
    (full_disk / "cp").chmod(0o755)
    with monkeypatch.context() as patch:
        patch.setenv("PATH", f"{full_disk}{os.pathsep}{os.environ['PATH']}")
        assert _run_macos(target, source, tmp_path).returncode != 0
    assert _tree(target) == before  # not half of each version

    result = _run_macos(target, source, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "pyproject.toml").is_file()
    assert (target / ".venv").is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
@pytest.mark.parametrize("folder", ["Ana & Juan", "Tom(1)", "plain"])
def test_windows_the_setup_the_app_brings_is_run_whatever_the_folder_is_called(tmp_path, folder):
    # The setup here is a stand-in that only says it ran: the real one installs and launches.
    files = {**_app_files("26.0101.0000"), "install-windows.bat": "@echo off\r\necho STAND-IN-SETUP-RAN\r\nexit /b 0\r\n"}
    source = _make_download(tmp_path / "download.zip", files)

    result = _run_windows(tmp_path / folder / "Traductor", source, setup=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "STAND-IN-SETUP-RAN" in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_a_setup_that_fails_makes_the_installer_fail(tmp_path):
    files = {**_app_files("26.0101.0000"), "install-windows.bat": "@echo off\r\nexit /b 7\r\n"}
    source = _make_download(tmp_path / "download.zip", files)

    result = _run_windows(tmp_path / "Traductor", source, setup=True)

    assert result.returncode == 7


def test_a_copy_of_the_app_put_there_by_hand_is_left_alone(install, tmp_path):
    source = _make_download(tmp_path / "download.zip", _app_files("26.0202.0000"))
    target = tmp_path / "unzipped-by-hand"
    target.mkdir()
    (target / "pyproject.toml").write_text(PROJECT_FILE)
    (target / "my_changes.py").write_text("edited by its owner")

    result = install(target, source)

    assert result.returncode != 0
    assert (target / "my_changes.py").read_text() == "edited by its owner"
    assert "not a Traductor install" in result.stdout + result.stderr


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_the_setup_the_app_brings_is_run_and_its_failure_is_the_installers(tmp_path):
    # The setups here are stand-ins: the real one installs BlackHole and launches the app.
    working = {**_app_files("26.0101.0000"), "install-macos.command": "#!/bin/bash\necho STAND-IN-SETUP-RAN\n"}
    target = tmp_path / "Traductor"

    result = _run_macos(target, _make_download(tmp_path / "working.zip", working), tmp_path, setup=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "STAND-IN-SETUP-RAN" in result.stdout

    failing = {**_app_files("26.0101.0000"), "install-macos.command": "#!/bin/bash\nexit 7\n"}
    result = _run_macos(target, _make_download(tmp_path / "failing.zip", failing), tmp_path, setup=True)

    assert result.returncode == 7


def _run_the_one_file(arguments: list[str], installer_url: str) -> subprocess.CompletedProcess[str]:
    """The file a Windows user double-clicks, fetching the installer from a local address."""
    env = dict(os.environ)
    env["TRADUCTOR_INSTALLER_URL"] = installer_url
    return subprocess.run(
        ["cmd.exe", "/c", str(WINDOWS_ONE_FILE), *arguments],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=180,
        env=env,
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_the_one_file_fetches_the_installer_and_runs_it(tmp_path):
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    target = tmp_path / "Traductor"

    result = _run_the_one_file(
        ["-InstallDir", str(target), "-Source", str(source), "-SkipSetup"], WINDOWS_INSTALLER.as_uri()
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "pyproject.toml").is_file()
    assert "26.0101.0000" in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_the_one_file_says_so_when_nothing_was_installed(tmp_path):
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    foreign = tmp_path / "Documents"
    foreign.mkdir()
    (foreign / "thesis.txt").write_text("not ours")

    refused = _run_the_one_file(
        ["-InstallDir", str(foreign), "-Source", str(source), "-SkipSetup"], WINDOWS_INSTALLER.as_uri()
    )

    assert refused.returncode != 0
    assert "NOT installed" in refused.stdout
    assert (foreign / "thesis.txt").read_text() == "not ours"

    unreachable = _run_the_one_file(
        ["-InstallDir", str(tmp_path / "Traductor"), "-SkipSetup"], (tmp_path / "no-such-installer.ps1").as_uri()
    )

    assert unreachable.returncode != 0
    assert "could not be downloaded" in unreachable.stdout
    assert not (tmp_path / "Traductor").exists()


def _stand_in_pkill(tmp_path: Path, monkeypatch) -> Path:
    """A pkill that stops nothing and writes down what it was asked to stop."""
    tools = tmp_path / "process-tools"
    tools.mkdir()
    asked = tmp_path / "pkill-asked.txt"
    (tools / "pkill").write_text('#!/bin/bash\nprintf "%s\\n" "$2" >> "$PKILL_ASKED"\n', newline="\n")
    (tools / "pkill").chmod(0o755)
    monkeypatch.setenv("PKILL_ASKED", asked.as_posix())
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    return asked


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_the_root_of_the_disk_is_refused_before_anything_is_stopped(tmp_path, monkeypatch):
    asked = _stand_in_pkill(tmp_path, monkeypatch)
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))

    result = _run_macos(Path("/"), source, tmp_path)

    assert result.returncode != 0
    assert "Nothing was changed" in result.stdout + result.stderr
    assert not asked.exists()


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_the_running_copy_is_looked_for_by_the_folders_name_as_written(tmp_path, monkeypatch):
    asked = _stand_in_pkill(tmp_path, monkeypatch)
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    target = tmp_path / "My (old) Mac+1" / "Traductor"

    result = _run_macos(target, source, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    pattern = asked.read_text().strip()
    assert pattern.endswith(r"/My \(old\) Mac\+1/Traductor/\.venv/")


def _stand_in_pgrep(tmp_path: Path, target: Path, times_running: int) -> Path:
    """A pgrep that finds the app running so many times, and notes whether its files are still there."""
    tools, found = tmp_path / "process-tools", tmp_path / "pgrep-found.txt"
    (tools / "pgrep").write_text(
        f"""#!/bin/bash
[ -f "{target.as_posix()}/pyproject.toml" ] && echo whole >> "{found.as_posix()}" || echo emptied >> "{found.as_posix()}"
[ "$(grep -c . "{found.as_posix()}")" -le {times_running} ]
""",
        newline="\n",
    )
    (tools / "pgrep").chmod(0o755)
    (tools / "sleep").write_text("#!/bin/bash\n", newline="\n")
    (tools / "sleep").chmod(0o755)
    return found


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
@pytest.mark.parametrize(("times_running", "asked_to_stop"), [(3, 1), (10_000, 2)])
def test_macos_the_running_copy_is_gone_before_its_files_are(tmp_path, monkeypatch, times_running, asked_to_stop):
    # It gives the Mac's sound back before it ends; one that does not end is ended.
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    target = tmp_path / "Traductor"
    assert _run_macos(target, source, tmp_path).returncode == 0
    asked = _stand_in_pkill(tmp_path, monkeypatch)
    found = _stand_in_pgrep(tmp_path, target, times_running)

    result = _run_macos(target, source, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    looked = found.read_text().split()
    assert len(looked) >= 3 and set(looked) == {"whole"}
    assert len(asked.read_text().split("\n")) - 1 == asked_to_stop


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_the_open_traductor_is_asked_to_close_whatever_its_process_is_called(tmp_path):
    # With Homebrew's Python the process does not carry the folder's name, and pkill misses it.
    files = _app_files("26.0101.0000")
    files["install-macos.command"] = "#!/bin/bash\necho the setup ran\n"
    source = _make_download(tmp_path / "download.zip", files)
    target = tmp_path / "Traductor"
    assert _run_macos(target, source, tmp_path).returncode == 0
    seen: list[str] = []

    class Traductor(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            seen.append(f"{self.command} {self.path} {'whole' if (target / 'pyproject.toml').exists() else 'emptied'}")
            # Asked to close, it still answers twice; then it is gone.
            self.send_response(200 if len(seen) < 4 else 500)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = _answer

        def log_message(self, *_: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Traductor) as open_one:
        threading.Thread(target=open_one.serve_forever, daemon=True).start()
        result = _run_macos(target, source, tmp_path, setup=True, address=f"http://127.0.0.1:{open_one.server_port}")
        open_one.shutdown()

    assert result.returncode == 0, result.stdout + result.stderr
    assert seen == ["POST /shutdown whole"] + ["GET /health whole"] * 3
    assert "the setup ran" in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_the_download_is_opened_without_the_archive_module(tmp_path, monkeypatch):
    # Started from PowerShell 7, Windows PowerShell finds that one's archive module first and
    # its Expand-Archive fails there. Stood in for by a module whose Expand-Archive always fails.
    module = tmp_path / "modules" / "Microsoft.PowerShell.Archive"
    module.mkdir(parents=True)
    (module / "Microsoft.PowerShell.Archive.psm1").write_text(
        "function Expand-Archive { throw 'the archive module of another PowerShell' }\n"
        "Export-ModuleMember -Function Expand-Archive\n"
    )
    monkeypatch.setenv("PSModulePath", f"{module.parent}{os.pathsep}{os.environ.get('PSModulePath', '')}")
    source = _make_download(tmp_path / "download.zip", _app_files("26.0101.0000"))
    target = tmp_path / "Traductor"

    result = _run_windows(target, source)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "pyproject.toml").is_file()


_FAILS_THIS_TIME = {
    "install-windows.bat": "@echo off\r\nexit /b 7\r\n",
    "install-macos.command": "#!/bin/bash\nexit 7\n",
}
_WORKS = {
    "install-windows.bat": "@echo off\r\ncd /d \"%~dp0\"\r\necho [%TRADUCTOR_UPDATE%]> setup-ran.txt\r\nexit /b 0\r\n",
    "install-macos.command": '#!/bin/bash\ncd "$(dirname "$0")"\necho "[${TRADUCTOR_UPDATE:-}]" > setup-ran.txt\n',
}


def test_an_update_whose_setup_fails_leaves_the_earlier_version(install, tmp_path):
    target = tmp_path / "Traductor"
    earlier = {**_app_files("26.0101.0000"), "only_in_the_earlier.py": "still needed by it\n"}
    assert install(target, _make_download(tmp_path / "first.zip", earlier)).returncode == 0
    (target / ".venv").mkdir()
    (target / ".venv" / "library.txt").write_text("the environment")
    before = _tree(target)
    later = {**_app_files("26.0202.0000"), **_FAILS_THIS_TIME, "only_in_the_later.py": "\n"}

    result = install(target, _make_download(tmp_path / "second.zip", later), setup=True)

    assert result.returncode == 7
    assert _tree(target) == before
    assert "26.0101.0000 is back" in result.stdout + result.stderr


def test_an_update_that_works_leaves_nothing_of_the_earlier_version(install, tmp_path):
    target = tmp_path / "Traductor"
    assert install(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000"))).returncode == 0
    later = {**_app_files("26.0202.0000"), **_WORKS}

    result = install(target, _make_download(tmp_path / "second.zip", later), setup=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(path.name for path in target.iterdir()) == sorted(
        {name.split("/")[0] for name in later} | {".traductor-install", "setup-ran.txt"}
    )
    assert (target / "setup-ran.txt").read_text().strip() == "[]"  # run by hand: it may ask and wait


@contextmanager
def _open_traductor(version: str) -> Iterator[tuple[str, list[str]]]:
    """A Traductor that answers at its address, and what it was asked."""
    asked: list[str] = []

    class Traductor(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(f"{self.command} {self.path}")
            body = f'{{"status": "ok", "version": "{version}"}}'.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *_: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Traductor) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}", asked
        server.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_the_app_updates_itself_with_nothing_to_answer(tmp_path, monkeypatch):
    target = tmp_path / "Traductor"
    assert _run_windows(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000"))).returncode == 0
    later = _make_download(tmp_path / "second.zip", {**_app_files("26.0202.0000"), **_WORKS})

    with _open_traductor("26.0202.0000") as (address, asked):
        monkeypatch.setenv("TRADUCTOR_ADDRESS", address)
        result = _run_windows(target, later, setup=True, update=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "setup-ran.txt").read_text().strip() == "[1]"  # told that nobody is there to answer
    assert asked == ["GET /health"]  # its window stays until the new version is open


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_an_update_that_fails_opens_the_earlier_version_again(tmp_path):
    # The earlier version here is a stand-in that writes down how it was opened.
    target = tmp_path / "Traductor"
    stand_in = (
        "import pathlib, sys\n"
        "pathlib.Path('opened.tmp').write_text(' '.join(sys.argv[1:]))\n"
        "pathlib.Path('opened.tmp').rename('opened.txt')\n"
    )
    earlier = {**_app_files("26.0101.0000"), "traductor/__main__.py": stand_in}
    assert _run_windows(target, _make_download(tmp_path / "first.zip", earlier)).returncode == 0
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(target / ".venv")], check=True, timeout=60)
    later = _make_download(tmp_path / "second.zip", {**_app_files("26.0202.0000"), **_FAILS_THIS_TIME})

    result = _run_windows(target, later, setup=True, update=True)

    assert result.returncode == 7
    deadline = time.monotonic() + 15
    while not (target / "opened.txt").exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert (target / "opened.txt").read_text() == "--update-failed"


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_an_update_that_stops_unexpectedly_says_so_and_ends(tmp_path):
    target = tmp_path / "Traductor"
    assert _run_windows(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000"))).returncode == 0
    before = _tree(target)

    result = _run_windows(target, tmp_path / "removed-meanwhile.zip", setup=True, update=True)

    assert result.returncode == 1
    assert "ERROR: The update stopped" in result.stdout
    assert _tree(target) == before


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_the_app_updates_itself_and_is_not_closed_by_it(tmp_path, monkeypatch):
    # There the window that says so is the app's own, and it is the app that waits for the installer.
    target = tmp_path / "Traductor"
    assert _run_macos(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000")), tmp_path).returncode == 0
    stopped = _stand_in_pkill(tmp_path, monkeypatch)
    monkeypatch.setenv("TRADUCTOR_UPDATE", "1")
    later = _make_download(tmp_path / "second.zip", {**_app_files("26.0202.0000"), **_WORKS})

    with _open_traductor("26.0101.0000") as (address, asked):
        result = _run_macos(target, later, tmp_path, setup=True, address=address)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "setup-ran.txt").read_text().strip() == "[1]"
    assert not stopped.exists() and asked == []


def test_the_real_setups_wait_for_nobody_when_the_app_updates_itself():
    windows = (REPO_ROOT / "install-windows.bat").read_text(encoding="utf-8").splitlines()
    waiting = [line.strip() for line in windows if re.search(r"(^|\s)(pause|timeout /t)\b", line)]
    assert waiting and all(line.startswith("if not defined TRADUCTOR_UPDATE ") for line in waiting)

    # Installing BlackHole asks for the Mac's password: only by hand.
    macos = (REPO_ROOT / "install-macos.command").read_text(encoding="utf-8")
    assert macos.index('if [ -n "${TRADUCTOR_UPDATE:-}" ]') < macos.index("brew install --cask blackhole-2ch ||")


@pytest.mark.parametrize("cut", ["while the earlier files were leaving", "while the new ones were coming"])
def test_an_update_cut_short_loses_nothing_even_if_the_next_one_fails(install, tmp_path, cut):
    # The computer was turned off half way: what was set aside is the only whole version there is.
    target = tmp_path / "Traductor"
    earlier = {**_app_files("26.0101.0000"), "only_in_the_earlier.py": "still needed by it\n"}
    assert install(target, _make_download(tmp_path / "first.zip", earlier)).returncode == 0
    before = _tree(target)
    aside = target / (".leaving" if "leaving" in cut else ".previous")
    aside.mkdir()
    shutil.move(target / "src", aside / "src")
    if aside.name == ".previous":
        for path in [p for p in target.iterdir() if p.name not in (".traductor-install", ".previous")]:
            shutil.move(path, aside / path.name)
        (target / "src").mkdir()
        (target / "only_in_the_later.py").write_text("")
        (target / ".next").mkdir()

    result = install(
        target,
        _make_download(tmp_path / "second.zip", {**_app_files("26.0202.0000"), **_FAILS_THIS_TIME}),
        setup=True,
    )

    assert result.returncode == 7
    assert _tree(target) == before


@pytest.mark.parametrize("changed", [True, False])
def test_an_update_that_fails_puts_the_earlier_libraries_back_too(install, request, tmp_path, monkeypatch, changed):
    target = tmp_path / "Traductor"
    earlier = {**_app_files("26.0101.0000"), "uv.lock": "earlier\n", ".python-version": "3.12\n"}
    assert install(target, _make_download(tmp_path / "first.zip", earlier)).returncode == 0
    tools = tmp_path / "uv-tools"
    tools.mkdir()
    (tools / "uv.bat").write_text("@echo off\r\n(echo %*& type uv.lock)> uv-ran.txt\r\n")
    (tools / "uv").write_text('#!/bin/bash\n{ echo "$*"; cat uv.lock; } > uv-ran.txt\n', newline="\n")
    (tools / "uv").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    later = {**earlier, **_app_files("26.0202.0000"), **_FAILS_THIS_TIME, "uv.lock": "later\n" if changed else "earlier\n"}

    result = install(target, _make_download(tmp_path / "second.zip", later), setup=True)

    assert result.returncode == 7
    ran = target / "uv-ran.txt"
    assert ran.exists() == changed
    if changed:
        assert ran.read_text().split() == ["sync", "--python", "3.12", "earlier"]


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_a_new_version_that_ends_as_it_opens_gives_way_to_the_earlier_one(tmp_path, monkeypatch):
    target = tmp_path / "Traductor"
    assert _run_windows(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000"))).returncode == 0
    before = _tree(target)
    works_and_opens_nothing = {**_app_files("26.0202.0000"), "install-windows.bat": "@echo off\r\nexit /b 0\r\n"}
    monkeypatch.setenv("TRADUCTOR_ADDRESS", "http://127.0.0.1:9")

    result = _run_windows(target, _make_download(tmp_path / "second.zip", works_and_opens_nothing), setup=True, update=True)

    assert result.returncode == 1
    assert "did not stay open" in result.stdout and "26.0101.0000 is back" in result.stdout
    assert _tree(target) == before


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows installer needs Windows")
def test_windows_a_traductor_opened_meanwhile_is_told_that_it_is_being_updated(tmp_path, monkeypatch):
    target = tmp_path / "Traductor"
    assert _run_windows(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000"))).returncode == 0
    ask = "from traductor.application.self_update import another_under_way as a; print(a())"
    setup = f'@echo off\r\nset "PYTHONPATH={REPO_ROOT / "src"}"\r\n"{sys.executable}" -c "{ask}" > "%~dp0told.txt"\r\nexit /b 0\r\n'
    later = {**_app_files("26.0202.0000"), "install-windows.bat": setup}

    with _open_traductor("26.0202.0000") as (address, _):
        monkeypatch.setenv("TRADUCTOR_ADDRESS", address)
        result = _run_windows(target, _make_download(tmp_path / "second.zip", later), setup=True, update=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "told.txt").read_text().strip() == "True"


@pytest.mark.skipif(_bash() is None, reason="no shell to run the macOS installer")
def test_macos_cut_short_while_the_earlier_version_is_thrown_away_the_new_one_is_kept(tmp_path, monkeypatch):
    target = tmp_path / "Traductor"
    assert _run_macos(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000")), tmp_path).returncode == 0
    cut = tmp_path / "cut-short"
    cut.mkdir()
    # Asked to remove a whole version, it removes half of it and stops there.
    (cut / "rm").write_text(
        '#!/bin/bash\ncase "${2##*/}" in .previous | .discarded)\n'
        '  [ ! -d "$2" ] || { /bin/rm -rf "$2/src" "$2"/*/src; exit 1; };;\nesac\n'
        'exec /bin/rm "$@"\n',
        newline="\n",
    )
    (cut / "rm").chmod(0o755)
    with monkeypatch.context() as patch:
        patch.setenv("PATH", f"{cut}{os.pathsep}{os.environ['PATH']}")
        later = _make_download(tmp_path / "second.zip", {**_app_files("26.0202.0000"), **_WORKS})
        assert _run_macos(target, later, tmp_path, setup=True).returncode == 0
    left = [path for path in target.iterdir() if path.name in (".previous", ".leaving", ".next", ".discarded")]
    assert len(left) == 1  # half of the earlier version, as intended
    whole = {name: said for name, said in _tree(target).items() if not name.startswith(left[0].name)}

    failing = {**_app_files("26.0303.0000"), **_FAILS_THIS_TIME}
    result = _run_macos(target, _make_download(tmp_path / "third.zip", failing), tmp_path, setup=True)

    assert result.returncode == 7
    assert _tree(target) == whole


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keeps an open file from being removed")
def test_windows_an_earlier_version_that_cannot_be_thrown_away_stays_whole(tmp_path):
    target = tmp_path / "Traductor"
    earlier = {**_app_files("26.0101.0000"), "uv.lock": "lock\n"}
    assert _run_windows(target, _make_download(tmp_path / "first.zip", earlier)).returncode == 0
    (target / ".traductor-install").rename(tmp_path / "marker")
    before = _tree(target)
    (tmp_path / "marker").rename(target / ".traductor-install")
    # The setup lasts long enough for something, an antivirus, to open a file of the earlier version.
    setup = "@echo off\r\nping -n 3 127.0.0.1 >nul\r\nexit /b 0\r\n"
    later = _make_download(tmp_path / "second.zip", {**earlier, **_app_files("26.0202.0000"), "install-windows.bat": setup})
    done = threading.Event()

    def _antivirus() -> None:
        while not done.is_set():
            try:
                with open(target / ".previous" / "uv.lock"):
                    done.wait(60)
            except OSError:
                time.sleep(0.02)

    watching = threading.Thread(target=_antivirus)
    watching.start()
    try:
        result = _run_windows(target, later, setup=True)
    finally:
        done.set()
        watching.join()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "26.0202.0000" in (target / "src" / "traductor" / "_version.py").read_text()
    assert _tree(target / ".previous") == before


def test_libraries_that_cannot_be_put_back_are_said(install, tmp_path, monkeypatch):
    target = tmp_path / "Traductor"
    earlier = {**_app_files("26.0101.0000"), "uv.lock": "earlier\n"}
    assert install(target, _make_download(tmp_path / "first.zip", earlier)).returncode == 0
    tools = tmp_path / "uv-tools"
    tools.mkdir()
    (tools / "uv.bat").write_text("@exit /b 2\r\n")
    (tools / "uv").write_text("#!/bin/bash\nexit 2\n", newline="\n")
    (tools / "uv").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    later = {**earlier, **_app_files("26.0202.0000"), **_FAILS_THIS_TIME, "uv.lock": "later\n"}

    result = install(target, _make_download(tmp_path / "second.zip", later), setup=True)

    assert result.returncode == 7
    assert "Its libraries could not be put back" in result.stdout + result.stderr


def test_what_is_left_of_a_discarded_version_is_in_nobodys_way(install, tmp_path):
    # An earlier update could not throw all of it away, and one of its files is still in use.
    target = tmp_path / "Traductor"
    assert install(target, _make_download(tmp_path / "first.zip", _app_files("26.0101.0000"))).returncode == 0
    (target / ".discarded" / "src").mkdir(parents=True)
    in_use = target / ".discarded" / "src" / "in_use.py"
    in_use.write_text("")
    with open(in_use):
        second = _make_download(tmp_path / "second.zip", {**_app_files("26.0202.0000"), **_WORKS})
        result = install(target, second, setup=True)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not (target / ".previous").exists()

    failing = {**_app_files("26.0303.0000"), **_FAILS_THIS_TIME}
    assert install(target, _make_download(tmp_path / "third.zip", failing), setup=True).returncode == 7
    assert "26.0202.0000" in (target / "src" / "traductor" / "_version.py").read_text()
    assert not (target / "src" / "in_use.py").exists()
    assert not (target / ".discarded").exists()
