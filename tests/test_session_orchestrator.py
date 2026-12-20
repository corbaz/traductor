import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.session_orchestrator import LiveTranslationOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile, SessionStatus, TranslationEvent
from traductor.domain.ports import FloatAudio


class FakeRouter:
    def __init__(self) -> None:
        self.default_out = "sys-g432"

    def supports_auto_routing(self) -> bool:
        return True

    def get_default_output_device_id(self) -> str | None:
        return self.default_out

    def get_default_output_device_name(self) -> str | None:
        return "Altavoces (G432 Gaming Headset)"

    def set_default_output_device(self, device_id_or_name: str) -> bool:
        self.default_out = device_id_or_name
        return True


class FakeCaptureStream:
    def __init__(self) -> None:
        self._cb: Callable[[FloatAudio], None] | None = None
        self.started = False

    def start(self, sink: CaptureSink, on_frames: Callable[[FloatAudio], None]) -> None:
        del sink
        self._cb = on_frames
        self.started = True

    def emit(self, samples: FloatAudio) -> None:
        if self._cb is not None:
            self._cb(samples)

    def stop(self) -> None:
        self.started = False
        self._cb = None


class FakePlaybackStream:
    def __init__(self) -> None:
        self.played: list[tuple[str, int, int]] = []
        self.event = threading.Event()

    def play_pcm(self, output_device_id: str, samples: FloatAudio, sample_rate: int) -> None:
        self.played.append((output_device_id, int(samples.shape[0]), sample_rate))
        self.event.set()

    def stop(self) -> None:
        pass


class AlwaysSpeechThenSilenceVad:
    def __init__(self) -> None:
        self.count = 0

    def reset(self) -> None:
        self.count = 0

    def speech_probability(self, frame_16k: FloatAudio) -> float:
        del frame_16k
        self.count += 1
        return 0.95 if self.count <= 22 else 0.02


class FakeAsr:
    def transcribe_english(self, audio_16k: FloatAudio) -> str:
        assert audio_16k.shape[0] > 0
        return "Welcome to our architecture tutorial."


class FakeMt:
    def translate_en_to_es(self, english_text: str) -> str:
        assert "architecture" in english_text
        return "Bienvenido a nuestro tutorial de arquitectura."


class FakeTts:
    def __init__(self) -> None:
        self.scales: list[float] = []

    def synthesize_spanish(
        self,
        spanish_text: str,
        length_scale: float = 1.0,
    ) -> tuple[FloatAudio, int]:
        assert "arquitectura" in spanish_text
        self.scales.append(length_scale)
        return np.full(2205, 0.2, dtype=np.float32), 22050


def test_orchestrator_mutes_via_sink_translates_and_plays_to_headset(tmp_path: Path) -> None:
    store = JsonConfigStore(config_dir=tmp_path)
    router = FakeRouter()
    guard = AudioRouteGuard(router=router, config_store=store)
    capture = FakeCaptureStream()
    playback = FakePlaybackStream()
    tts = FakeTts()

    events: list[TranslationEvent] = []
    statuses: list[SessionStatus] = []

    orchestrator = LiveTranslationOrchestrator(
        route_guard=guard,
        capture_stream=capture,
        playback_stream=playback,
        vad_factory=AlwaysSpeechThenSilenceVad,
        asr_provider=lambda: FakeAsr(),
        mt_provider=lambda: FakeMt(),
        tts_provider=lambda: tts,
        on_status=statuses.append,
        on_translation=events.append,
    )

    headset = HeadsetProfile(
        profile_id="g432",
        display_name="G432 Gaming Headset",
        output_device_id="sd:11",
        output_device_name="Altavoces (G432 Gaming Headset)",
        mic_device_id="sd:12",
        mic_device_name="Micrófono (G432 Gaming Headset)",
        system_output_device_id="sys-g432",
    )
    sink = CaptureSink(
        sink_output_id="sd:10",
        sink_output_name="Beyond TV",
        capture_input_id="wpatch:13",
        capture_input_name="Beyond TV [Loopback]",
        mode="wasapi_loopback",
        system_sink_output_id="sys-tv",
    )

    orchestrator.start(headset=headset, sink=sink, base_length_scale=0.95)
    assert router.default_out == "sys-tv"
    assert orchestrator.status == SessionStatus.ACTIVE

    # Feed 22 frames of speech + 16 frames of silence (38 * 512 samples)
    for _ in range(38):
        capture.emit(np.full(512, 0.25, dtype=np.float32))

    assert playback.event.wait(timeout=3.0)
    time.sleep(0.05)

    assert len(events) == 1
    assert events[0].source_text == "Welcome to our architecture tutorial."
    assert events[0].translated_text == "Bienvenido a nuestro tutorial de arquitectura."
    assert playback.played[0][0] == "sd:11"

    orchestrator.stop()
    assert orchestrator.status == SessionStatus.IDLE
    assert router.default_out == "sys-g432"


class _SpanishAsr:
    def __init__(self) -> None:
        self.langs: list[str] = []

    def transcribe(self, audio_16k: FloatAudio, source_lang: str = "en") -> str:
        del audio_16k
        self.langs.append(source_lang)
        return "Bienvenidos a nuestro tutorial de arquitectura."


class _MtNeverAsked:
    def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
        raise AssertionError(f"asked to translate {text!r} from {source_lang} to {target_lang}")

    def translate_en_to_es(self, english_text: str) -> str:
        raise AssertionError(f"asked to translate {english_text!r}")


def test_sound_in_spanish_is_said_again_in_spanish_without_translating(tmp_path: Path) -> None:
    capture = FakeCaptureStream()
    playback = FakePlaybackStream()
    asr = _SpanishAsr()
    tts = FakeTts()
    events: list[TranslationEvent] = []
    orchestrator = LiveTranslationOrchestrator(
        route_guard=AudioRouteGuard(router=FakeRouter(), config_store=JsonConfigStore(config_dir=tmp_path)),
        capture_stream=capture,
        playback_stream=playback,
        vad_factory=AlwaysSpeechThenSilenceVad,
        asr_provider=lambda: asr,
        mt_provider=lambda: _MtNeverAsked(),
        tts_provider=lambda: tts,
        on_translation=events.append,
    )
    orchestrator.start(
        headset=HeadsetProfile("g432", "G432", "sd:11", "Altavoces", "sd:12", "Mic", system_output_device_id="sys-g432"),
        sink=CaptureSink("sd:10", "TV", "wpatch:13", "TV [Loopback]", "wasapi_loopback", system_sink_output_id="sys-tv"),
        base_length_scale=1.0,
        direction="es_to_es",
    )
    try:
        for _ in range(38):
            capture.emit(np.full(512, 0.25, dtype=np.float32))
        assert playback.event.wait(timeout=3.0)
        time.sleep(0.05)
    finally:
        orchestrator.stop()

    assert asr.langs == ["es"]  # heard as Spanish
    assert len(events) == 1
    assert events[0].source_text == events[0].translated_text == "Bienvenidos a nuestro tutorial de arquitectura."
    assert len(tts.scales) == 1  # and spoken once, with our voice
