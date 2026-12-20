"""Speaker gender from speech audio: male, female, or None when it cannot tell."""

from __future__ import annotations

import numpy as np

from traductor.application.speaker_gender import estimate_speaker_gender

RATE = 16000


def _voice(f0: float, seconds: float, seed: int = 0, vibrato: float = 0.04) -> np.ndarray:
    """Harmonic source at f0 (slowly wobbling like intonation) with noise."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    wobble = 1.0 + vibrato * np.sin(2 * np.pi * 0.7 * t + rng.uniform(0, 6))
    phase = 2 * np.pi * np.cumsum(f0 * wobble) / RATE
    sig = sum(np.sin(k * phase) / k for k in range(1, 6))
    sig = 0.3 * sig / np.max(np.abs(sig))
    return (sig + rng.normal(0, 0.005, n)).astype(np.float32)


def _speech(f0: float, seconds: float = 12.0, seed: int = 0) -> np.ndarray:
    """Voice in 0.8 s phrases separated by 0.4 s pauses of faint noise."""
    rng = np.random.default_rng(seed + 100)
    parts = []
    total = 0.0
    while total < seconds:
        parts.append(_voice(f0, 0.8, seed + len(parts)))
        parts.append(rng.normal(0, 0.003, int(0.4 * RATE)).astype(np.float32))
        total += 1.2
    return np.concatenate(parts)


def test_low_voice_is_male():
    assert estimate_speaker_gender(_speech(110.0), RATE) == "Male"


def test_high_voice_is_female():
    assert estimate_speaker_gender(_speech(210.0), RATE) == "Female"


def test_silence_is_unknown():
    assert estimate_speaker_gender(np.zeros(RATE * 10, dtype=np.float32), RATE) is None


def test_noise_only_is_unknown():
    noise = np.random.default_rng(1).normal(0, 0.1, RATE * 10).astype(np.float32)
    assert estimate_speaker_gender(noise, RATE) is None


def test_too_little_speech_is_unknown():
    audio = np.concatenate([_voice(110.0, 0.2), np.zeros(RATE * 10, dtype=np.float32)])
    assert estimate_speaker_gender(audio, RATE) is None


def test_pitch_in_the_uncertain_band_is_unknown():
    assert estimate_speaker_gender(_speech(162.0), RATE) is None


def test_two_speakers_of_different_gender_are_unknown():
    audio = np.concatenate([_speech(110.0, 8.0), _speech(210.0, 8.0, seed=5)])
    assert estimate_speaker_gender(audio, RATE) is None


def test_int16_input_is_accepted():
    pcm = (_speech(110.0) * 32767).astype(np.int16)
    assert estimate_speaker_gender(pcm, RATE) == "Male"


def test_empty_array_is_unknown():
    assert estimate_speaker_gender(np.zeros(0, dtype=np.float32), RATE) is None


def test_other_sample_rate_is_handled():
    n = int(22050 * 8)
    t = np.arange(n) / 22050
    tone = sum(np.sin(2 * np.pi * 210 * k * t) / k for k in range(1, 6)) * 0.1
    assert estimate_speaker_gender(tone.astype(np.float32), 22050) == "Female"
