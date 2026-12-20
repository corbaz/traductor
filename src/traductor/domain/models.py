"""Core domain entities for the local headset live audio translator."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

SinkMode = Literal["virtual_cable", "wasapi_loopback"]
VoiceGender = Literal["Male", "Female"]
VoiceLanguage = Literal["es", "en"]
TranslationDirection = Literal["en_to_es", "es_to_en"]


@dataclass(frozen=True)
class SpanishVoiceProfile:
    voice_id: str
    persona_name: str
    gender: VoiceGender
    accent: str
    onnx_model_id: str
    speaker_id: int | None = None
    natural_length_scale: float = 1.0
    language: VoiceLanguage = "es"
    # Online voices only: the service's voice name, and the local voice that speaks when the
    # service cannot. Both are empty for a local voice.
    online_voice: str = ""
    fallback_voice_id: str = ""

    @property
    def display_label(self) -> str:
        return f"{self.persona_name} — {self.gender} ({self.accent})"


VoiceProfile = SpanishVoiceProfile


class SessionStatus(str, Enum):
    IDLE = "idle"
    PREPARING = "preparing"
    ACTIVE = "active"
    ERROR = "error"


@dataclass(frozen=True)
class AudioEndpoint:
    id: str
    name: str
    host_api: str
    is_input: bool
    is_output: bool
    default_sample_rate: int
    channels: int
    is_loopback: bool = False
    is_virtual_sink: bool = False
    system_device_id: str | None = None


@dataclass(frozen=True)
class HeadsetProfile:
    profile_id: str
    display_name: str
    output_device_id: str
    output_device_name: str
    mic_device_id: str | None = None
    mic_device_name: str | None = None
    system_output_device_id: str | None = None

    @property
    def has_paired_microphone(self) -> bool:
        return bool(self.mic_device_id)


@dataclass(frozen=True)
class CaptureSink:
    sink_output_id: str
    sink_output_name: str
    capture_input_id: str
    capture_input_name: str
    mode: SinkMode
    system_sink_output_id: str | None = None

    @property
    def display_label(self) -> str:
        if self.mode == "virtual_cable":
            return f"{self.sink_output_name} (Virtual Silent Cable)"
        return f"{self.sink_output_name} (Secondary Silent WASAPI Sink)"


@dataclass(frozen=True)
class TranslationEvent:
    source_text: str
    translated_text: str
    asr_ms: float
    mt_ms: float
    tts_ms: float
    total_ms: float


@dataclass(frozen=True)
class MediaClockSnapshot:
    app_id: str
    title: str
    artist: str
    position_sec: float
    duration_sec: float
    is_playing: bool
    source_url: str | None = None


@dataclass(frozen=True)
class AppConfig:
    selected_profile_id: str = ""
    headset_output_id: str = ""
    headset_output_name: str = ""
    headset_mic_id: str | None = None
    headset_mic_name: str | None = None
    sink_output_id: str = ""
    sink_output_name: str = ""
    capture_input_id: str = ""
    sink_mode: SinkMode = "virtual_cable"
    whisper_model: str = "small.en"
    direction: TranslationDirection = "en_to_es"
    spanish_voice: str = "es_ES-davefx-medium"
    english_voice: str = "en_US-ryan-high"
    # The voice the viewer chose by hand for each kind of speaker: {"es:Female": voice id, ...}.
    voice_by_gender: dict[str, str] = field(default_factory=dict)
    speech_length_scale: float = 1.0
    auto_pause_media: bool = False
    show_floating_subtitles: bool = True
    subtitle_pos_x: int | None = None
    subtitle_pos_y: int | None = None


@dataclass(frozen=True)
class RecoveryState:
    previous_default_output_id: str
    previous_default_output_name: str
    active_sink_output_id: str
