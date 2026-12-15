from pathlib import Path

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.domain.models import AppConfig, RecoveryState


def test_persists_and_reloads_app_config_with_headset_and_mic(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    cfg = AppConfig(
        selected_profile_id="g432",
        headset_output_id="win-out-g432",
        headset_output_name="Altavoces (G432 Gaming Headset)",
        headset_mic_id="win-in-g432",
        headset_mic_name="Micrófono (G432 Gaming Headset)",
        sink_output_id="out-vbcable",
        capture_input_id="in-vbcable",
        sink_mode="virtual_cable",
        whisper_model="base.en",
        spanish_voice="es_MX-ald-medium",
        speech_length_scale=0.95,
    )

    store.save_config(cfg)
    loaded = store.load_config()

    assert loaded == cfg
    assert loaded.headset_mic_id == "win-in-g432"


def test_persists_and_clears_crash_recovery_audio_state(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    assert store.load_recovery_state() is None

    recovery = RecoveryState(
        previous_default_output_id="win-out-g432",
        previous_default_output_name="Altavoces (G432 Gaming Headset)",
        active_sink_output_id="out-vbcable",
    )
    store.save_recovery_state(recovery)

    loaded = store.load_recovery_state()
    assert loaded == recovery

    store.clear_recovery_state()
    assert store.load_recovery_state() is None
