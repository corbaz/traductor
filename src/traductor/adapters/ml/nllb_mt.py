"""Local INT8 English-to-Spanish neural translation via Meta NLLB-200 (600M) on CTranslate2."""

from __future__ import annotations

import os
import re
from pathlib import Path

import ctranslate2
import sentencepiece as spm

from traductor.adapters.ml.glossary import (
    apply_spanish_post_edits,
    protect_terms_for_translation,
    restore_protected_terms,
)

NLLB_SOURCE_LANG = "eng_Latn"
NLLB_TARGET_LANG = "spa_Latn"

_SPECIAL_TOKENS: frozenset[str] = frozenset(
    {
        NLLB_SOURCE_LANG,
        NLLB_TARGET_LANG,
        "</s>",
        "<s>",
        "<pad>",
        "<unk>",
    }
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def strip_nllb_special_tokens(tokens: list[str]) -> list[str]:
    """Remove NLLB language prefix tags and EOS/PAD markers before SentencePiece decoding."""
    cleaned: list[str] = []
    for tok in tokens:
        if tok == "</s>":
            break
        if tok in _SPECIAL_TOKENS:
            continue
        cleaned.append(tok)
    return cleaned


class NllbCTranslate2Translator:
    """Translates idiomatic English into natural Spanish locally using NLLB-200 distilled 600M."""

    def __init__(self, model_dir: Path, cpu_threads: int | None = None) -> None:
        threads = cpu_threads or max(2, min(6, (os.cpu_count() or 4) // 2 + 1))
        self._translator = ctranslate2.Translator(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=threads,
        )
        self._sp = spm.SentencePieceProcessor(
            model_file=str(model_dir / "sentencepiece.bpe.model")
        )
        self._extra_glossary: list[str] = []

    def set_extra_glossary(self, terms: list[str]) -> None:
        """Set dynamic video-specific proper nouns (e.g. 'Claude Duet') protected during translation."""
        self._extra_glossary = list(terms or [])

    def translate(
        self,
        text: str,
        source_lang: str = "en",
        target_lang: str = "es",
        protected_terms: list[str] | None = None,
    ) -> str:
        cleaned = text.strip()
        if not cleaned:
            return ""

        src_code = NLLB_TARGET_LANG if str(source_lang).lower().startswith("es") else NLLB_SOURCE_LANG
        tgt_code = NLLB_SOURCE_LANG if str(target_lang).lower().startswith("en") else NLLB_TARGET_LANG

        merged_terms = list(self._extra_glossary) + list(protected_terms or [])
        protected_text, term_map = protect_terms_for_translation(
            cleaned,
            source_lang=source_lang,
            target_lang=target_lang,
            extra_terms=merged_terms,
        )

        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(protected_text) if s.strip()]
        if not sentences:
            return ""

        tokenized_batch = [
            [src_code] + list(self._sp.encode(sentence, out_type=str)) + ["</s>"]
            for sentence in sentences
        ]
        target_prefixes = [[tgt_code]] * len(tokenized_batch)

        results = self._translator.translate_batch(
            tokenized_batch,
            target_prefix=target_prefixes,
            beam_size=3,
            max_decoding_length=224,
            repetition_penalty=1.15,
        )

        translated_parts: list[str] = []
        for res in results:
            if not res.hypotheses:
                continue
            filtered = strip_nllb_special_tokens(list(res.hypotheses[0]))
            decoded = self._sp.decode(filtered).strip()
            if decoded:
                translated_parts.append(decoded)

        joined = " ".join(translated_parts).strip()
        restored = restore_protected_terms(joined, term_map)
        if str(source_lang).lower().startswith("en") and str(target_lang).lower().startswith("es"):
            restored = apply_spanish_post_edits(
                restored,
                source_en=cleaned,
                protected_terms=merged_terms,
            )
        return restored

    def translate_en_to_es(self, english_text: str) -> str:
        return self.translate(english_text, source_lang="en", target_lang="es")
