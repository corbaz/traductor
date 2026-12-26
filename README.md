# Traductor — Local Headset Live Audio Dubbing (EN ⇄ ES)

A consumer-friendly cross-platform toolbar application (**Windows** & **macOS**) that translates incoming YouTube, browser, or screen audio between **English ⇄ Spanish** directly into your headset while muting the original audio to your ears. Speech recognition and translation run on your machine; the voices are online neural voices, with local voices taking over when there is no connection.

## Key Capabilities

- **Spanish first on YouTube**: on every video the pill picks what you hear by itself: YouTube's own Spanish audio track when the video has one, our voices when it has none. See [On YouTube: the pill](#on-youtube-the-pill).
- **Dubbing both ways (`EN → ES` & `ES → EN`)**, plus Spanish over a Spanish video (`ES → ES`), with online neural voices (Microsoft, through `edge-tts`: `Jorge`, `Dalia`, `Alonso`, `Paloma`, `Tomás`, `Elena`, `Álvaro`, `Elvira`; in English `Andrew`, `Ava`, `Guy`, `Jenny`) and local Piper voices that take over without a connection.
- **A man's or a woman's voice after the speaker**: the app listens to the start of the video and picks a male or a female voice by itself; a voice you pick by hand is remembered for each language and gender.
- **Instant Pause, Resume & Timeline Seek (`< 40 ms`)**: Pressing Pause or scrubbing the YouTube timeline cuts dubbed audio immediately, resumes from the exact pause point, and jumps straight to any seeked scene.
- **On the video's own clock**: the `youtube_speed_bridge/` extension reports the video's position, speed and pauses to the app, so each sentence is spoken when it is said on screen. The video's speed is yours: it changes only when you ask for it, on the pill or in YouTube's menu, and our voice keeps up with it.
- **Simple 2-Tab UI + Built-in System Doctor**:
  - **Start**: Language direction, Output, Voice + Test button, YouTube Sync & On-Screen Subtitles switches, giant Start/Stop button, and printed build version (`v: yy.mmdd.hhmm`).
  - **Config & Doctor**: Real-time system readiness check (Headset, Silent Audio Driver, Browser Extension, Offline AI Cache) with 1-click fix buttons.
