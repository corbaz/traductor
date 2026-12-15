"""Local INT8 English-to-Spanish neural machine translation via CTranslate2 + SentencePiece."""

from __future__ import annotations

import re
from pathlib import Path

import ctranslate2
import sentencepiece as spm

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


class MarianCTranslate2Translator:
    """Translates English text to Spanish locally in ~20ms on CPU using INT8 MarianMT."""

    def __init__(self, model_dir: Path, cpu_threads: int = 4) -> None:
        self._translator = ctranslate2.Translator(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=max(1, cpu_threads),
        )
        self._sp_source = spm.SentencePieceProcessor(model_file=str(model_dir / "source.spm"))
        self._sp_target = spm.SentencePieceProcessor(model_file=str(model_dir / "target.spm"))

    def translate_en_to_es(self, english_text: str) -> str:
        cleaned = english_text.strip()
        if not cleaned:
            return ""

        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
        if not sentences:
            return ""

        tokenized_batch = [
            list(self._sp_source.encode(sentence, out_type=str)) + ["</s>"]
            for sentence in sentences
        ]
        results = self._translator.translate_batch(
            tokenized_batch,
            beam_size=2,
            max_decoding_length=192,
            repetition_penalty=1.15,
        )

        translated_parts: list[str] = []
        for res in results:
            if not res.hypotheses:
                continue
            tokens = list(res.hypotheses[0])
            if "</s>" in tokens:
                tokens = tokens[: tokens.index("</s>")]
            tokens = [tok for tok in tokens if tok not in ("<pad>", "<unk>")]
            decoded = self._sp_target.decode(tokens).strip()
            if decoded:
                translated_parts.append(decoded)

        return " ".join(translated_parts).strip()
