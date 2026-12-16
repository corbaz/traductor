import json
from pathlib import Path

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.model_manager import pick_voice_for_gender

REMOVED_NAMES = (
    "music_mode",
    "auto_gender_match",
    "estimate_speaker_gender_from_pcm",
    "MarianCTranslate2Translator",
    "marian_mt",
    "opus-mt",
    "selected_translation_model",
    "selected_whisper_model",
    "distil-medium",
)


def test_no_removed_feature_name_remains_in_source_tree() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "traductor"
    offenders: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        if path.name == "marian_mt.py":
            # The module is deleted separately; its own text names the removed feature.
            continue
        text = path.read_text(encoding="utf-8")
        for name in REMOVED_NAMES:
            if name in text:
                offenders.append(f"{path.relative_to(src_root)}: {name}")
    assert offenders == []


def test_old_config_with_removed_keys_still_loads_and_keeps_remaining_values(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "music_mode": True,
                "auto_gender_match": True,
                "translation_model": "opus-mt",
                "direction": "es_to_en",
                "spanish_voice": "es_MX-claude-high",
            }
        ),
        encoding="utf-8",
    )
    loaded = JsonConfigStore(config_dir=tmp_path).load_config()
    assert loaded.direction == "es_to_en"
    assert loaded.spanish_voice == "es_MX-claude-high"


def test_on_video_gender_button_path_still_picks_a_female_spanish_voice() -> None:
    voice = pick_voice_for_gender("Female", target_lang="es", current_voice_id="es_ES-davefx-medium")
    assert voice.gender == "Female"
    assert voice.language == "es"
