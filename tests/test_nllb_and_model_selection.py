import json
import os
from pathlib import Path

from traductor.adapters.ml.nllb_mt import (
    NLLB_SOURCE_LANG,
    NLLB_TARGET_LANG,
    strip_nllb_special_tokens,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.model_manager import (
    AVAILABLE_TRANSLATION_MODELS,
    AVAILABLE_WHISPER_MODELS,
    LocalModelManager,
)
from traductor.domain.models import AppConfig


def test_app_config_defaults_to_nllb_600m_and_migrates_legacy_json(tmp_path: Path) -> None:
    # Simulate an existing config.json written before translation_model existed
    legacy_json = {
        "selected_profile_id": "g432",
        "headset_output_id": "sd:11",
        "whisper_model": "base.en",
    }
    (tmp_path / "config.json").write_text(json.dumps(legacy_json), encoding="utf-8")

    store = JsonConfigStore(config_dir=tmp_path)
    loaded = store.load_config()
    assert loaded.translation_model == "nllb-600m"
    assert "distil-medium.en" in AVAILABLE_WHISPER_MODELS
    assert "nllb-600m" in AVAILABLE_TRANSLATION_MODELS
    assert "opus-mt" in AVAILABLE_TRANSLATION_MODELS


def test_strip_nllb_special_tokens_removes_lang_codes_and_eos() -> None:
    raw = [NLLB_TARGET_LANG, "▁Es", "▁pan", "▁comido", ".", "</s>", "<pad>"]
    cleaned = strip_nllb_special_tokens(raw)
    assert cleaned == ["▁Es", "▁pan", "▁comido", "."]
    assert NLLB_SOURCE_LANG == "eng_Latn"
    assert NLLB_TARGET_LANG == "spa_Latn"


def test_control_panel_exposes_translator_model_selector() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from traductor.ui.control_panel import ControlPanelWindow

    _ = QApplication.instance() or QApplication([])
    panel = ControlPanelWindow(
        on_toggle_translation=lambda: None,
        on_refresh_devices=lambda: None,
        on_install_virtual_cable=lambda: None,
        on_selection_changed=lambda: None,
        on_quit_app=lambda: None,
    )
    panel.populate_devices(
        [],
        [],
        AppConfig(whisper_model="distil-medium.en", translation_model="nllb-600m"),
    )
    assert panel.selected_whisper_model() == "distil-medium.en"
    assert panel.selected_translation_model() == "nllb-600m"
    panel.force_close()


def test_nllb_600m_translates_idiomatic_english_on_cpu() -> None:
    manager = LocalModelManager()
    nllb = manager.get_mt("nllb-600m")
    out = nllb.translate_en_to_es(
        "Don't worry about setting this up, it's really easy once you understand the basics."
    )
    assert out
    assert "spa_Latn" not in out
    assert "eng_Latn" not in out
    assert any(w in out.lower() for w in ("preocup", "fácil", "sencill", "básic", "entend"))
