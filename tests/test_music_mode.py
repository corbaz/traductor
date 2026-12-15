import os
import threading
from pathlib import Path

import numpy as np

from traductor.adapters.ml.whisper_asr import clean_music_transcript
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.session_orchestrator import LiveTranslationOrchestrator
from traductor.application.vad_segmenter import VadPhraseSegmenter
from traductor.domain.models import AppConfig, CaptureSink, HeadsetProfile


class MusicSuppressingVad:
    """Simulates Silero VAD returning near-zero speech prob when instruments play over vocals."""

    def reset(self) -> None:
        pass

    def speech_probability(self, frame_16k: np.ndarray) -> float:
        del frame_16k
        return 0.02


def test_vad_segmenter_blocks_music_by_default_but_emits_windows_in_music_mode() -> None:
    vad = MusicSuppressingVad()
    song_frame = np.full(512, 0.12, dtype=np.float32)  # Active musical energy (RMS = 0.12)

    # Default spoken mode: Silero returns 0.02 -> 0 phrases emitted
    spoken_seg = VadPhraseSegmenter(vad=vad, music_mode=False)
    spoken_emitted: list[np.ndarray] = []
    for _ in range(130):
        spoken_emitted.extend(spoken_seg.push_samples(song_frame))
    assert spoken_emitted == []

    # Music mode enabled: bypasses Silero 0.02 block using acoustic RMS and emits ~3.8s window
    music_seg = VadPhraseSegmenter(vad=vad, music_mode=True, music_window_seconds=2.0)
    music_emitted: list[np.ndarray] = []
    for _ in range(80):  # 80 * 32ms = 2.56s > 2.0s window
        music_emitted.extend(music_seg.push_samples(song_frame))
    assert len(music_emitted) == 1
    assert music_emitted[0].shape[0] >= int(1.5 * 16000)

    # Silent pause in music mode must NOT emit empty noise
    silent_seg = VadPhraseSegmenter(vad=vad, music_mode=True, music_window_seconds=2.0)
    silent_frame = np.zeros(512, dtype=np.float32)
    silent_emitted: list[np.ndarray] = []
    for _ in range(80):
        silent_emitted.extend(silent_seg.push_samples(silent_frame))
    assert silent_emitted == []


def test_clean_music_transcript_strips_music_tags_notes_and_prompt_echo() -> None:
    assert clean_music_transcript("♪ We are the champions, my friends ♫") == (
        "We are the champions, my friends"
    )
    assert clean_music_transcript("[Music] Hold on to that feeling (Music)") == (
        "Hold on to that feeling"
    )
    assert clean_music_transcript("[Music] ♪ ♫ (Instrumental)") == ""
    assert clean_music_transcript("English song lyrics:") == ""


def test_config_store_persists_music_mode_and_defaults_false(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    assert store.load_config().music_mode is False

    store.save_config(AppConfig(selected_profile_id="g432", music_mode=True))
    assert store.load_config().music_mode is True


def test_orchestrator_toggles_music_mode_live_and_forwards_to_asr(tmp_path: Path) -> None:
    from tests.test_session_orchestrator import (
        FakeCaptureStream,
        FakeMt,
        FakePlaybackStream,
        FakeRouter,
        FakeTts,
    )

    seen_music_flags: list[bool] = []
    done = threading.Event()

    class RecordingAsr:
        def transcribe_english(self, audio_16k: np.ndarray, music_mode: bool = False) -> str:
            assert audio_16k.shape[0] > 0
            seen_music_flags.append(music_mode)
            done.set()
            return "Walking on sunshine, feeling good."

    store = JsonConfigStore(config_dir=tmp_path)
    guard = AudioRouteGuard(router=FakeRouter(), config_store=store)
    capture = FakeCaptureStream()
    playback = FakePlaybackStream()

    orchestrator = LiveTranslationOrchestrator(
        route_guard=guard,
        capture_stream=capture,
        playback_stream=playback,
        vad_factory=MusicSuppressingVad,
        asr_provider=RecordingAsr,
        mt_provider=FakeMt,
        tts_provider=FakeTts,
    )

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432 Gaming Headset",
        output_device_id="sd:11",
        output_device_name="Altavoces (G432 Gaming Headset)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:10",
        sink_output_name="Beyond TV",
        capture_input_id="wpatch:13",
        capture_input_name="Beyond TV [Loopback]",
        mode="wasapi_loopback",
        system_sink_output_id="sys-tv",
    )

    # Start in spoken mode, then flip switch to Music Mode LIVE while active!
    orchestrator.start(headset=headset, sink=sink, music_mode=False)
    orchestrator.set_music_mode(True)

    # Feed 3.9s of music frames (where Silero VAD outputs 0.02!) followed by pause
    for _ in range(130):
        capture.emit(np.full(512, 0.15, dtype=np.float32))

    assert done.wait(timeout=3.0)
    assert seen_music_flags == [True]
    orchestrator.stop()
