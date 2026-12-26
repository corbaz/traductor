# auto-update

Objective: opening Traductor brings it, and its browser extension, up to date; the user does nothing.
Branch: `feat/auto-update` (from `main` at `6b05240`) | Delivery: fast-forward `main` and push once it passes on Windows (the user's standing instruction) | Test runner: `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider` (the macOS installer's tests also on Windows, with `TRADUCTOR_TEST_BASH` naming a bash)

## Specs

- **S1** (L1) "si abre la app actualiza la app si hay nueva" Opening an installed Traductor looks for a newer version. With one, a small window says so, the new version is put in place and opened by itself. With none, or with no Internet, it opens as always, no later than a few seconds.
- **S2** (L1) "y actualiza la extension tambien luego recarga y listo" The extension takes the new version by itself, and the YouTube pages that were open go on with it: no `chrome://extensions`, no refreshing by hand.
- **S3** (L1) "sencillo ui/ux para user facilicimo" Nothing to answer and no console window. The window can be sent away ("Not now"), which opens the version that is there.
- **S4** (assumption, mine) An update that fails leaves the version that was there, working, and says why; a new version that cannot even start is never put in place.
- **S5** (assumption, mine, as in `installer.md` S4) A Git checkout, or a copy the installer did not make, is never updated by itself.

## Tasks

- [x] **T1** (S1, S4) | Route: inline | The installers put the earlier version back when they fail, and have a way to be run by the app: `installer/`, `install-windows.bat`, `install-macos.command`. Commit `e3271b1`. Risk: item 5.
- [x] **T2** (S1, S3, S4, S5) | Route: inline | The app: looking for the version, preparing and trying it, the window, handing over. Risk: item 5.
- [x] **T3** (S2) | Route: inline | The extension: reloads once for each version, and its page scripts take over from earlier ones.
- [ ] **T4** (S1 to S5) | Route: inline | A real update on Windows from an installed copy, README, CI, publication.

## Log

- **L1** (2026-12-26, user, verbatim, to "¿quieres que agregue un botón en la app que avise cuando hay versión nueva y la actualice, así no tienes que usar Terminal?"): "Sí, todo automático en las nuevas versiones. el user debe tener facilitado todo si abre la app actualiza la app si hay nueva y actualiza la extension tambien luego recarga y listo sencillo ui/ux para user facilicimo"
- **L2** (2026-12-26). Found first. The installers already do the work (download, replace, `uv sync`, open), so the app runs the new version's own installer rather than a second road. An ordinary update is a 0.7 MB download. Windows keeps the files of a running environment locked, so there the app has to be closed for the last step; on macOS it does not. The extension already reloads itself when the app says it is newer, but one loaded from another folder never becomes newer and would reload without end.
- **L3** (2026-12-26, T1; RED 9 failed, then `tests/test_installer.py` 36 passed on Windows, the macOS installer's run by Git's bash). The version that was there is moved aside, not removed, and comes back if a file is in use, the copy fails or the setup fails. Seen while doing it: the window kept the installer from ending, and an error nobody foresaw was not said; both corrected and tested.
- **L4** (2026-12-26, T2, T3; real updates on this PC: a copy installed apart, on port 18999, with its own Desktop and settings). Opened, it found the new version, tried it, and opened it 12 to 15 s later with a window on screen all along; one whose setup fails was put back, opened and said why. In a real Chromium with a YouTube video open and the earlier extension, the pill was the new version's half a second after the app opened, in the same page, never refreshed. The same extension added from another folder reloaded once, and stayed.
- **L5** (2026-12-26, user, verbatim, while it was being tried): "esta tardando un momnton que esta pasando".
- **L6** (2026-12-26, independent verifier on `37a6cb6`: S4 failed, the rest passed, nothing run on a Mac; native review of `6b05240..770aa10`, lenses risk, resilience and reliability: one correction, `--minimized` lost in an update, made in `770aa10`; approved). Corrected in the commit that brings this line, each with its test seen failing first: an update that fails also puts the earlier libraries back; one cut short (the computer turned off) is recognised by the next, which starts from the whole version; the new files are copied beside the earlier ones and take their place by a change of names; on Windows a new version that ends as it opens gives way to the earlier one, and Traductor opened again meanwhile leaves the update alone; without uv, new libraries are not put in place untried; the update window closed while installing no longer leaves nobody watching; the extension tries the next version although its script has not ended. Real updates again on this PC: opened twice, and one that breaks as it opens.
- **L7** Known limits: the new version comes from the tip of `main`, as with the installer run by hand, so whoever can push there reaches every installed copy; an update cut short in the instant the names change, or while the libraries are being replaced, needs the installer run once more; and none of it has been run on a real Mac.
- **L8** (2026-12-26, native review of `770aa10..b3b6668`, lenses resilience and reliability: approved; verifier's recheck: libraries and untried versions fixed, one instant left). Corrected in the commit that brings this line, tests seen failing first: the earlier version is thrown away under another name (`.discarded`), so that what is left of it after a cut is never taken for a whole version; on Windows, libraries that cannot be put back are said; the test of the installer's sign no longer depends on what else is running.
