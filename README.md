# Traductor — Local Headset Live Audio Dubbing (EN ⇄ ES)

A consumer-friendly, **100% local/offline** cross-platform toolbar application (**Windows** & **macOS**) that translates incoming YouTube, browser, or screen audio between **English ⇄ Spanish** directly into your headset while muting the original audio to your ears.

## Key Capabilities

- **Bidirectional Dubbing (`EN → ES` & `ES → EN`)**: Flip translation direction in one click with human-named offline neural voices in both **Spanish** (`David`, `Daniela HD`, `Claudia HD`, `Pedro`, `Natalia`) and **English** (`Ryan HD`, `Lessac HD`, `Amy`, `Joe`, `Alba`).
- **Instant Pause, Resume & Timeline Seek (`< 40 ms`)**: Pressing Pause or scrubbing the YouTube timeline cuts dubbed audio immediately, resumes from the exact pause point, and jumps straight to any seeked scene.
- **Dynamic ~90% Video Speed Bridge**: Coordinates YouTube HTML5 playback inside an imperceptible `86%–100%` band via the local `youtube_speed_bridge/` extension so voices speak calmly and naturally without drifting.
- **Simple 2-Tab UI + Built-in System Doctor**:
  - **Start**: Language direction, Headset, Voice + Test button, YouTube Sync & On-Screen Subtitles switches, giant Start/Stop button, and printed build version (`version: yyyy.mmdd.hhss`).
  - **Config & Doctor**: Real-time system readiness check (Headset, Silent Audio Driver, Browser Extension, Offline AI Cache) with 1-click fix buttons.
- **Automatic `yyyy.mmdd.hhss` Versioning**: Tracked `.githooks/pre-commit` and `.githooks/pre-push` automatically stamp `src/traductor/_version.py` and `youtube_speed_bridge/manifest.json` on every commit and push.
- **One-Click Installers**: Double-click `install-windows.bat` on Windows or `install-macos.command` on macOS (sets up Python 3.12 via `uv`, BlackHole 2ch on Mac, and creates a Desktop launcher).

## Architecture

Structured with **Hexagonal Architecture (Ports & Adapters)** under `src/traductor/`:

- `domain/`: Pure entities (`HeadsetProfile`, `CaptureSink`, `AppConfig`, `RecoveryState`) and `Protocol` ports.
- `application/`: Headset endpoint matcher, crash-safe `AudioRouteGuard`, streaming `VadPhraseSegmenter`, `LocalModelManager`, and `LiveTranslationOrchestrator`.
- `adapters/audio/`: Native Windows `IPolicyConfig` COM + `PyAudioWPatch` WASAPI Loopback, macOS `CoreAudio` (`ctypes`), PortAudio streams, and `soxr` polyphase resampling.
- `adapters/ml/`: Local `ONNX Runtime` and `CTranslate2` INT8 engines.
- `ui/`: `PySide6` System Tray / Menu Bar controller and compact Control Panel.

## Quick Start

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
- **macOS**: Double-click `traductor-macos.command`.

### CLI Diagnostics & Preloading

```bash
# Inspect detected headsets (speakers + microphone) and silent capture bridges
uv run traductor --doctor

# Pre-download and warm up all ~220 MB of local INT8/ONNX models
uv run traductor --preload-models

# Start directly minimized in the Windows System Tray / macOS Menu Bar
uv run traductor --minimized
```

### Run Automated Tests

```bash
uv run pytest -v
```
