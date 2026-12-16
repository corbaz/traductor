import threading
import time
from pathlib import Path

import numpy as np

from traductor.adapters.audio.dsp import time_stretch_pitch_preserving, trim_audio_silence
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.transcript_fetcher import (
    RawSubtitleCue,
    coalesce_subtitle_cues,
)
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import (
    YoutubePreBufferOrchestrator,
)
from traductor.domain.models import CaptureSink, HeadsetProfile, MediaClockSnapshot
from traductor.domain.ports import FloatAudio


def test_coalesce_handles_youtube_overlapping_display_durations_into_full_sentences() -> None:
    # Real YouTube auto-captions report ~4.2s display duration even when next cue starts 1.6s later!
    overlapping = [
        RawSubtitleCue(0.00, 4.10, "Okay, so over the last 6 weeks,"),
        RawSubtitleCue(1.56, 5.80, "Anthropic has shipped three new models,"),
        RawSubtitleCue(3.64, 7.90, "put docs, slides, and designs inside"),
        RawSubtitleCue(6.08, 9.80, "every single chat."),
        RawSubtitleCue(8.10, 12.00, "Let's break them all down clearly."),
    ]
    merged = coalesce_subtitle_cues(overlapping)

    # First 4 fragments (0.00s -> 8.10s, ending with period '.') MUST coalesce into 1 sentence!
    assert len(merged) == 2
    assert "Anthropic has shipped three new models" in merged[0].english_text
    assert merged[0].english_text.endswith("every single chat.")
    assert merged[0].start_sec == 0.0
    assert 7.5 <= merged[0].end_sec <= 8.15


def test_trim_silence_and_pitch_preserving_time_stretch_fit_exact_duration() -> None:
    sr = 22050
    lead_pad = np.zeros(int(0.18 * sr), dtype=np.float32)
    t = np.linspace(0.0, 2.0, int(2.0 * sr), endpoint=False, dtype=np.float32)
    voice = (0.4 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    trail_pad = np.zeros(int(0.20 * sr), dtype=np.float32)
    padded = np.concatenate([lead_pad, voice, trail_pad])

    trimmed = trim_audio_silence(padded, sample_rate=sr)
    trimmed_sec = trimmed.shape[0] / sr
    assert 1.98 <= trimmed_sec <= 2.08

    # Compress 2.0s audio by 1.25x -> ~1.60s without NaNs or clipping
    stretched = time_stretch_pitch_preserving(trimmed, sample_rate=sr, rate=1.25)
    stretched_sec = stretched.shape[0] / sr
    assert 1.52 <= stretched_sec <= 1.68
    assert not np.isnan(stretched).any()
    assert float(np.max(np.abs(stretched))) <= 1.0


def test_closed_loop_orchestrator_prevents_cumulative_drift_over_20_fast_segments(
    tmp_path: Path,
) -> None:
    from tests.test_session_orchestrator import FakeRouter

    speed_factor = 10.0  # Simulate 40s of dense video in ~4s real wall time!
    finished_all = threading.Event()
    drift_samples: list[float] = []

    class FastSimulatedMedia:
        def __init__(self) -> None:
            self.is_playing = True
            self.pos = 0.0
            self._wall = time.monotonic()

        def pause_media(self) -> bool:
            if self.is_playing:
                self.pos = self.current_pos()
                self.is_playing = False
            return True

        def resume_media(self) -> bool:
            if not self.is_playing:
                self._wall = time.monotonic()
                self.is_playing = True
            return True

        def current_pos(self) -> float:
            if not self.is_playing:
                return self.pos
            return self.pos + (time.monotonic() - self._wall) * speed_factor

        def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
            del include_url
            return MediaClockSnapshot(
                app_id="Chrome",
                title="Fast Talker Benchmark",
                artist="Channel",
                position_sec=self.current_pos(),
                duration_sec=80.0,
                is_playing=self.is_playing,
                source_url="https://www.youtube.com/watch?v=tcb5q_6jwvY",
            )

    media = FastSimulatedMedia()

    # 10 consecutive tight 4.0s sentences (40s total video) where raw Spanish TTS @0.95 is 5.8s!
    cues = [
        RawSubtitleCue(
            start_sec=i * 4.0,
            end_sec=(i + 1) * 4.0,
            text=f"Sentence number {i} with dense technical content.",
        )
        for i in range(10)
    ]

    class DenseFetcher:
        def fetch_english_cues(
            self,
            youtube_url_or_query: str,
            expected_duration_sec: float | None = None,
        ) -> list[RawSubtitleCue]:
            del youtube_url_or_query, expected_duration_sec
            return cues

    class WordyMt:
        def translate(self, english_text: str, source_lang: str = "en", target_lang: str = "es") -> str:
            del source_lang, target_lang
            return f"Oración extensa en español para {english_text}"

    class LongSpanishTts:
        def synthesize_spanish(
            self,
            spanish_text: str,
            length_scale: float = 0.95,
        ) -> tuple[FloatAudio, int]:
            del spanish_text
            # At scale 0.95 -> 5.8s (> 4.0s slot!); scales linearly with length_scale down to 0.55
            sr = 22050
            dur_sec = 5.8 * (length_scale / 0.95)
            t = np.linspace(0.0, dur_sec, int(sr * dur_sec), endpoint=False, dtype=np.float32)
            audio = (0.3 * np.sin(2.0 * np.pi * 200.0 * t)).astype(np.float32)
            return audio, sr

    played_count = 0

    class RealtimeSimulatedPlayback:
        def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int) -> None:
            nonlocal played_count
            del output_device_id
            expected_start = played_count * 4.0
            actual_video_now = media.current_pos()
            drift_samples.append(actual_video_now - expected_start)

            # Sleep proportional to real audio duration divided by speed_factor
            audio_dur_sec = samples.shape[0] / float(sample_rate)
            time.sleep(audio_dur_sec / speed_factor)
            played_count += 1
            if played_count >= 10:
                finished_all.set()

        def stop(self) -> None:
            pass

    store = JsonConfigStore(config_dir=tmp_path)
    guard = AudioRouteGuard(router=FakeRouter(), config_store=store)
    orch = YoutubePreBufferOrchestrator(
        route_guard=guard,
        playback_stream=RealtimeSimulatedPlayback(),
        media_transport=media,
        transcript_fetcher=DenseFetcher(),
        mt_provider=WordyMt,
        tts_provider=LongSpanishTts,
        initial_buffer_seconds=25.0,
        lookahead_buffer_seconds=45.0,
    )

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432",
        output_device_id="sd:11",
        output_device_name="Altavoces (G432)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:10",
        sink_output_name="CABLE Input",
        capture_input_id="sd:12",
        capture_input_name="CABLE Output",
        mode="virtual_cable",
        system_sink_output_id="sys-cable",
    )

    orch.start(youtube_url="", headset=headset, sink=sink)
    assert finished_all.wait(timeout=8.0)
    orch.stop()

    # Speech 45% longer than its place, ten sentences in a row: left alone it would end 18 s late.
    # Every sentence is still spoken, none starts more than the planner's hard limit late (2.0 s,
    # plus the 15.6 ms Windows timer quantum, which is 0.16 s at this 10x simulated speed), and
    # the delay does not keep growing.
    assert len(drift_samples) == 10
    assert max(abs(d) for d in drift_samples) < 2.0 + 0.45
    assert drift_samples[-1] <= max(drift_samples[:6]) + 0.45
