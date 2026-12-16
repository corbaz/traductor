"""Streaming 16 kHz speech phrase segmenter backed by VAD and acoustic RMS."""

from __future__ import annotations

from collections import deque

import numpy as np

from traductor.domain.ports import FloatAudio, VadPort

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32 ms @ 16 kHz


class VadPhraseSegmenter:
    """Segments continuous 16 kHz PCM into natural speech phrases."""

    def __init__(
        self,
        vad: VadPort,
        threshold: float = 0.45,
        min_speech_seconds: float = 0.45,
        min_silence_seconds: float = 0.50,
        max_speech_seconds: float = 5.8,
        pre_roll_frames: int = 5,
    ) -> None:
        self._vad = vad
        self._threshold = threshold
        self._min_speech_frames = max(1, int(round(min_speech_seconds * SAMPLE_RATE / FRAME_SAMPLES)))
        self._min_silence_frames = max(
            1, int(round(min_silence_seconds * SAMPLE_RATE / FRAME_SAMPLES))
        )
        self._max_speech_frames = max(
            self._min_speech_frames + 4,
            int(round(max_speech_seconds * SAMPLE_RATE / FRAME_SAMPLES)),
        )
        self._pre_roll: deque[FloatAudio] = deque(maxlen=max(1, pre_roll_frames))
        self._remainder = np.empty(0, dtype=np.float32)
        self._active_frames: list[FloatAudio] = []
        self._speech_frame_count = 0
        self._trailing_silence_frames = 0
        self._in_speech = False

    def reset(self) -> None:
        self._vad.reset()
        self._pre_roll.clear()
        self._remainder = np.empty(0, dtype=np.float32)
        self._active_frames.clear()
        self._speech_frame_count = 0
        self._trailing_silence_frames = 0
        self._in_speech = False

    def push_samples(self, samples_16k: FloatAudio) -> list[FloatAudio]:
        if samples_16k.size == 0:
            return []

        buf = (
            np.concatenate([self._remainder, samples_16k])
            if self._remainder.size > 0
            else samples_16k
        )
        total = buf.shape[0]
        full_end = (total // FRAME_SAMPLES) * FRAME_SAMPLES
        self._remainder = buf[full_end:].copy()

        emitted: list[FloatAudio] = []
        for offset in range(0, full_end, FRAME_SAMPLES):
            frame = np.ascontiguousarray(buf[offset : offset + FRAME_SAMPLES], dtype=np.float32)
            chunk = self._process_frame(frame)
            if chunk is not None:
                emitted.append(chunk)
        return emitted

    def flush(self) -> FloatAudio | None:
        if self._in_speech and self._speech_frame_count >= self._min_speech_frames:
            phrase = np.concatenate(self._active_frames).astype(np.float32, copy=False)
            self._clear_phrase_state()
            return phrase
        self._clear_phrase_state()
        return None

    def _clear_phrase_state(self) -> None:
        self._active_frames.clear()
        self._speech_frame_count = 0
        self._trailing_silence_frames = 0
        self._in_speech = False

    def _is_frame_active(self, frame: FloatAudio) -> bool:
        return self._vad.speech_probability(frame) >= self._threshold

    def _process_frame(self, frame: FloatAudio) -> FloatAudio | None:
        is_active = self._is_frame_active(frame)

        if not self._in_speech:
            if is_active:
                self._in_speech = True
                self._active_frames = list(self._pre_roll) + [frame]
                self._pre_roll.clear()
                self._speech_frame_count = 1
                self._trailing_silence_frames = 0
            else:
                self._pre_roll.append(frame)
            return None

        # Currently inside a speech segment
        self._active_frames.append(frame)
        if is_active:
            self._speech_frame_count += 1
            self._trailing_silence_frames = 0
        else:
            self._trailing_silence_frames += 1

        if self._trailing_silence_frames >= self._min_silence_frames:
            if self._speech_frame_count >= self._min_speech_frames:
                phrase = np.concatenate(self._active_frames).astype(np.float32, copy=False)
                self._clear_phrase_state()
                return phrase
            self._clear_phrase_state()
            return None

        if len(self._active_frames) >= self._max_speech_frames:
            return self._force_valley_split()

        return None

    def _force_valley_split(self) -> FloatAudio:
        """Split continuous fast speech at the lowest-energy frame near window end."""
        total_frames = len(self._active_frames)
        search_window = min(14, max(2, total_frames // 4))
        start_idx = total_frames - search_window

        lowest_idx = total_frames - 1
        lowest_rms = float("inf")
        for idx in range(start_idx, total_frames):
            f = self._active_frames[idx]
            rms = float(np.sqrt(np.mean(f * f)))
            if rms <= lowest_rms:
                lowest_rms = rms
                lowest_idx = idx

        split_at = lowest_idx + 1
        emitted_frames = self._active_frames[:split_at]
        carry_frames = self._active_frames[split_at:]

        phrase = np.concatenate(emitted_frames).astype(np.float32, copy=False)
        if carry_frames:
            self._active_frames = carry_frames
            self._speech_frame_count = len(carry_frames)
            self._trailing_silence_frames = 0
            self._in_speech = True
        else:
            self._clear_phrase_state()
        return phrase
