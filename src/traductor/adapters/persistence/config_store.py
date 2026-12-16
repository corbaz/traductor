"""JSON persistence for headset selection and crash-safe OS audio restoration."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from platformdirs import user_config_dir

from traductor.domain.models import AppConfig, RecoveryState


class JsonConfigStore:
    def __init__(self, config_dir: Path | None = None) -> None:
        self._dir = config_dir or Path(user_config_dir("traductor", appauthor=False))
        self._dir.mkdir(parents=True, exist_ok=True)
        self._config_path = self._dir / "config.json"
        self._recovery_path = self._dir / "recovery_state.json"

    @property
    def config_dir(self) -> Path:
        return self._dir

    def load_config(self) -> AppConfig:
        if not self._config_path.exists():
            return AppConfig()
        try:
            raw = json.loads(self._config_path.read_text(encoding="utf-8"))
            allowed = AppConfig.__dataclass_fields__.keys()
            filtered = {k: v for k, v in raw.items() if k in allowed}
            if filtered.get("whisper_model") == "distil-medium.en":
                filtered["whisper_model"] = "small.en"
            return AppConfig(**filtered)
        except (OSError, json.JSONDecodeError, TypeError):
            return AppConfig()

    def save_config(self, config: AppConfig) -> None:
        self._atomic_write_json(self._config_path, asdict(config))

    def load_recovery_state(self) -> RecoveryState | None:
        if not self._recovery_path.exists():
            return None
        try:
            raw = json.loads(self._recovery_path.read_text(encoding="utf-8"))
            return RecoveryState(
                previous_default_output_id=str(raw["previous_default_output_id"]),
                previous_default_output_name=str(raw["previous_default_output_name"]),
                active_sink_output_id=str(raw["active_sink_output_id"]),
            )
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            return None

    def save_recovery_state(self, state: RecoveryState) -> None:
        self._atomic_write_json(self._recovery_path, asdict(state))

    def clear_recovery_state(self) -> None:
        try:
            self._recovery_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _atomic_write_json(self, target: Path, payload: dict[str, object]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(target.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(target)
