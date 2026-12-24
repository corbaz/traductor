# mac-pill

Objective: the pill and the app on macOS behave as on Windows; what differs is corrected as the user sees it on a real Mac.
Branch: `feat/mac-pill` (from `main` at `d77591f`) | Delivery: `ask-on-risk` (publish only when the user asks) | Test runner: `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider`.

## Specs

- **S1** (L1) "Necesito hacer una branche para MAC E implementar la barra. Tal cual la de Windows Idéntica" The pill on macOS is the one of Windows, except where the system itself gets in its way.
- **S2** (L2) "en mac en pantalla completa la barra que atra de los icono de la barra de mac top" On a full screen on a Mac the pill is not behind the system's menu bar; on Windows it stays where it was. Checks: `tests/test_audio_choice.py` (`on_a_mac*`), the user's Mac.
- **S3** (L3) "El chat de esta emisión en directo está inhabilitado modo normal que lo oculte normal cine" The box with that notice is hidden in the normal view and in cinema mode, in any language; a stream whose chat works keeps it (assumption, mine). Checks: `tests/test_audio_choice.py` (`the_box_of_a_stream_without_chat_is_hidden`), a real page.
- **S4** (L5) "los auriculares deberian estra por default cuando hay uno" A headset that connects while the app is open is listed, chosen and made the system's default output, on macOS as on Windows; a screen that connects does not take its place (assumption, mine); an output chosen by hand stays until another headset connects (assumption, mine). Checks: `tests/test_headset_connected.py`, `tests/test_headset_matcher.py`, the user's Mac.

## Tasks

- [x] **T1** (S2) | Route: inline | `HUD_INSIDE_TOP` in `youtube_speed_bridge/content.js`. Evidence: L2.
- [x] **T2** (S3) | Route: inline | a rule in the extension's style. Evidence: L3.
- [ ] **T3** (S1) | Route: inline | the user compares the pill on the Mac; `Nuestra voz` cannot be tried on that machine (L4).
- [x] **T4** (S4) | Route: inline | `get_os_hotplug_fingerprint` on macOS, `is_headset`, `refresh_devices`. Evidence: L5. Not seen on a Mac yet.

## Log

- **L1** (2026-12-23, user, verbatim): in `odd/tasks/installer.md`, L1 and S6 there.
- **L2** (2026-12-23, user, verbatim): "en mac en pantalla completa la barra que atra de los icono de la barra de mac top". The pill sat 12 px below the top of a full screen, where macOS brings its menu bar down over the page. On a Mac it now sits at 48 px (the menu bar is taken as at most 39 px, on a screen with a notch: not measured on the user's). RED then GREEN. Not seen on a Mac yet; if Chrome also shows a title bar there, 48 is not enough.
- **L3** (2026-12-23, user, verbatim): "El chat de esta emisión en directo está inhabilitado modo normal que lo oculte normal cine". Looked at on real streams, in Chrome on Windows. The box is `ytd-live-chat-frame` with a `ytd-message-renderer` inside. YouTube hides it by itself in that browser (`hide-chat-frame`), so it was brought back by taking that attribute off. Going from a stream without chat to one with chat without loading the page, the old notice stays inside the working chat, put out with an inline `display: none`: a rule that only looked for the notice hid that chat, seen on the page. With the rule kept: hidden in both views, working chat on show (402x909).
- **L4** (2026-12-23). The models cannot be downloaded on the user's Mac: Zscaler, a company's web filter, answers 403 for `huggingface.co`. The user asked whether the models already on Windows could go in the repository ("en windows ya tengo para bajados no se puede poner en el repo"): not done, it would be a way around that filter.
- **L5** (2026-12-24, user, verbatim): "yo habilite un auricula Minoso y refreque la pag del video y no estaban por salida el minoso ques por donde tendria que haber salido ya que elos auriculares deberian estra por default cuando hay uno". A MINISO X15PRO; Windows last had it connected on 2026-11-26, so this was taken to be the Mac. Cause: the app looks for new devices every 2.5 s by a fingerprint of the system's list, and outside Windows that fingerprint was always empty, which reads as "nothing changed"; reloading the page asks the app for the same old list. Now macOS's fingerprint is CoreAudio's own list of devices. A headset that connects also becomes the system's default output (the README said that plugging a device in changed nothing in the system). When the app starts, the output is the system's own if that is a headset. RED (12 failed) then GREEN; whole suite 757 passed, 11 skipped, on Windows. Known limit: a headset that connects during a dub is taken when the dub ends.
