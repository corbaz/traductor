"""CLI and GUI entry point for Traductor."""

from __future__ import annotations

import argparse
import os
import sys

from traductor.adapters.audio.device_catalog import SystemAudioDeviceCatalog
from traductor.adapters.audio.router_factory import create_os_audio_router
from traductor.adapters.network_trust import trust_the_computers_certificates
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.headset_matcher import (
    discover_capture_sinks,
    match_headset_profiles,
)
from traductor.application.model_manager import LocalModelManager
from traductor.application.self_update import Search, another_under_way, installed_folder, why_it_failed
from traductor.application.single_instance import ensure_single_traductor_instance


def _run_doctor() -> int:
    catalog = SystemAudioDeviceCatalog()
    router = create_os_audio_router()
    endpoints = catalog.list_endpoints()
    profiles = match_headset_profiles(endpoints)

    print("=== Traductor Local Audio Diagnostics ===")
    print(f"Platform: {sys.platform}")
    print(f"Auto OS Default Output Switching Supported: {router.supports_auto_routing()}")
    print(f"Current OS Default Output: {router.get_default_output_device_name() or 'Unknown'}")
    print("\nDetected Headset Profiles (Output + Microphone):")
    for idx, p in enumerate(profiles, start=1):
        mic_info = p.mic_device_name or "None (Output only)"
        print(f"  {idx}. {p.display_name}")
        print(f"     - Speakers:   {p.output_device_name} ({p.output_device_id})")
        print(f"     - Microphone: {mic_info} ({p.mic_device_id})")

    excluded_id = profiles[0].output_device_id if profiles else None
    excluded_name = profiles[0].output_device_name if profiles else None
    sinks = discover_capture_sinks(
        endpoints,
        excluded_output_id=excluded_id,
        excluded_output_name=excluded_name,
    )
    print("\nDetected Silent Capture Bridges:")
    if not sinks:
        print("  (None detected — install VB-Cable on Windows or BlackHole 2ch on macOS)")
    for idx, s in enumerate(sinks, start=1):
        print(f"  {idx}. {s.display_label}")
        print(f"     - Sink Output:   {s.sink_output_name} ({s.sink_output_id})")
        print(f"     - Capture Input: {s.capture_input_name} ({s.capture_input_id})")
    return 0


def _run_preload_models(
    whisper_model: str,
    spanish_voice: str,
) -> int:
    manager = LocalModelManager()
    print(f"Cache directory: {manager.cache_root}")
    manager.ensure_all_loaded(
        whisper_model=whisper_model,
        spanish_voice=spanish_voice,
        on_progress=lambda msg: print(f"[models] {msg}", flush=True),
    )
    print("[models] All local speech translation models are cached and verified.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="traductor",
        description="100% local system tray / menu bar live English-to-Spanish headset translator.",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Inspect detected headsets (speakers + mic), silent capture bridges, and OS routing.",
    )
    parser.add_argument(
        "--preload-models",
        action="store_true",
        help="Download and verify all 100%% local INT8/ONNX models before launching GUI.",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start minimized directly in the Windows System Tray / macOS Menu Bar.",
    )
    parser.add_argument(
        "--whisper-model",
        default="small.en",
        help="Local faster-whisper INT8 model name (default: small.en).",
    )
    parser.add_argument(
        "--spanish-voice",
        default="es_ES-davefx-medium",
        help="Local Piper TTS Spanish voice ID (default: es_ES-davefx-medium).",
    )
    # Said by the installer when it opens this version again (see installer/install.ps1).
    parser.add_argument("--update-failed", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not trust_the_computers_certificates():
        print(
            "[network] This computer's own certificates cannot be used: on a network that inspects"
            " connections the online voices and the captions may not be reached.",
            file=sys.stderr,
        )

    # The one the installer itself opens is told so in its environment.
    opened_by_hand = os.environ.get("TRADUCTOR_UPDATE") != "1"
    if opened_by_hand and installed_folder() is not None and another_under_way():
        return 0  # the new version is about to open by itself

    # Left for the version an update opens after this one: the installer hands down the environment.
    minimized = args.minimized or os.environ.get("TRADUCTOR_MINIMIZED") == "1"
    if minimized:
        os.environ["TRADUCTOR_MINIMIZED"] = "1"

    search = None
    if not args.doctor and not args.preload_models:
        # On macOS it is Traductor.app that opens the new version, and it always shows the window.
        would_show = minimized and sys.platform == "darwin"
        if installed_folder() is not None and not args.update_failed and not would_show:
            search = Search()  # meanwhile Traductor goes on opening
        # Shut down any older running Traductor tray instances so port 18765 & audio routing stay clean
        ensure_single_traductor_instance()

    # Always check crash recovery first
    store = JsonConfigStore()
    guard = AudioRouteGuard(router=create_os_audio_router(), config_store=store)
    guard.recover_if_needed()

    if args.doctor:
        return _run_doctor()

    if args.preload_models:
        return _run_preload_models(
            args.whisper_model,
            args.spanish_voice,
        )

    if sys.platform == "win32":
        # Give Windows Taskbar our own explicit AppUserModelID so it displays our graphic YT icon
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "Traductor.LiveDubbing.App"
            )
        except Exception:
            pass

    from traductor.ui.application import TraductorApplication, listen_to_signals
    from traductor.ui.icons import build_app_icon
    from traductor.ui.macos_dock import leave_the_dock_to_the_app
    from traductor.ui.tray_app import TraductorTrayApp
    from traductor.ui.update_window import LOG, could_not_update, update_before_opening

    with leave_the_dock_to_the_app():
        qt_app = TraductorApplication(sys.argv)
    qt_app.setApplicationName("Traductor")
    qt_app.setWindowIcon(build_app_icon())
    problem = could_not_update(why_it_failed(LOG)) if args.update_failed else ""
    if search is not None:
        update = update_before_opening(qt_app, search.result())
        if update.ends_here:
            return 0
        problem = update.problem
    controller = TraductorTrayApp(qt_app, show_panel_on_start=not minimized)
    qt_app.when_asked_to_quit(controller.close_everything)
    if problem:
        controller.tell_a_problem(problem)
    _listening = listen_to_signals(quit=controller.quit_application, show=controller.show_control_panel)
    return int(qt_app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
