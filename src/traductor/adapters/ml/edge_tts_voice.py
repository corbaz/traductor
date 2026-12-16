"""Online neural voices (Microsoft Edge's read-aloud service, through ``edge-tts``) with a local fallback.

Each sentence spoken by one of these voices is sent as text to Microsoft's servers. Nothing is
sent while a local voice is selected. The service is free and unofficial, so it may fail or change
without notice: a sentence the service cannot speak in time is spoken by the local voice instead.
From then on the local voice speaks every sentence at once, and the service is tried again aside,
every so often and less and less often, without ever holding a sentence back.
"""

from __future__ import annotations

import asyncio
import io
import math
import threading
import time
from collections.abc import Callable

import numpy as np

from traductor.adapters.audio.dsp import trim_audio_silence
from traductor.domain.ports import FloatAudio, SpeechSynthesizerPort

ONLINE_SAMPLE_RATE = 24_000  # the service answers with 24 kHz mono MP3

_CONNECT_TIMEOUT_SEC = 4
_RECEIVE_TIMEOUT_SEC = 6
_BASE_TIMEOUT_SEC = 6.0
_TIMEOUT_PER_CHAR_SEC = 0.04
_MAX_TIMEOUT_SEC = 15.0
_DEFAULT_RETRY_AFTER_SEC = 30.0
_DEFAULT_MAX_RETRY_AFTER_SEC = 300.0
# The local voice is normalized to full scale; the online one arrives quieter.
_TARGET_PEAK = 0.9
_MAX_GAIN = 4.0

FetchMp3 = Callable[[str, str, str], bytes]
DecodeMp3 = Callable[[bytes], tuple[FloatAudio, int]]


def rate_for_length_scale(length_scale: float) -> str:
    """The service's rate setting ("+30%") for a length scale (1 / 1.30): its pace is linear."""
    try:
        scale = float(length_scale)
    except (TypeError, ValueError):
        return "+0%"
    if not math.isfinite(scale) or scale <= 0.0:
        return "+0%"
    percent = int(round((1.0 / scale - 1.0) * 100.0))
    return f"{max(-50, min(100, percent)):+d}%"


def deadline_for(text: str) -> float:
    """How long a sentence is waited for: longer sentences take the service longer to speak."""
    return min(_MAX_TIMEOUT_SEC, _BASE_TIMEOUT_SEC + _TIMEOUT_PER_CHAR_SEC * len(text))


def decode_mp3(data: bytes) -> tuple[FloatAudio, int]:
    """Decodes MP3 bytes to mono float PCM at the file's own sample rate."""
    import av

    parts: list[np.ndarray] = []
    sample_rate = ONLINE_SAMPLE_RATE
    with av.open(io.BytesIO(data), mode="r", format="mp3") as container:
        resampler = av.AudioResampler(format="fltp", layout="mono")
        frames = list(container.decode(audio=0)) + [None]
        for frame in frames:
            for out in resampler.resample(frame):
                sample_rate = int(out.sample_rate)
                parts.append(np.asarray(out.to_ndarray(), dtype=np.float32).reshape(-1))
    if not parts:
        return np.empty(0, dtype=np.float32), sample_rate
    return np.concatenate(parts).astype(np.float32, copy=False), sample_rate


def fetch_mp3_from_edge(text: str, voice: str, rate: str) -> bytes:
    """Asks the service to speak one text and returns the MP3 it streams back."""
    import edge_tts

    async def _collect() -> bytes:
        speech = edge_tts.Communicate(
            text,
            voice,
            rate=rate,
            connect_timeout=_CONNECT_TIMEOUT_SEC,
            receive_timeout=_RECEIVE_TIMEOUT_SEC,
        )
        audio = bytearray()
        async for chunk in speech.stream():
            if chunk["type"] == "audio":
                audio += chunk["data"]
        return bytes(audio)

    return asyncio.run(_collect())


