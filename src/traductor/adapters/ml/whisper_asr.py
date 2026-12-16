"""Local INT8 CPU English speech recognizer powered by faster-whisper."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

from traductor.adapters.youtube.audio_track_transcriber import build_sentence_cues_from_words
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.domain.ports import FloatAudio

_HALLUCINATION_PHRASES: frozenset[str] = frozenset(
    {
        "thank you.",
        "thank you",
        "thanks for watching!",
        "thanks for watching.",
        "subtitles by the amara.org community",
        "you",
        "[music]",
        "(music)",
        "music",
    }
)

class FasterWhisperRecognizer:
    """Transcribes 16 kHz English speech on CPU using INT8 quantization."""

    def __init__(
        self,
        model_size: str = "small.en",
        cache_dir: Path | None = None,
        cpu_threads: int | None = None,
    ) -> None:
        self._model_size = str(model_size)
        threads = cpu_threads or max(2, min(6, (os.cpu_count() or 4) // 2 + 1))
        self._model = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
            download_root=str(cache_dir) if cache_dir else None,
        )

    def _safe_prompt(self, prompt: str | None) -> str | None:
        # Verified benchmark: distil-whisper checkpoints return empty transcripts when given initial_prompt!
        if not prompt or self._model_size.lower().startswith("distil-"):
            return None
        return prompt.strip() or None

    def transcribe(
        self,
        audio_16k: FloatAudio,
        source_lang: str = "en",
        initial_prompt: str | None = None,
    ) -> str:
        if audio_16k.size < 3200:
            return ""
        rms = float(np.sqrt(np.mean(audio_16k * audio_16k)))
        if rms < 0.0025:
            return ""

        lang_code = "es" if str(source_lang).lower().startswith("es") else "en"
        effective_prompt = self._safe_prompt(initial_prompt)
        segments, _ = self._model.transcribe(
            audio_16k,
            language=lang_code,
            task="transcribe",
            beam_size=1,
            best_of=1,
            temperature=0.0,
            initial_prompt=effective_prompt,
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=False,
        )

        max_no_speech = 0.72
        parts: list[str] = []
        for seg in segments:
            if seg.no_speech_prob > max_no_speech:
                continue
            cleaned = seg.text.strip()
            if not cleaned:
                continue
            lowered = cleaned.lower()
            if lowered in _HALLUCINATION_PHRASES and seg.no_speech_prob > 0.35:
                continue
            parts.append(cleaned)

        return " ".join(parts).strip()

    def transcribe_window_with_timestamps(
        self,
        audio_16k: FloatAudio,
        source_lang: str = "en",
        initial_prompt: str | None = None,
        offset_sec: float = 0.0,
    ) -> list[RawSubtitleCue]:
        """Transcribe a full-context audio window into clean full-sentence timestamped cues."""
        if audio_16k.size < 3200:
            return []
        rms = float(np.sqrt(np.mean(audio_16k * audio_16k)))
        if rms < 0.002:
            return []

        lang_code = "es" if str(source_lang).lower().startswith("es") else "en"
        segments, _ = self._model.transcribe(
            audio_16k,
            language=lang_code,
            task="transcribe",
            beam_size=1,
            best_of=1,
            temperature=0.0,
            initial_prompt=self._safe_prompt(initial_prompt),
            condition_on_previous_text=True,
            word_timestamps=True,
            vad_filter=False,
        )
        words: list[tuple[str, float, float]] = []
        for seg in segments:
            if seg.no_speech_prob > 0.78:
                continue
            seg_words = getattr(seg, "words", None) or []
            if seg_words:
                for w in seg_words:
                    words.append((str(w.word), float(w.start), float(w.end)))
            elif seg.text and seg.text.strip():
                words.append((seg.text.strip(), float(seg.start), float(seg.end)))
        return build_sentence_cues_from_words(words, offset_sec=offset_sec)

    def transcribe_english(
        self,
        audio_16k: FloatAudio,
    ) -> str:
        return self.transcribe(audio_16k, source_lang="en")
