"""Tell from speech audio whether the speaker is a man or a woman (or that it cannot be told).

The answer comes from the median fundamental frequency (F0) of voiced frames, found with a
normalised autocorrelation computed for all frames at once. The function answers ``None``
whenever the evidence is weak, because a wrong voice is worse than the viewer's own choice.
"""

from __future__ import annotations

import numpy as np

# Frame analysed at a time: 48 ms holds at least three periods of the lowest pitch searched.
_FRAME_SECONDS = 0.048
_HOP_SECONDS = 0.024
# Analyse at most this many frames, spread evenly over the audio (bounds the CPU time).
_MAX_FRAMES = 1200
# Pitch search range: adult speech lives well inside it.
_MIN_F0_HZ = 70.0
_MAX_F0_HZ = 400.0
# A frame is voiced when its normalised autocorrelation peak reaches this value.
_VOICED_PEAK = 0.55
# A frame is silent below this RMS, or below this fraction of the loud frames' RMS.
_MIN_RMS = 0.008
_RELATIVE_RMS = 0.08
# Fewer voiced frames than this is too little speech to decide (about 1.2 s of voice).
_MIN_VOICED_FRAMES = 50
# Median F0 up to _MALE_MAX_HZ is a man, from _FEMALE_MIN_HZ a woman; in between it is unclear.
_MALE_MAX_HZ = 150.0
_FEMALE_MIN_HZ = 175.0
# The voiced frames must agree: this share of them within _SPREAD_SEMITONES of the median.
_SPREAD_SEMITONES = 5.0
_MIN_AGREEMENT = 0.65


def _to_mono_float(samples) -> np.ndarray:
    pcm = np.asarray(samples)
    if pcm.ndim == 2:
        pcm = pcm.mean(axis=1)
    pcm = pcm.reshape(-1)
    if pcm.dtype == np.int16:
        return pcm.astype(np.float32) / 32768.0
    if pcm.dtype.kind in "iu":
        return pcm.astype(np.float32) / float(np.iinfo(pcm.dtype).max)
    return pcm.astype(np.float32, copy=False)


def _frames(pcm: np.ndarray, frame_len: int, hop: int) -> np.ndarray:
    count = (pcm.size - frame_len) // hop + 1
    starts = np.arange(count) * hop
    if count > _MAX_FRAMES:
        starts = starts[np.linspace(0, count - 1, _MAX_FRAMES).astype(int)]
    index = starts[:, None] + np.arange(frame_len)[None, :]
    return pcm[index]


def _frame_f0s(frames: np.ndarray, sample_rate: int) -> np.ndarray:
    """F0 in Hz of every voiced frame (silent and unvoiced frames are dropped)."""
    frames = frames - frames.mean(axis=1, keepdims=True)
    rms = np.sqrt((frames * frames).mean(axis=1))
    loud = rms >= max(_MIN_RMS, _RELATIVE_RMS * float(np.percentile(rms, 95)))
    frames = frames[loud]
    if frames.shape[0] == 0:
        return np.empty(0)

    n = frames.shape[1]
    size = 1 << (2 * n - 1).bit_length()
    spectrum = np.fft.rfft(frames, size, axis=1)
    acf = np.fft.irfft(spectrum * np.conj(spectrum), size, axis=1)[:, :n]
    # Unbiased: a lag has fewer overlapping samples, so rescale before comparing peaks.
    acf = acf / (n - np.arange(n))[None, :] / np.maximum(acf[:, :1] / n, 1e-12)

    lag_min = int(sample_rate / _MAX_F0_HZ)
    lag_max = min(int(sample_rate / _MIN_F0_HZ), n - 2)
    window = acf[:, lag_min : lag_max + 1]
    best = window.max(axis=1)
    # The first strong peak, not the highest: the highest may be a multiple of the period.
    strong = window >= 0.9 * best[:, None]
    lag = lag_min + strong.argmax(axis=1)
    # Refine to a fraction of a sample with a parabola through the peak.
    lag = np.clip(lag, lag_min + 1, lag_max - 1)
    rows = np.arange(lag.size)
    left, mid, right = acf[rows, lag - 1], acf[rows, lag], acf[rows, lag + 1]
    denom = left - 2 * mid + right
    shift = np.where(np.abs(denom) > 1e-9, 0.5 * (left - right) / denom, 0.0)
    f0 = sample_rate / (lag + np.clip(shift, -1, 1))
    return f0[best >= _VOICED_PEAK]


def estimate_speaker_gender(samples, sample_rate: int = 16000) -> str | None:
    """"Male", "Female", or None when it cannot tell."""
    pcm = _to_mono_float(samples)
    frame_len = int(sample_rate * _FRAME_SECONDS)
    hop = max(1, int(sample_rate * _HOP_SECONDS))
    if sample_rate <= 0 or pcm.size < frame_len * 2:
        return None

    f0 = _frame_f0s(_frames(pcm, frame_len, hop), sample_rate)
    if f0.size < _MIN_VOICED_FRAMES:
        return None

    median = float(np.median(f0))
    if _MALE_MAX_HZ < median < _FEMALE_MIN_HZ:
        return None
    semitones = np.abs(12.0 * np.log2(f0 / median))
    if float((semitones <= _SPREAD_SEMITONES).mean()) < _MIN_AGREEMENT:
        return None
    return "Male" if median <= _MALE_MAX_HZ else "Female"