class EdgeNeuralSynthesizer:
    """Speaks with an online voice and hands a sentence to the local voice whenever that fails."""

    def __init__(
        self,
        voice_name: str,
        fallback: SpeechSynthesizerPort,
        fallback_length_scale: float = 1.0,
        fetch_mp3: FetchMp3 = fetch_mp3_from_edge,
        decode: DecodeMp3 = decode_mp3,
        timeout_sec: float | None = None,
        retry_after_sec: float = _DEFAULT_RETRY_AFTER_SEC,
        max_retry_after_sec: float = _DEFAULT_MAX_RETRY_AFTER_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._voice_name = voice_name
        self._fallback = fallback
        # The local voice's own natural scale: the pace asked for is relative to each voice's.
        self._fallback_length_scale = float(fallback_length_scale)
        self._fetch = fetch_mp3
        self._decode = decode
        self._timeout_sec = None if timeout_sec is None else float(timeout_sec)
        self._retry_after_sec = float(retry_after_sec)
        self._max_retry_after_sec = max(float(max_retry_after_sec), float(retry_after_sec))
        self._clock = clock
        self._lock = threading.Lock()
        self._retry_at = 0.0
        self._quiet_sec = self._retry_after_sec  # grows while the service stays down
        self._failure = ""
        self._probe: threading.Thread | None = None

    def engine_state(self) -> tuple[str, str]:
        """``("online", "")`` or ``("fallback", why)``: who spoke the last sentence."""
        with self._lock:
            return ("fallback", self._failure) if self._failure else ("online", "")

    def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0) -> tuple[FloatAudio, int]:
        cleaned = spanish_text.strip()
        if not cleaned:
            return np.empty(0, dtype=np.float32), ONLINE_SAMPLE_RATE

        with self._lock:
            failing = bool(self._failure)
        if not failing:
            try:
                pcm, sample_rate = self._speak_online(cleaned, length_scale)
            except Exception as exc:  # network, service, timeout, audio: the local voice takes over
                self._note_failure(exc, still_down=False)
            else:
                self._note_success()
                return pcm, sample_rate
        else:
            self._try_again_aside(cleaned, length_scale)

        return self._fallback.synthesize_spanish(
            cleaned,
            length_scale=float(length_scale) * self._fallback_length_scale,
        )

    def _try_again_aside(self, text: str, length_scale: float) -> None:
        """Once the quiet period is over, asks the service again on its own thread."""
        with self._lock:
            if self._clock() < self._retry_at or (self._probe is not None and self._probe.is_alive()):
                return

            def _work() -> None:
                try:
                    self._speak_online(text, length_scale)
                except Exception as exc:
                    self._note_failure(exc, still_down=True)
                else:
                    self._note_success()

            self._retry_at = self._clock() + self._quiet_sec
            self._probe = threading.Thread(target=_work, name="traductor-online-voice-retry", daemon=True)
            self._probe.start()

    def _note_failure(self, exc: Exception, still_down: bool) -> None:
        with self._lock:
            if still_down:
                self._quiet_sec = min(self._max_retry_after_sec, self._quiet_sec * 2.0)
            self._failure = (str(exc).strip() or type(exc).__name__)[:120]
            self._retry_at = self._clock() + self._quiet_sec

    def _note_success(self) -> None:
        with self._lock:
            self._failure = ""
            self._retry_at = 0.0
            self._quiet_sec = self._retry_after_sec

    def _speak_online(self, text: str, length_scale: float) -> tuple[FloatAudio, int]:
        mp3 = self._fetch_in_time(text, rate_for_length_scale(length_scale))
        if not mp3:
            raise RuntimeError("the online voice service sent no audio")
        pcm, sample_rate = self._decode(mp3)
        pcm = trim_audio_silence(pcm, sample_rate=sample_rate)
        if pcm.size == 0 or sample_rate <= 0:
            raise RuntimeError("the online voice service sent only silence")
        peak = float(np.abs(pcm).max())
        if peak > 1e-4:
            pcm = (pcm * min(_MAX_GAIN, _TARGET_PEAK / peak)).astype(np.float32, copy=False)
        return pcm, int(sample_rate)

    def _fetch_in_time(self, text: str, rate: str) -> bytes:
        """Runs the request on its own thread so a silent service never holds the dub back."""
        answer: dict[str, object] = {}
        done = threading.Event()

        def _work() -> None:
            try:
                answer["data"] = self._fetch(text, self._voice_name, rate)
            except BaseException as exc:  # noqa: BLE001 - reported to the caller below
                answer["error"] = exc
            finally:
                done.set()

        threading.Thread(target=_work, name="traductor-online-voice", daemon=True).start()
        if not done.wait(deadline_for(text) if self._timeout_sec is None else self._timeout_sec):
            raise TimeoutError("the online voice service did not answer in time")
        error = answer.get("error")
        if isinstance(error, BaseException):
            raise error if isinstance(error, Exception) else RuntimeError(str(error) or type(error).__name__)
        data = answer.get("data")
        return data if isinstance(data, bytes) else b""
