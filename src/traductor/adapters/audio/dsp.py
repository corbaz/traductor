"""Audio DSP helpers: downmixing, polyphase resampling, silence trimming, and faster speech."""

from __future__ import annotations

from fractions import Fraction

import numpy as np
import soxr
from numpy.typing import NDArray

from traductor.domain.ports import FloatAudio

TARGET_ASR_SAMPLE_RATE = 16000


def to_float32_pcm(samples: NDArray[np.generic]) -> NDArray[np.float32]:
    if samples.dtype == np.float32:
        return np.clip(samples, -1.0, 1.0)
    if samples.dtype == np.float64:
        return np.clip(samples.astype(np.float32), -1.0, 1.0)
    if samples.dtype == np.int16:
        return (samples.astype(np.float32) / 32768.0).clip(-1.0, 1.0)
    if samples.dtype == np.int32:
        return (samples.astype(np.float32) / 2147483648.0).clip(-1.0, 1.0)
    return samples.astype(np.float32)


def normalize_to_mono_16k(
    frames: NDArray[np.generic],
    source_rate: int,
) -> NDArray[np.float32]:
    """Convert arbitrary channel/rate PCM buffer to 16 kHz mono float32."""
    pcm = to_float32_pcm(frames)
    if pcm.size == 0:
        return np.empty(0, dtype=np.float32)

    if pcm.ndim == 2:
        mono = pcm[:, 0] if pcm.shape[1] == 1 else np.mean(pcm, axis=1, dtype=np.float32)
    else:
        mono = pcm.reshape(-1).astype(np.float32, copy=False)

    if int(source_rate) == TARGET_ASR_SAMPLE_RATE:
        return np.ascontiguousarray(mono, dtype=np.float32)

    resampled = soxr.resample(mono, int(source_rate), TARGET_ASR_SAMPLE_RATE, quality="HQ")
    return np.ascontiguousarray(resampled, dtype=np.float32)


def trim_audio_silence(
    samples: NDArray[np.generic],
    sample_rate: int,
    threshold: float = 0.006,
    pad_ms: float = 20.0,
) -> NDArray[np.float32]:
    """Strip dead leading/trailing digital silence from TTS buffers with click-free micro-fades."""
    pcm = to_float32_pcm(samples).reshape(-1)
    if pcm.size == 0 or sample_rate <= 0:
        return pcm

    active = np.flatnonzero(np.abs(pcm) >= threshold)
    if active.size == 0:
        return pcm[: min(pcm.size, int(sample_rate * 0.05))].copy()

    pad = max(0, int(round(sample_rate * (pad_ms / 1000.0))))
    start = max(0, int(active[0]) - pad)
    end = min(pcm.size, int(active[-1]) + pad + 1)
    trimmed = pcm[start:end].copy()

    fade_n = min(trimmed.size // 4, max(1, int(sample_rate * 0.006)))
    if fade_n > 1:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        trimmed[:fade_n] *= ramp
        trimmed[-fade_n:] *= ramp[::-1]

    return np.ascontiguousarray(trimmed, dtype=np.float32)


def speech_at_speed(samples: FloatAudio, sample_rate: int, speed: float) -> FloatAudio:
    """The same speech said `speed` times as fast, at its own pitch: slower under 1.0."""
    if speed == 1.0 or speed <= 0.0 or sample_rate <= 0 or samples.size == 0:
        return samples
    import av

    graph = av.filter.Graph()
    source = graph.add_abuffer(
        format="flt", sample_rate=sample_rate, layout="mono", time_base=Fraction(1, sample_rate)
    )
    last = source
    while speed < 0.5:  # the slowest one filter goes: the rest is for the next one
        half = graph.add("atempo", "0.5")
        last.link_to(half)
        last, speed = half, speed / 0.5
    tempo = graph.add("atempo", f"{speed:.4f}")
    sink = graph.add("abuffersink")
    last.link_to(tempo)
    tempo.link_to(sink)
    graph.configure()

    frame = av.AudioFrame.from_ndarray(to_float32_pcm(samples).reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate = sample_rate
    frame.pts = 0
    source.push(frame)
    source.push(None)
    parts: list[FloatAudio] = []
    while True:
        try:
            parts.append(np.asarray(sink.pull().to_ndarray(), dtype=np.float32).reshape(-1))
        except (av.error.EOFError, av.error.BlockingIOError):
            break
    return np.concatenate(parts) if parts else samples


def format_for_output_device(
    mono_samples: NDArray[np.generic],
    source_rate: int,
    target_rate: int,
    target_channels: int,
) -> NDArray[np.float32]:
    """Resample and expand mono TTS output to match a physical headset's native format."""
    pcm = to_float32_pcm(mono_samples).reshape(-1)
    if pcm.size == 0:
        return np.empty((0, max(1, target_channels)), dtype=np.float32)

    if int(source_rate) != int(target_rate):
        pcm = soxr.resample(pcm, int(source_rate), int(target_rate), quality="HQ").astype(
            np.float32,
            copy=False,
        )

    channels = max(1, min(int(target_channels), 2))
    if channels == 1:
        return pcm.reshape(-1, 1)
    return np.column_stack([pcm, pcm]).astype(np.float32, copy=False)