- **Automatic `yy.mmdd.hhmm` versioning, Buenos Aires time (UTC-3)**: `.githooks/pre-commit` stamps `src/traductor/_version.py` and `youtube_speed_bridge/manifest.json` on every commit (`scripts/bump_version.py`), and `.githooks/pre-push` tags every push `vYY.MMDD.HHMM`. The stamp is shown as `v: 26.1220.1345` on the pill, in the control panel and in the extension's popup.
- **Installers that fetch the app from this repository**: one file to double-click on Windows, one line in Terminal on macOS (see [Install](#install)). They set up Python 3.12 via `uv`, BlackHole 2ch on Mac, and `Traductor` on the Desktop (an app on macOS); run again, they update it.

## On YouTube: the pill

The browser extension in `youtube_speed_bridge/` (loaded unpacked; the **Config & Doctor** tab checks it) draws a small pill on every YouTube video. It reloads itself when the app is newer than it. A page that was open keeps one pill: the copy of the pill that was on it is taken away when the extension loads again.

**Where the pill is** — across the player's top edge, in the middle: half of it above the edge and half inside, also in cinema mode and when the window is made wider. It goes up with the player when the page is scrolled (and passes behind YouTube's top bar), stays inside the window when the player is narrower than it, and on a full screen, where nothing shows above the player, it sits inside at the top. Its lists (`voice ▾`, `Salida ▾`) open right under their own button. The `–` button at the right end (`Minimizar`) puts the pill away: a small square with a headset on it stays at the player's top right corner, a click on it brings the pill back, and the choice is kept for the next videos.

**How the video is laid out** — `Cine | Normal | Completa`, at the left of the `↺` button: YouTube's own cinema mode, its normal player and the full screen, switched with YouTube's own buttons (so its saved preference stays in step) and marked after whichever is on, also when YouTube's buttons are used. Every video opens in cinema mode; a layout chosen afterwards is kept for that video, and a video that opens on a full screen stays there.

**How fast the video plays** — `‹ 1.00x ›`, at the right of `Subtítulos`: each click on an arrow makes the video 0.25x slower or faster, from 0.25x to 2x. It is the player's own speed: the number follows YouTube's menu and its keys too, and is green away from 1.00x, where a double click on it takes the video back to 1.00x. Our voice goes with it at every speed, slower or faster, at its own pitch, so it stays with the subtitles; a change is taken in the middle of a sentence.

**Choosing a voice** — `Voz masculina | Voz femenina` and the voice's name only choose the voice: the video goes on as it is, and our dub starts when `Nuestra voz` is pressed. While our voice is the one heard, another voice changes the dub that is running.

**How wide the pill is** — never wider than its player. Beside the list of videos (`Normal`) the player is narrower than in `Cine`: the pill first drops the names of its groups (`Audio`, `Vol`; `Mudo` stays), then is made smaller as a whole, down to three quarters of its size at most. Where that is still too wide (half a screen, a small window) it goes without its version, and then without what YouTube's own player has buttons for (`Subtítulos`, the speed and `Cine | Normal | Completa`); only in the smallest windows is it made smaller still, so that its last button is always at hand. It takes everything back as soon as the player is wide again.

**What you hear** — `Original | Doblado | Nuestra voz`, chosen by itself on each video. `Original` is the video as it was uploaded, `Doblado` an audio track the video itself brings (off when it brings none), `Nuestra voz` our own dub. When the video brings several dubbed tracks the button reads `Doblado ▾` and opens their list, Spanish first, with a mark on the one heard; with one only it plays it at once. A track picked in YouTube's own settings menu, in any language, is `Doblado` too: the switch and the status line (`Doblado · Portugués (Brasil)`) follow it, and `Original` takes the video back to its own audio. So is a dubbed track the video is found playing with nobody having asked for it on the pill: YouTube keeps the viewer's last pick and starts the next videos (and the same one loaded again) with it, and the switch says `Doblado` from the start; `Original` takes the video back. The rule on each video:

1. **English video with a Spanish audio track**: YouTube's Spanish track is selected as the video loads, where the video is.
2. **English video without one**: our voices start by themselves from where the video is (from 0:00 on a video that has just begun), with a man's or a woman's voice after the speaker.
3. **Spanish video**: left as it is. The `Español | English` switch appears: `English` selects YouTube's English track when there is one, and `Nuestra voz` dubs it into English with our voices. With `Español`, `Nuestra voz` says the video again in Spanish with our voice and the real one silenced.

Music and live videos are left alone. A choice you make by hand stays for that video, and you can go from YouTube's track to our voices and back at any time.

**Voice** — `Voz masculina | Voz femenina` and a menu with every voice of that language. The ones marked `online` are Microsoft's free voices and need its service (each sentence is sent to it as text); the ones marked `offline` speak on this computer. While the service does not answer, one offline voice speaks for several online ones, so they sound the same: the pill says whose voice it is (`Nuestra voz · David`), the voice's name turns amber and its list says why.

**Subtitles** — always YouTube's own, in Spanish: the video's Spanish subtitles when it has them, YouTube's automatic translation when it does not. The `Subtítulos` switch only turns them on or off. When YouTube answers with nothing, as it does to a player that asks before it is ready, they are asked for again until they come. The app draws no subtitles of its own over a YouTube dub. While they are on, the extension shows them at the bottom of the video, in the middle, in lilac (`#C4B5FD`); this is a style on the page only, so the viewer's own YouTube subtitle settings are left as they are.

**Our voice says the subtitles** — dubbing into Spanish, `Nuestra voz` reads the same subtitles the screen shows, word for word: only what nobody says (`[Música]`, `♪`, `>>`) is left out. The lines are put together into whole sentences, each one spoken when its first word is said, so a sentence can begin a moment before its last line is on the screen. Nothing has to be transcribed or translated then. YouTube is given up to 9 seconds to load them (it usually takes 2 or 3). A video without subtitles in Spanish, or with `Subtítulos` off since it was opened, is dubbed from the app's own reading of its sound and its own translation; if subtitles appear later, our voice goes on with them from the next sentence.

**Advertisements** — an advertisement is not the video: it is left to play, our voice is silent over it, and the dub goes on where the video was (`Esperando el anuncio...` when it comes before the video).

**The video's own sound during our dub** — the extension mutes the video's tab (as the tab's own speaker button does), so nothing of the video reaches any sound device, and gives the sound back when our dub ends; a tab you muted yourself stays muted. The system's default output is not touched. Only when the app has to listen to the video's sound (no audio track to read, no captions) is that sound sent to the silent device, as before; another program that replays that device would then be heard.

**The video's own sound when nothing is dubbed** — with no dub and no listening running, the app never leaves the system's default output on the silent virtual cable (a video gone back to its own sound would not be heard): it gives the default back to the output chosen for our voice. The pill says what is heard (`Original`, `Doblado · Español` or `Nuestra voz`), also once our voice has been stopped. **How loud our voice is** — as loud as the video's own volume bar says, and silent when that bar is muted: the tab is muted while our voice replaces the video's sound, so the bar (and the keyboard's volume keys on the player) turns our voice up and down instead, also in the middle of a sentence. The pill has the same volume on a bar of its own (`Vol`): moving it sets the player's volume (and un-mutes a muted player), and it follows the player's bar when that one is moved. **When Windows itself is silenced** (its speaker muted, or its volume at nothing) the pill says so instead of showing a volume nobody hears: the bar stands at nothing and its name reads `Mudo`, in red. Moving the bar, or a click on `Mudo`, takes Windows' mute off (its volume is left as it was, unless it was at nothing); the app reads Windows every 1.5 s, so a mute set or lifted in Windows shows on the pill too. On macOS the system's mute is not read.

**Where the sound comes out** — any sound output the machine has enabled (headset, TV, speakers; virtual cables are left out). It is chosen with the pill's `Salida ▾` button, in the window's `Output` list or in the tray menu's `Audio Output`: the three are the same choice, it is saved, and a dub that is running moves to the new output at once, in the middle of a sentence too. An output chosen by hand also becomes the system's default output, because the browser plays a video's own sound (`Original YouTube`, `YouTube`) there: everything of the video is heard on the output chosen (picking again the output already shown sets it once more). A headset that connects while the app is open is chosen by itself, within a few seconds, and becomes the system's default output as well (during a dub, once it ends); a TV or a monitor that is turned on does not take its place. Starting the app changes nothing in the system: if the system already plays on a headset, that is the output chosen.

**Two tabs** — the app follows the tab you last acted in (its pill, play, a seek) while it stays in front and our dub runs for it; another tab that merely plays does not take the dub away. Of two windows that each play a video and where nothing was clicked, the app follows the one in use and stays with it.

**Version** — the build stamp (`v: yy.mmdd.hhmm`, Buenos Aires time) is at the right end of the pill.

**How soon our voice starts** — the video is held only until the sentences that begin in its next 5 seconds are ready (on the machine it was measured on, about 6 s when our voice reads the subtitles and about 7 s when the app reads the sound itself); the ones after them are prepared while those are heard, and a sentence that is late makes the video wait for it (`Leyendo lo que sigue...`). To get there, the app loads its reader, translator and voice when it opens (only what is already on the machine: nothing is downloaded then), and fetches the audio track of a video our voices can dub as soon as the tab shows it. Those tracks are kept in the app's cache folder (`yt_audio`), held under 400 MB: the ones used longest ago go first. While the video stands still for our voice, a turning ring in the middle of it says that the app is at work; it carries no words (the pill's line says what is being done: `Leyendo los subtítulos...`, `Descargando el audio...`, `Leyendo el comienzo...`, `Preparando la voz...`) and it goes as soon as the video plays. Without subtitles to read, the video's audio is read in windows of 22 to 28 seconds: the sentence a window's end cuts is left for the next reading, which begins where the last whole sentence ends, so no sentence is said twice where two readings meet.

**Play, pause, stop** — the first button is YouTube's own play/pause (either one moves the other); `■` ends our dub and leaves the video playing as it was; `↺` starts the video again.

## Architecture

Structured with **Hexagonal Architecture (Ports & Adapters)** under `src/traductor/`:

- `domain/`: Pure entities (`HeadsetProfile`, `CaptureSink`, `AppConfig`, `RecoveryState`) and `Protocol` ports.
- `application/`: Headset endpoint matcher, crash-safe `AudioRouteGuard`, streaming `VadPhraseSegmenter`, `LocalModelManager`, and `LiveTranslationOrchestrator`.
- `adapters/audio/`: Native Windows `IPolicyConfig` COM + `PyAudioWPatch` WASAPI Loopback, macOS `CoreAudio` (`ctypes`), PortAudio streams, and `soxr` polyphase resampling.
- `adapters/ml/`: Local `ONNX Runtime` and `CTranslate2` INT8 engines.
- `ui/`: `PySide6` System Tray / Menu Bar controller and compact Control Panel.

## Install

Nothing has to be installed beforehand (no Git, no Python): the installer downloads the app from this repository into its own folder, builds its Python environment, puts `Traductor` on the Desktop (a shortcut on Windows, a link to the app on macOS) and starts it. The first run takes a few minutes and needs the Internet. **Running the installer again updates the app** to the repository's latest version and keeps the environment and your settings; a Traductor that is open is closed first, and the new one opens.

**Windows**

1. Download [`Traductor-Setup-Windows.bat`](https://github.com/corbaz/traductor/raw/main/installer/Traductor-Setup-Windows.bat) (right click, *Save link as*).
2. Double-click it. Windows may say it protected your PC, since the file is not signed: *More info*, then *Run anyway*.

The app is installed in `%LOCALAPPDATA%\Programs\Traductor` (its settings live apart, in `%LOCALAPPDATA%\traductor`, and are never touched).

**macOS**

Open Terminal and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/corbaz/traductor/main/installer/install.sh | bash
```

The app is installed in `~/Traductor` (its settings live apart, in `~/Library/Application Support/traductor`). With Homebrew present, BlackHole 2ch (the silent audio bridge) is installed too.

From then on it opens like any other app, with no Terminal: from the Apps menu, by a double click on `Traductor` on the Desktop, or with Command + Space and its name. The app itself is `Traductor.app` in the Applications folder (in `~/Applications` for an account that may not write there); drag it to the Dock to keep it there. While Traductor is open its icon is in the Dock: a click on it shows the window, and *Quit* closes Traductor. Closing the window only hides it. The first time, macOS may ask to let Traductor control the browser or use the microphone: the first is how it pauses and resumes the video, the second how it hears the computer's sound when it translates live. If it fails it says why; the whole record is in `~/Library/Logs/Traductor.log`, and that of the time before in `Traductor.previous.log`.

**The browser extension, once per browser** — Chrome only lets an extension outside its store be added by hand. In the app's window click **Connect Browser** and follow its two steps: open `chrome://extensions`, turn on *Developer mode*, and drag in the `youtube_speed_bridge` folder the app shows. After that the extension updates itself whenever the app does.

**Updating** — opening Traductor is enough. When there is a newer version a small window says so, the new one is put in place and opened, and the browser extension and the YouTube pages that were open go on with it: nothing to press, nothing to refresh. It takes a few seconds, more when a version needs new libraries. *Not now* opens the version you have; the next time it is offered again. With no Internet it opens as always.

The new version is tried on your computer before it replaces yours. If anything fails yours is put back, opens, and says why; the whole record is in `update.log`, in `%LOCALAPPDATA%\traductor\Cache` on Windows and in `~/Library/Caches/traductor` on macOS. A version older than 26.1226.1100 does not know how to do this: run the installer once more, on Windows the same file, on macOS the same line in Terminal. A Git checkout is never updated by itself.

**On a company's network** — the offline models (the reader, the translator and the voices) are downloaded from Hugging Face the first time they are needed. A web filter such as Zscaler may refuse it, and then Traductor says so by its name. Whoever manages that computer or its network can allow `huggingface.co` and `*.hf.co`. Until then YouTube's own sound and its Spanish track work as always, from the pill; our voices and the live translation need the models. Such a network may also sign every connection with the company's own certificate: Traductor accepts the certificates the computer trusts, as the browser does, and no others.

**What the installer will not touch** — a folder that is not empty and was not made by this installer (a copy of the app unzipped by hand included), and a Git checkout of this repository (there, run `install-windows.bat` or `install-macos.command` inside it). A download that is not the app changes nothing. An update that fails (a file in use, a full disk, no Internet) puts back the version that was there; one cut short by closing its window is put right by running the installer again. An update replaces everything in the install folder except the Python environment, so keep nothing of your own in it.

## Quick Start (from a checkout)

### Prerequisites

- [`uv`](https://docs.astral.sh/uv/) (automatically uses **Python 3.12** via `.python-version`).
- Recommended silent virtual audio bridge for universal muting on single-device machines:
  - **Windows**: Click **Install Virtual Cable** inside the Control Panel (installs official **VB-Cable**), or use any silent secondary WASAPI output endpoint.
  - **macOS**: Click **Install Virtual Cable** or run `brew install --cask blackhole-2ch`.

### Run the Toolbar Application

```bash
uv sync --python 3.12
uv run traductor
```

Or launch directly via:
- **Windows**: Double-click `traductor-windows.bat` (starts without keeping a console window open).
- **macOS**: Double-click `traductor-macos.command` (keeps a Terminal window open), or run `bash installer/make-macos-app.sh .` once to get `Traductor.app`.

### CLI Diagnostics & Preloading

```bash
# Inspect detected headsets (speakers + microphone) and silent capture bridges
uv run traductor --doctor

# Pre-download and warm up the ~1.2 GB of local INT8/ONNX models
uv run traductor --preload-models

# Start directly minimized in the Windows System Tray / macOS Menu Bar
uv run traductor --minimized
```

### Run Automated Tests

```bash
uv run pytest -v
```
