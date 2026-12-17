"""The YouTube orchestrator speaks whole sentences, at an even pace, and never touches the video speed."""

from __future__ import annotations

from pathlib import Path
import threading
import time

import numpy as np

from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.audio_track_transcriber import YouTubeAudioTrackSession
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile, MediaClockSnapshot

VIDEO_URL = "https://www.youtube.com/watch?v=piFzI2TU0eI"
SECONDS_PER_CHAR = 0.06
SAMPLE_RATE = 16000


class _Router:
    def supports_auto_routing(self) -> bool:
        return False

    def get_default_output_device_id(self) -> str:
        return "out"

    def set_default_output_device(self, _device: str) -> bool:
        return True


class _Playback:
    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id, should_abort
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


class _PausedVideo:
    def pause_media(self) -> bool:
        return True

    def resume_media(self) -> bool:
        return True

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot:
        del include_url
        return MediaClockSnapshot("chrome", "Talk", "Channel", 0.0, 120.0, False, VIDEO_URL)


class _SentenceTranscriber:
    """The video's own audio track, already read as full sentences."""

    def __init__(
        self,
        sentences: list[RawSubtitleCue],
        audio_path: Path,
        video_sec: float | None = None,
    ) -> None:
        self._sentences = sentences
        self._audio_path = audio_path
        self._video_sec = video_sec
        self.rest_of_video = threading.Event()

    def fetch_metadata_and_audio(self, youtube_url: str, source_lang: str = "en") -> YouTubeAudioTrackSession:
        del youtube_url
        return YouTubeAudioTrackSession(
            video_id="piFzI2TU0eI",
            title="Talk",
            audio_path=self._audio_path,
            duration_sec=self._video_sec or self._sentences[-1].end_sec,
            whisper_prompt="",
            protected_terms=[],
            source_lang=source_lang,
        )

    def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
        del session, asr, window_sec
        if self._video_sec is not None and start_sec > 0.0:
            # The rest of a longer video has not been read yet.
            self.rest_of_video.wait(timeout=10.0)
            return []
        return [cue for cue in self._sentences if cue.end_sec > start_sec]


class _CaptionFetcher:
    def __init__(self, cues: list[RawSubtitleCue]) -> None:
        self.cues = cues
        self.calls = 0

    def fetch_cues(self, query: str, source_lang: str = "en", expected_duration_sec=None):
        del query, source_lang, expected_duration_sec
        self.calls += 1
        return self.cues


class _SameLengthMt:
    def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
        del source_lang, target_lang
        return text


