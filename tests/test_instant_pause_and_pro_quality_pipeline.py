"""Tests for S28: instant pause cut in Live mode, small.en default, glossary guard & rolling audio cues."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np

from traductor.adapters.ml.glossary import (
    apply_spanish_post_edits,
    extract_video_context,
    protect_terms_for_translation,
    restore_protected_terms,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.audio_track_transcriber import (
    YouTubeAudioTrackSession,
    build_sentence_cues_from_words,
    merge_rolling_cues,
)
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.session_orchestrator import LiveTranslationOrchestrator
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import AppConfig, CaptureSink, HeadsetProfile, MediaClockSnapshot


def test_app_config_defaults_to_small_en_and_migrates_broken_distil_medium(tmp_path: Path) -> None:
    assert AppConfig().whisper_model == "small.en"
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"whisper_model": "distil-medium.en"}), encoding="utf-8")
    loaded = JsonConfigStore(config_dir=tmp_path).load_config()
    assert loaded.whisper_model == "small.en"


def test_glossary_extracts_proper_nouns_and_protects_terms_and_idioms() -> None:
    prompt, terms = extract_video_context(
        title="Every Claude Duet Concept Explained for Normal People",
        tags=["claude duet", "claude code", "anthropic claude"],
        chapters=[
            {"title": "1. Duet vs the Claude app"},
            {"title": "21. Hidden instructions (prompt injection)"},
        ],
    )
    assert "Claude Duet" in prompt
    assert "Claude Code" in prompt or "Claude" in prompt
    assert "Claude Duet" in terms

    src = "Every Claude Duet concept explained in plain English, including prompt injection."
    protected, mapping = protect_terms_for_translation(src, extra_terms=terms)
    assert "Claude Duet" not in protected
    assert "prompt injection" not in protected

    # Simulate NLLB leaving placeholders intact
    fake_mt = f"Cada concepto de {protected.split()[1]} explicado en lenguaje sencillo, incluyendo {protected.split()[-1].rstrip('.')}."
    restored = restore_protected_terms(fake_mt, mapping)
    final = apply_spanish_post_edits(restored, source_en=src, protected_terms=terms)
    assert "Claude Duet" in final
    assert "inyección de prompts" in final

    # Also test post-edit fallback if NLLB literally outputs "inyección rápida" or "dúo de Claude"
    bad_mt = "El dúo de Claude evita la inyección rápida en el equipo de Claude."
    fixed = apply_spanish_post_edits(
        bad_mt,
        source_en="Claude Duet prevents prompt injection in Claude Team.",
        protected_terms=["Claude Duet", "Claude Team"],
    )
    assert "inyección de prompts" in fixed
    assert "Claude Duet" in fixed


def test_sentence_cues_from_words_and_rolling_window_merge_deduplicate_overlap() -> None:
    words = [
        ("Hello", 0.0, 0.4),
        ("world.", 0.4, 0.9),
        ("This", 1.0, 1.3),
        ("is", 1.3, 1.5),
        ("Claude", 1.5, 2.0),
        ("Duet!", 2.0, 2.6),
    ]
    cues = build_sentence_cues_from_words(words, offset_sec=10.0)
    assert len(cues) == 2
    assert cues[0].text == "Hello world."
    assert abs(cues[0].start_sec - 10.0) < 0.01
    assert abs(cues[0].end_sec - 10.9) < 0.01
    assert cues[1].text == "This is Claude Duet!"
    assert abs(cues[1].start_sec - 11.0) < 0.01

    existing = [RawSubtitleCue(0.0, 5.0, "First sentence."), RawSubtitleCue(5.1, 9.8, "Second sentence.")]
    incoming = [RawSubtitleCue(5.0, 9.7, "Second sentence."), RawSubtitleCue(9.9, 14.0, "Third sentence.")]
    merged = merge_rolling_cues(existing, incoming)
    assert [c.text for c in merged] == ["First sentence.", "Second sentence.", "Third sentence."]


def test_live_orchestrator_cuts_audio_immediately_on_pause_and_flushes_on_seek(tmp_path: Path) -> None:
    started_play = threading.Event()
    aborted_play = threading.Event()
    resumed_play = threading.Event()
    play_calls = 0

    class _DummyRouter:
        def supports_auto_routing(self) -> bool:
            return False

        def get_default_output_device_id(self) -> str:
            return "out"

        def set_default_output_device(self, _d: str) -> bool:
            return True

    class _DummyCapture:
        def __init__(self) -> None:
            self.cb = None

        def start(self, sink: CaptureSink, on_frames) -> None:
            del sink
            self.cb = on_frames

        def stop(self) -> None:
            return None

    class _InterruptiblePlayback:
        def __init__(self) -> None:
            self.stop_called = threading.Event()

        def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
            nonlocal play_calls
            del output_device_id
            play_calls += 1
            started_play.set()
            if play_calls >= 2:
                resumed_play.set()
            played = 0.0
            total = samples.shape[0] / float(sample_rate)
            while played < total:
                if self.stop_called.is_set() or (should_abort is not None and should_abort()):
                    aborted_play.set()
                    return played
                time.sleep(0.01)
                played += 0.05
            return played

        def stop(self) -> None:
            self.stop_called.set()

    class _AlwaysSpeechVad:
        def speech_probability(self, frame: np.ndarray) -> float:
            del frame
            return 0.9

        def reset(self) -> None:
            return None

    class _DummyAsr:
        def transcribe(self, audio_16k: np.ndarray, source_lang: str = "en", music_mode: bool = False) -> str:
            del audio_16k, source_lang, music_mode
            return "Hello world."

    class _DummyMt:
        def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del text, source_lang, target_lang
            return "Hola mundo."

    class _DummyTts:
        def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
            del text, length_scale
            # 3.0 seconds of audio at 16 kHz
            return np.full(48000, 0.2, dtype=np.float32), 16000

    pb = _InterruptiblePlayback()
    orch = LiveTranslationOrchestrator(
        route_guard=AudioRouteGuard(_DummyRouter(), JsonConfigStore(tmp_path)),
        capture_stream=_DummyCapture(),
        playback_stream=pb,
        vad_factory=_AlwaysSpeechVad,
        asr_provider=_DummyAsr,
        mt_provider=_DummyMt,
        tts_provider=_DummyTts,
    )
    try:
        orch.start(
            headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
            sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        )
        # Enqueue a 3.0s audio clip directly
        orch._playback_queue.put((np.full(48000, 0.2, dtype=np.float32), 16000))
        assert started_play.wait(timeout=1.5)

        t0 = time.perf_counter()
        orch.set_paused(True)
        assert aborted_play.wait(timeout=0.35), "Pause did not cut audio immediately!"
        assert (time.perf_counter() - t0) < 0.35

        # Resume -> plays remaining audio!
        pb.stop_called.clear()
        orch.set_paused(False)
        assert resumed_play.wait(timeout=1.5), "Play did not resume paused remainder!"

        # Flush on seek/video change clears pending queues without error
        orch._playback_queue.put((np.full(16000, 0.1, dtype=np.float32), 16000))
        orch.flush_pending()
        assert orch._playback_queue.empty()
    finally:
        orch.stop()


def test_youtube_prebuffer_falls_back_to_rolling_audio_transcriber_and_applies_glossary(
    tmp_path: Path,
) -> None:
    applied_glossary: list[list[str]] = []
    window_calls: list[float] = []

    class _DummyRouter:
        def supports_auto_routing(self) -> bool:
            return False

        def get_default_output_device_id(self) -> str:
            return "out"

        def set_default_output_device(self, _d: str) -> bool:
            return True

    class _DummyPlayback:
        def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
            del output_device_id, should_abort
            return samples.shape[0] / float(sample_rate)

        def stop(self) -> None:
            return None

    class _DummyMedia:
        def pause_media(self) -> bool:
            return True

        def resume_media(self) -> bool:
            return True

        def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot:
            del include_url
            return MediaClockSnapshot(
                app_id="chrome",
                title="Every Claude Duet Concept Explained",
                artist="The AI Workforce",
                position_sec=0.0,
                duration_sec=50.0,
                is_playing=False,
                source_url="https://www.youtube.com/watch?v=piFzI2TU0eI",
            )

    class _FailingFetcher:
        def fetch_cues(self, query: str, source_lang: str = "en", expected_duration_sec=None):
            del query, source_lang, expected_duration_sec
            raise RuntimeError("HTTP Error 429: Too Many Requests")

    class _FakeAudioTranscriber:
        def fetch_metadata_and_audio(self, youtube_url: str, source_lang: str = "en") -> YouTubeAudioTrackSession:
            del youtube_url
            return YouTubeAudioTrackSession(
                video_id="piFzI2TU0eI",
                title="Every Claude Duet Concept Explained",
                audio_path=tmp_path / "fake.m4a",
                duration_sec=50.0,
                whisper_prompt="Claude Duet, prompt injection",
                protected_terms=["Claude Duet", "prompt injection"],
                source_lang=source_lang,
            )

        def transcribe_window(self, session: YouTubeAudioTrackSession, asr: object, start_sec: float, window_sec: float = 28.0):
            del session, asr, window_sec
            window_calls.append(round(start_sec, 1))
            if start_sec < 1.0:
                return [
                    RawSubtitleCue(0.0, 5.0, "Every Claude Duet concept explained."),
                    RawSubtitleCue(5.2, 10.5, "Watch out for prompt injection."),
                ]
            return [
                RawSubtitleCue(5.2, 10.5, "Watch out for prompt injection."),
                RawSubtitleCue(19.5, 25.0, "This is the next rolling window sentence."),
            ]

    class _DummyMt:
        def set_extra_glossary(self, terms: list[str]) -> None:
            applied_glossary.append(list(terms))

        def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return f"ES:{text}"

    class _DummyTts:
        def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
            del text, length_scale
            return np.zeros(1600, dtype=np.float32), 16000

    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_DummyRouter(), JsonConfigStore(tmp_path)),
        playback_stream=_DummyPlayback(),
        media_transport=_DummyMedia(),
        transcript_fetcher=_FailingFetcher(),
        mt_provider=_DummyMt,
        tts_provider=_DummyTts,
        audio_transcriber=_FakeAudioTranscriber(),
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=6.0,
        lookahead_buffer_seconds=20.0,
    )
    try:
        orch.start(
            youtube_url="https://www.youtube.com/watch?v=piFzI2TU0eI",
            headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
            sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        )
        assert applied_glossary and "Claude Duet" in applied_glossary[0]
        # Wait briefly for rolling background ASR thread to append the deduplicated 3rd sentence
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and len(orch._segments) < 3:
            time.sleep(0.05)
        assert [s.english_text for s in orch._segments] == [
            "Every Claude Duet concept explained.",
            "Watch out for prompt injection.",
            "This is the next rolling window sentence.",
        ]
        assert [s.index for s in orch._segments] == [0, 1, 2]
        assert len(window_calls) >= 2
    finally:
        orch.stop()
