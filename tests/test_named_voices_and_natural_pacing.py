import numpy as np

from traductor.application.model_manager import (
    SPANISH_VOICE_PROFILES,
    LocalModelManager,
    resolve_spanish_voice_profile,
)


def test_spanish_voice_catalog_has_human_named_male_and_female_profiles() -> None:
    labels = [p.display_label for p in SPANISH_VOICE_PROFILES]
    genders = {p.gender for p in SPANISH_VOICE_PROFILES}

    assert "Male" in genders and "Female" in genders
    assert any("Pedro" in lbl for lbl in labels)
    assert any("Natalia" in lbl for lbl in labels)
    assert any("Daniela" in lbl for lbl in labels)

    pedro = resolve_spanish_voice_profile("es_ES-sharvard-medium:0")
    natalia = resolve_spanish_voice_profile("es_ES-sharvard-medium:1")
    assert pedro.onnx_model_id == "es_ES-sharvard-medium"
    assert pedro.speaker_id == 0
    assert natalia.onnx_model_id == "es_ES-sharvard-medium"
    assert natalia.speaker_id == 1

    # Deprecated robotic "es_MX-ald-medium" ("Alejandro") is removed and migrates cleanly
    assert all(p.persona_name != "Alejandro" for p in SPANISH_VOICE_PROFILES)
    assert all(p.voice_id != "es_MX-ald-medium" for p in SPANISH_VOICE_PROFILES)
    legacy = resolve_spanish_voice_profile("es_MX-ald-medium")
    assert legacy.onnx_model_id != "es_MX-ald-medium"


def test_pedro_and_natalia_synthesize_distinct_spanish_voices_locally() -> None:
    mgr = LocalModelManager()
    pedro_tts = mgr.get_tts("es_ES-sharvard-medium:0")
    natalia_tts = mgr.get_tts("es_ES-sharvard-medium:1")

    shared_phrase = "Hola, esta es una prueba local de voz en español."
    pcm_m, sr_m = pedro_tts.synthesize_spanish(shared_phrase, length_scale=1.0)
    pcm_f, sr_f = natalia_tts.synthesize_spanish(shared_phrase, length_scale=1.0)

    assert sr_m >= 16000 and sr_f >= 16000
    assert pcm_m.dtype == np.float32 and pcm_f.dtype == np.float32
    assert pcm_m.shape[0] > sr_m // 2
    assert pcm_f.shape[0] > sr_f // 2
    overlap = min(pcm_m.shape[0], pcm_f.shape[0])
    assert not np.allclose(pcm_m[:overlap], pcm_f[:overlap], atol=1e-3)
