"""Real-time audio capture from silent sinks and targeted PCM playback to the user's headset."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

import numpy as np
import sounddevice as sd

from traductor.adapters.audio.dsp import format_for_output_device, normalize_to_mono_16k
from traductor.domain.models import CaptureSink
from traductor.domain.ports import FloatAudio


def _stream_latency_sec(stream: object) -> float:
    """The length of an output stream's buffer, 0.0 when the stream does not say."""
    try:
        latency = float(getattr(stream, "latency", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return latency if 0.0 < latency < 5.0 else 0.0


def _parse_sd_index(device_id: str) -> int:
    if device_id.startswith("sd:"):
        return int(device_id.split(":", 1)[1])
    return int(device_id)


class UnifiedAudioCaptureStream:
    """Captures 16 kHz mono float32 PCM from virtual cables (PortAudio) or WASAPI Loopback."""

    def __init__(self) -> None:
        self._sd_stream: sd.InputStream | None = None
        self._pa_instance = None
        self._pa_stream = None
        self._lock = threading.Lock()

    def start(self, sink: CaptureSink, on_frames: Callable[[FloatAudio], None]) -> None:
        self.stop()
        with self._lock:
            if sink.capture_input_id.startswith("wpatch:") and sys.platform == "win32":
                self._start_wasapi_loopback(sink.capture_input_id, on_frames)
            else:
                self._start_sounddevice_input(sink.capture_input_id, on_frames)

    def _start_sounddevice_input(
        self,
        capture_input_id: str,
        on_frames: Callable[[FloatAudio], None],
    ) -> None:
        dev_idx = _parse_sd_index(capture_input_id)
        info = sd.query_devices(dev_idx)
        native_rate = int(round(float(info["default_samplerate"])))
        channels = max(1, min(int(info["max_input_channels"]), 2))
        blocksize = max(512, int(native_rate * 0.032))

        def _callback(indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
            del frames, time_info, status
            mono_16k = normalize_to_mono_16k(indata.copy(), source_rate=native_rate)
            if mono_16k.size > 0:
                on_frames(mono_16k)

        stream = sd.InputStream(
            device=dev_idx,
            samplerate=native_rate,
            channels=channels,
            dtype="float32",
            blocksize=blocksize,
            callback=_callback,
        )
        stream.start()
        self._sd_stream = stream

    def _start_wasapi_loopback(
        self,
        capture_input_id: str,
        on_frames: Callable[[FloatAudio], None],
    ) -> None:
        import pyaudiowpatch as pyaudio

        dev_idx = int(capture_input_id.split(":", 1)[1])
        pa = pyaudio.PyAudio()
        info = pa.get_device_info_by_index(dev_idx)
        native_rate = int(round(float(info["defaultSampleRate"])))
        channels = max(1, int(info["maxInputChannels"]))
        frames_per_buffer = max(512, int(native_rate * 0.032))

        def _pa_callback(
            in_data: bytes | None,
            frame_count: int,
            time_info: dict[str, float],
            status_flags: int,
        ) -> tuple[None, int]:
            del frame_count, time_info, status_flags
            if in_data:
                raw = np.frombuffer(in_data, dtype=np.float32)
                if channels > 1 and raw.size >= channels:
                    usable = (raw.size // channels) * channels
                    shaped = raw[:usable].reshape(-1, channels)
                else:
                    shaped = raw
                mono_16k = normalize_to_mono_16k(shaped, source_rate=native_rate)
                if mono_16k.size > 0:
                    on_frames(mono_16k)
            return (None, pyaudio.paContinue)

        stream = pa.open(
            format=pyaudio.paFloat32,
            channels=channels,
            rate=native_rate,
            input=True,
            input_device_index=dev_idx,
            frames_per_buffer=frames_per_buffer,
            stream_callback=_pa_callback,
        )
        stream.start_stream()
        self._pa_instance = pa
        self._pa_stream = stream

    def stop(self) -> None:
        with self._lock:
            if self._sd_stream is not None:
                try:
                    self._sd_stream.stop()
                    self._sd_stream.close()
                except Exception:
                    pass
                self._sd_stream = None

            if self._pa_stream is not None:
                try:
                    self._pa_stream.stop_stream()
                    self._pa_stream.close()
                except Exception:
                    pass
                self._pa_stream = None

            if self._pa_instance is not None:
                try:
                    self._pa_instance.terminate()
                except Exception:
                    pass
                self._pa_instance = None


# How much speech the headset stream holds ahead of what is heard. The device's shortest buffer
# (22 ms on WASAPI) ran dry whenever a write was held up by other threads (94 to 141 ms measured),
# and the voice crackled. A pause still cuts at once: the buffer is thrown away, not played out.
_OUTPUT_BUFFER_SEC = 0.25


class DirectHeadsetPlaybackStream:
    """Plays synthesized Spanish PCM strictly to the user's selected headset over a warm stream."""

    def __init__(self) -> None:
        self._abort_event = threading.Event()
        self._play_lock = threading.Lock()
        self._out_stream: sd.OutputStream | None = None
        self._stream_key: tuple[int, int, int] | None = None
        self._volume = 1.0

    def set_volume(self, volume: float) -> None:
        """How loud what is played is, 0.0 to 1.0; heard from the next 25 ms block on."""
        try:
            value = float(volume)
        except (TypeError, ValueError):
            return
        if value != value:  # not a number
            value = 1.0
        self._volume = min(1.0, max(0.0, value))

    def _ensure_warm_stream(
        self,
        dev_idx: int,
        target_rate: int,
        channels: int,
    ) -> sd.OutputStream:
        desired_key = (dev_idx, target_rate, channels)
        if (
            self._out_stream is not None
            and self._stream_key == desired_key
            and self._out_stream.active
        ):
            return self._out_stream

        self._close_stream_unlocked()
        try:
            stream = sd.OutputStream(
                device=dev_idx,
                samplerate=target_rate,
                channels=channels,
                dtype="float32",
                latency=_OUTPUT_BUFFER_SEC,
            )
        except Exception:
            stream = sd.OutputStream(
                device=dev_idx,
                samplerate=target_rate,
                channels=channels,
                dtype="float32",
            )
        stream.start()
        self._out_stream = stream
        self._stream_key = desired_key
        return stream

    def _close_stream_unlocked(self) -> None:
        if self._out_stream is not None:
            try:
                self._out_stream.stop()
                self._out_stream.close()
            except Exception:
                pass
            self._out_stream = None
            self._stream_key = None

    def _abort_stream_unlocked(self) -> None:
        if self._out_stream is not None:
            try:
                self._out_stream.abort()
                self._out_stream.close()
            except Exception:
                pass
            self._out_stream = None
            self._stream_key = None

    def play_pcm(
        self,
        output_device_id: str,
        samples: FloatAudio,
        sample_rate: int,
        should_abort: Callable[[], bool] | None = None,
    ) -> float:
        if samples.size == 0 or (should_abort is not None and should_abort()):
            return 0.0
        self._abort_event.clear()
        dev_idx = _parse_sd_index(output_device_id)
        info = sd.query_devices(dev_idx)
        target_rate = int(round(float(info["default_samplerate"])))
        target_channels = max(1, min(int(info["max_output_channels"]), 2))

        formatted = format_for_output_device(
            mono_samples=samples,
            source_rate=sample_rate,
            target_rate=target_rate,
            target_channels=target_channels,
        )
        if formatted.shape[0] == 0:
            return 0.0

        # 25ms micro-blocks + low-latency stream allow <30ms instant cut on pause or seek.
        chunk_frames = max(256, int(target_rate * 0.025))
        played_frames = 0
        unheard_frames = 0
        with self._play_lock:
            try:
                if self._abort_event.is_set() or (should_abort is not None and should_abort()):
                    self._abort_stream_unlocked()
                    return 0.0
                out_stream = self._ensure_warm_stream(dev_idx, target_rate, formatted.shape[1])
                cursor = 0
                total = formatted.shape[0]
                while cursor < total:
                    if self._abort_event.is_set() or (should_abort is not None and should_abort()):
                        # abort() throws the buffer away at once: what was still in it was never
                        # heard, so it is not counted as played (it is said when the video resumes).
                        unheard_frames = int(_stream_latency_sec(out_stream) * target_rate)
                        self._abort_stream_unlocked()
                        break
                    end = min(cursor + chunk_frames, total)
                    block = formatted[cursor:end]
                    volume = self._volume
                    if volume != 1.0:
                        block = block * np.float32(volume)
                    out_stream.write(np.ascontiguousarray(block))
                    cursor = end
                    played_frames = cursor
                # Everything is handed over, but its end is still in the buffer: stay until it has
                # been heard, so a pause in that last moment still cuts it.
                drain_until = time.monotonic() + (_stream_latency_sec(out_stream) if cursor >= total else 0.0)
                while self._out_stream is not None:
                    left = drain_until - time.monotonic()
                    if left <= 0.0:
                        break
                    if self._abort_event.is_set() or (should_abort is not None and should_abort()):
                        unheard_frames = int(left * target_rate)
                        self._abort_stream_unlocked()
                        break
                    time.sleep(min(0.01, left))
            except Exception:
                self._abort_stream_unlocked()
                raise
        heard_frames = max(0, played_frames - unheard_frames)
        return heard_frames / float(target_rate) if target_rate > 0 else 0.0

    def stop(self) -> None:
        self._abort_event.set()
        with self._play_lock:
            self._abort_stream_unlocked()
