"""Traductor brings itself up to date when it is opened: found, prepared and tried, then handed over."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from traductor.application import self_update
from traductor.application.self_update import NewVersion, Search, UpdateError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = "26.0101.0000"
LATER = "26.0202.0000"
PROJECT_FILE = '[project]\nname = "traductor"\n'


def _app(version: str, **more: str) -> dict[str, str]:
    """The least that starts as Traductor does."""
    return {
        "pyproject.toml": PROJECT_FILE,
        "uv.lock": "the libraries\n",
        ".python-version": "3.12\n",
        "src/traductor/__init__.py": "",
        "src/traductor/_version.py": f'APP_VERSION = "{version}"\n',
        "src/traductor/__main__.py": "",
        "src/traductor/ui/__init__.py": "",
        "src/traductor/ui/tray_app.py": "",
        "src/traductor/ui/update_window.py": "",
        **more,
    }


def _installed(folder: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(content)
    (folder / ".traductor-install").write_text("")
    return folder


@pytest.fixture
def published(tmp_path, monkeypatch):
    """Publishes a version where the app looks for it; `published(None)` is no Internet."""
    place = tmp_path / "published"
    place.mkdir()
    monkeypatch.setenv("TRADUCTOR_UPDATE_FROM", place.as_uri())
    monkeypatch.setattr(self_update, "APP_VERSION", HERE)

    def publish(files: dict[str, str]) -> None:
        (place / "_version.py").write_text(files["src/traductor/_version.py"])
        with zipfile.ZipFile(place / "main.zip", "w") as archive:
            for name, content in files.items():
                archive.writestr(f"traductor-main/{name}", content)

    return publish


# --- Which copies, and which version ----------------------------------------------------------


def test_only_a_copy_the_installer_made_updates_itself(tmp_path):
    installed = _installed(tmp_path / "installed", _app(HERE))
    by_hand = _installed(tmp_path / "by-hand", _app(HERE))
    (by_hand / ".traductor-install").unlink()
    checkout = _installed(tmp_path / "checkout", _app(HERE))
    (checkout / ".git").mkdir()

    def of(folder: Path) -> Path | None:
        return self_update.installed_folder(folder / "src" / "traductor" / "_version.py")

    assert of(installed) == installed.resolve()
    assert of(by_hand) is None
    assert of(checkout) is None


@pytest.mark.parametrize(
    ("said", "found"),
    [
        (f'APP_VERSION = "{LATER}"\n', LATER),
        (f'APP_VERSION = "{HERE}"\n', None),
        ('APP_VERSION = "25.1231.2359"\n', None),
        ("<html>Sign in to the hotel's network</html>", None),
        ('APP_VERSION = "newest"\n', None),
    ],
)
def test_only_a_later_version_is_taken_for_one(published, tmp_path, said, found):
    (tmp_path / "published" / "_version.py").write_text(said)

    assert self_update.newer_version() == found


def test_with_no_internet_there_is_no_newer_version(published):
    assert self_update.newer_version() is None  # nothing is published: the address does not answer


def test_the_search_keeps_nobody_waiting(monkeypatch):
    slow = threading.Event()
    monkeypatch.setattr(self_update, "newer_version", lambda: slow.wait(20) and LATER)
    started = time.monotonic()

    search = Search(patience_sec=0.3)

    assert search.result() is None
    assert time.monotonic() - started < 2
    slow.set()


# --- Preparing it: downloaded, opened, tried --------------------------------------------------


def _prepare(folder: Path, tmp_path: Path, cancelled=lambda: False) -> NewVersion | None:
    return self_update.prepare(folder, tmp_path / "workshop", cancelled)


def test_the_new_version_is_downloaded_opened_and_tried(published, tmp_path):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER))

    new = _prepare(folder, tmp_path)

    assert new is not None
    assert new.version == LATER
    assert (new.root / "pyproject.toml").is_file()
    assert zipfile.is_zipfile(new.download)
    assert HERE in (folder / "src" / "traductor" / "_version.py").read_text()  # nothing touched yet


def test_a_version_that_cannot_start_is_refused_and_says_why(published, tmp_path):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER, **{"src/traductor/ui/tray_app.py": "raise RuntimeError('forgotten file')\n"}))

    with pytest.raises(UpdateError, match="forgotten file"):
        _prepare(folder, tmp_path)


def test_what_is_tried_is_the_new_version_and_not_the_one_that_is_open(published, tmp_path):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    note = tmp_path / "tried.txt"
    published(_app(LATER, **{"src/traductor/__main__.py": f"open({note.as_posix()!r}, 'w').write(__file__)\n"}))

    new = _prepare(folder, tmp_path)

    assert new is not None and Path(note.read_text()).is_relative_to(new.root)


@pytest.mark.parametrize("name", ["uv.lock", ".python-version"])
def test_new_libraries_are_brought_and_tried_before_anything_is_replaced(published, tmp_path, monkeypatch, name):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER, **{name: "something else\n"}))
    ran: list[tuple[list[str], dict[str, str]]] = []

    def _run(command, cwd, env, cancelled):
        ran.append((list(command), env))
        return 0, str(cwd / "src" / "traductor" / "__init__.py")

    monkeypatch.setattr(self_update, "_run", _run)
    monkeypatch.setattr(self_update, "_uv", lambda: "uv")

    new = _prepare(folder, tmp_path)

    assert new is not None
    sync, trial = ran
    assert sync[0] == ["uv", "sync", "--python", "3.12"]  # what the setup runs: it finds all of it brought
    own = Path(sync[1]["UV_PROJECT_ENVIRONMENT"])
    assert own.is_relative_to(tmp_path / "workshop")
    assert Path(trial[0][0]).is_relative_to(own)


def test_the_same_libraries_are_not_brought_again(published, tmp_path, monkeypatch):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER))
    monkeypatch.setattr(self_update, "_uv", lambda: pytest.fail("nothing to bring"))

    assert _prepare(folder, tmp_path) is not None


def test_libraries_that_cannot_be_brought_leave_all_as_it_was(published, tmp_path, monkeypatch):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER, **{"uv.lock": "something else\n"}))
    monkeypatch.setattr(self_update, "_uv", lambda: "uv")
    monkeypatch.setattr(self_update, "_run", lambda *_a: (2, "error: no route to pypi.org"))

    with pytest.raises(UpdateError, match="no route to pypi.org"):
        _prepare(folder, tmp_path)


def test_without_uv_new_libraries_are_not_put_in_place_untried(published, tmp_path, monkeypatch):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER, **{"uv.lock": "something else\n"}))
    monkeypatch.setattr(self_update, "_uv", lambda: None)

    with pytest.raises(UpdateError, match="uv was not found.*installer"):
        _prepare(folder, tmp_path)


def test_a_download_that_is_not_newer_after_all_is_no_update(published, tmp_path):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(HERE))

    assert _prepare(folder, tmp_path) is None


@pytest.mark.parametrize("broken", [b"<html>Blocked by the company</html>", b""])
def test_a_download_that_is_not_traductor_is_refused(published, tmp_path, broken):
    folder = _installed(tmp_path / "Traductor", _app(HERE))
    published(_app(LATER))
    (tmp_path / "published" / "main.zip").write_bytes(broken)

    with pytest.raises(UpdateError, match="not Traductor"):
        _prepare(folder, tmp_path)


def test_the_download_failing_is_told_in_plain_words(published, tmp_path):
    folder = _installed(tmp_path / "Traductor", _app(HERE))

    with pytest.raises(UpdateError, match="could not be downloaded"):
        _prepare(folder, tmp_path)


def test_sent_away_it_stops_at_once_even_while_something_runs(tmp_path):
    asked = threading.Event()
    threading.Timer(0.5, asked.set).start()
    started = time.monotonic()

    with pytest.raises(UpdateError):
        self_update._run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, dict(os.environ), asked.is_set)

    assert time.monotonic() - started < 5


# --- Handing over to the new version's own installer ------------------------------------------


def _new(tmp_path: Path) -> NewVersion:
    root = tmp_path / "workshop" / "tree" / "traductor-main"
    (root / "installer").mkdir(parents=True)
    return NewVersion(LATER, root, tmp_path / "workshop" / "traductor.zip")


def test_on_windows_its_installer_is_run_with_no_console(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(self_update.subprocess, "Popen", lambda command, **how: seen.update(command=command, **how))
    new = _new(tmp_path)

    self_update.hand_over(new, tmp_path / "Traductor", tmp_path / "update.log", platform="win32")

    command = seen["command"]
    assert Path(command[0]).is_absolute() and command[0].lower().endswith("powershell.exe")
    assert command[command.index("-File") + 1] == str(new.root / "installer" / "install.ps1")
    assert command[command.index("-InstallDir") + 1] == str(tmp_path / "Traductor")
    assert command[command.index("-Source") + 1] == str(new.download)
    assert command[-1] == "-Update"
    assert seen["creationflags"] & 0x08000000  # CREATE_NO_WINDOW
    assert seen["stdin"] == subprocess.DEVNULL


def test_on_a_mac_its_installer_outlives_the_app(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(self_update.subprocess, "Popen", lambda command, **how: seen.update(command=command, **how))
    monkeypatch.setenv("TRADUCTOR_APP", "1")
    new = _new(tmp_path)

    self_update.hand_over(new, tmp_path / "Traductor", tmp_path / "update.log", platform="darwin")

    assert seen["command"] == ["/bin/bash", str(new.root / "installer" / "install.sh")]
    assert seen["env"]["TRADUCTOR_DIR"] == str(tmp_path / "Traductor")
    assert seen["env"]["TRADUCTOR_SOURCE"] == str(new.download)
    assert seen["env"]["TRADUCTOR_UPDATE"] == "1"
    assert seen["start_new_session"] is True


def test_why_an_installer_failed_is_the_last_error_it_said(tmp_path):
    log = tmp_path / "update.log"
    log.write_text("[1/3] Reading...\nERROR: one\nERROR: The disk is full (año). Traductor is back.\nbye\n", encoding="utf-8")

    assert self_update.why_it_failed(log) == "The disk is full (año). Traductor is back."
    assert self_update.why_it_failed(tmp_path / "none.log") == ""


# --- What the user sees ------------------------------------------------------------------------


@pytest.fixture
def window(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from traductor.ui import update_window

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(self_update, "APP_VERSION", HERE)
    monkeypatch.setattr(update_window, "APP_VERSION", HERE)
    monkeypatch.setattr(update_window, "WORKSHOP", tmp_path / "workshop")
    monkeypatch.setattr(update_window, "LOG", tmp_path / "update.log")
    monkeypatch.setattr(update_window, "installed_folder", lambda: tmp_path / "Traductor")
    monkeypatch.setattr(update_window, "TICK_MS", 10)
    shown: list[object] = []
    monkeypatch.setattr(update_window.UpdateWindow, "showEvent", lambda self, _event: shown.append(self))

    def open_app(version: str | None, prepare=None, installer=None):
        monkeypatch.setattr(update_window, "prepare", prepare or (lambda *_: _new(tmp_path)))
        monkeypatch.setattr(update_window, "hand_over", lambda *_: installer)
        return update_window.update_before_opening(app, version), shown

    return open_app


class _Installer:
    """An installer that ends after a while, as told."""

    def __init__(self, code: int | None, looks: int = 3) -> None:
        self.code, self.looks = code, looks

    def poll(self) -> int | None:
        self.looks -= 1
        return None if self.looks > 0 else self.code


def test_with_nothing_newer_no_window_is_seen(window):
    outcome, shown = window(None)

    assert (outcome.ends_here, outcome.problem, shown) == (False, "", [])


def test_with_a_newer_one_it_takes_over(window):
    outcome, shown = window(LATER, installer=_Installer(0))

    assert outcome.ends_here and outcome.problem == ""
    assert len(shown) == 1
    assert not shown[0].isVisible()


def test_an_update_that_cannot_be_prepared_opens_this_version_and_says_why(window):
    def _broken(*_: object) -> None:
        raise UpdateError("The new version could not be downloaded (no route).")

    outcome, _ = window(LATER, prepare=_broken)

    assert not outcome.ends_here
    assert LATER in outcome.problem and HERE in outcome.problem
    assert "could not be downloaded (no route)" in outcome.problem


def test_what_nobody_foresaw_opens_this_version_too(window):
    def _broken(*_: object) -> None:
        raise PermissionError("the folder is read-only")

    outcome, _ = window(LATER, prepare=_broken)

    assert not outcome.ends_here and "the folder is read-only" in outcome.problem


def test_an_installer_that_fails_opens_this_version_and_says_why(window, tmp_path):
    (tmp_path / "update.log").write_text("ERROR: The disk is full.\n")

    outcome, _ = window(LATER, installer=_Installer(1))

    assert not outcome.ends_here and "The disk is full." in outcome.problem


def test_a_newer_version_that_was_not_there_after_all_opens_this_one_in_silence(window):
    outcome, _ = window(LATER, prepare=lambda *_: None)

    assert (outcome.ends_here, outcome.problem) == (False, "")


@pytest.mark.parametrize("how", ["the button", "closing the window"])
def test_not_now_opens_this_version_at_once(window, how):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from traductor.ui.update_window import UpdateWindow

    def _slow(_folder, _workshop, cancelled):
        until = time.monotonic() + 20
        while not cancelled() and time.monotonic() < until:
            time.sleep(0.01)
        raise UpdateError("sent away")

    def _send_away() -> None:
        shown = [widget for widget in QApplication.topLevelWidgets() if isinstance(widget, UpdateWindow)]
        view = next(widget for widget in shown if widget.isVisible())
        view.not_now.click() if how == "the button" else view.close()

    QTimer.singleShot(200, _send_away)
    started = time.monotonic()

    outcome, _ = window(LATER, prepare=_slow)

    assert (outcome.ends_here, outcome.problem) == (False, "")
    assert time.monotonic() - started < 3


def test_its_window_closed_while_installing_how_it_ends_still_counts(window, tmp_path):
    from PySide6.QtWidgets import QApplication

    from traductor.ui.update_window import UpdateWindow

    (tmp_path / "update.log").write_text("ERROR: The disk is full.\n")

    class _Closed(_Installer):
        def poll(self) -> int | None:
            for view in QApplication.topLevelWidgets():
                if isinstance(view, UpdateWindow):
                    view.close()
            return super().poll()

    outcome, _ = window(LATER, installer=_Closed(1))

    assert not outcome.ends_here and "The disk is full." in outcome.problem


def test_once_it_is_being_installed_it_cannot_be_sent_away(window):
    seen: list[bool] = []

    class _Watched(_Installer):
        def poll(self) -> int | None:
            from PySide6.QtWidgets import QApplication

            from traductor.ui.update_window import UpdateWindow

            seen.extend(w.not_now.isVisible() for w in QApplication.topLevelWidgets() if isinstance(w, UpdateWindow) and w.isVisible())
            return super().poll()

    window(LATER, installer=_Watched(0))

    assert seen and not any(seen)


# --- Opening Traductor ---------------------------------------------------------------------------


@pytest.fixture
def opening(monkeypatch):
    """Opens Traductor with everything around the update stood in for; gives what happened."""
    from unittest.mock import MagicMock

    from traductor import __main__ as entry
    from traductor.ui import application, tray_app, update_window

    happened: list[str] = []
    monkeypatch.setattr(os, "environ", dict(os.environ))  # what one Traductor leaves for the next ends with the test
    monkeypatch.setattr(sys, "platform", "win32")

    def open_it(arguments: list[str], installed: bool = True, outcome=update_window.Outcome(), under_way: bool = False):
        monkeypatch.setattr(entry, "another_under_way", lambda: under_way)
        for name in ("JsonConfigStore", "AudioRouteGuard", "create_os_audio_router"):
            monkeypatch.setattr(entry, name, MagicMock())
        monkeypatch.setattr(entry, "trust_the_computers_certificates", lambda: happened.append("trust") or True)
        monkeypatch.setattr(entry, "ensure_single_traductor_instance", lambda: happened.append("one"))
        monkeypatch.setattr(entry, "installed_folder", lambda: Path("here") if installed else None)
        monkeypatch.setattr(entry, "Search", lambda: happened.append("search") or MagicMock(result=lambda: LATER))
        monkeypatch.setattr(entry, "why_it_failed", lambda _log: "The disk is full.")
        qt = MagicMock()
        qt.exec.return_value = 5
        monkeypatch.setattr(application, "TraductorApplication", lambda _arguments: qt)
        monkeypatch.setattr(application, "listen_to_signals", MagicMock())
        controller = MagicMock()
        monkeypatch.setattr(
            tray_app,
            "TraductorTrayApp",
            lambda *_a, show_panel_on_start: happened.append("open" if show_panel_on_start else "open minimized") or controller,
        )
        monkeypatch.setattr(
            update_window, "update_before_opening", lambda _app, version: happened.append(f"update {version}") or outcome
        )
        return entry.main(arguments), happened, controller

    return open_it


def test_an_installed_traductor_looks_for_a_newer_one_while_it_opens(opening):
    code, happened, controller = opening([])

    assert code == 5
    assert happened == ["trust", "search", "one", f"update {LATER}", "open"]
    controller.tell_a_problem.assert_not_called()


def test_when_the_new_one_takes_over_this_one_does_not_open(opening):
    from traductor.ui.update_window import Outcome

    code, happened, _ = opening([], outcome=Outcome(ends_here=True))

    assert code == 0 and "open" not in happened


def test_why_there_was_no_update_is_shown_in_the_window_that_opens(opening):
    from traductor.ui.update_window import Outcome

    _, _, controller = opening([], outcome=Outcome(problem="no route"))

    controller.tell_a_problem.assert_called_once_with("no route")


def test_opened_again_by_an_update_that_failed_it_says_why_and_does_not_try_at_once(opening):
    _, happened, controller = opening(["--update-failed"])

    assert happened == ["trust", "one", "open"]
    assert "The disk is full." in controller.tell_a_problem.call_args[0][0]


def test_any_other_copy_opens_as_always(opening):
    _, happened, _ = opening([], installed=False)

    assert happened == ["trust", "one", "open"]


@pytest.mark.parametrize("how", [[], ["--update-failed"]])
def test_asked_to_open_minimized_the_one_that_follows_an_update_does_too(opening, how):
    from traductor.ui.update_window import Outcome

    opening(["--minimized"], outcome=Outcome(ends_here=True))
    _, happened, _ = opening(how)  # opened by the installer, which has what the first one was left with

    assert happened[-1] == "open minimized"


def test_on_a_mac_one_asked_to_open_minimized_is_not_updated_then(opening, monkeypatch):
    # There it is Traductor.app that opens the new version, and it always shows the window.
    monkeypatch.setattr(sys, "platform", "darwin")

    _, happened, _ = opening(["--minimized"])

    assert happened == ["trust", "one", "open minimized"]


def test_opened_again_while_it_is_being_updated_it_leaves_the_update_alone(opening):
    code, happened, _ = opening([], under_way=True)

    assert code == 0
    assert happened == ["trust"]  # closes nobody, looks for nothing: the new version is about to open


def test_the_version_the_installer_opens_does_open(opening, monkeypatch):
    monkeypatch.setenv("TRADUCTOR_UPDATE", "1")  # the installer waits for it, and has not ended yet

    _, happened, _ = opening([], under_way=True)

    assert happened[-1] == "open"


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows installer leaves this sign")
def test_an_installer_at_work_is_seen_only_while_it_is(monkeypatch):
    import ctypes

    name = f"Local\\TraductorUpdateTest{os.getpid()}"  # not the real one: another test may be holding it
    monkeypatch.setattr(self_update, "_UNDER_WAY", name)
    assert self_update.another_under_way() is False

    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateMutexW.restype = ctypes.c_void_p
    held = kernel.CreateMutexW(None, True, name)
    seen = self_update.another_under_way()
    kernel.CloseHandle(ctypes.c_void_p(held))

    assert seen is True
    assert self_update.another_under_way() is False
