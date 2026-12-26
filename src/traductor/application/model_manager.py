"""Downloads, caches, and initializes 100% local INT8/ONNX speech translation models."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from huggingface_hub import snapshot_download
from piper_tts.download_voices import download_voice
from platformdirs import user_cache_dir

from traductor.adapters.ml.edge_tts_voice import EdgeNeuralSynthesizer
from traductor.adapters.ml.nllb_mt import NllbCTranslate2Translator
from traductor.adapters.ml.piper_tts import PiperSpanishSynthesizer
from traductor.adapters.ml.silero_vad import SileroOnnxVad
from traductor.adapters.ml.whisper_asr import FasterWhisperRecognizer
from traductor.application.download_errors import naming_a_web_filter
from traductor.domain.models import SpanishVoiceProfile
from traductor.domain.ports import SpeechSynthesizerPort, TextTranslatorPort

NLLB_CT2_REPO_ID = "JustFrederik/nllb-200-distilled-600M-ct2-int8"

SPANISH_VOICE_PROFILES: tuple[SpanishVoiceProfile, ...] = (
    SpanishVoiceProfile(
        voice_id="es_ES-davefx-medium",
        persona_name="David",
        gender="Male",
        accent="Spain",
        onnx_model_id="es_ES-davefx-medium",
        speaker_id=None,
        natural_length_scale=1.0,
    ),
    SpanishVoiceProfile(
        voice_id="es_AR-daniela-high",
        persona_name="Daniela",
        gender="Female",
        accent="Rioplatense HD",
        onnx_model_id="es_AR-daniela-high",
        speaker_id=None,
        natural_length_scale=1.0,
    ),
    SpanishVoiceProfile(
        voice_id="es_MX-claude-high",
        persona_name="Claudia",
        gender="Female",
        accent="Neutral HD",
        onnx_model_id="es_MX-claude-high",
        speaker_id=None,
        natural_length_scale=0.84,
    ),
    SpanishVoiceProfile(
        voice_id="es_ES-sharvard-medium:0",
        persona_name="Pedro",
        gender="Male",
        accent="Spain",
        onnx_model_id="es_ES-sharvard-medium",
        speaker_id=0,
        natural_length_scale=0.88,
    ),
    SpanishVoiceProfile(
        voice_id="es_ES-sharvard-medium:1",
        persona_name="Natalia",
        gender="Female",
        accent="Spain",
        onnx_model_id="es_ES-sharvard-medium",
        speaker_id=1,
        natural_length_scale=0.88,
    ),
)
ENGLISH_VOICE_PROFILES: tuple[SpanishVoiceProfile, ...] = (
    SpanishVoiceProfile(
        voice_id="en_US-ryan-high",
        persona_name="Ryan",
        gender="Male",
        accent="US HD",
        onnx_model_id="en_US-ryan-high",
        speaker_id=None,
        natural_length_scale=1.0,
        language="en",
    ),
    SpanishVoiceProfile(
        voice_id="en_US-lessac-high",
        persona_name="Lessac",
        gender="Female",
        accent="US HD",
        onnx_model_id="en_US-lessac-high",
        speaker_id=None,
        natural_length_scale=1.0,
        language="en",
    ),
    SpanishVoiceProfile(
        voice_id="en_US-amy-medium",
        persona_name="Amy",
        gender="Female",
        accent="US",
        onnx_model_id="en_US-amy-medium",
        speaker_id=None,
        natural_length_scale=1.0,
        language="en",
    ),
    SpanishVoiceProfile(
        voice_id="en_US-joe-medium",
        persona_name="Joe",
        gender="Male",
        accent="US",
        onnx_model_id="en_US-joe-medium",
        speaker_id=None,
        natural_length_scale=1.0,
        language="en",
    ),
    SpanishVoiceProfile(
        voice_id="en_GB-alba-medium",
        persona_name="Alba",
        gender="Female",
        accent="UK",
        onnx_model_id="en_GB-alba-medium",
        speaker_id=None,
        natural_length_scale=1.0,
        language="en",
    ),
)


def _online(
    service_voice: str,
    persona_name: str,
    gender: str,
    accent: str,
    fallback_voice_id: str,
    language: str = "es",
) -> SpanishVoiceProfile:
    return SpanishVoiceProfile(
        voice_id=f"edge:{service_voice}",
        persona_name=persona_name,
        gender=gender,  # type: ignore[arg-type]
        accent=accent,
        onnx_model_id="",
        natural_length_scale=1.0,
        language=language,  # type: ignore[arg-type]
        online_voice=service_voice,
        fallback_voice_id=fallback_voice_id,
    )


# Online neural voices (Microsoft, through edge-tts). Each names the local voice of its language
# and gender that speaks whenever the service cannot.
ONLINE_SPANISH_VOICE_PROFILES: tuple[SpanishVoiceProfile, ...] = (
    _online("es-MX-DaliaNeural", "Dalia", "Female", "Mexico", "es_MX-claude-high"),
    _online("es-MX-JorgeNeural", "Jorge", "Male", "Mexico", "es_ES-davefx-medium"),
    _online("es-US-PalomaNeural", "Paloma", "Female", "US Latino", "es_MX-claude-high"),
    _online("es-US-AlonsoNeural", "Alonso", "Male", "US Latino", "es_ES-davefx-medium"),
    _online("es-AR-ElenaNeural", "Elena", "Female", "Argentina", "es_AR-daniela-high"),
    _online("es-AR-TomasNeural", "Tomás", "Male", "Argentina", "es_ES-davefx-medium"),
    _online("es-ES-ElviraNeural", "Elvira", "Female", "Spain", "es_ES-sharvard-medium:1"),
    _online("es-ES-AlvaroNeural", "Álvaro", "Male", "Spain", "es_ES-sharvard-medium:0"),
)
ONLINE_ENGLISH_VOICE_PROFILES: tuple[SpanishVoiceProfile, ...] = (
    _online("en-US-AvaNeural", "Ava", "Female", "US", "en_US-lessac-high", language="en"),
    _online("en-US-AndrewNeural", "Andrew", "Male", "US", "en_US-ryan-high", language="en"),
    _online("en-US-JennyNeural", "Jenny", "Female", "US", "en_US-lessac-high", language="en"),
    _online("en-US-GuyNeural", "Guy", "Male", "US", "en_US-ryan-high", language="en"),
)
# Local voices first: an id that only names a model file keeps resolving to a local voice.
ALL_VOICE_PROFILES: tuple[SpanishVoiceProfile, ...] = (
    SPANISH_VOICE_PROFILES
    + ENGLISH_VOICE_PROFILES
    + ONLINE_SPANISH_VOICE_PROFILES
    + ONLINE_ENGLISH_VOICE_PROFILES
)
AVAILABLE_SPANISH_VOICES: tuple[str, ...] = tuple(p.voice_id for p in SPANISH_VOICE_PROFILES)
AVAILABLE_ENGLISH_VOICES: tuple[str, ...] = tuple(p.voice_id for p in ENGLISH_VOICE_PROFILES)
_DEPRECATED_SPANISH_VOICES: frozenset[str] = frozenset({"es_MX-ald-medium", "es_MX-ald-x_low"})


def get_voices_for_language(language: str) -> tuple[SpanishVoiceProfile, ...]:
    """The voices offered for 'es' (Spanish) or 'en' (English): online ones first, then local."""
    if str(language).lower().startswith("en"):
        return ONLINE_ENGLISH_VOICE_PROFILES + ENGLISH_VOICE_PROFILES
    return ONLINE_SPANISH_VOICE_PROFILES + SPANISH_VOICE_PROFILES


def voice_menu_label(profile: SpanishVoiceProfile) -> str:
    """What the voice menu shows: the name, and whether the voice is online (its sentences are
    sent to the service) or speaks on this computer."""
    origin = f"online ({profile.accent})" if profile.online_voice else "offline"
    return f"{profile.persona_name} · {origin}"


def resolve_voice_profile(
    voice_id: str,
    target_lang: str | None = None,
) -> SpanishVoiceProfile:
    """Resolve any Spanish or English named voice profile with clean fallback/migration."""
    cleaned = (voice_id or "").strip()
    if cleaned in _DEPRECATED_SPANISH_VOICES:
        return SPANISH_VOICE_PROFILES[0]
    for profile in ALL_VOICE_PROFILES:
        if profile.voice_id == cleaned:
            return profile
    for profile in ALL_VOICE_PROFILES:
        if cleaned and profile.onnx_model_id == cleaned:
            return profile
    if ":" in cleaned:
        model_part, spk_part = cleaned.split(":", 1)
        if model_part and spk_part.isdigit():
            lang = "en" if model_part.startswith("en_") else "es"
            return SpanishVoiceProfile(
                voice_id=cleaned,
                persona_name=model_part,
                gender="Male",
                accent="Custom",
                onnx_model_id=model_part,
                speaker_id=int(spk_part),
                natural_length_scale=1.0,
                language=lang,  # type: ignore[arg-type]
            )
    if target_lang and str(target_lang).lower().startswith("en"):
        return ENGLISH_VOICE_PROFILES[0]
    return SPANISH_VOICE_PROFILES[0]


def resolve_spanish_voice_profile(voice_id: str) -> SpanishVoiceProfile:
    """Resolve a human-named Spanish voice profile, auto-migrating deprecated voices."""
    return resolve_voice_profile(voice_id, target_lang="es")


def pick_voice_for_gender(
    gender: str,
    target_lang: str = "es",
    current_voice_id: str | None = None,
) -> SpanishVoiceProfile:
    """Pick a curated voice matching detected speaker gender ('Male' or 'Female')."""
    want_gender = "Female" if str(gender).lower().startswith("f") else "Male"
    lang_norm = "en" if str(target_lang).lower().startswith("en") else "es"

    if current_voice_id:
        cur = resolve_voice_profile(current_voice_id, target_lang=lang_norm)
        if cur.language == lang_norm and cur.gender == want_gender:
            return cur

    candidates = get_voices_for_language(lang_norm)
    if current_voice_id:
        # Stay with the kind of voice in use: online with online, local with local.
        online = bool(resolve_voice_profile(current_voice_id, target_lang=lang_norm).online_voice)
        candidates = tuple(vp for vp in candidates if bool(vp.online_voice) == online) + candidates
    else:
        candidates = tuple(vp for vp in candidates if not vp.online_voice) + candidates
    for vp in candidates:
        if vp.gender == want_gender:
            return vp
    return candidates[0]


def _whisper_model_for(whisper_model: str, source_lang: str) -> str:
    """The reader model a language needs: an English-only one cannot read Spanish."""
    if str(source_lang).lower().startswith("es") and whisper_model.endswith(".en"):
        return "small" if "medium" in whisper_model or "small" in whisper_model else "base"
    return whisper_model


def _whisper_is_here(whisper_model: str, folder: Path) -> bool:
    """Whether that reader model is already on this machine; nothing is fetched to find out."""
    try:
        from faster_whisper.utils import download_model

        download_model(whisper_model, local_files_only=True, cache_dir=str(folder))
        return True
    except Exception:
        return False


class LocalModelManager:
    """Thread-safe lazy loader and local disk cache manager for ASR, MT, and TTS engines."""

    def __init__(self, cache_root: Path | None = None) -> None:
        self._root = cache_root or (Path(user_cache_dir("traductor", appauthor=False)) / "models")
        self._whisper_dir = self._root / "whisper"
        self._nllb_dir = self._root / "nllb-200-600m-ct2-int8"
        self._piper_dir = self._root / "piper"
        for folder in (self._whisper_dir, self._nllb_dir, self._piper_dir):
            folder.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._loaded_whisper_key: str | None = None
        self._asr: FasterWhisperRecognizer | None = None
        self._mt: TextTranslatorPort | None = None
        self._loaded_voice_key: str | None = None
        self._tts: SpeechSynthesizerPort | None = None
        # Keep a few loaded voices warm in RAM so Male <-> Female switches take 0 ms.
        self._tts_cache: dict[str, SpeechSynthesizerPort] = {}
        # Online voices are light and remember who spoke last, so they are kept for good.
        self._online_voices: dict[str, EdgeNeuralSynthesizer] = {}

    @property
    def cache_root(self) -> Path:
        return self._root

    def create_vad(self) -> SileroOnnxVad:
        return SileroOnnxVad()

    def ensure_all_loaded(
        self,
        whisper_model: str = "small.en",
        spanish_voice: str = "es_ES-davefx-medium",
        on_progress: Callable[[str], None] | None = None,
    ) -> tuple[FasterWhisperRecognizer, TextTranslatorPort, SpeechSynthesizerPort]:
        with self._lock:
            asr = self._ensure_asr_unlocked(whisper_model, on_progress)
            mt = self._ensure_mt_unlocked(on_progress)
            tts = self._ensure_tts_unlocked(spanish_voice, on_progress)
            return asr, mt, tts

    def get_asr(
        self,
        whisper_model: str = "small.en",
        source_lang: str = "en",
    ) -> FasterWhisperRecognizer:
        with self._lock:
            return self._ensure_asr_unlocked(_whisper_model_for(whisper_model, source_lang), None)

    def load_what_is_here(
        self,
        whisper_model: str = "small.en",
        source_lang: str = "en",
        voice_id: str = "es_ES-davefx-medium",
    ) -> list[str]:
        """Load the reader, the translator and the voice that are already on this machine.

        Meant for when the app opens, so the first dub does not wait for them. Nothing is
        downloaded: what is missing is fetched when a dub first needs it, as before. Returns what
        was loaded (``reader``, ``translator``, ``voice``); one that fails is left out, never
        raised. The lock is taken once per model, so a dub that starts meanwhile waits for one.
        """
        reader = _whisper_model_for(whisper_model, source_lang)
        steps: tuple[tuple[str, Callable[[], bool], Callable[[], object]], ...] = (
            (
                "reader",
                lambda: _whisper_is_here(reader, self._whisper_dir),
                lambda: self._ensure_asr_unlocked(reader, None),
            ),
            (
                "translator",
                lambda: (self._nllb_dir / "model.bin").exists(),
                lambda: self._ensure_mt_unlocked(None),
            ),
            (
                "voice",
                lambda: self._voice_is_here(voice_id),
                lambda: self._ensure_tts_unlocked(voice_id, None),
            ),
        )
        loaded: list[str] = []
        for name, is_here, load in steps:
            try:
                if not is_here():
                    continue
                with self._lock:
                    load()
                loaded.append(name)
            except Exception:
                continue
        return loaded

    def _voice_is_here(self, voice_id: str) -> bool:
        """Whether a voice needs no download: an online one is as present as its local stand-in."""
        profile = resolve_voice_profile(voice_id)
        if profile.online_voice:
            profile = resolve_voice_profile(profile.fallback_voice_id, target_lang=profile.language)
        return all(
            (self._piper_dir / f"{profile.onnx_model_id}{ending}").exists()
            for ending in (".onnx", ".onnx.json")
        )

    def get_mt(self) -> TextTranslatorPort:
        with self._lock:
            return self._ensure_mt_unlocked(None)

    def get_tts(self, voice_id: str = "es_ES-davefx-medium") -> SpeechSynthesizerPort:
        with self._lock:
            return self._ensure_tts_unlocked(voice_id, None)

    def voice_engine_state(self, voice_id: str) -> tuple[str, str]:
        """Who speaks for this voice: ``("local", "")``, ``("online", "")`` or ``("fallback", why)``."""
        profile = resolve_voice_profile(voice_id)
        if not profile.online_voice:
            return "local", ""
        # Read without the manager's lock: it is held for as long as a voice downloads or loads.
        loaded = self._online_voices.get(profile.voice_id)
        return loaded.engine_state() if loaded is not None else ("online", "")

    def inspect_cache_health(self) -> tuple[bool, str]:
        """Inspect local disk cache for the Doctor diagnostics panel."""
        has_nllb = (self._nllb_dir / "model.bin").exists()
        cached_voices = sorted(p.stem for p in self._piper_dir.glob("*.onnx"))
        if has_nllb and cached_voices:
            return True, f"Ready ({len(cached_voices)} local voices + NLLB)"
        if has_nllb:
            return False, "Translator ready; download a voice via 'Test Voice'"
        return False, "Not downloaded yet (~650 MB)"

    def _ensure_asr_unlocked(
        self,
        whisper_model: str,
        on_progress: Callable[[str], None] | None,
    ) -> FasterWhisperRecognizer:
        if self._asr is not None and self._loaded_whisper_key == whisper_model:
            return self._asr
        if on_progress:
            on_progress(f"Loading local Whisper ({whisper_model} INT8)...")
        with naming_a_web_filter():
            self._asr = FasterWhisperRecognizer(
                model_size=whisper_model, cache_dir=self._whisper_dir
            )
        self._loaded_whisper_key = whisper_model
        return self._asr

    def _ensure_mt_unlocked(
        self,
        on_progress: Callable[[str], None] | None,
    ) -> TextTranslatorPort:
        if self._mt is not None:
            return self._mt

        # Meta NLLB-200 distilled 600M INT8 is the only translator
        nllb_bin = self._nllb_dir / "model.bin"
        if not nllb_bin.exists():
            if on_progress:
                on_progress(
                    "Downloading Meta NLLB-200 600M INT8 translator (~615 MB, one-time)..."
                )
            with naming_a_web_filter():
                snapshot_download(
                    repo_id=NLLB_CT2_REPO_ID,
                    local_dir=str(self._nllb_dir),
                    allow_patterns=[
                        "config.json",
                        "model.bin",
                        "sentencepiece.bpe.model",
                        "shared_vocabulary.txt",
                    ],
                )
        elif on_progress:
            on_progress("Loading Meta NLLB-200 600M INT8 translator...")

        self._mt = NllbCTranslate2Translator(model_dir=self._nllb_dir)
        return self._mt

    def _ensure_tts_unlocked(
        self,
        voice_id: str,
        on_progress: Callable[[str], None] | None,
    ) -> SpeechSynthesizerPort:
        profile = resolve_voice_profile(voice_id)
        cached = self._online_voices.get(profile.voice_id) or self._tts_cache.get(profile.voice_id)
        if cached is not None:
            self._tts = cached
            self._loaded_voice_key = profile.voice_id
            return cached

        if profile.online_voice:
            # The local voice is loaded first, so it is ready before the network is ever needed.
            fallback_profile = resolve_voice_profile(profile.fallback_voice_id, target_lang=profile.language)
            fallback = self._ensure_tts_unlocked(fallback_profile.voice_id, on_progress)
            online = EdgeNeuralSynthesizer(
                voice_name=profile.online_voice,
                fallback=fallback,
                fallback_length_scale=fallback_profile.natural_length_scale,
            )
            self._online_voices[profile.voice_id] = online
            self._tts = online
            self._loaded_voice_key = profile.voice_id
            return online

        onnx_path = self._piper_dir / f"{profile.onnx_model_id}.onnx"
        json_path = self._piper_dir / f"{profile.onnx_model_id}.onnx.json"
        lang_label = "English" if profile.language == "en" else "Spanish"
        if not (onnx_path.exists() and json_path.exists()):
            if on_progress:
                on_progress(
                    f"Downloading {lang_label} voice {profile.persona_name} "
                    f"({profile.onnx_model_id})..."
                )
            with naming_a_web_filter():
                download_voice(profile.onnx_model_id, self._piper_dir)
        elif on_progress:
            on_progress(
                f"Loading {lang_label} voice {profile.persona_name} ({profile.gender})..."
            )

        synth = PiperSpanishSynthesizer(
            voice_onnx_path=onnx_path,
            speaker_id=profile.speaker_id,
        )
        self._remember_voice(profile.voice_id, synth)
        return synth

    def _remember_voice(self, voice_id: str, synth: SpeechSynthesizerPort) -> None:
        if len(self._tts_cache) >= 6:
            oldest_key = next(iter(self._tts_cache))
            del self._tts_cache[oldest_key]
        self._tts_cache[voice_id] = synth
        self._tts = synth
        self._loaded_voice_key = voice_id
