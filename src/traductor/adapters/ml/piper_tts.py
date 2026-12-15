"""Local neural Spanish Text-to-Speech adapter powered by Piper TTS (ONNX Runtime CPU)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from piper_tts import PiperVoice, SynthesisConfig

from traductor.adapters.audio.dsp import trim_audio_silence
from traductor.domain.ports import FloatAudio


class PiperSpanishSynthesizer:
    """Synthesizes natural Spanish speech locally on CPU with dynamic catch-up speed control."""

    def __init__(self, voice_onnx_path: Path, speaker_id: int | None = None) -> None:
        self._voice = PiperVoice.load(str(voice_onnx_path), use_cuda=False)
        self._default_rate = int(self._voice.config.sample_rate)
        self._speaker_id = speaker_id

    def synthesize_spanish(
        self,
        spanish_text: str,
        length_scale: float = 1.0,
    ) -> tuple[FloatAudio, int]:
        cleaned = spanish_text.strip()
        if not cleaned:
            return np.empty(0, dtype=np.float32), self._default_rate

        # Piper neural length_scale adjusts phoneme duration directly without altering vocal pitch
        clamped_scale = max(0.52, min(1.35, float(length_scale)))
        syn_kwargs: dict[str, object] = {
            "length_scale": clamped_scale,
            "sentence_silence": 0.02,
            "normalize_audio": True,
        }
        if self._speaker_id is not None:
            syn_kwargs["speaker_id"] = int(self._speaker_id)
        syn_cfg = SynthesisConfig(**syn_kwargs)  # type: ignore[arg-type]

        chunks: list[np.ndarray] = []
        sample_rate = self._default_rate
        for audio_chunk in self._voice.synthesize(cleaned, syn_config=syn_cfg):
            sample_rate = int(audio_chunk.sample_rate)
            arr = np.asarray(audio_chunk.audio_float_array, dtype=np.float32).reshape(-1)
            if arr.size > 0:
                chunks.append(arr)

        if not chunks:
            return np.empty(0, dtype=np.float32), sample_rate

        combined = np.concatenate(chunks).astype(np.float32, copy=False)
        trimmed = trim_audio_silence(combined, sample_rate=sample_rate)
        return trimmed, sample_rate