class _RecordingTts:
    """Speech whose length follows the text and the requested length scale, as a real voice does."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        self.calls.append((text, length_scale))
        seconds = len(text) * SECONDS_PER_CHAR * length_scale
        return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32), SAMPLE_RATE


def _start(
    tmp_path: Path,
    sentences: list[RawSubtitleCue],
    captions: list[RawSubtitleCue] | None = None,
    transcriber: _SentenceTranscriber | None = None,
):
    tts = _RecordingTts()
    fetcher = _CaptionFetcher(captions or [])
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=_PausedVideo(),
        transcript_fetcher=fetcher,
        mt_provider=_SameLengthMt,
        tts_provider=lambda: tts,
        audio_transcriber=transcriber or _SentenceTranscriber(sentences, tmp_path / "fake.m4a"),
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=60.0,
        lookahead_buffer_seconds=60.0,
    )
    orch.start(
        youtube_url=VIDEO_URL,
        headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
        sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        base_length_scale=1.0,
    )
    return orch, tts, fetcher


def _chunks(orch: YoutubePreBufferOrchestrator, count: int) -> list:
    """The first ``count`` prepared sentences; the ones past the start are prepared in the background."""
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and any(i not in orch._buffered for i in range(count)):
        time.sleep(0.02)
    return [orch._buffered[i] for i in range(count)]


def _sentence(start: float, end: float, chars: int, word: str) -> RawSubtitleCue:
    """A sentence of exactly ``chars`` characters, made of its own word so no two look alike."""
    return RawSubtitleCue(start, end, ((word + " ") * chars)[:chars].rstrip().ljust(chars, "."))


def test_full_sentences_from_the_audio_track_are_used_even_when_caption_cues_exist(tmp_path: Path) -> None:
    sentences = [
        RawSubtitleCue(0.0, 5.0, "This whole sentence comes from the audio track."),
        RawSubtitleCue(5.5, 11.0, "And so does this second complete sentence."),
    ]
    captions = [
        RawSubtitleCue(0.0, 2.0, "this whole sentence"),
        RawSubtitleCue(2.0, 4.0, "comes from the"),
        RawSubtitleCue(4.0, 7.0, "audio track and so does"),
    ]

    orch, _, fetcher = _start(tmp_path, sentences, captions)
    try:
        assert [seg.english_text for seg in orch._segments] == [cue.text for cue in sentences]
        assert fetcher.calls == 0
    finally:
        orch.stop()


def test_sentences_that_fit_their_place_are_never_sped_up(tmp_path: Path) -> None:
    # 2.4 s of speech (40 characters) in places of 5 s, one second apart.
    sentences = [_sentence(i * 6.0, i * 6.0 + 5.0, 40, f"calm{i}") for i in range(5)]

    orch, tts, _ = _start(tmp_path, sentences)
    try:
        tempos = [chunk.tempo for chunk in _chunks(orch, 5)]
        assert all(0.90 <= tempo <= 1.0 for tempo in tempos), tempos
        assert all(1.0 <= scale <= 1.0 / 0.90 + 1e-6 for _, scale in tts.calls)
        assert len(tts.calls) <= 2 * 5
    finally:
        orch.stop()


def test_speech_too_long_for_its_place_shares_one_gentle_tempo_instead_of_rushing_single_sentences(
    tmp_path: Path,
) -> None:
    # 4.8 s of speech (80 characters) for every 4.2 s of video, eight sentences without a pause,
    # then a ninth one that would fit by itself.
    sentences = [_sentence(i * 4.2, (i + 1) * 4.2, 80, f"dense{i}") for i in range(8)]
    sentences.append(_sentence(8 * 4.2, 8 * 4.2 + 6.0, 60, "closing"))

    orch, tts, _ = _start(tmp_path, sentences)
    try:
        chunks = _chunks(orch, 9)
        tempos = [chunk.tempo for chunk in chunks]
        dense = tempos[:8]
        # Faster than natural, inside the comfortable range, and close to each other.
        assert all(1.0 < tempo <= 1.25 for tempo in dense), tempos
        assert max(dense) - min(dense) <= 0.12, tempos
        assert all(abs(b - a) <= 0.06 + 0.05 + 1e-6 for a, b in zip(dense, dense[1:])), tempos
        # Each sentence's audio is what the voice produced at that tempo: nothing is stretched after.
        for chunk in chunks:
            natural = len(chunk.spanish_text) * SECONDS_PER_CHAR
            assert abs(chunk.duration_sec - natural / chunk.tempo) < 0.05
        assert len(tts.calls) <= 2 * 9
    finally:
        orch.stop()


def test_a_slow_voice_keeps_up_with_dense_speech_instead_of_starting_every_sentence_late(
    tmp_path: Path,
) -> None:
    # This voice says 16.7 characters a second; the video needs 23.5 (80 characters every 3.4 s).
    sentences = [_sentence(i * 3.4, (i + 1) * 3.4, 80, f"quick{i}") for i in range(16)]

    orch, _, _ = _start(tmp_path, sentences)
    try:
        chunks = _chunks(orch, 16)
        late, end = [], 0.0
        for sentence, chunk in zip(sentences, chunks):
            start = max(sentence.start_sec, end + 0.10) if late else sentence.start_sec
            late.append(start - sentence.start_sec)
            end = start + chunk.duration_sec
        # 23.5 characters a second is inside the range a dub is spoken at: no sentence starts
        # further behind than the 1.2 s it may borrow from the ones after it, and the last one
        # ends within the pause that follows the speech.
        assert max(late) < 1.2 + 0.15, [round(x, 2) for x in late]
        assert end - sentences[-1].end_sec < 0.8 + 0.45 + 0.15
        assert all(chunk.tempo <= 1.50 for chunk in chunks)
    finally:
        orch.stop()


def test_the_pause_after_the_last_known_sentence_is_not_borrowed_while_more_of_the_video_is_unread(
    tmp_path: Path,
) -> None:
    # Six dense sentences are known (0 to 20.4 s) of a video two minutes long: what follows them is
    # probably more speech, not a pause to finish late in.
    sentences = [_sentence(i * 3.4, (i + 1) * 3.4, 80, f"early{i}") for i in range(6)]
    transcriber = _SentenceTranscriber(sentences, tmp_path / "fake.m4a", video_sec=120.0)

    orch, _, _ = _start(tmp_path, sentences, transcriber=transcriber)
    try:
        end = 0.0
        for sentence, chunk in zip(sentences, _chunks(orch, 6)):
            end = max(sentence.start_sec, end + 0.10) + chunk.duration_sec
        assert end - sentences[-1].end_sec <= 0.45 + 0.15
    finally:
        transcriber.rest_of_video.set()
        orch.stop()


class _RealTimePlayback:
    """Plays in real time and stops as soon as the orchestrator asks, like the audio device does."""

    def __init__(self) -> None:
        self.plays: list[tuple[float, float]] = []  # (length, played)

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id
        length = samples.shape[0] / float(sample_rate)
        started = time.monotonic()
        while time.monotonic() - started < length:
            if should_abort is not None and should_abort():
                break
            time.sleep(0.01)
        played = time.monotonic() - started
        self.plays.append((length, played))
        return played

    def stop(self) -> None:
        return None


class _VideoAtSpeed:
    """A video the viewer watches at their own speed (no browser bridge: the app is not told it)."""

    def __init__(self, speed: float) -> None:
        self._speed = speed
        self._playing = False
        self._pos = 0.0
        self._wall = time.monotonic()
        self._lock = threading.Lock()

    def _advance(self) -> None:
        now = time.monotonic()
        if self._playing:
            self._pos += (now - self._wall) * self._speed
        self._wall = now

    def pause_media(self) -> bool:
        with self._lock:
            self._advance()
            self._playing = False
        return True

    def resume_media(self) -> bool:
        with self._lock:
            self._advance()
            self._playing = True
        return True

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot:
        del include_url
        with self._lock:
            self._advance()
            return MediaClockSnapshot("chrome", "Talk", "Channel", self._pos, 300.0, self._playing, VIDEO_URL)


def test_speech_is_not_cut_short_when_the_viewer_watches_at_four_times_the_speed(tmp_path: Path) -> None:
    # Found by the independent verifier: the video moving at 4x was taken for a jump, so every
    # sentence was cut after about a second and started again.
    sentences = [_sentence(i * 10.0, i * 10.0 + 6.0, 40, f"fast{i}") for i in range(3)]
    playback = _RealTimePlayback()
    tts = _RecordingTts()
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=playback,
        media_transport=_VideoAtSpeed(4.0),
        transcript_fetcher=_CaptionFetcher([]),
        mt_provider=_SameLengthMt,
        tts_provider=lambda: tts,
        audio_transcriber=_SentenceTranscriber(sentences, tmp_path / "fake.m4a"),
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=60.0,
        lookahead_buffer_seconds=60.0,
    )
    orch.start(
        youtube_url=VIDEO_URL,
        headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
        sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        base_length_scale=1.0,
    )
    try:
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and len(playback.plays) < 2:
            time.sleep(0.05)
    finally:
        orch.stop()

    assert len(playback.plays) >= 2
    cut_short = [(round(length, 2), round(played, 2)) for length, played in playback.plays[:2] if played < length - 0.15]
    assert cut_short == []


def test_a_voice_change_while_a_sentence_is_prepared_leaves_nothing_of_the_old_voice_behind(
    tmp_path: Path,
) -> None:
    # Found by the independent verifier: the sentence being prepared when the voice changed wrote
    # the old voice's pace and its end time into the state the new voice starts from.
    from traductor.adapters.youtube.transcript_fetcher import SubtitleSegment
    from traductor.application.dub_timeline import SourceSpeechRate

    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=_PausedVideo(),
        transcript_fetcher=_CaptionFetcher([]),
        mt_provider=_SameLengthMt,
        tts_provider=lambda: None,  # type: ignore[arg-type,return-value]
    )

    class _SlowOldVoice:
        changed = False

        def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
            # The voice change lands while this sentence is being spoken by the old voice.
            if not self.changed:
                self.changed = True
                with orch._buffer_cond:
                    orch._voice_generation += 1
                    orch._forget_voice_pace()
            return np.zeros(int(len(text) * 0.12 * length_scale * SAMPLE_RATE), dtype=np.float32), SAMPLE_RATE

    segments = [
        SubtitleSegment(i, i * 3.0, i * 3.0 + 2.5, f"This is a rather ordinary sentence number {i}.")
        for i in range(4)
    ]

    orch._build_chunk(segments, 0, _SameLengthMt(), _SlowOldVoice(), 1.0, 0)

    fresh = SourceSpeechRate().seconds_per_char
    assert orch._target_speech.seconds_per_char == fresh
    assert orch._source_speech.seconds_per_char == fresh
    assert orch._pace_key is None
    assert orch._pace_free_sec is None


def test_stopping_while_a_sentence_is_awaited_does_not_pause_the_video(tmp_path: Path) -> None:
    class _CountingVideo(_PausedVideo):
        pauses = 0

        def pause_media(self) -> bool:
            self.pauses += 1
            return True

    video = _CountingVideo()
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=video,
        transcript_fetcher=_CaptionFetcher([]),
        mt_provider=_SameLengthMt,
        tts_provider=lambda: None,  # type: ignore[arg-type,return-value]
    )
    orch._stop_event.set()

    assert orch._wait_or_rebuffer_chunk(0) is None
    assert video.pauses == 0


class _PauseAsSentenceEnds(_RealTimePlayback):
    """The viewer pauses the video just as the first sentence finishes, and plays again shortly after."""

    def __init__(self, video: _VideoAtSpeed, pause_with_left_sec: float) -> None:
        super().__init__()
        self._video = video
        self._left_sec = pause_with_left_sec
        self._paused_once = False

    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        if self._paused_once:
            return super().play_pcm(output_device_id, samples, sample_rate, should_abort)
        self._paused_once = True
        length = samples.shape[0] / float(sample_rate)
        played = max(0.0, length - self._left_sec)
        time.sleep(played)
        self._video.pause_media()
        self.plays.append((length, played))
        threading.Timer(0.4, self._video.resume_media).start()
        return played


def _run_with_a_pause_at_the_end_of_the_first_sentence(tmp_path: Path, left_sec: float) -> list[float]:
    sentences = [_sentence(0.0, 1.5, 20, "first"), _sentence(4.0, 5.0, 10, "second")]
    video = _VideoAtSpeed(1.0)
    playback = _PauseAsSentenceEnds(video, left_sec)
    tts = _RecordingTts()
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=playback,
        media_transport=video,
        transcript_fetcher=_CaptionFetcher([]),
        mt_provider=_SameLengthMt,
        tts_provider=lambda: tts,
        audio_transcriber=_SentenceTranscriber(sentences, tmp_path / "fake.m4a"),
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=60.0,
        lookahead_buffer_seconds=60.0,
    )
    orch.start(
        youtube_url=VIDEO_URL,
        headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
        sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        base_length_scale=1.0,
    )
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and len(playback.plays) < 2:
            time.sleep(0.05)
        time.sleep(0.2)
    finally:
        orch.stop()
    return [round(length, 2) for length, _played in playback.plays]


def test_a_sentence_already_said_is_not_said_again_after_a_pause_at_its_very_end(tmp_path: Path) -> None:
    # Reported by the user: "cuando hacía un corte volvía a repetir las últimas palabras y seguía
    # bien después". A pause that fell on the last instant of a sentence left it as the one to speak.
    first, second = _run_with_a_pause_at_the_end_of_the_first_sentence(tmp_path, left_sec=0.0)[:2]

    # The second thing heard is the second sentence, half as long as the first.
    assert second < first * 0.7


def test_a_sentence_paused_with_only_an_instant_left_is_not_said_again(tmp_path: Path) -> None:
    first, second = _run_with_a_pause_at_the_end_of_the_first_sentence(tmp_path, left_sec=0.1)[:2]

    assert second < first * 0.7
