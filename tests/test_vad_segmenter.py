import numpy as np

from traductor.application.vad_segmenter import VadPhraseSegmenter


class SequenceVad:
    def __init__(self, probs: list[float], default: float = 0.05) -> None:
        self._probs = list(probs)
        self._default = default
        self._idx = 0

    def reset(self) -> None:
        self._idx = 0

    def speech_probability(self, frame_16k: np.ndarray) -> float:
        del frame_16k
        if self._idx < len(self._probs):
            val = self._probs[self._idx]
            self._idx += 1
            return val
        return self._default


def test_emits_phrase_after_speech_and_silence_pause() -> None:
    # 5 silence frames -> 25 speech frames (0.8s) -> 15 silence frames (0.48s)
    probs = [0.1] * 5 + [0.9] * 25 + [0.1] * 15
    vad = SequenceVad(probs)
    seg = VadPhraseSegmenter(
        vad=vad,
        threshold=0.5,
        min_speech_seconds=0.45,
        min_silence_seconds=0.38,
        max_speech_seconds=4.5,
    )

    emitted: list[np.ndarray] = []
    frame = np.full(512, 0.25, dtype=np.float32)
    for _ in range(len(probs)):
        emitted.extend(seg.push_samples(frame))

    assert len(emitted) == 1
    # Must contain at least the 25 active speech frames (25 * 512 = 12800 samples)
    assert emitted[0].shape[0] >= 25 * 512


def test_discards_short_noise_clicks() -> None:
    # Only 4 frames (128ms) of loud spike followed by silence
    probs = [0.1] * 3 + [0.95] * 4 + [0.05] * 20
    vad = SequenceVad(probs)
    seg = VadPhraseSegmenter(
        vad=vad,
        threshold=0.5,
        min_speech_seconds=0.45,
        min_silence_seconds=0.35,
        max_speech_seconds=4.5,
    )

    emitted: list[np.ndarray] = []
    frame = np.full(512, 0.3, dtype=np.float32)
    for _ in range(len(probs)):
        emitted.extend(seg.push_samples(frame))

    assert emitted == []


def test_forces_clean_split_on_continuous_nonstop_speech() -> None:
    # 70 frames = 2.24s continuous speech with max_speech_seconds=1.5s
    probs = [0.92] * 70
    vad = SequenceVad(probs, default=0.92)
    seg = VadPhraseSegmenter(
        vad=vad,
        threshold=0.5,
        min_speech_seconds=0.4,
        min_silence_seconds=0.35,
        max_speech_seconds=1.5,
    )

    emitted: list[np.ndarray] = []
    frame = np.full(512, 0.2, dtype=np.float32)
    for _ in range(70):
        emitted.extend(seg.push_samples(frame))

    assert len(emitted) == 1
    assert 0.9 * 16000 <= emitted[0].shape[0] <= 1.6 * 16000
