"""Audio DSP helpers: downmixing, polyphase resampling, silence trimming, and WSOLA time-stretch."""

from __future__ import annotations

import numpy as np
import soxr
from numpy.typing import NDArray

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


def time_stretch_pitch_preserving(
    samples: NDArray[np.generic],
    sample_rate: int,
    rate: float,
) -> NDArray[np.float32]:
    """Speed up or slow down speech using phase-aligned WSOLA without changing vocal pitch."""
    pcm = to_float32_pcm(samples).reshape(-1)
    if pcm.size == 0 or sample_rate <= 0 or abs(rate - 1.0) < 0.02:
        return pcm

    clamped_rate = max(0.70, min(1.45, float(rate)))
    win_len = max(128, int(round(sample_rate * 0.028)))  # 28 ms Hann grain
    if win_len % 2 == 1:
        win_len += 1
    if pcm.size <= win_len * 2:
        return pcm

    syn_hop = win_len // 2  # 50% overlap -> constant unity gain with Hann window
    ana_hop = max(1, int(round(syn_hop * clamped_rate)))
    seek_radius = max(8, int(round(sample_rate * 0.006)))  # +-6 ms glottal pitch alignment

    window = np.hanning(win_len).astype(np.float32)
    est_out_len = int(pcm.size / clamped_rate) + win_len * 2
    out = np.zeros(est_out_len, dtype=np.float32)
    norm = np.zeros(est_out_len, dtype=np.float32)

    ana_pos = 0
    syn_pos = 0
    max_ana = pcm.size - win_len

    # Seed first grain
    out[:win_len] += pcm[:win_len] * window
    norm[:win_len] += window
    prev_natural_next = pcm[syn_hop : syn_hop + win_len] if syn_hop + win_len <= pcm.size else None

    nominal_ana_pos = float(ana_hop)
    syn_pos = syn_hop

    while int(round(nominal_ana_pos)) < max_ana and syn_pos + win_len < est_out_len:
        center_ana = int(round(nominal_ana_pos))
        best_pos = center_ana
        if prev_natural_next is not None and prev_natural_next.size == win_len:
            lo = max(0, center_ana - seek_radius)
            hi = min(max_ana, center_ana + seek_radius)
            if hi > lo:
                corr_len = syn_hop
                ref = prev_natural_next[:corr_len]
                ref_energy = float(np.dot(ref, ref))
                if ref_energy > 1e-7:
                    search_span = pcm[lo : hi + corr_len]
                    strides = np.lib.stride_tricks.sliding_window_view(search_span, corr_len)
                    dots = strides @ ref
                    best_pos = lo + int(np.argmax(dots))

        grain = pcm[best_pos : best_pos + win_len]
        out[syn_pos : syn_pos + win_len] += grain * window
        norm[syn_pos : syn_pos + win_len] += window

        next_nat = best_pos + syn_hop
        prev_natural_next = (
            pcm[next_nat : next_nat + win_len] if next_nat + win_len <= pcm.size else None
        )

        # Advance strictly along nominal trajectory so macroscopic duration == len(pcm) / rate!
        nominal_ana_pos += clamped_rate * syn_hop
        syn_pos += syn_hop

    valid_len = syn_pos + syn_hop
    valid_out = out[:valid_len]
    valid_norm = np.maximum(norm[:valid_len], 1e-4)
    normalized = np.clip(valid_out / valid_norm, -1.0, 1.0)
    return np.ascontiguousarray(normalized, dtype=np.float32)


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
