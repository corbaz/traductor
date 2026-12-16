"""Real-time multi-threaded orchestrator for muting source audio and playing Spanish in headset."""

from __future__ import annotations

import atexit
import queue
import threading
import time
from collections.abc import Callable

from traductor.adapters.audio.dsp import estimate_speaker_gender_from_pcm
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.vad_segmenter import VadPhraseSegmenter
from traductor.domain.models import (
    CaptureSink,
    HeadsetProfile,
    SessionStatus,
    TranslationEvent,
)
from traductor.domain.ports import (
    AudioCaptureStreamPort,
    AudioPlaybackStreamPort,
    FloatAudio,
    MediaTransportPort,
    SpeechRecognizerPort,
    SpeechSynthesizerPort,
    TextTranslatorPort,
    VadPort,
)


class LiveTranslationOrchestrator:
    """Coordinates silent sink routing, VAD phrase capture, local EN->ES ML, and headset output."""

    def __init__(
        self,
        route_guard: AudioRouteGuard,
        capture_stream: AudioCaptureStreamPort,
        playback_stream: AudioPlaybackStreamPort,
        vad_factory: Callable[[], VadPort],
        asr_provider: Callable[[], SpeechRecognizerPort],
        mt_provider: Callable[[], TextTranslatorPort],
        tts_provider: Callable[[], SpeechSynthesizerPort],
        media_transport: MediaTransportPort | None = None,
        on_status: Callable[[SessionStatus], None] | None = None,
        on_translation: Callable[[TranslationEvent], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_info: Callable[[str], None] | None = None,
        on_speaker_gender_detected: Callable[[str], None] | None = None,
    ) -> None:
        self._route_guard = route_guard
        self._capture = capture_stream
        self._playback = playback_stream
        self._vad_factory = vad_factory
        self._asr_provider = asr_provider
        self._mt_provider = mt_provider
        self._tts_provider = tts_provider
        self._media_transport = media_transport

        self._on_status = on_status
        self._on_translation = on_translation
        self._on_error = on_error
        self._on_info = on_info
        self._on_speaker_gender_detected = on_speaker_gender_detected

        self._status = SessionStatus.IDLE
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._paused_cond = threading.Condition()
        self._paused_remainder: tuple[FloatAudio, int] | None = None
        self._flush_generation = 0

        self._phrase_queue: queue.Queue[FloatAudio | None] = queue.Queue(maxsize=12)
        self._playback_queue: queue.Queue[tuple[FloatAudio, int] | None] = queue.Queue(maxsize=12)

        self._inference_thread: threading.Thread | None = None
        self._playback_thread: threading.Thread | None = None
        self._segmenter: VadPhraseSegmenter | None = None
        self._segmenter_lock = threading.Lock()
        self._music_mode = False
        self._auto_pause_media = False
        self._capture_gated = False
        self._headset_output_id = ""
        self._source_lang = "en"
        self._target_lang = "es"
        self._active_tts: SpeechSynthesizerPort | None = None
        self._active_base_scale = 1.0
        self._auto_gender_match = True
        self._manual_voice_override = False
        self._last_reported_gender: str | None = None

        atexit.register(self._safe_atexit_cleanup)

    @property
    def status(self) -> SessionStatus:
        return self._status

    @property
    def music_mode(self) -> bool:
        return self._music_mode

    @property
    def auto_pause_media(self) -> bool:
        return self._auto_pause_media

    @property
    def is_paused(self) -> bool:
        return self._paused_event.is_set()

    def set_paused(self, paused: bool) -> None:
        """Immediately pause or resume headset playback, inference, and capture."""
        want_paused = bool(paused)
        should_stop_playback = False
        with self._paused_cond:
            if want_paused == self._paused_event.is_set():
                return
            if want_paused:
                self._paused_event.set()
                self._capture_gated = True
                should_stop_playback = True
            else:
                self._paused_event.clear()
                self._capture_gated = False
            self._paused_cond.notify_all()
        if should_stop_playback:
            with self._segmenter_lock:
                if self._segmenter is not None:
                    self._segmenter.reset()
            try:
                self._playback.stop()
            except Exception:
                pass

    def flush_pending(self) -> None:
        """Abort current clip and discard queued phrases/audio on timeline seek or video change."""
        with self._paused_cond:
            self._flush_generation += 1
            self._paused_remainder = None
            self._paused_cond.notify_all()
        with self._segmenter_lock:
            if self._segmenter is not None:
                self._segmenter.reset()
        self._drain_queues()
        try:
            self._playback.stop()
        except Exception:
            pass

    def _wait_while_paused(self) -> None:
        with self._paused_cond:
            while self._paused_event.is_set() and not self._stop_event.is_set():
                self._paused_cond.wait(timeout=0.15)

    def _play_interruptible(
        self,
        output_device_id: str,
        samples: FloatAudio,
        sample_rate: int,
        should_abort: Callable[[], bool],
    ) -> float:
        try:
            played = self._playback.play_pcm(  # type: ignore[call-arg]
                output_device_id=output_device_id,
                samples=samples,
                sample_rate=sample_rate,
                should_abort=should_abort,
            )
            if isinstance(played, (int, float)):
                return float(played)
            return (samples.shape[0] / float(sample_rate)) if sample_rate > 0 else 0.0
        except TypeError:
            self._playback.play_pcm(
                output_device_id=output_device_id,
                samples=samples,
                sample_rate=sample_rate,
            )
            return (samples.shape[0] / float(sample_rate)) if sample_rate > 0 else 0.0

    def set_music_mode(self, enabled: bool) -> None:
        """Toggle Music / Song Lyrics Mode live without interrupting an active session."""
        self._music_mode = bool(enabled)
        with self._segmenter_lock:
            if self._segmenter is not None:
                self._segmenter.set_music_mode(self._music_mode)

    def set_auto_pause_media(self, enabled: bool) -> None:
        """Toggle phrase-by-phrase Auto-Pause Video Sync Mode live."""
        self._auto_pause_media = bool(enabled)
        if not self._auto_pause_media:
            self._capture_gated = False

    def set_auto_gender_match(self, enabled: bool) -> None:
        self._auto_gender_match = bool(enabled)

    def switch_voice_live(
        self,
        new_base_length_scale: float | None = None,
        manual: bool = False,
    ) -> None:
        if manual:
            self._manual_voice_override = True
        if self._status != SessionStatus.ACTIVE or self._stop_event.is_set():
            return
        self._active_tts = self._tts_provider()
        if new_base_length_scale is not None:
            self._active_base_scale = float(new_base_length_scale)

    def start(
        self,
        headset: HeadsetProfile,
        sink: CaptureSink,
        base_length_scale: float = 1.0,
        music_mode: bool = False,
        auto_pause_media: bool = False,
        direction: str = "en_to_es",
        auto_gender_match: bool = True,
    ) -> None:
        with self._lock:
            if self._status in (SessionStatus.PREPARING, SessionStatus.ACTIVE):
                return
            self._set_status(SessionStatus.PREPARING)

        try:
            self._music_mode = bool(music_mode)
            self._auto_pause_media = bool(auto_pause_media)
            self._auto_gender_match = bool(auto_gender_match)
            self._manual_voice_override = False
            self._last_reported_gender = None
            self._active_base_scale = float(base_length_scale)
            self._capture_gated = False
            self._headset_output_id = headset.output_device_id
            if direction == "es_to_en":
                self._source_lang, self._target_lang = "es", "en"
            else:
                self._source_lang, self._target_lang = "en", "es"

            if self._on_info:
                self._on_info("Preparing local speech models...")
            asr = self._asr_provider()
            mt = self._mt_provider()
            tts = self._tts_provider()
            self._active_tts = tts
            vad = self._vad_factory()
            segmenter = VadPhraseSegmenter(
                vad=vad,
                min_silence_seconds=0.42 if self._auto_pause_media else 0.50,
                max_speech_seconds=4.4 if self._auto_pause_media else 5.8,
                music_mode=self._music_mode,
            )

            self._drain_queues()
            self._stop_event.clear()
            with self._paused_cond:
                self._paused_event.clear()
                self._paused_remainder = None
                self._flush_generation += 1
                self._paused_cond.notify_all()
            self._segmenter = segmenter

            # Switch OS default audio to silent sink so English original is muted to user's ears
            self._route_guard.activate_silent_sink(headset=headset, sink=sink)

            self._playback_thread = threading.Thread(
                target=self._playback_loop,
                args=(headset.output_device_id,),
                name="traductor-headset-playback",
                daemon=True,
            )
            self._inference_thread = threading.Thread(
                target=self._inference_loop,
                args=(asr, mt, tts, base_length_scale, headset.output_device_id),
                name="traductor-local-inference",
                daemon=True,
            )
            self._playback_thread.start()
            self._inference_thread.start()

            self._capture.start(sink=sink, on_frames=self._handle_captured_frames)
            with self._lock:
                self._set_status(SessionStatus.ACTIVE)
            if self._on_info:
                mode_note = " [Auto-Pause Sync]" if self._auto_pause_media else ""
                self._on_info(
                    f"Live translating EN -> ES into {headset.display_name}{mode_note}."
                )
        except Exception as exc:
            self._capture.stop()
            self._stop_event.set()
            self._route_guard.restore_previous_output()
            with self._lock:
                self._set_status(SessionStatus.ERROR)
            if self._on_error:
                self._on_error(str(exc))
            raise

    def stop(self) -> None:
        with self._lock:
            if self._status == SessionStatus.IDLE:
                self._route_guard.restore_previous_output()
                return

        self._stop_event.set()
        self._capture_gated = False
        with self._paused_cond:
            self._paused_event.clear()
            self._paused_remainder = None
            self._flush_generation += 1
            self._paused_cond.notify_all()
        self._capture.stop()
        self._playback.stop()

        # Unblock worker threads promptly
        self._push_nonblocking(self._phrase_queue, None)
        self._push_nonblocking(self._playback_queue, None)

        if self._inference_thread is not None and self._inference_thread.is_alive():
            self._inference_thread.join(timeout=2.0)
        if self._playback_thread is not None and self._playback_thread.is_alive():
            self._playback_thread.join(timeout=2.0)

        self._inference_thread = None
        self._playback_thread = None
        self._drain_queues()
        self._route_guard.restore_previous_output()

        with self._lock:
            self._set_status(SessionStatus.IDLE)
        if self._on_info:
            self._on_info("Stopped translation and restored normal headset audio.")

    def _handle_captured_frames(self, samples_16k: FloatAudio) -> None:
        if (
            self._stop_event.is_set()
            or self._paused_event.is_set()
            or self._segmenter is None
            or self._capture_gated
        ):
            return
        with self._segmenter_lock:
            if self._capture_gated:
                return
            phrases = self._segmenter.push_samples(samples_16k)
            if phrases and self._auto_pause_media:
                # Gate further incoming browser fade-out frames until this phrase finishes
                self._capture_gated = True
                self._segmenter.reset()
                phrases = [phrases[0]]

        for phrase in phrases:
            if self._stop_event.is_set():
                break
            if self._phrase_queue.full():
                try:
                    self._phrase_queue.get_nowait()
                except queue.Empty:
                    pass
            self._push_nonblocking(self._phrase_queue, phrase)

    def _inference_loop(
        self,
        asr: SpeechRecognizerPort,
        mt: TextTranslatorPort,
        tts: SpeechSynthesizerPort,
        base_length_scale: float,
        headset_output_id: str,
    ) -> None:
        while not self._stop_event.is_set():
            self._wait_while_paused()
            if self._stop_event.is_set():
                break
            flush_gen = self._flush_generation
            try:
                phrase = self._phrase_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if phrase is None or self._stop_event.is_set():
                break
            if self._paused_event.is_set() or self._flush_generation != flush_gen:
                continue

            sync_pause_mode = self._auto_pause_media and self._media_transport is not None
            paused_by_us = False
            if sync_pause_mode and self._media_transport is not None:
                self._capture_gated = True
                paused_by_us = self._media_transport.pause_media()

            try:
                t0 = time.perf_counter()
                if (
                    self._auto_gender_match
                    and not self._manual_voice_override
                    and self._on_speaker_gender_detected is not None
                ):
                    detected = estimate_speaker_gender_from_pcm(phrase, sample_rate=16000)
                    if detected and detected != self._last_reported_gender:
                        self._last_reported_gender = detected
                        self._on_speaker_gender_detected(detected)

                if hasattr(asr, "transcribe"):
                    source_text = asr.transcribe(  # type: ignore[attr-defined]
                        phrase,
                        source_lang=self._source_lang,
                        music_mode=self._music_mode,
                    )
                else:
                    try:
                        source_text = asr.transcribe_english(phrase, music_mode=self._music_mode)
                    except TypeError:
                        source_text = asr.transcribe_english(phrase)
                if not source_text or self._stop_event.is_set():
                    continue
                t1 = time.perf_counter()

                if hasattr(mt, "translate"):
                    translated_text = mt.translate(  # type: ignore[attr-defined]
                        source_text,
                        source_lang=self._source_lang,
                        target_lang=self._target_lang,
                    )
                else:
                    translated_text = mt.translate_en_to_es(source_text)
                if not translated_text or self._stop_event.is_set():
                    continue
                t2 = time.perf_counter()

                cur_scale = self._active_base_scale
                if sync_pause_mode:
                    # Video is paused waiting for us: speak calmly at natural speed
                    effective_scale = cur_scale
                else:
                    backlog = self._phrase_queue.qsize() + self._playback_queue.qsize()
                    effective_scale = cur_scale
                    if backlog >= 2:
                        effective_scale = max(0.74, cur_scale * 0.80)
                    elif backlog == 1:
                        effective_scale = max(0.80, cur_scale * 0.90)

                active_tts = self._active_tts or tts
                pcm, sample_rate = active_tts.synthesize_spanish(
                    translated_text,
                    length_scale=effective_scale,
                )
                t3 = time.perf_counter()

                if (
                    self._stop_event.is_set()
                    or self._paused_event.is_set()
                    or self._flush_generation != flush_gen
                ):
                    continue

                if self._on_translation:
                    self._on_translation(
                        TranslationEvent(
                            source_text=source_text,
                            translated_text=translated_text,
                            asr_ms=round((t1 - t0) * 1000.0, 1),
                            mt_ms=round((t2 - t1) * 1000.0, 1),
                            tts_ms=round((t3 - t2) * 1000.0, 1),
                            total_ms=round((t3 - t0) * 1000.0, 1),
                        )
                    )

                if pcm.size > 0 and not self._stop_event.is_set():
                    if sync_pause_mode:
                        # Block until headset finishes speaking the Spanish phrase (aborting on pause/seek)
                        self._play_interruptible(
                            output_device_id=headset_output_id,
                            samples=pcm,
                            sample_rate=sample_rate,
                            should_abort=lambda fg=flush_gen: (
                                self._stop_event.is_set()
                                or self._paused_event.is_set()
                                or self._flush_generation != fg
                            ),
                        )
                    else:
                        if self._playback_queue.full():
                            try:
                                self._playback_queue.get_nowait()
                            except queue.Empty:
                                pass
                        self._push_nonblocking(self._playback_queue, (pcm, sample_rate))
            except Exception as exc:
                if self._on_error and not self._stop_event.is_set():
                    self._on_error(f"Translation pipeline warning: {exc}")
            finally:
                if sync_pause_mode:
                    with self._segmenter_lock:
                        if self._segmenter is not None:
                            self._segmenter.reset()
                        if not self._paused_event.is_set():
                            self._capture_gated = False
                    if (
                        paused_by_us
                        and self._media_transport is not None
                        and not self._stop_event.is_set()
                        and not self._paused_event.is_set()
                    ):
                        self._media_transport.resume_media()

    def _playback_loop(self, headset_output_id: str) -> None:
        while not self._stop_event.is_set():
            self._wait_while_paused()
            if self._stop_event.is_set():
                break

            item: tuple[FloatAudio, int] | None = None
            with self._paused_cond:
                if self._paused_remainder is not None:
                    item = self._paused_remainder
                    self._paused_remainder = None
                flush_gen = self._flush_generation

            if item is None:
                try:
                    item = self._playback_queue.get(timeout=0.25)
                except queue.Empty:
                    continue
                if item is None or self._stop_event.is_set():
                    break
                with self._paused_cond:
                    if self._flush_generation != flush_gen:
                        continue
                    if self._paused_event.is_set():
                        self._paused_remainder = item
                        continue

            pcm, sample_rate = item
            try:
                played_sec = self._play_interruptible(
                    output_device_id=headset_output_id,
                    samples=pcm,
                    sample_rate=sample_rate,
                    should_abort=lambda fg=flush_gen: (
                        self._stop_event.is_set()
                        or self._paused_event.is_set()
                        or self._flush_generation != fg
                    ),
                )
                if self._paused_event.is_set() and not self._stop_event.is_set():
                    consumed = int(round(played_sec * sample_rate))
                    if sample_rate > 0 and consumed < pcm.shape[0] - int(sample_rate * 0.15):
                        with self._paused_cond:
                            if self._flush_generation == flush_gen and self._paused_event.is_set():
                                self._paused_remainder = (pcm[consumed:], sample_rate)
            except Exception as exc:
                if self._on_error and not self._stop_event.is_set():
                    self._on_error(f"Headset playback error: {exc}")

    def _set_status(self, new_status: SessionStatus) -> None:
        self._status = new_status
        if self._on_status:
            self._on_status(new_status)

    def _drain_queues(self) -> None:
        for q in (self._phrase_queue, self._playback_queue):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break

    @staticmethod
    def _push_nonblocking(q: queue.Queue, item: object) -> None:
        try:
            q.put_nowait(item)
        except queue.Full:
            pass

    def _safe_atexit_cleanup(self) -> None:
        try:
            self.stop()
        except Exception:
            try:
                self._route_guard.restore_previous_output()
            except Exception:
                pass
