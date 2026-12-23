# installer

Objective: someone with no tools on their machine (the user's son, on Windows; a Mac user) installs Traductor from its repository with one download, and updates it the same way.
Branch: `feat/installer` (from `main` at `5c669f2`) | Delivery: `ask-on-risk` (publish only when the user asks) | Test runner: `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider` (the macOS installer's tests also run on Windows with `TRADUCTOR_TEST_BASH` naming a shell).

## Specs

- **S1** (L1) "me gustaría que Tengo un instalador esto. Cuestión que yo vaya a la máquina. de mi hijo, por ejemplo, y él se la puede instalar Él tiene una Windows" On Windows one downloaded file, double-clicked, installs the app with nothing installed beforehand (no Git, no Python) and starts it. Checks: `tests/test_installer.py` (`windows`), a real install from the branch's archive into a folder of its own.
- **S2** (L1) "habría que armar un instalador para los usuarios tanto de Windows como Mac" On macOS the same, as one line pasted in Terminal (a downloaded `.command` is not executable, so a file to double-click is not offered: assumption, mine). Checks: `tests/test_installer.py` (`macos`), run on macOS by the CI.
- **S3** (L1) "Donde se descargue, no sé el repo. Y el instalador o el instalador instale directamente desde el" The installer takes the app from the repository (`main`, as a zip, so Git is not needed), and run again it brings the latest version, keeping the environment already built and the user's settings. Checks: `tests/test_installer.py`.
- **S4** (assumption, mine: an installer that deletes must not delete what is not its own) A folder that is not empty and is not an earlier install, a Git checkout, and a download that is not the app are left exactly as they are, with a message saying so. Checks: `tests/test_installer.py`.
- **S5** (assumption, mine) The README tells an end user how to install, how to update and the one step no installer can do (adding the extension to Chrome by hand).
- **S6** (L1) "Necesito hacer una branche para MAC E implementar la barra. Tal cual la de Windows Idéntica" The pill on macOS identical to Windows. NOT in this document: a feature of its own, opened once it is known what differs on a real Mac (L3).

## Tasks

- [x] **T1** (S1, S3, S4) | Route: inline | `installer/install.ps1` and the one file to download, `installer/Traductor-Setup-Windows.bat`. Evidence: L2, L4.
- [x] **T2** (S2, S3, S4) | Route: inline | `installer/install.sh`; scripts marked executable and their line endings fixed by `.gitattributes`. Evidence: L2, L4.
- [x] **T3** (S5) | Route: inline | README `Install`; the CI runs `tests/test_installer.py` on both systems. Risk: item 5 (installers, CI).
- [ ] **T4** (S1, S2, S3) | Route: inline | Published: the branch in `main` on GitHub, where the installers fetch from. The user's decision.

## Log

- **L1** (2026-12-23, user, verbatim): "Necesito hacer una branche para MAC E implementar la barra. Tal cual la de Windows Idéntica Hoy en día la estoy probando mismo. máquinas pero me gustaría que Tengo un instalador esto. Cuestión que yo vaya a la máquina. de mi hijo, por ejemplo, y él se la puede instalar Él tiene una Windows y habría que armar un instalador para los usuarios tanto de Windows como Mac. Donde se descargue, no sé el repo. Y el instalador o el instalador instale directamente desde el Se entiende"
- **L2** (2026-12-23, T1, T2). Checked first: the repository already has `install-windows.bat` and `install-macos.command`, but both work only inside a folder that already holds the app (they `cd` to their own folder and run `uv sync`), so the son would first have to get the folder; and `install-macos.command` is stored without its executable bit. So the new installers only do what was missing, fetch and place, and then run the setup the app already brings: download the zip of `main`, check it is the app (`pyproject.toml` naming `traductor`), stop a copy running from the folder, remove the earlier version except `.venv`, copy the new one, run `install-windows.bat` / `install-macos.command`. The Windows folder is `%LOCALAPPDATA%\Programs\Traductor` and NOT `%LOCALAPPDATA%\Traductor`: that one is where the app keeps `config.json` and its model cache (`user_config_dir("traductor")`), seen on this machine. RED seen: 10 tests failing (no installer yet).
- **L3** (2026-12-23, S6). What is known about the Mac without one: the pill is the Chrome extension, the same code on both systems; the app's macOS side has its own adapters (`macos_router.py`, `MacOsMediaTransport`) that were never run on a real Mac, and at least one thing is known to differ, the system's mute is not read there (`is_default_output_silenced()` answers unknown, so `Mudo` never shows). The CI's macOS job is the only Mac this work can reach, and on 2026-12-23 it was not given a machine. Asked the user how the Mac is reached.
