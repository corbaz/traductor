import json
from pathlib import Path

from traductor.adapters.ml.nllb_mt import (
    NLLB_SOURCE_LANG,
    NLLB_TARGET_LANG,
    strip_nllb_special_tokens,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.model_manager import LocalModelManager


def test_legacy_config_json_without_newer_keys_still_loads(tmp_path: Path) -> None:
    # Simulate an existing config.json written before most settings existed
    legacy_json = {
        "selected_profile_id": "g432",
        "headset_output_id": "sd:11",
        "whisper_model": "base.en",
    }
    (tmp_path / "config.json").write_text(json.dumps(legacy_json), encoding="utf-8")

    store = JsonConfigStore(config_dir=tmp_path)
    loaded = store.load_config()
    assert loaded.selected_profile_id == "g432"
    assert loaded.headset_output_id == "sd:11"
    assert loaded.whisper_model == "base.en"


def test_strip_nllb_special_tokens_removes_lang_codes_and_eos() -> None:
    raw = [NLLB_TARGET_LANG, "▁Es", "▁pan", "▁comido", ".", "</s>", "<pad>"]
    cleaned = strip_nllb_special_tokens(raw)
    assert cleaned == ["▁Es", "▁pan", "▁comido", "."]
    assert NLLB_SOURCE_LANG == "eng_Latn"
    assert NLLB_TARGET_LANG == "spa_Latn"


def test_nllb_600m_translates_idiomatic_english_on_cpu() -> None:
    manager = LocalModelManager()
    nllb = manager.get_mt()
    out = nllb.translate_en_to_es(
        "Don't worry about setting this up, it's really easy once you understand the basics."
    )
    assert out
    assert "spa_Latn" not in out
    assert "eng_Latn" not in out
    assert any(w in out.lower() for w in ("preocup", "fácil", "sencill", "básic", "entend"))
