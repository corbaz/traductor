"""YouTube dubbing orchestrator: sentences spoken ahead of time, at an even pace, on the video clock."""

from __future__ import annotations

import atexit
from collections.abc import Callable
from dataclasses import dataclass, replace
import threading
import time

from traductor.adapters.audio.dsp import speech_at_speed
from traductor.adapters.ml.glossary import extract_video_context
from traductor.adapters.youtube.audio_track_transcriber import (
    YouTubeAudioTrackSession,
    YoutubeAudioTrackTranscriber,
    merge_rolling_cues,
)
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.subtitle_sentences import sentences_from_subtitles
from traductor.adapters.youtube.transcript_fetcher import (
    RawSubtitleCue,
    SubtitleSegment,
    YoutubeTranscriptFetcher,
    coalesce_subtitle_cues,
    extract_youtube_video_id,
)
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.speaker_gender import estimate_speaker_gender
from traductor.application.dub_timeline import (
    DEFAULT_CONFIG as TIMELINE,
    SentenceLoad,
    SourceSpeechRate,
    TempoPlan,
    config_for_voice,
    plan_tempo,
)
from traductor.domain.models import (
    CaptureSink,
    HeadsetProfile,
    MediaClockSnapshot,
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

# A sentence the video has left this far behind is not spoken any more (only after a jump).
# What is ready before the video is let go: every sentence that begins in the next seconds. It
# covers the time the sentence after them takes to prepare (about 3 s measured); the rest is
# prepared while those are heard, and a sentence that is late still makes the video wait for it.
START_BUFFER_SEC = 5.0
# A first reading whose first sentence begins later than this after the start is made again.
_LATE_OPENING_SEC = 6.0
_STALE_SENTENCE_SEC = 4.0
# The video's audio is read in windows. A sentence that ends this close to a window's end was cut
# by it: it is left for the next reading. Where a window ends without speech, the next one begins
# this long before that end.
_WINDOW_EDGE_SEC = 1.5
_WINDOW_LEAD_SEC = 2.5
# How long a chunk that is not ready yet is waited for before the video is paused.
_CHUNK_GRACE_SEC = 0.35
# How long the video waits for a sentence's voice before the dub looks again at what to do.
_CHUNK_WAIT_SEC = 25.0
# One sentence that takes this long to prepare is not coming: its voice does not answer.
_CHUNK_STUCK_SEC = 90.0
# The fastest a browser plays a video. Used when the viewer's speed is not known (no browser bridge).
_MAX_VIDEO_SPEED = 4.0
# How far ahead of a sentence its pace is planned.
_PACE_LOOKAHEAD_SEC = 30.0
# A sentence is spoken a second time only when its real length moves its tempo by more than this.
_RESPEAK_TEMPO_DELTA = 0.05
# Who speaks is told from this much of the video's sound, taken where the dub starts; when that
# cannot tell (music, an opening without speech), from as much again a little further on.
_SPEAKER_SAMPLE_SEC = 45.0
_SPEAKER_SECOND_LOOK_SEC = 60.0


# How long YouTube is given to load the subtitles our voice is to read: about 3 s as a rule, 8 s for
# the translation of a long video. Those that come later are taken up in the middle of the dub.
_SUBTITLES_WAIT_SEC = 9.0


def _clock_text(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


class DubStopped(RuntimeError):
    """A dub was stopped on purpose while it was still starting: nothing failed."""


class _SameLanguage:
    """Stands in for the translator when a video is spoken again in its own language."""

    def translate(self, text: str, source_lang: str = "es", target_lang: str = "es") -> str:
        del source_lang, target_lang
        return text


class _TranslatorWhenNeeded:
    """The app's translator, loaded for the first sentence it has to translate: subtitles that are
    in Spanish already need none."""

    def __init__(self, provider: Callable[[], TextTranslatorPort]) -> None:
        self._provider = provider
        self._loaded: TextTranslatorPort | None = None
        self._terms: list[str] | None = None
        self._lock = threading.Lock()

    def set_extra_glossary(self, terms: list[str]) -> None:
        with self._lock:
            self._terms = list(terms)
            self._tell_terms()

    def _tell_terms(self) -> None:
        if self._terms is not None and hasattr(self._loaded, "set_extra_glossary"):
            self._loaded.set_extra_glossary(list(self._terms))  # type: ignore[union-attr]

    def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
        with self._lock:
            if self._loaded is None:
                self._loaded = self._provider()
                self._tell_terms()
        return self._loaded.translate(text, source_lang=source_lang, target_lang=target_lang)  # type: ignore[call-arg]


@dataclass(frozen=True)
class _VideoText:
    """What a dub says of a video, and what comes with it."""

    segments: list[SubtitleSegment]
    ready_to_say: bool = False
    """In the language of the dub already: the subtitles on the screen."""
    terms: list[str] | None = None
    """Names not to be translated, when the video's audio track told them."""
    sound: YouTubeAudioTrackSession | None = None
    """The video's audio track, to tell who speaks."""
    rolling: tuple[YouTubeAudioTrackSession, SpeechRecognizerPort, list[RawSubtitleCue], float] | None = None
    """The reading of the audio track to go on with as the video plays."""


@dataclass(frozen=True)
class BufferedDubChunk:
    segment: SubtitleSegment
    slot_sec: float
    spanish_text: str
    pcm: FloatAudio
    sample_rate: int
    mt_ms: float
    tts_ms: float
    tempo: float = 1.0

    @property
    def duration_sec(self) -> float:
        return (self.pcm.shape[0] / float(self.sample_rate)) if self.sample_rate > 0 else 0.0


class YoutubePreBufferOrchestrator:
    """Speaks a video's sentences in the target language ahead of the video clock.

    The video always plays at its own speed. Each sentence is synthesized once, at the tempo
    ``dub_timeline`` plans for it, and starts at its source start or right after the previous one.
    """

    def __init__(
        self,
        route_guard: AudioRouteGuard,
        playback_stream: AudioPlaybackStreamPort,
        media_transport: MediaTransportPort,
        transcript_fetcher: YoutubeTranscriptFetcher | object,
        mt_provider: Callable[[], TextTranslatorPort],
        tts_provider: Callable[[], SpeechSynthesizerPort],
        speed_bridge: YoutubeSpeedBridgeServer | None = None,
        capture_stream: AudioCaptureStreamPort | None = None,
        vad_factory: Callable[[], VadPort] | None = None,
        audio_transcriber: YoutubeAudioTrackTranscriber | object | None = None,
        asr_provider: Callable[[], SpeechRecognizerPort] | None = None,
        initial_buffer_seconds: float = 25.0,
        lookahead_buffer_seconds: float = 45.0,
        on_status: Callable[[SessionStatus], None] | None = None,
        on_translation: Callable[[TranslationEvent], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_info: Callable[[str], None] | None = None,
        on_detected_source: Callable[[str], None] | None = None,
        speaker_voice: Callable[[str, str], float | None] | None = None,
    ) -> None:
        """``speaker_voice(gender, video_id)`` is called once per video, before its first sentence
        is spoken, when the video's sound tells whether a man or a woman speaks (``Male`` or
        ``Female``). It picks the voice ``tts_provider`` gives from then on and returns that
        voice's length scale, or None to go on with the voice in use.
        """
        self._route_guard = route_guard
        self._playback = playback_stream
        self._media = media_transport
        self._fetcher = transcript_fetcher
        self._mt_provider = mt_provider
        self._tts_provider = tts_provider
        self._speed_bridge = speed_bridge
        self._capture_stream = capture_stream
        self._vad_factory = vad_factory
        self._audio_transcriber = audio_transcriber
        self._asr_provider = asr_provider

        self._initial_buffer_sec = max(5.0, float(initial_buffer_seconds))
        self._lookahead_buffer_sec = max(self._initial_buffer_sec, float(lookahead_buffer_seconds))

        self._on_status = on_status
        self._on_translation = on_translation
        self._on_error = on_error
        self._on_info = on_info
        self._on_detected_source = on_detected_source
        self._speaker_voice = speaker_voice

        self._status = SessionStatus.IDLE
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        # Since when the sentences being prepared only fail; None while they come out.
        self._producer_failing_since: float | None = None
        self._producer_building_since: float | None = None
        # Where the running dub's voice comes out; None while nothing is dubbed.
        self._output_device_id: str | None = None
        self._voice_volume_set: float | None = None
        self._speed_change_failed = False  # this computer cannot change our voice's speed: plan
        self._voice_follows_bar = False  # only while a dub of ours holds the output
        self._playback_abort_event = threading.Event()
        self._transport_abort_reason = ""
        self._buffer_cond = threading.Condition()

        self._segments: list[SubtitleSegment] = []
        self._buffered: dict[int, BufferedDubChunk] = {}
        self._translated_texts: dict[tuple[int, int], str] = {}
        # The subtitles on the screen our voice is reading, as the browser told them.
        self._subtitles_read: list[RawSubtitleCue] | None = None
        self._current_video_sec = 0.0
        self._target_seg_idx = 0
        self._active_media_title = ""
        self._active_video_id: str | None = None
        self._failed_video_until: dict[str, float] = {}
        self._video_generation = 0
        self._voice_generation = 0
        self._switching = False
        self._pending_voice_switch: tuple[float | None, str | None, str] | None = None
        self._active_tts: SpeechSynthesizerPort | None = None
        self._active_base_scale = 1.0
        self._active_sink: CaptureSink | None = None
        self._source_lang = "en"
        self._target_lang = "es"

        self._producer_thread: threading.Thread | None = None
        self._player_thread: threading.Thread | None = None
        self._asr_thread: threading.Thread | None = None
        self._audio_session: YouTubeAudioTrackSession | None = None
        self._audio_frontier_sec = 0.0
        self._audio_seek_request_sec: float | None = None
        self._raw_cues_accum: list[RawSubtitleCue] = []
        # Length of the video whose sentences are read from its audio as it plays; None when
        # every sentence is known from the start (captions).
        self._sentences_video_sec: float | None = None

        # Even pace: where the last planned sentence ends on the video clock, and at what pace.
        self._pace_lock = threading.Lock()
        self._pace_key: tuple[int, int, int] | None = None
        self._pace_free_sec: float | None = None
        self._pace_shared: float | None = None
        self._source_speech = SourceSpeechRate()
        self._target_speech = SourceSpeechRate()

        atexit.register(self._safe_atexit)

    @property
    def status(self) -> SessionStatus:
        return self._status

    def _query_clock(self, include_url: bool = False) -> MediaClockSnapshot | None:
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            bridge_clock = self._speed_bridge.get_live_clock()
            if bridge_clock is not None:
                return bridge_clock
        try:
            return self._media.get_media_clock(include_url=include_url)
        except TypeError:
            return self._media.get_media_clock()

    def _give_sound_back(self) -> None:
        """The video's own sound is heard again: its tab is no longer muted, the system's sound is back."""
        if self._speed_bridge is not None:
            self._speed_bridge.set_mute_original(False)
        self._voice_at_full_volume()
        self._route_guard.restore_previous_output()

    def set_output_device(self, output_device_id: str) -> None:
        """The running dub goes on through another output, the sentence being said included."""
        with self._lock:
            if self._status in (SessionStatus.ACTIVE, SessionStatus.PREPARING) and output_device_id:
                self._output_device_id = str(output_device_id)

    def _pause_video(self) -> bool:
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            self._speed_bridge.queue_action("pause")
            return True
        return self._media.pause_media()

    def _resume_video(self) -> bool:
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            self._speed_bridge.queue_action("play")
            return True
        return self._media.resume_media()

    def _resume_video_reliably(self) -> None:
        """Issue play and confirm browser video leaves paused state so it never stalls."""
        self._resume_video()
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            deadline = time.monotonic() + 0.55
            while time.monotonic() < deadline and not self._stop_event.is_set():
                clk = self._speed_bridge.get_live_clock()
                if clk is not None and clk.is_playing:
                    return
                time.sleep(0.05)
                if not self._stop_event.is_set():
                    self._speed_bridge.queue_action("play")

    def _on_bridge_transport_event(self, is_playing: bool, pos_sec: float, event_name: str) -> None:
        del pos_sec
        if event_name == "video_changed":
            self._transport_abort_reason = "video_changed"
            self._playback_abort_event.set()
        elif not is_playing or event_name == "pause":
            self._transport_abort_reason = "pause"
            self._playback_abort_event.set()
        elif event_name in ("seeking", "seeked"):
            self._transport_abort_reason = "seek"
            self._playback_abort_event.set()

    def _follow_voice_volume(self) -> None:
        """Our voice is as loud as the volume bar of the video says (its tab is muted meanwhile)."""
        set_volume = getattr(self._playback, "set_volume", None)
        if set_volume is None or self._speed_bridge is None or not self._voice_follows_bar:
            return  # a last look after the sound was given back must not turn the output down
        volume = self._speed_bridge.voice_volume
        if isinstance(volume, float) and volume != self._voice_volume_set:
            self._voice_volume_set = volume
            set_volume(volume)

    def _voice_at_full_volume(self) -> None:
        """Whatever is played next through the same output is not left turned down."""
        self._voice_follows_bar = False
        set_volume = getattr(self._playback, "set_volume", None)
        if set_volume is not None and self._voice_volume_set is not None:
            set_volume(1.0)
        self._voice_volume_set = None

    def _play_interruptible(
        self,
        output_device_id: str,
        samples: FloatAudio,
        sample_rate: int,
        should_abort: Callable[[], bool],
    ) -> float:
        """Say `samples` on the dub's output and tell how much of it was heard, in seconds of `samples`.

        `output_device_id` is the output the dub started on. When another one is chosen meanwhile,
        or the video's speed changes, what is left of the sentence goes on there, or at that speed,
        at once.
        """
        heard_sec = 0.0
        while True:
            device = self._output_device_id or output_device_id
            wanted_speed = self._voice_speed()
            rest = samples[int(heard_sec * sample_rate) :]
            if rest.shape[0] == 0:
                return heard_sec
            rest, speed = self._at_speed(rest, sample_rate, wanted_speed)
            if self._speed_change_failed:
                wanted_speed = 1.0
            # Kept once seen: what changed can be back as it was before the cut sound has closed,
            # and the rest of the sentence still has to be said.
            changed = threading.Event()

            def _cut(
                playing_on: str = device, playing_at: float = wanted_speed, changed: threading.Event = changed
            ) -> bool:
                self._follow_voice_volume()  # the bar is followed while the sentence is said
                if should_abort():
                    return True
                if (
                    self._output_device_id or output_device_id
                ) != playing_on or self._voice_speed() != playing_at:
                    changed.set()
                return changed.is_set()

            self._follow_voice_volume()
            try:
                played = self._playback.play_pcm(  # type: ignore[call-arg]
                    output_device_id=device,
                    samples=rest,
                    sample_rate=sample_rate,
                    should_abort=_cut,
                )
            except TypeError:
                # A player that cannot be interrupted says the whole of it where it started.
                self._playback.play_pcm(
                    output_device_id=device,
                    samples=rest,
                    sample_rate=sample_rate,
                )
                return samples.shape[0] / float(sample_rate) if sample_rate > 0 else 0.0
            whole_sec = rest.shape[0] / float(sample_rate)
            played_sec = float(played) if isinstance(played, (int, float)) else whole_sec
            if played_sec >= whole_sec:
                return samples.shape[0] / float(sample_rate)
            heard_sec += played_sec * speed
            if should_abort() or not changed.is_set():
                return heard_sec

    def _voice_speed(self) -> float:
        """How fast our voice is played: as fast as the video, so it stays with the subtitles."""
        return 1.0 if self._speed_change_failed else self._playback_rate()

    def _at_speed(self, samples: FloatAudio, sample_rate: int, speed: float) -> tuple[FloatAudio, float]:
        """The samples at a speed, and the speed they are at: 1.0 when it cannot be changed."""
        if speed == 1.0:
            return samples, 1.0
        try:
            changed = speech_at_speed(samples, sample_rate, speed)
        except Exception as exc:
            # Said late rather than not at all; the sentences after it are planned knowing it.
            self._speed_change_failed = True
            if self._on_info:
                self._on_info(f"Our voice cannot follow the speed of the video on this computer ({exc})")
            return samples, 1.0
        return changed, (1.0 if changed is samples else speed)  # a tail too short is left as it is

    def _fetch_cues_browser_first(
        self,
        query: str,
        source_lang: str,
        expected_duration_sec: float | None = None,
    ) -> list[RawSubtitleCue]:
        """Prefer logged-in browser captions via Speed Bridge (zero HTTP 429!), else fallback."""
        vid = extract_youtube_video_id(query)
        if (
            vid
            and self._speed_bridge is not None
            and self._speed_bridge.is_connected
            and hasattr(self._speed_bridge, "request_browser_captions")
        ):
            browser_cues = self._speed_bridge.request_browser_captions(
                vid,
                lang=source_lang,
                timeout_sec=3.8,
            )
            if browser_cues:
                return browser_cues

        if hasattr(self._fetcher, "fetch_cues"):
            if expected_duration_sec is not None:
                return self._fetcher.fetch_cues(  # type: ignore[attr-defined]
                    query,
                    source_lang=source_lang,
                    expected_duration_sec=expected_duration_sec,
                )
            return self._fetcher.fetch_cues(  # type: ignore[attr-defined]
                query,
                source_lang=source_lang,
            )
        if expected_duration_sec is not None:
            return self._fetcher.fetch_english_cues(  # type: ignore[attr-defined]
                query,
                expected_duration_sec=expected_duration_sec,
            )
        return self._fetcher.fetch_english_cues(query)  # type: ignore[attr-defined]

    def _find_segment_index_for_time(self, video_sec: float) -> int:
        for i, s in enumerate(self._segments):
            if s.end_sec >= video_sec + 0.15:
                return i
        return len(self._segments)

    def _pace_for_speaker(
        self,
        session: YouTubeAudioTrackSession,
        from_sec: float,
        stopped: Callable[[], bool] | None = None,
    ) -> float | None:
        """Tell who speaks in this video, if its sound says; the length scale of the voice picked.

        None when nobody is to be told, the sound cannot be had or does not say, or the voice in
        use goes on. A dub that is stopped (``stopped()``, the stop event otherwise) tells nobody:
        the voice picked for a speaker is kept by the app. Never raises: a dub does not fail over
        this.
        """
        read_audio = getattr(self._audio_transcriber, "read_audio", None)
        if self._speaker_voice is None or not callable(read_audio):
            return None
        halted = stopped if stopped is not None else self._stop_event.is_set
        try:
            for look_at in (from_sec, from_sec + _SPEAKER_SECOND_LOOK_SEC):
                if halted():
                    return None
                if look_at > from_sec and 0.0 < session.duration_sec < look_at + 10.0:
                    break
                gender = estimate_speaker_gender(read_audio(session, look_at, _SPEAKER_SAMPLE_SEC), 16000)
                if halted():
                    return None
                if gender is not None:
                    pace = self._speaker_voice(gender, session.video_id)
                    return None if pace is None else float(pace)
        except Exception:
            pass
        return None

    @staticmethod
    def _apply_video_glossary(mt: TextTranslatorPort, protected_terms: list[str]) -> None:
        if hasattr(mt, "set_extra_glossary"):
            try:
                mt.set_extra_glossary(list(protected_terms))  # type: ignore[attr-defined]
            except Exception:
                pass

    @staticmethod
    def _cues_to_segments(cues: list[RawSubtitleCue], start_index: int = 0) -> list[SubtitleSegment]:
        return [
            SubtitleSegment(
                index=start_index + offset,
                start_sec=cue.start_sec,
                end_sec=cue.end_sec,
                english_text=cue.text,
            )
            for offset, cue in enumerate(cues)
        ]

    def _refresh_glossary_async(
        self,
        query: str,
        mt: TextTranslatorPort,
        video_gen: int,
        base_terms: list[str],
    ) -> None:
        transcriber = self._audio_transcriber
        if transcriber is None or not hasattr(transcriber, "fetch_metadata_only"):
            return
        if extract_youtube_video_id(query) is None:
            return

        def _worker() -> None:
            try:
                _, fetched_terms = transcriber.fetch_metadata_only(query)  # type: ignore[attr-defined]
            except Exception:
                return
            if not fetched_terms or self._stop_event.is_set() or video_gen != self._video_generation:
                return
            merged: list[str] = list(base_terms)
            seen = {t.lower() for t in merged}
            for term in fetched_terms:
                if term.lower() not in seen:
                    merged.append(term)
                    seen.add(term.lower())
            self._apply_video_glossary(mt, merged)

        threading.Thread(target=_worker, name="traductor-yt-glossary", daemon=True).start()

    @staticmethod
    def _trim_incomplete_edge_cue(
        cues: list[RawSubtitleCue],
        window_start: float,
        window_end: float,
        duration_sec: float,
    ) -> tuple[list[RawSubtitleCue], float]:
        """What is kept of one reading of the audio, and where the next reading begins.

        The sentence the window's end cuts is left out. The reader gives the part of it that it
        heard, often closed with a full stop as if it were whole; kept, it would be said and then
        said again, whole, from the next reading. The next reading begins where the last sentence
        kept ends, so no word is read twice and none is left unread.
        """
        if duration_sec > 0.0 and window_end >= duration_sec - 0.5:
            return cues, window_end  # the video ends here: nothing follows to complete a sentence
        if not cues:
            return cues, window_end - _WINDOW_LEAD_SEC
        if (
            len(cues) > 1
            and cues[-1].end_sec >= window_end - _WINDOW_EDGE_SEC
            and cues[-2].end_sec >= window_start + 6.0  # the reading still goes forward
        ):
            return cues[:-1], cues[-2].end_sec
        return cues, min(window_end, max(cues[-1].end_sec, window_end - _WINDOW_LEAD_SEC))

    def _load_initial_audio_track(
        self,
        query: str,
        source_lang: str,
        start_pos: float,
        hold_at: float | None,
    ) -> tuple[YouTubeAudioTrackSession, SpeechRecognizerPort, list[RawSubtitleCue], float]:
        if self._audio_transcriber is None or self._asr_provider is None:
            raise RuntimeError("Audio-track transcriber not configured.")
        if extract_youtube_video_id(query) is None:
            raise RuntimeError("No YouTube URL available for audio-track transcription.")

        if self._on_info:
            self._on_info("Downloading the video's audio track to read its sentences...")
        if self._speed_bridge is not None:
            self._speed_bridge.set_hud_state(
                busy_message="Descargando el audio...",
                hold_paused_at=hold_at,
            )
        session = self._audio_transcriber.fetch_metadata_and_audio(  # type: ignore[attr-defined]
            query,
            source_lang=source_lang,
        )
        if self._stop_event.is_set():
            raise DubStopped("Stopped while downloading audio track.")

        if self._on_info:
            self._on_info("Reading the opening sentences...")
        if self._speed_bridge is not None:
            self._speed_bridge.set_hud_state(
                busy_message="Leyendo el comienzo...",
                hold_paused_at=hold_at,
            )
        asr = self._asr_provider()
        init_window = 22.0
        cues = list(
            self._audio_transcriber.transcribe_window(  # type: ignore[attr-defined]
                session,
                asr,
                start_sec=start_pos,
                window_sec=init_window,
            )
        )
        if cues and session.whisper_prompt and cues[0].start_sec - start_pos > _LATE_OPENING_SEC:
            # Given the video's title as a hint, the reader now and then skips the opening of a
            # window that begins in the middle of a sentence, and the video would play that long
            # with no voice. Read once more without the hint; the reading that begins earlier is
            # used, so a start that does open in silence keeps what it had.
            if self._stop_event.is_set():
                raise DubStopped("Stopped while reading the opening sentences.")
            unhinted = list(
                self._audio_transcriber.transcribe_window(  # type: ignore[attr-defined]
                    replace(session, whisper_prompt=""),
                    asr,
                    start_sec=start_pos,
                    window_sec=init_window,
                )
            )
            if unhinted and unhinted[0].start_sec < cues[0].start_sec:
                cues = unhinted
        frontier = start_pos + init_window
        if not cues and (session.duration_sec <= 0.0 or frontier < session.duration_sec - 1.0):
            second_start = max(0.0, frontier - 2.0)
            second_window = 28.0
            cues = list(
                self._audio_transcriber.transcribe_window(  # type: ignore[attr-defined]
                    session,
                    asr,
                    start_sec=second_start,
                    window_sec=second_window,
                )
            )
            cues, frontier = self._trim_incomplete_edge_cue(
                cues,
                window_start=second_start,
                window_end=second_start + second_window,
                duration_sec=session.duration_sec,
            )
        else:
            cues, frontier = self._trim_incomplete_edge_cue(
                cues,
                window_start=start_pos,
                window_end=frontier,
                duration_sec=session.duration_sec,
            )
        return session, asr, cues, frontier

    def _start_rolling_asr(
        self,
        session: YouTubeAudioTrackSession,
        asr: SpeechRecognizerPort,
        video_gen: int,
        initial_cues: list[RawSubtitleCue],
        frontier_sec: float,
    ) -> None:
        with self._buffer_cond:
            if video_gen != self._video_generation or self._stop_event.is_set():
                return
            self._audio_session = session
            self._raw_cues_accum = list(initial_cues)
            self._audio_frontier_sec = float(frontier_sec)
            self._audio_seek_request_sec = None
        self._asr_thread = threading.Thread(
            target=self._rolling_asr_loop,
            args=(session, asr, video_gen),
            name="traductor-yt-rolling-asr",
            daemon=True,
        )
        self._asr_thread.start()

    def _request_audio_seek_if_needed(self, video_sec: float) -> None:
        if self._audio_session is None:
            return
        # Only a video that has gone past what is being read: up to there the reading goes on by
        # itself, and asking for it again would read the end of a known sentence a second time.
        if video_sec > self._audio_frontier_sec + 2.0:
            self._audio_seek_request_sec = max(0.0, float(video_sec) - 1.0)

    def _rolling_asr_loop(
        self,
        session: YouTubeAudioTrackSession,
        asr: SpeechRecognizerPort,
        video_gen: int,
    ) -> None:
        transcriber = self._audio_transcriber
        if transcriber is None:
            return
        window_sec = 28.0
        empty_streak = 0
        while not self._stop_event.is_set():
            with self._buffer_cond:
                if video_gen != self._video_generation or self._audio_session is not session:
                    return
                seek_req = self._audio_seek_request_sec
                self._audio_seek_request_sec = None
                if seek_req is not None and seek_req > self._audio_frontier_sec:
                    start_sec = max(0.0, seek_req)
                    self._audio_frontier_sec = start_sec
                else:
                    frontier = self._audio_frontier_sec
                    if session.duration_sec > 0.0 and frontier >= session.duration_sec - 0.35:
                        self._buffer_cond.wait(timeout=0.35)
                        continue
                    target_horizon = max(60.0, self._current_video_sec + 90.0)
                    if frontier >= target_horizon:
                        self._buffer_cond.wait(timeout=0.25)
                        continue
                    start_sec = max(0.0, frontier)

            if session.duration_sec > 0.0 and start_sec >= session.duration_sec - 0.25:
                with self._buffer_cond:
                    if video_gen == self._video_generation:
                        self._audio_frontier_sec = session.duration_sec
                        self._buffer_cond.notify_all()
                continue

            try:
                new_cues = list(
                    transcriber.transcribe_window(  # type: ignore[attr-defined]
                        session,
                        asr,
                        start_sec=start_sec,
                        window_sec=window_sec,
                    )
                )
            except Exception as exc:
                if self._on_error and not self._stop_event.is_set():
                    self._on_error(f"Rolling transcription warning: {exc}")
                time.sleep(0.4)
                continue

            with self._buffer_cond:
                if self._stop_event.is_set() or video_gen != self._video_generation:
                    return
                next_frontier = start_sec + window_sec
                if session.duration_sec > 0.0:
                    next_frontier = min(session.duration_sec, next_frontier)
                trimmed_cues, next_frontier = self._trim_incomplete_edge_cue(
                    new_cues,
                    window_start=start_sec,
                    window_end=next_frontier,
                    duration_sec=session.duration_sec,
                )
                if trimmed_cues:
                    empty_streak = 0
                    prev_len = len(self._raw_cues_accum)
                    merged = merge_rolling_cues(self._raw_cues_accum, trimmed_cues)
                    added = merged[prev_len:]
                    if added:
                        self._raw_cues_accum = merged
                        new_segs = self._cues_to_segments(added, start_index=len(self._segments))
                        self._segments.extend(new_segs)
                else:
                    empty_streak += 1
                    if session.duration_sec <= 0.0 and empty_streak >= 3:
                        self._buffer_cond.notify_all()
                        return
                self._audio_frontier_sec = max(self._audio_frontier_sec, next_frontier)
                self._buffer_cond.notify_all()

    def restart_from_zero(self) -> None:
        """Rewind active YouTube video cleanly back to 0:00 and restart synced audio from segment 0."""
        if self._status != SessionStatus.ACTIVE or self._stop_event.is_set():
            return
        with self._buffer_cond:
            self._target_seg_idx = 0
            self._current_video_sec = 0.0
            self._transport_abort_reason = "seek"
            self._playback_abort_event.set()
            self._buffer_cond.notify_all()
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None)
            self._speed_bridge.queue_seek(0.0)
            self._speed_bridge.queue_action("play")
        if self._on_info:
            self._on_info("Restarting synced video from 0:00...")

    def switch_voice_live(
        self,
        new_base_length_scale: float | None = None,
        manual: bool = False,
        voice_gender: str | None = None,
        voice_label: str = "",
    ) -> None:
        """Schedule a clean, race-free voice hot-swap with spinner, cached MT reuse, and auto-resume."""
        del manual  # kept for callers; manual choice no longer interacts with detection
        if self._status != SessionStatus.ACTIVE or self._stop_event.is_set():
            return

        label = voice_label or "otra voz"
        if self._speed_bridge is not None:
            self._speed_bridge.set_voice_state(
                gender=voice_gender,
                busy_message=f"Cambiando a {label}...",
            )

        with self._buffer_cond:
            self._pending_voice_switch = (new_base_length_scale, voice_gender, label)
            self._transport_abort_reason = "voice_switch"
            self._playback_abort_event.set()
            self._buffer_cond.notify_all()

    def start(
        self,
        youtube_url: str,
        headset: HeadsetProfile,
        sink: CaptureSink,
        base_length_scale: float = 1.0,
        direction: str = "en_to_es",
        voice_gender: str = "Male",
        suppress_start_error_callback: bool = False,
        keep_frozen_on_error: bool = False,
        start_at_sec: float = 0.0,
        called_off: Callable[[], bool] | None = None,
    ) -> None:
        """Dub the video the browser shows, from ``start_at_sec`` on.

        ``direction`` is ``en_to_es``, ``es_to_en`` or ``es_to_es``: the last one speaks a video
        in Spanish again in Spanish with our voice, so nothing is translated.

        A start that is stopped (``stop()``, or ``called_off()`` turning true, which also covers a
        stop asked for before this start began) raises ``DubStopped`` after undoing what it did:
        the video is not left held, and the session is idle.
        """

        def _stopped() -> bool:
            return self._stop_event.is_set() or (called_off is not None and called_off())

        def _leave_if_stopped() -> None:
            if _stopped():
                raise DubStopped("Dub stopped while it was starting.")

        with self._lock:
            if self._status in (SessionStatus.PREPARING, SessionStatus.ACTIVE):
                return
            if called_off is not None and called_off():
                raise DubStopped("Dub called off before it began.")
            # Cleared here, under the lock: a stop() that comes after this is never lost.
            self._stop_event.clear()
            self._set_status(SessionStatus.PREPARING)
            self._producer_failing_since = None
            self._producer_building_since = None
            # From here on an output chosen meanwhile stands: the dub starts on it.
            self._output_device_id = headset.output_device_id
            self._voice_follows_bar = True

        start_at = max(0.0, float(start_at_sec))
        self._active_sink = sink
        self._active_base_scale = float(base_length_scale)
        if self._speed_bridge is not None:
            self._speed_bridge.set_hud_state(
                direction=direction,
                gender=voice_gender,
                busy_message="Preparando nuestra voz...",
                hold_paused_at=start_at,
            )
        if direction == "es_to_en":
            self._source_lang, self._target_lang = "es", "en"
        elif direction == "es_to_es":
            self._source_lang, self._target_lang = "es", "es"
        else:
            self._source_lang, self._target_lang = "en", "es"

        paused_at_startup = False
        try:
            self._playback_abort_event.clear()
            self._transport_abort_reason = ""
            with self._buffer_cond:
                self._video_generation += 1
                start_gen = self._video_generation
                self._switching = False
                self._pending_voice_switch = None
                self._segments = []
                self._buffered = {}
                self._translated_texts = {}
                self._subtitles_read = None
                self._active_video_id = None
                self._audio_session = None
                self._audio_frontier_sec = 0.0
                self._audio_seek_request_sec = None
                self._raw_cues_accum = []

            # 0. Silence the video's own sound at once, so none of it is heard under our dub: in
            # its tab when the tab can (nothing of it then reaches any device, whoever listens
            # to it), by moving the system's sound to the silent device otherwise.
            if self._speed_bridge is not None and self._speed_bridge.tab_can_mute:
                self._speed_bridge.set_mute_original(True)
            else:
                self._route_guard.activate_silent_sink(headset=headset, sink=sink)

            # 1. Always prioritize the LIVE ACTIVE YouTube video playing on the machine first!
            clock = self._query_clock(include_url=True)
            expected_dur: float | None = None
            start_pos = 0.0
            live_machine_query = ""
            bridge_connected = self._speed_bridge is not None and self._speed_bridge.is_connected

            _leave_if_stopped()
            if clock is not None:
                self._active_media_title = clock.title
                expected_dur = clock.duration_sec if clock.duration_sec > 0 else None
                if not bridge_connected and 0.0 <= clock.position_sec < max(5.0, clock.duration_sec - 3.0):
                    start_pos = clock.position_sec
                if clock.source_url:
                    live_machine_query = clock.source_url.strip()

            query = live_machine_query or youtube_url.strip()
            if not query and clock is not None and clock.title:
                query = f"{clock.title} {clock.artist}".strip()

            if not query:
                raise ValueError(
                    "Open a YouTube video in your browser (or paste a YouTube link) and click START."
                )

            self._active_video_id = extract_youtube_video_id(query)
            if self._on_detected_source and live_machine_query:
                self._on_detected_source(live_machine_query)

            # Take the video to where the dub starts and HOLD it PAUSED there while preparing!
            if bridge_connected and self._speed_bridge is not None:
                self._speed_bridge.set_hud_state(hold_paused_at=start_at)
                self._speed_bridge.queue_seek_and_pause(start_at)
                paused_at_startup = True
                start_pos = start_at
                settle_deadline = time.monotonic() + 0.45
                while time.monotonic() < settle_deadline:
                    clk_check = self._speed_bridge.get_live_clock()
                    if (
                        clk_check is not None
                        and not clk_check.is_playing
                        and abs(clk_check.position_sec - start_at) <= 0.6
                    ):
                        break
                    time.sleep(0.03)
            else:
                paused_at_startup = self._pause_video()
                settled_clock = self._query_clock(include_url=False)
                if settled_clock is not None and 0.0 <= settled_clock.position_sec:
                    start_pos = settled_clock.position_sec

            _leave_if_stopped()
            if self._on_info:
                label = (
                    (clock.title[:42] + "...")
                    if (clock and len(clock.title) > 42)
                    else (clock.title if clock and clock.title else query)
                )
                src_name = "Spanish" if self._source_lang == "es" else "English"
                self._on_info(
                    f"Paused at {_clock_text(start_pos)} — loading {src_name} captions for '{label}'..."
                )

            text = self._load_sentences(
                query,
                start_pos=start_pos,
                hold_at=start_pos if bridge_connected else None,
                expected_duration_sec=expected_dur,
            )
            pending_asr_launch = text.rolling
            _leave_if_stopped()

            segments = text.segments
            if not segments:
                raise RuntimeError("No readable subtitle lines found in this video.")

            if text.sound is not None:
                speaker_pace = self._pace_for_speaker(text.sound, start_pos, _stopped)
                _leave_if_stopped()
                if speaker_pace is not None:
                    base_length_scale = speaker_pace
                    self._active_base_scale = speaker_pace

            if self._on_info:
                tgt_name = "English" if self._target_lang == "en" else "Spanish"
                self._on_info(f"Loading local translator + {tgt_name} voice...")
            mt: TextTranslatorPort = (
                _SameLanguage()
                if self._source_lang == self._target_lang
                else _TranslatorWhenNeeded(self._mt_provider)
            )
            if text.ready_to_say:
                self._keep_as_said(segments, start_gen)
            elif text.terms is not None:
                self._apply_video_glossary(mt, text.terms)
            else:
                title_terms: list[str] = []
                if clock is not None and clock.title:
                    _, title_terms = extract_video_context(title=clock.title)
                self._apply_video_glossary(mt, title_terms)
                self._refresh_glossary_async(query, mt, start_gen, title_terms)
            tts = self._tts_provider()
            with self._buffer_cond:
                self._active_tts = tts
                self._voice_generation += 1
                self._forget_voice_pace()

            first_idx = 0
            for idx, seg in enumerate(segments):
                if seg.end_sec >= start_pos + 0.2:
                    first_idx = idx
                    break

            self._segments = segments
            self._current_video_sec = start_pos
            self._target_seg_idx = first_idx

            # 2. Pre-buffer initial horizon while background lookahead builds 45s behind it
            horizon_end = start_pos + self._initial_buffer_sec
            initial_indices = [
                seg.index
                for seg in segments[first_idx:]
                if seg.start_sec <= horizon_end
            ]
            if not initial_indices and first_idx < len(segments):
                initial_indices = [segments[first_idx].index]

            total_init = len(initial_indices)
            for step_n, seg_idx in enumerate(initial_indices, start=1):
                _leave_if_stopped()
                if self._on_info:
                    self._on_info(
                        f"Pre-buffering from {_clock_text(start_pos)} ({step_n}/{total_init})..."
                    )
                if self._speed_bridge is not None:
                    self._speed_bridge.set_hud_state(
                        busy_message="Preparando la voz...",
                        hold_paused_at=start_pos if bridge_connected else None,
                    )
                chunk = self._build_chunk(
                    segments, seg_idx, mt, tts, base_length_scale, start_gen
                )
                with self._buffer_cond:
                    self._buffered[seg_idx] = chunk
                    self._buffer_cond.notify_all()

            _leave_if_stopped()
            # 3. Release pause-hold, clear spinner, register transport hook, and start cleanly!
            if self._speed_bridge is not None:
                self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None)
                self._speed_bridge.set_transport_listener(self._on_bridge_transport_event)

            if paused_at_startup:
                self._resume_video_reliably()
                paused_at_startup = False

            # 5. Launch background rolling ASR (when using direct audio), lookahead producer & player
            if pending_asr_launch is not None:
                a_sess, a_asr, a_cues, a_frontier = pending_asr_launch
                self._start_rolling_asr(a_sess, a_asr, start_gen, a_cues, a_frontier)
            self._producer_thread = threading.Thread(
                target=self._lookahead_producer_loop,
                args=(mt,),
                name="traductor-yt-lookahead",
                daemon=True,
            )
            self._player_thread = threading.Thread(
                target=self._clock_synced_playback_loop,
                args=(headset.output_device_id, start_pos, mt),
                name="traductor-yt-sync-player",
                daemon=True,
            )
            self._producer_thread.start()
            self._player_thread.start()

            with self._lock:
                # Under the lock stop() takes: either it is seen here, or it finds the dub active.
                _leave_if_stopped()
                self._set_status(SessionStatus.ACTIVE)
            if self._on_info:
                self._on_info(
                    f"Synced YouTube dubbing active ({total_init} sentences buffered, "
                    f"{int(self._lookahead_buffer_sec)}s lookahead)."
                )
        except Exception as exc:
            stopped_on_purpose = isinstance(exc, DubStopped) or _stopped()
            self._stop_event.set()
            self._playback_abort_event.set()
            if stopped_on_purpose:
                # Nothing failed: undo what this start did and leave the video free.
                if self._speed_bridge is not None:
                    self._speed_bridge.set_transport_listener(None)
                    self._speed_bridge.release_control()
                self._give_sound_back()
                with self._lock:
                    if self._status != SessionStatus.IDLE:
                        self._set_status(SessionStatus.IDLE)
                if isinstance(exc, DubStopped):
                    raise
                raise DubStopped(str(exc) or "Dub stopped while it was starting.") from exc
            if keep_frozen_on_error:
                # Caller is seamlessly handing off to offline Whisper: keep the video FROZEN & MUTED!
                if self._speed_bridge is not None:
                    self._speed_bridge.set_transport_listener(None)
                    self._speed_bridge.set_hud_state(
                        busy_message="Preparando el audio...",
                        hold_paused_at=start_at,
                        session_state="preparing",
                    )
                with self._lock:
                    self._status = SessionStatus.IDLE
            else:
                if self._speed_bridge is not None:
                    self._speed_bridge.set_transport_listener(None)
                    self._speed_bridge.release_control()
                if paused_at_startup:
                    self._resume_video_reliably()
                self._give_sound_back()
                with self._lock:
                    self._status = SessionStatus.IDLE if suppress_start_error_callback else SessionStatus.ERROR
                    if not suppress_start_error_callback and self._on_status:
                        self._on_status(SessionStatus.ERROR)
                if self._on_error and not suppress_start_error_callback:
                    self._on_error(str(exc))
            raise

    def stop(self, preserve_freeze: bool = False) -> None:
        if self._speed_bridge is not None:
            # Our dub ends here, whoever takes over: the tab may sound again (a video kept
            # frozen stays paused, so nothing of it is heard meanwhile).
            self._speed_bridge.set_mute_original(False)
        with self._lock:
            if self._status == SessionStatus.IDLE:
                if not preserve_freeze:
                    self._give_sound_back()
                return
            self._stop_event.set()  # under the lock start() ends on: never lost, never late
        self._playback_abort_event.set()
        if self._capture_stream is not None:
            try:
                self._capture_stream.stop()
            except Exception:
                pass
        if self._speed_bridge is not None:
            self._speed_bridge.set_transport_listener(None)
            if not preserve_freeze:
                self._speed_bridge.release_control()
        self._playback.stop()
        with self._buffer_cond:
            self._buffer_cond.notify_all()

        if self._producer_thread is not None and self._producer_thread.is_alive():
            self._producer_thread.join(timeout=2.0)
        if self._player_thread is not None and self._player_thread.is_alive():
            self._player_thread.join(timeout=2.0)
        if self._asr_thread is not None and self._asr_thread.is_alive():
            self._asr_thread.join(timeout=2.0)

        self._producer_thread = None
        self._player_thread = None
        self._asr_thread = None
        self._audio_session = None
        self._output_device_id = None
        self._give_sound_back()

        with self._lock:
            self._set_status(SessionStatus.IDLE)
        if self._on_info:
            self._on_info("Stopped YouTube Pre-Buffer dubbing and restored headset audio.")

    def _load_sentences(
        self,
        query: str,
        start_pos: float,
        hold_at: float | None,
        expected_duration_sec: float | None = None,
        required: bool = True,
    ) -> _VideoText:
        """What our voice is to say of the video, sentence by sentence, with its timing.

        The subtitles the viewer reads come first: what is heard is what is read. Without them,
        full sentences read from the video's own audio track are preferred: they carry real
        sentence boundaries, which caption cues (short rolling fragments) do not. Caption cues are
        the fallback when the audio track cannot be had.
        """
        audio_error: Exception | None = None
        self._sentences_video_sec = None
        video_id = extract_youtube_video_id(query)
        read = self._text_of_subtitles(self._subtitles_to_read(video_id, hold_at))
        if read is not None:
            return replace(read, sound=self._sound_of_the_video(query, hold_at))
        if self._stop_event.is_set():
            raise DubStopped("Stopped while waiting for the subtitles.")
        if (
            self._audio_transcriber is not None
            and self._asr_provider is not None
            and extract_youtube_video_id(query) is not None
        ):
            try:
                audio_sess, asr_engine, audio_cues, frontier_sec = self._load_initial_audio_track(
                    query=query,
                    source_lang=self._source_lang,
                    start_pos=start_pos,
                    hold_at=hold_at,
                )
                if audio_cues:
                    # They may have come while the audio was being read.
                    read = self._text_of_subtitles(self._subtitles_shown(video_id))
                    if read is not None:
                        return replace(read, sound=audio_sess)
                    self._sentences_video_sec = float(audio_sess.duration_sec)
                    self._audio_frontier_sec = float(frontier_sec)
                    return _VideoText(
                        self._cues_to_segments(audio_cues),
                        terms=list(audio_sess.protected_terms),
                        sound=audio_sess,
                        rolling=(audio_sess, asr_engine, audio_cues, frontier_sec),
                    )
            except DubStopped:
                raise
            except Exception as exc:
                audio_error = exc

        extra = {} if expected_duration_sec is None else {"expected_duration_sec": expected_duration_sec}
        try:
            cues = self._fetch_cues_browser_first(query, source_lang=self._source_lang, **extra)
        except Exception:
            if required or audio_error is not None:
                raise
            cues = []
        if cues:
            return _VideoText(coalesce_subtitle_cues(cues))
        if audio_error is not None:
            raise audio_error
        if required:
            raise RuntimeError("No readable subtitle lines found in this video.")
        return _VideoText([])

    def _text_of_subtitles(self, shown: list[RawSubtitleCue] | None) -> _VideoText | None:
        if shown is None:
            return None
        self._subtitles_read = shown
        sentences = sentences_from_subtitles(shown)
        return _VideoText(sentences, ready_to_say=True) if sentences else None

    def _subtitles_to_read(
        self, video_id: str | None, hold_at: float | None
    ) -> list[RawSubtitleCue] | None:
        """The subtitles on the screen in the language of the dub; None without any.

        A page just opened is given a moment to load them, once its advertisement is over. Switched
        off, they are not waited for.
        """
        shown = self._subtitles_shown(video_id)
        if shown is not None or video_id is None or self._target_lang != "es":
            return shown
        ask = getattr(self._speed_bridge, "request_shown_subtitles", None)
        if ask is None or getattr(self._speed_bridge, "subtitles_on", False) is not True:
            return None
        told: bool | None = None
        deadline = time.monotonic() + _SUBTITLES_WAIT_SEC
        while not self._stop_event.is_set():
            in_ad = getattr(self._speed_bridge, "ad_showing", False) is True
            if in_ad != told:
                told = in_ad
                self._speed_bridge.set_hud_state(  # type: ignore[union-attr]
                    busy_message="Esperando el anuncio..." if in_ad else "Leyendo los subtítulos...",
                    hold_paused_at=hold_at,
                )
            if in_ad:
                deadline = time.monotonic() + _SUBTITLES_WAIT_SEC
            left = deadline - time.monotonic()
            shown = ask(video_id, "es", timeout_sec=min(0.5, max(0.0, left)))
            if isinstance(shown, list) and shown:
                return shown
            if left <= 0.0 or self._speed_bridge.subtitles_on is not True:  # type: ignore[union-attr]
                return None  # the player has none after all, or they were switched off
            time.sleep(0.03)  # it answers at once when the tab is not there
        return None

    def _subtitles_shown(self, video_id: str | None) -> list[RawSubtitleCue] | None:
        """The subtitles in the language of the dub that YouTube has loaded for this video."""
        if video_id is None or self._target_lang != "es":
            return None  # the subtitles are always in Spanish
        look = getattr(self._speed_bridge, "shown_subtitles", None)
        shown = look(video_id, "es") if look is not None else None
        return shown if isinstance(shown, list) and shown else None

    def _sound_of_the_video(self, query: str, hold_at: float | None) -> YouTubeAudioTrackSession | None:
        """The video's audio track, when somebody wants to know who speaks. Never raises."""
        if self._speaker_voice is None or not hasattr(self._audio_transcriber, "read_audio"):
            return None
        if self._speed_bridge is not None:
            self._speed_bridge.set_hud_state(busy_message="Descargando el audio...", hold_paused_at=hold_at)
        try:
            return self._audio_transcriber.fetch_metadata_and_audio(  # type: ignore[union-attr]
                query, source_lang=self._source_lang
            )
        except Exception:
            return None  # the voice in use reads them

    def _keep_as_said(self, segments: list[SubtitleSegment], video_gen: int) -> None:
        """These sentences are said as they are: nothing is left to translate."""
        self._translated_texts.update({(video_gen, seg.index): seg.english_text for seg in segments})

    def _new_subtitles(self) -> list[RawSubtitleCue] | None:
        """Subtitles on the screen that our voice is not reading yet; None without any."""
        shown = self._subtitles_shown(self._active_video_id)
        if shown is None or shown is self._subtitles_read:
            return None
        if shown == self._subtitles_read:
            self._subtitles_read = shown  # the same ones, told again
            return None
        return shown

    def _take_up_new_subtitles(self) -> bool:
        """Subtitles that came to the screen after the dub began, or others than those being read,
        are what our voice says from here on. Whether there were any."""
        shown = self._new_subtitles()
        if shown is None:
            return False
        self._subtitles_read = shown
        sentences = sentences_from_subtitles(shown)
        if not sentences:
            return False
        clock = self._query_clock(include_url=False)
        with self._buffer_cond:
            if clock is not None:
                self._current_video_sec = clock.position_sec
            self._video_generation += 1  # ends the reading of the audio and what was being prepared
            self._audio_session = None
            self._sentences_video_sec = None
            self._segments = sentences
            self._buffered = {}
            self._translated_texts = {}
            self._keep_as_said(sentences, self._video_generation)
            # The one that is about to begin: those before it have been said, in other words.
            now = self._current_video_sec
            self._target_seg_idx = next(
                (seg.index for seg in sentences if seg.start_sec >= now - 0.5), len(sentences)
            )
            self._buffer_cond.notify_all()
        if self._on_info:
            self._on_info("Our voice goes on with the subtitles on the screen.")
        return True

    @staticmethod
    def _raw_cue_slot_for_segment(segments: list[SubtitleSegment], seg_idx: int) -> float:
        seg = segments[seg_idx]
        if seg_idx + 1 < len(segments):
            return max(0.8, segments[seg_idx + 1].start_sec - seg.start_sec - 0.01)
        return max(1.2, seg.end_sec - seg.start_sec + 1.0)

    def _build_chunk(
        self,
        segments: list[SubtitleSegment],
        seg_idx: int,
        mt: TextTranslatorPort,
        tts: SpeechSynthesizerPort,
        base_length_scale: float,
        video_gen: int,
    ) -> BufferedDubChunk:
        seg = segments[seg_idx]

        t0 = time.perf_counter()
        cache_key = (video_gen, seg_idx)
        cached_translation = self._translated_texts.get(cache_key)
        if cached_translation:
            spanish = cached_translation
        else:
            spanish = (
                mt.translate(  # type: ignore[attr-defined]
                    seg.english_text,
                    source_lang=self._source_lang,
                    target_lang=self._target_lang,
                )
                or seg.english_text
            )
            self._translated_texts[cache_key] = spanish
        t1 = time.perf_counter()

        # The voice this sentence is prepared for: if it changes meanwhile, nothing learned from
        # this sentence may reach the state the new voice starts from.
        voice_gen = self._voice_generation
        plan, free_sec = self._plan_sentence(segments, seg_idx, spanish, video_gen, voice_gen)
        pcm, rate = tts.synthesize_spanish(spanish, length_scale=base_length_scale / plan.tempo)
        synth_dur = (pcm.shape[0] / float(rate)) if rate > 0 else 0.0
        # The plan was made from estimated lengths. Now that this sentence's real length is known
        # (and with it, how fast this voice speaks), it is spoken again only if that changes its
        # tempo audibly.
        natural_sec = synth_dur * plan.tempo
        with self._pace_lock:
            if voice_gen == self._voice_generation:
                self._target_speech.observe(spanish, natural_sec)
                self._source_speech.observe(seg.english_text, natural_sec)
        actual, _ = self._plan_sentence(
            segments, seg_idx, spanish, video_gen, voice_gen, natural_sec=natural_sec
        )
        if rate > 0 and abs(actual.tempo - plan.tempo) > _RESPEAK_TEMPO_DELTA:
            plan = actual
            pcm, rate = tts.synthesize_spanish(spanish, length_scale=base_length_scale / plan.tempo)
            synth_dur = (pcm.shape[0] / float(rate)) if rate > 0 else 0.0
        else:
            plan = TempoPlan(actual.shared, plan.tempo)
        self._note_placed(seg, seg_idx, video_gen, voice_gen, plan, free_sec, synth_dur)
        t2 = time.perf_counter()

        return BufferedDubChunk(
            segment=seg,
            slot_sec=self._raw_cue_slot_for_segment(segments, seg_idx),
            spanish_text=spanish,
            pcm=pcm,
            sample_rate=rate,
            mt_ms=round((t1 - t0) * 1000.0, 1),
            tts_ms=round((t2 - t1) * 1000.0, 1),
            tempo=plan.tempo,
        )

    def _playback_rate(self) -> float:
        """The video's own speed as the browser reports it; 1.0 without the browser bridge."""
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            return max(0.25, min(4.0, float(self._speed_bridge.last_reported_rate)))
        return 1.0

    def _planned_speed(self) -> float:
        """The speed of the video a sentence of ours is placed for. The voice is played as fast as
        the video, so it takes at any speed the place it takes at the normal one."""
        return self._playback_rate() if self._speed_change_failed else 1.0

    def _fastest_video_speed(self) -> float:
        """How fast the video can be moving: the viewer's speed with some slack when the browser
        reports it, otherwise the fastest a browser plays."""
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            return max(1.0, self._playback_rate()) * 1.25
        return _MAX_VIDEO_SPEED

    def _plan_sentence(
        self,
        segments: list[SubtitleSegment],
        seg_idx: int,
        target_text: str,
        video_gen: int,
        voice_gen: int,
        natural_sec: float | None = None,
    ) -> tuple[TempoPlan, float | None]:
        """The pace for one sentence, from the sentences after it; and where the one before it ends.

        ``natural_sec`` is the sentence's measured length at tempo 1.0, once it has been spoken;
        before that it is estimated from its text.
        """
        seg = segments[seg_idx]
        with self._pace_lock:
            key = self._pace_key
            same_video = key is not None and key[0] == video_gen
            follows = key == (video_gen, voice_gen, seg_idx - 1)
            free_sec = self._pace_free_sec if follows else None
            previous = self._pace_shared if same_video else None
            own_natural = (
                self._target_speech.estimate(target_text) if natural_sec is None else natural_sec
            )
            upcoming = [SentenceLoad(seg.start_sec, seg.end_sec, own_natural)]
            for later in segments[seg_idx + 1 :]:
                known = self._translated_texts.get((video_gen, later.index))
                natural = (
                    self._target_speech.estimate(known)
                    if known
                    else self._source_speech.estimate(later.english_text)
                )
                upcoming.append(SentenceLoad(later.start_sec, later.end_sec, natural))
                if later.start_sec > seg.start_sec + _PACE_LOOKAHEAD_SEC:
                    break
            config = config_for_voice(self._target_speech.seconds_per_char)
            if self._more_sentences_may_follow():
                # The pause after the last known sentence is not there to finish late in.
                config = replace(config, tail_sec=0.0)
        return plan_tempo(free_sec, upcoming, previous, self._planned_speed(), config), free_sec

    def _forget_voice_pace(self) -> None:
        """A different voice or language speaks at its own pace: it is learned again."""
        with self._pace_lock:
            self._source_speech = SourceSpeechRate()
            self._target_speech = SourceSpeechRate()
            self._pace_key = None
            self._pace_free_sec = None
            self._pace_shared = None

    def _more_sentences_may_follow(self) -> bool:
        """Whether the video's audio is still being read past the last known sentence."""
        video_sec = self._sentences_video_sec
        if video_sec is None:
            return False
        return video_sec <= 0.0 or self._audio_frontier_sec < video_sec - 0.5

    def _note_placed(
        self,
        seg: SubtitleSegment,
        seg_idx: int,
        video_gen: int,
        voice_gen: int,
        plan: TempoPlan,
        free_sec: float | None,
        synth_dur: float,
    ) -> None:
        """Records where this sentence ends on the video clock, for the one that follows it."""
        start = seg.start_sec
        if free_sec is not None:
            start = max(start, free_sec + TIMELINE.min_gap_sec)
        end_sec = start + synth_dur * self._planned_speed()
        with self._pace_lock:
            if voice_gen != self._voice_generation or video_gen != self._video_generation:
                return  # prepared for a voice or a video that is no longer the current one
            self._pace_free_sec = end_sec
            self._pace_shared = plan.shared
            self._pace_key = (video_gen, voice_gen, seg_idx)

    def _lookahead_producer_loop(
        self,
        mt: TextTranslatorPort,
    ) -> None:
        while not self._stop_event.is_set():
            next_to_build: int | None = None
            build_gen = 0
            voice_gen = 0
            active_tts: SpeechSynthesizerPort | None = None
            active_scale = 1.0
            segments_snapshot: list[SubtitleSegment] = []
            with self._buffer_cond:
                if self._switching:
                    self._buffer_cond.wait(timeout=0.15)
                    continue
                build_gen = self._video_generation
                voice_gen = self._voice_generation
                active_tts = self._active_tts
                active_scale = self._active_base_scale
                segments_snapshot = list(self._segments)
                horizon = self._current_video_sec + self._lookahead_buffer_sec
                for idx in range(self._target_seg_idx, len(segments_snapshot)):
                    seg = segments_snapshot[idx]
                    if seg.start_sec > horizon:
                        break
                    if idx not in self._buffered:
                        next_to_build = idx
                        break

                if next_to_build is None or active_tts is None:
                    self._buffer_cond.wait(timeout=0.25)
                    continue

            self._producer_building_since = time.monotonic()
            try:
                chunk = self._build_chunk(
                    segments_snapshot,
                    next_to_build,
                    mt,
                    active_tts,
                    active_scale,
                    build_gen,
                )
                with self._buffer_cond:
                    # Discard stale chunk if video OR voice changed while building!
                    if (
                        not self._switching
                        and build_gen == self._video_generation
                        and voice_gen == self._voice_generation
                    ):
                        self._buffered[next_to_build] = chunk
                        self._buffer_cond.notify_all()
                self._producer_failing_since = None
            except Exception as exc:
                if self._producer_failing_since is None:
                    self._producer_failing_since = time.monotonic()
                if self._on_error and not self._stop_event.is_set():
                    self._on_error(f"Lookahead buffer warning: {exc}")
                time.sleep(0.2)
            finally:
                self._producer_building_since = None

    def _read_video_sec(
        self,
        fallback_anchor_pos: float,
        fallback_anchor_wall: float,
    ) -> tuple[float, bool, float, float]:
        clock = self._query_clock(include_url=False)
        if clock is not None and (clock.duration_sec > 0 or clock.position_sec > 0):
            now_wall = time.monotonic()
            return clock.position_sec, clock.is_playing, clock.position_sec, now_wall
        now_wall = time.monotonic()
        return fallback_anchor_pos + (now_wall - fallback_anchor_wall), True, fallback_anchor_pos, fallback_anchor_wall

    def _detect_new_video_url(self) -> str | None:
        """Return new YouTube URL if the browser navigated to a different playlist/sidebar video."""
        if not self._active_video_id:
            return None
        clk = self._query_clock(include_url=False)
        if clk is None or not clk.source_url:
            return None
        live_vid = extract_youtube_video_id(clk.source_url)
        if live_vid and live_vid != self._active_video_id:
            if time.monotonic() < self._failed_video_until.get(live_vid, 0.0):
                return None
            return clk.source_url.strip()
        return None

    def _perform_voice_switch(
        self,
        mt: TextTranslatorPort,
        new_scale: float | None,
        voice_gender: str | None,
        voice_label: str,
    ) -> None:
        """Pause cleanly with spinner, reuse cached translations, rebuild 3 cues, and auto-resume."""
        with self._buffer_cond:
            self._switching = True
            self._pending_voice_switch = None
            my_vgen = self._video_generation
            segments_snapshot = list(self._segments)
            self._buffer_cond.notify_all()

        self._playback_abort_event.clear()
        self._transport_abort_reason = ""
        if self._speed_bridge is not None:
            self._speed_bridge.set_voice_state(
                gender=voice_gender,
                busy_message=f"Cambiando a {voice_label}...",
            )
        if self._on_info:
            self._on_info(f"Switching voice to {voice_label} (preserving video position)...")

        paused = self._pause_video()
        try:
            new_tts = self._tts_provider()
            eff_scale = float(new_scale) if new_scale is not None else self._active_base_scale

            # Re-anchor target cue to current video position right where we paused
            clk = self._query_clock(include_url=False)
            cur_vid_pos = clk.position_sec if clk is not None else self._current_video_sec
            start_idx = self._find_segment_index_for_time(cur_vid_pos)

            with self._buffer_cond:
                self._active_tts = new_tts
                self._active_base_scale = eff_scale
                self._voice_generation += 1
                self._forget_voice_pace()
                self._buffered = {}
                self._target_seg_idx = start_idx
                self._current_video_sec = cur_vid_pos

            # Re-synthesize just the next 3 cues (~12s) using cached translations (<0.8s total!)
            preload_indices = list(range(start_idx, min(len(segments_snapshot), start_idx + 3)))
            for idx in preload_indices:
                if self._stop_event.is_set() or self._pending_voice_switch is not None:
                    break
                chunk = self._build_chunk(
                    segments_snapshot, idx, mt, new_tts, eff_scale, my_vgen
                )
                with self._buffer_cond:
                    self._buffered[idx] = chunk
                    self._buffer_cond.notify_all()

            if self._on_info:
                self._on_info(f"Voice switched to {voice_label} — resuming playback!")
        except Exception as exc:
            if self._on_error and not self._stop_event.is_set():
                self._on_error(f"Voice switch warning: {exc}")
        finally:
            with self._buffer_cond:
                self._switching = False
                self._buffer_cond.notify_all()
            if self._speed_bridge is not None:
                self._speed_bridge.set_voice_state(gender=voice_gender, busy_message="")
            if paused and not self._stop_event.is_set():
                self._resume_video_reliably()

    def _switch_to_new_video(
        self,
        new_url: str,
        mt: TextTranslatorPort,
    ) -> bool:
        """Flush previous video buffer completely, rewind new video to 0:00, and pre-buffer."""
        new_vid = extract_youtube_video_id(new_url)
        if not new_vid or self._stop_event.is_set():
            return False

        # 1. Serialize against producer thread and flush old video buffer + translations
        with self._buffer_cond:
            self._switching = True
            self._video_generation += 1
            my_gen = self._video_generation
            self._segments = []
            self._buffered = {}
            self._translated_texts = {}
            self._subtitles_read = None
            self._target_seg_idx = 0
            self._current_video_sec = 0.0
            self._active_video_id = new_vid
            self._audio_session = None
            self._audio_frontier_sec = 0.0
            self._audio_seek_request_sec = None
            self._raw_cues_accum = []
            active_tts = self._active_tts
            active_scale = self._active_base_scale
            self._buffer_cond.notify_all()

        self._playback_abort_event.clear()
        self._transport_abort_reason = ""
        if self._on_detected_source:
            self._on_detected_source(new_url)
        if self._on_info:
            self._on_info("New YouTube video detected — rewinding to 0:00 & loading captions...")
        if self._speed_bridge is not None:
            self._speed_bridge.set_hud_state(
                busy_message="Cargando el video...",
                hold_paused_at=0.0,
            )

        # 2. Pause & HOLD at 0:00 while pre-buffering the newly selected video
        if self._speed_bridge is not None and self._speed_bridge.is_connected:
            self._speed_bridge.set_controlling(True)
            self._speed_bridge.queue_seek_and_pause(0.0)
            settle_deadline = time.monotonic() + 0.40
            while time.monotonic() < settle_deadline and not self._stop_event.is_set():
                clk = self._speed_bridge.get_live_clock()
                if clk is not None and not clk.is_playing and clk.position_sec <= 0.6:
                    break
                time.sleep(0.03)
        else:
            self._pause_video()

        try:
            self._apply_video_glossary(mt, [])
            text = self._load_sentences(new_url, start_pos=0.0, hold_at=0.0, required=False)
            pending_asr_launch = text.rolling
            if text.ready_to_say:
                self._keep_as_said(text.segments, my_gen)
            elif text.terms is not None:
                self._apply_video_glossary(mt, text.terms)
            else:
                clk_title = ""
                clk_now = self._query_clock(include_url=False)
                if clk_now is not None and clk_now.title:
                    clk_title = clk_now.title
                title_terms: list[str] = []
                if clk_title:
                    _, title_terms = extract_video_context(title=clk_title)
                self._apply_video_glossary(mt, title_terms)
                self._refresh_glossary_async(new_url, mt, my_gen, title_terms)

            new_segments = text.segments
            if not new_segments or self._stop_event.is_set():
                if self._on_info:
                    self._on_info("New video has no captions available.")
                return False

            if text.sound is not None:
                speaker_pace = self._pace_for_speaker(text.sound, 0.0)
                if speaker_pace is not None:
                    speaker_tts = self._tts_provider()
                    with self._buffer_cond:
                        self._active_tts = speaker_tts
                        self._active_base_scale = speaker_pace
                        self._voice_generation += 1
                        self._forget_voice_pace()

            with self._buffer_cond:
                self._segments = new_segments
                self._target_seg_idx = 0
                self._current_video_sec = 0.0

            horizon_end = self._initial_buffer_sec
            init_indices = (
                [seg.index for seg in new_segments if seg.start_sec <= horizon_end][:3]
                or [0]
            )
            for step_n, seg_idx in enumerate(init_indices, start=1):
                if self._stop_event.is_set():
                    return False
                if self._detect_new_video_url() is not None:
                    return False
                if self._on_info:
                    self._on_info(f"Buffering new video ({step_n}/{len(init_indices)})...")
                if self._speed_bridge is not None:
                    # The pill speaks Spanish, and says the same as when a dub is started by hand.
                    self._speed_bridge.set_voice_state(
                        busy_message="Preparando la voz..."
                    )
                cur_tts = self._active_tts or active_tts
                cur_scale = self._active_base_scale
                if cur_tts is None:
                    return False
                chunk = self._build_chunk(
                    new_segments, seg_idx, mt, cur_tts, cur_scale, my_gen
                )
                with self._buffer_cond:
                    self._buffered[seg_idx] = chunk
                    self._buffer_cond.notify_all()

            if pending_asr_launch is not None:
                a_sess, a_asr, a_cues, a_frontier = pending_asr_launch
                self._start_rolling_asr(a_sess, a_asr, my_gen, a_cues, a_frontier)
            if self._on_info:
                self._on_info("Synced dubbing active on new YouTube video from 0:00.")
            return True
        except Exception as exc:
            self._failed_video_until[new_vid] = time.monotonic() + 15.0
            if self._on_info and not self._stop_event.is_set():
                self._on_info(f"New video captions unavailable ({exc}) — resuming video.")
            return False
        finally:
            with self._buffer_cond:
                self._switching = False
                self._buffer_cond.notify_all()
            if self._speed_bridge is not None:
                self._speed_bridge.set_hud_state(busy_message="", hold_paused_at=None)
            if not self._stop_event.is_set():
                self._resume_video_reliably()

    def _clock_synced_playback_loop(
        self,
        headset_output_id: str,
        initial_pos_sec: float,
        mt: TextTranslatorPort,
    ) -> None:
        anchor_pos = initial_pos_sec
        anchor_wall = time.monotonic()
        last_pos = initial_pos_sec
        last_cue_end_sec = float("-inf")
        # Stores (seg_idx, remaining_pcm, sample_rate, paused_video_sec, next_start) when paused mid-cue
        paused_resume_state: tuple[int, FloatAudio, int, float, float] | None = None

        while not self._stop_event.is_set():
            self._follow_voice_volume()
            # 1. Process any pending live voice switch cleanly (with spinner & guaranteed resume!)
            pending_vs = self._pending_voice_switch
            if pending_vs is not None:
                paused_resume_state = None
                self._perform_voice_switch(mt, pending_vs[0], pending_vs[1], pending_vs[2])
                clk_after = self._query_clock(include_url=False)
                if clk_after is not None:
                    anchor_pos = clk_after.position_sec
                    anchor_wall = time.monotonic()
                    last_pos = clk_after.position_sec
                continue

            # 2. Check if user selected a new video from YouTube sidebar / playlist!
            new_video_url = self._detect_new_video_url()
            if new_video_url is not None:
                paused_resume_state = None
                if self._switch_to_new_video(new_video_url, mt):
                    anchor_pos = 0.0
                    anchor_wall = time.monotonic()
                    last_pos = 0.0
                continue

            # 3. Say what the subtitles say from the moment there are some to read.
            if self._take_up_new_subtitles():
                paused_resume_state = None
                continue

            if self._target_seg_idx >= len(self._segments):
                if self._speed_bridge is not None:
                    self._speed_bridge.set_controlling(False)
                audio_sess = self._audio_session
                if audio_sess is not None and (
                    audio_sess.duration_sec <= 0.0
                    or self._audio_frontier_sec < audio_sess.duration_sec - 0.5
                ):
                    video_sec, is_playing, anchor_pos, anchor_wall = self._read_video_sec(
                        anchor_pos, anchor_wall
                    )
                    with self._buffer_cond:
                        self._current_video_sec = video_sec
                        self._request_audio_seek_if_needed(video_sec)
                        self._buffer_cond.notify_all()
                    if is_playing:
                        self._pause_video()
                        if self._speed_bridge is not None:
                            self._speed_bridge.set_hud_state(busy_message="Leyendo lo que sigue...")
                        try:
                            wait_until = time.monotonic() + 18.0
                            with self._buffer_cond:
                                while (
                                    self._target_seg_idx >= len(self._segments)
                                    and not self._stop_event.is_set()
                                    and self._pending_voice_switch is None
                                    and self._new_subtitles() is None
                                    and time.monotonic() < wait_until
                                ):
                                    if (
                                        audio_sess.duration_sec > 0.0
                                        and self._audio_frontier_sec >= audio_sess.duration_sec - 0.35
                                    ):
                                        break
                                    self._buffer_cond.wait(timeout=0.15)
                        finally:
                            if self._speed_bridge is not None:
                                self._speed_bridge.set_hud_state(busy_message="")
                            if not self._stop_event.is_set():
                                self._resume_video_reliably()
                        continue
                time.sleep(0.15)
                continue

            video_sec, is_playing, anchor_pos, anchor_wall = self._read_video_sec(
                anchor_pos, anchor_wall
            )
            if not is_playing:
                time.sleep(0.04)
                continue

            # If we paused mid-sentence, resume cleanly from that exact spot (unless user scrubbed!)
            if paused_resume_state is not None:
                p_idx, rem_pcm, p_sr, p_vid_sec, p_next_start = paused_resume_state
                paused_resume_state = None
                if abs(video_sec - p_vid_sec) <= 1.25 and rem_pcm.size > int(p_sr * 0.20):
                    self._playback_abort_event.clear()
                    self._transport_abort_reason = ""
                    probe_wall = time.monotonic()

                    def _should_abort_resume() -> bool:
                        nonlocal probe_wall
                        if self._stop_event.is_set() or self._playback_abort_event.is_set():
                            return True
                        now = time.monotonic()
                        if now - probe_wall >= 0.05:
                            probe_wall = now
                            clk = self._query_clock(include_url=False)
                            if clk is not None:
                                if not clk.is_playing:
                                    self._transport_abort_reason = "pause"
                                    self._playback_abort_event.set()
                                    return True
                                if (
                                    clk.position_sec < video_sec - 0.8
                                    or clk.position_sec > p_next_start + 1.5
                                ):
                                    self._transport_abort_reason = "seek"
                                    self._playback_abort_event.set()
                                    return True
                        return False

                    played_sec = self._play_interruptible(
                        headset_output_id, rem_pcm, p_sr, _should_abort_resume
                    )
                    post_sec, post_playing, anchor_pos, anchor_wall = self._read_video_sec(
                        anchor_pos, anchor_wall
                    )
                    last_pos = post_sec
                    if self._stop_event.is_set():
                        break
                    if self._transport_abort_reason in ("video_changed", "voice_switch"):
                        paused_resume_state = None
                        continue
                    if not post_playing or self._transport_abort_reason == "pause":
                        consumed = int(round(played_sec * p_sr))
                        if consumed < rem_pcm.shape[0] - int(p_sr * 0.20):
                            paused_resume_state = (
                                p_idx,
                                rem_pcm[consumed:],
                                p_sr,
                                post_sec,
                                p_next_start,
                            )
                        else:
                            # Nothing worth resuming is left: the sentence has been said.
                            with self._buffer_cond:
                                self._target_seg_idx = p_idx + 1
                                self._buffer_cond.notify_all()
                        continue
                    if self._transport_abort_reason == "seek":
                        new_idx = self._find_segment_index_for_time(post_sec)
                        with self._buffer_cond:
                            self._target_seg_idx = new_idx
                            self._current_video_sec = post_sec
                            self._request_audio_seek_if_needed(post_sec)
                            self._buffer_cond.notify_all()
                        continue
                    with self._buffer_cond:
                        self._target_seg_idx = p_idx + 1
                        self._buffer_cond.notify_all()
                    continue

            # Detect user timeline scrub / seek (> 2.0 seconds discontinuity)
            if abs(video_sec - last_pos) > 2.0:
                new_idx = self._find_segment_index_for_time(video_sec)
                with self._buffer_cond:
                    self._target_seg_idx = new_idx
                    self._current_video_sec = video_sec
                    self._request_audio_seek_if_needed(video_sec)
                    self._buffer_cond.notify_all()
                last_pos = video_sec
                continue

            last_pos = video_sec
            seg_idx = self._target_seg_idx
            with self._buffer_cond:
                self._current_video_sec = video_sec
                self._buffer_cond.notify_all()
                seg = self._segments[seg_idx]

            # Wait with high precision until video reaches this segment's start timestamp
            if video_sec < seg.start_sec - 0.03:
                sleep_for = min(0.035, max(0.008, seg.start_sec - video_sec - 0.02))
                time.sleep(sleep_for)
                continue

            # A breath, on the video clock, between two sentences that follow each other.
            breath_left = last_cue_end_sec + TIMELINE.min_gap_sec - video_sec
            if 0.0 < breath_left <= TIMELINE.min_gap_sec:
                time.sleep(min(0.02, breath_left))
                continue

            # A sentence that starts late is still spoken, right after the previous one. Only one
            # the video has left far behind (a jump) is passed over.
            next_start = (
                self._segments[seg_idx + 1].start_sec
                if seg_idx + 1 < len(self._segments)
                else seg.end_sec + 1.5
            )
            if (
                video_sec >= next_start
                and video_sec >= seg.start_sec + _STALE_SENTENCE_SEC
                and (
                    seg_idx + 1 < len(self._segments)
                    # The last sentence known, with the video long past its end: a reading that
                    # was under way when the viewer jumped ahead brought it.
                    or video_sec >= seg.end_sec + _STALE_SENTENCE_SEC
                )
            ):
                with self._buffer_cond:
                    self._target_seg_idx += 1
                continue

            chunk = self._wait_or_rebuffer_chunk(seg_idx)
            if self._stop_event.is_set():
                break
            if chunk is None:
                if self._sentences_are_being_prepared():
                    continue  # another voice, a seek or another video: looked at again from the top
                break

            # The live clock right before the audio starts: an interrupted cue resumes from here.
            video_now, _, anchor_pos, anchor_wall = self._read_video_sec(anchor_pos, anchor_wall)
            last_pos = video_now
            pcm_to_play = chunk.pcm

            if self._on_translation and not self._stop_event.is_set():
                self._on_translation(
                    TranslationEvent(
                        source_text=chunk.segment.english_text,
                        translated_text=chunk.spanish_text,
                        asr_ms=0.0,
                        mt_ms=chunk.mt_ms,
                        tts_ms=chunk.tts_ms,
                        total_ms=round(chunk.mt_ms + chunk.tts_ms, 1),
                    )
                )

            if pcm_to_play.size > 0 and not self._stop_event.is_set():
                # Play continuously with <40ms instant abort on user Pause or Timeline Seek!
                self._playback_abort_event.clear()
                self._transport_abort_reason = ""
                play_probe_wall = time.monotonic()
                play_start_sec = video_now
                reachable_sec = video_now

                def _should_abort_cue() -> bool:
                    nonlocal play_probe_wall, reachable_sec
                    if self._stop_event.is_set() or self._playback_abort_event.is_set():
                        return True
                    now = time.monotonic()
                    if now - play_probe_wall >= 0.05:
                        # Added up look by look: the viewer can change the speed meanwhile.
                        reachable_sec += (now - play_probe_wall) * self._fastest_video_speed()
                        play_probe_wall = now
                        clk = self._query_clock(include_url=False)
                        if clk is not None:
                            if not clk.is_playing:
                                self._transport_abort_reason = "pause"
                                self._playback_abort_event.set()
                                return True
                            # The video moves with the audio; a position it could not have
                            # reached by playing at the viewer's speed is a jump.
                            if (
                                clk.position_sec < play_start_sec - 0.8
                                or clk.position_sec > reachable_sec + 1.5
                            ):
                                self._transport_abort_reason = "seek"
                                self._playback_abort_event.set()
                                return True
                    return False

                played_sec = self._play_interruptible(
                    headset_output_id,
                    pcm_to_play,
                    chunk.sample_rate,
                    _should_abort_cue,
                )

                post_sec, post_playing, anchor_pos, anchor_wall = self._read_video_sec(
                    anchor_pos, anchor_wall
                )
                last_pos = post_sec
                last_cue_end_sec = post_sec
                if self._stop_event.is_set():
                    break

                if self._transport_abort_reason in ("video_changed", "voice_switch"):
                    paused_resume_state = None
                    continue

                if not post_playing or self._transport_abort_reason == "pause":
                    consumed = int(round(played_sec * chunk.sample_rate))
                    if consumed < pcm_to_play.shape[0] - int(chunk.sample_rate * 0.20):
                        paused_resume_state = (
                            seg_idx,
                            pcm_to_play[consumed:],
                            chunk.sample_rate,
                            post_sec,
                            next_start,
                        )
                    else:
                        # Nothing worth resuming is left: the sentence has been said.
                        with self._buffer_cond:
                            self._target_seg_idx = seg_idx + 1
                            self._buffer_cond.notify_all()
                    continue

                if self._transport_abort_reason == "seek":
                    new_idx = self._find_segment_index_for_time(post_sec)
                    with self._buffer_cond:
                        self._target_seg_idx = new_idx
                        self._current_video_sec = post_sec
                        self._request_audio_seek_if_needed(post_sec)
                        self._buffer_cond.notify_all()
                    continue
            else:
                post_sec, _, anchor_pos, anchor_wall = self._read_video_sec(
                    anchor_pos, anchor_wall
                )
                last_pos = post_sec

            with self._buffer_cond:
                cleanup_idx = seg_idx - 2
                if cleanup_idx in self._buffered:
                    del self._buffered[cleanup_idx]
                self._target_seg_idx = seg_idx + 1
                self._buffer_cond.notify_all()

    def _wait_or_rebuffer_chunk(self, seg_idx: int) -> BufferedDubChunk | None:
        with self._buffer_cond:
            # A chunk about to be ready is waited for without touching the video.
            grace_deadline = time.monotonic() + _CHUNK_GRACE_SEC
            self._buffer_cond.notify_all()
            while (
                seg_idx not in self._buffered
                and not self._stop_event.is_set()
                and time.monotonic() < grace_deadline
            ):
                self._buffer_cond.wait(timeout=0.05)
            if seg_idx in self._buffered:
                return self._buffered[seg_idx]
        if self._stop_event.is_set():
            return None

        # The sentence's voice is late: the video waits for it, and the pill says why. However
        # long it takes, the dub goes on with it; the wait is left without it only for what the
        # playback loop has to look at (a stop, another voice, a seek, another video) or when
        # nobody is preparing sentences any more (a voice that only fails counts as nobody).
        video_gen = self._video_generation
        if self._transport_abort_reason == "seek":
            # A seek from before this wait: the playback loop has looked at it already. Left
            # standing, it would end every wait at once and the video would go on by jolts.
            self._transport_abort_reason = ""
        rebuffer_paused = self._pause_video()
        if self._speed_bridge is not None:
            self._speed_bridge.set_hud_state(busy_message="Leyendo lo que sigue...")
        if self._on_info:
            self._on_info("Re-buffering Spanish audio from video timestamp...")
        try:
            deadline = time.monotonic() + _CHUNK_WAIT_SEC
            with self._buffer_cond:
                self._buffer_cond.notify_all()
                while seg_idx not in self._buffered and not self._stop_event.is_set():
                    if (
                        self._pending_voice_switch is not None
                        or video_gen != self._video_generation
                        or self._transport_abort_reason in ("seek", "video_changed")
                    ):
                        break
                    if time.monotonic() >= deadline:
                        if not self._sentences_are_being_prepared():
                            break
                        deadline = time.monotonic() + _CHUNK_WAIT_SEC
                    self._buffer_cond.wait(timeout=0.15)
                return self._buffered.get(seg_idx)
        finally:
            if self._speed_bridge is not None:
                self._speed_bridge.set_hud_state(busy_message="")
            if rebuffer_paused and not self._stop_event.is_set():
                self._resume_video_reliably()

    def _sentences_are_being_prepared(self) -> bool:
        """Somebody is preparing sentences: not only failing for a whole wait, nor stuck on one."""
        producer = self._producer_thread
        if producer is None or not producer.is_alive():
            return False
        building_since = self._producer_building_since
        if building_since is not None and (time.monotonic() - building_since) >= _CHUNK_STUCK_SEC:
            return False  # its voice neither answers nor fails
        failing_since = self._producer_failing_since
        return failing_since is None or (time.monotonic() - failing_since) < _CHUNK_WAIT_SEC

    def _set_status(self, new_status: SessionStatus) -> None:
        self._status = new_status
        if self._on_status:
            self._on_status(new_status)

    def _safe_atexit(self) -> None:
        try:
            self.stop()
        except Exception:
            try:
                self._give_sound_back()
            except Exception:
                pass
