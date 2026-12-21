"""Hexagonal port protocols decoupling application logic from OS audio and ML runtimes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from traductor.domain.models import (
    AppConfig,
    AudioEndpoint,
    CaptureSink,
    MediaClockSnapshot,
    RecoveryState,
)

FloatAudio = NDArray[np.float32]


class AudioDeviceCatalogPort(Protocol):
    def list_endpoints(self, force_rescan: bool = False) -> list[AudioEndpoint]: ...


class OsAudioRouterPort(Protocol):
    def supports_auto_routing(self) -> bool: ...

    def get_default_output_device_id(self) -> str | None: ...

    def get_default_output_device_name(self) -> str | None: ...

    def set_default_output_device(self, device_id_or_name: str) -> bool: ...

    def is_default_output_silenced(self) -> bool | None:
        """Whether the system's own output is muted or at no volume; None when it cannot be read."""
        ...

    def unsilence_default_output(self, wanted_level: float = 0.0) -> bool:
        """Give the system's output its sound back; `wanted_level` (0 to 1) only where it had none."""
        ...


class AudioCaptureStreamPort(Protocol):
    def start(self, sink: CaptureSink, on_frames: Callable[[FloatAudio], None]) -> None: ...

    def stop(self) -> None: ...


class AudioPlaybackStreamPort(Protocol):
    def play_pcm(
        self,
        output_device_id: str,
        samples: FloatAudio,
        sample_rate: int,
    ) -> None: ...

    def stop(self) -> None: ...


class MediaTransportPort(Protocol):
    def pause_media(self) -> bool: ...

    def resume_media(self) -> bool: ...

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot | None: ...


class VadPort(Protocol):
    def reset(self) -> None: ...

    def speech_probability(self, frame_16k: FloatAudio) -> float: ...


class SpeechRecognizerPort(Protocol):
    def transcribe_english(
        self,
        audio_16k: FloatAudio,
    ) -> str: ...


class TextTranslatorPort(Protocol):
    def translate_en_to_es(self, english_text: str) -> str: ...


class SpeechSynthesizerPort(Protocol):
    def synthesize_spanish(
        self,
        spanish_text: str,
        length_scale: float = 1.0,
    ) -> tuple[FloatAudio, int]: ...


class ConfigStorePort(Protocol):
    def load_config(self) -> AppConfig: ...

    def save_config(self, config: AppConfig) -> None: ...

    def load_recovery_state(self) -> RecoveryState | None: ...

    def save_recovery_state(self, state: RecoveryState) -> None: ...

    def clear_recovery_state(self) -> None: ...
