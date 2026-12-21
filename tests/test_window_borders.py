"""No sentence is said twice where two readings of the video's audio meet.

The audio is read in windows. The sentence a window's end cuts used to be kept as it was read (a
part of it) and read again, whole, by the next window: the viewer heard its beginning twice, every
25 seconds or so. A sentence the video has jumped far past is not said either.
"""

from __future__ import annotations

from pathlib import Path
import threading
import time

from tests.test_dub_pacing_in_orchestrator import (
    VIDEO_URL,
    _CaptionFetcher,
    _PausedVideo,
    _RealTimePlayback,
    _RecordingTts,
    _Router,
    _SameLengthMt,
    _VideoAtSpeed,
)
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.audio_track_transcriber import YouTubeAudioTrackSession
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator
from traductor.domain.models import CaptureSink, HeadsetProfile

HEADSET = HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic")
SINK = CaptureSink("sink", "CABLE", "in", "In", "virtual_cable")

# What the reader gave for the first two windows of a real video (NFd6u10Ez50, in Spanish): the
# sentence each window's end cuts comes back closed with a full stop, as if it were whole.
FIRST_WINDOW = [
    RawSubtitleCue(0.0, 5.12, "Como no podés llorar con la evolución que está teniendo BAN."),
    RawSubtitleCue(5.32, 10.62, "Supongo que conocéis el entorno de ejecución, pero es que BAN."),
    RawSubtitleCue(10.76, 15.28, "No es solo un entorno de ejecución, es un todo en uno."),
    RawSubtitleCue(15.46, 21.94, "No solo es una alternativa Node.js, a conexión de base de datos."),
]
SECOND_WINDOW = [
    RawSubtitleCue(21.94, 27.16, "de base de datos, instalador de paquetes, de testing, es tremendo."),
    RawSubtitleCue(27.16, 28.38, "es muy rápido."),
    RawSubtitleCue(38.84, 44.70, "¿Qué tiene de interesante esto para el mundo de la programación?"),
    RawSubtitleCue(44.92, 47.48, "Bueno pues es que Van es lo que utiliza cló..."),
]


def _trim(cues: list[RawSubtitleCue], start: float, end: float, video_sec: float = 600.0):
    return YoutubePreBufferOrchestrator._trim_incomplete_edge_cue(
        cues, window_start=start, window_end=end, duration_sec=video_sec
    )


def test_the_sentence_a_window_cuts_is_left_for_the_next_reading() -> None:
    kept, read_on_from = _trim(FIRST_WINDOW, 0.0, 22.0)

    assert [c.text for c in kept] == [c.text for c in FIRST_WINDOW[:3]]
    # The next reading begins where the last whole sentence ends: nothing is read twice.
    assert read_on_from == 15.28


def test_a_cut_sentence_closed_with_dots_is_left_for_the_next_reading_too() -> None:
    kept, read_on_from = _trim(SECOND_WINDOW, 19.5, 47.5)

    assert [c.text for c in kept] == [c.text for c in SECOND_WINDOW[:3]]
    assert read_on_from == 44.70


def test_a_sentence_that_ends_well_before_the_windows_end_is_kept() -> None:
    whole = FIRST_WINDOW[:3] + [RawSubtitleCue(15.46, 19.9, "Y esto es todo.")]

    kept, read_on_from = _trim(whole, 0.0, 22.0)

    assert [c.text for c in kept] == [c.text for c in whole]
    # What follows is read from the end of that sentence, not from inside it.
    assert read_on_from == 19.9


def test_a_window_that_ends_in_silence_is_read_on_a_little_before_its_end() -> None:
    quiet = FIRST_WINDOW[:2]

    kept, read_on_from = _trim(quiet, 0.0, 22.0)

    assert kept == quiet
    assert read_on_from == 19.5


def test_the_last_window_of_a_video_keeps_all_its_sentences() -> None:
    kept, read_on_from = _trim(FIRST_WINDOW, 0.0, 22.0, video_sec=22.2)

    assert kept == FIRST_WINDOW
    assert read_on_from == 22.0


def test_a_window_that_is_one_long_sentence_is_kept_so_the_reading_goes_on() -> None:
    lone = [RawSubtitleCue(0.4, 21.9, "Una sola frase muy larga.")]

    kept, read_on_from = _trim(lone, 0.0, 22.0)

    assert kept == lone
    assert read_on_from == 21.9


class _SpokenTrack:
    """Speech without a pause, read as the real reader reads a window.

    A window gives the words inside it; the sentence its end cuts comes back with the words that
    fit, closed with a full stop, and the one its start cuts comes back from the first word inside.
    """

    def __init__(self, audio_path: Path, sentences: int = 14) -> None:
        self._audio_path = audio_path
        self.windows: list[tuple[float, float]] = []
        self.words: list[tuple[str, float, float, int]] = []
        for s in range(sentences):
            start = s * 5.4
            for w in range(9):
                t0 = start + w * (5.2 / 9)
                self.words.append((f"s{s}w{w}", t0, t0 + 5.2 / 9, s))
        self.video_sec = self.words[-1][2] + 0.2

    def fetch_metadata_and_audio(self, youtube_url: str, source_lang: str = "en") -> YouTubeAudioTrackSession:
        del youtube_url
        return YouTubeAudioTrackSession(
            video_id="piFzI2TU0eI",
            title="Talk",
            audio_path=self._audio_path,
            duration_sec=self.video_sec,
            whisper_prompt="",
            protected_terms=[],
            source_lang=source_lang,
        )

    def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
        del session, asr
        end_sec = start_sec + window_sec
        self.windows.append((round(start_sec, 2), round(end_sec, 2)))
        cues: list[RawSubtitleCue] = []
        by_sentence: dict[int, list[tuple[str, float, float]]] = {}
        for word, t0, t1, s in self.words:
            if start_sec <= (t0 + t1) / 2 < end_sec:
                by_sentence.setdefault(s, []).append((word, t0, t1))
        for s in sorted(by_sentence):
            inside = by_sentence[s]
            cues.append(
                RawSubtitleCue(
                    round(max(start_sec, inside[0][1]), 3),
                    round(min(end_sec, inside[-1][2]), 3),
                    " ".join(w for w, _, _ in inside) + ".",
                )
            )
        return cues


def test_no_word_is_said_twice_and_none_is_lost_where_two_readings_meet(tmp_path: Path) -> None:
    track = _SpokenTrack(tmp_path / "fake.m4a")
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_RealTimePlayback(),
        media_transport=_PausedVideo(),
        transcript_fetcher=_CaptionFetcher([]),
        mt_provider=_SameLengthMt,
        tts_provider=_RecordingTts,
        audio_transcriber=track,
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=5.0,
        lookahead_buffer_seconds=45.0,
    )
    orch.start(youtube_url=VIDEO_URL, headset=HEADSET, sink=SINK, base_length_scale=1.0)
    try:
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and orch._audio_frontier_sec < 60.0:
            time.sleep(0.02)
        sentences = [seg.english_text for seg in orch._segments]
    finally:
        orch.stop()

    said = [w.strip(".") for text in sentences for w in text.split()]
    twice = sorted({w for w in said if said.count(w) > 1})
    assert twice == [], f"said twice: {twice}\nwindows read: {track.windows}"
    spoken = [w for w, _, _, _ in track.words][: len(said)]
    assert said == spoken, f"windows read: {track.windows}"
    assert len(said) >= 9 * 10  # the reading did go on past the first windows


class _OldSentencesArriveLate:
    """The opening is read at once; a reading of what follows it arrives when the test lets it."""

    def __init__(self, audio_path: Path) -> None:
        self._audio_path = audio_path
        self.late_reading = threading.Event()
        self._late_given = False

    def fetch_metadata_and_audio(self, youtube_url: str, source_lang: str = "en") -> YouTubeAudioTrackSession:
        del youtube_url
        return YouTubeAudioTrackSession(
            video_id="piFzI2TU0eI",
            title="Talk",
            audio_path=self._audio_path,
            duration_sec=300.0,
            whisper_prompt="",
            protected_terms=[],
            source_lang=source_lang,
        )

    def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
        del session, asr, window_sec
        if start_sec <= 0.0:
            return [RawSubtitleCue(0.0, 4.0, "The opening sentence is being said now.")]
        if not self._late_given:
            self._late_given = True
            self.late_reading.wait(timeout=10.0)
            return [
                RawSubtitleCue(24.0, 28.0, "An old sentence the video has left behind."),
                RawSubtitleCue(34.0, 38.0, "Another old sentence, the last one known."),
            ]
        time.sleep(0.05)
        return []


class _VideoThatJumps(_VideoAtSpeed):
    def jump_to(self, sec: float) -> None:
        with self._lock:
            self._advance()
            self._pos = sec


def test_a_sentence_the_video_has_jumped_far_past_is_not_said(tmp_path: Path) -> None:
    # Seen on the real app: the viewer jumped from 0:13 to 4:41 and the last sentence read before
    # the jump (the one of 1:33) was said there.
    track = _OldSentencesArriveLate(tmp_path / "fake.m4a")
    playback = _RealTimePlayback()
    video = _VideoThatJumps(1.0)
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=playback,
        media_transport=video,
        transcript_fetcher=_CaptionFetcher([]),
        mt_provider=_SameLengthMt,
        tts_provider=_RecordingTts,
        audio_transcriber=track,
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=5.0,
        lookahead_buffer_seconds=45.0,
    )
    orch.start(youtube_url=VIDEO_URL, headset=HEADSET, sink=SINK, base_length_scale=1.0)
    try:
        time.sleep(0.6)  # the opening sentence is being said
        video.jump_to(200.0)
        time.sleep(0.4)
        track.late_reading.set()  # the reading that was under way arrives: sentences of 0:24-0:38
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and len(orch._segments) < 3:
            time.sleep(0.02)
        time.sleep(1.5)
        known = len(orch._segments)
    finally:
        orch.stop()

    assert known == 3
    # Only the opening sentence was said (and cut by the jump): nothing old at 3:20.
    assert len(playback.plays) == 1, playback.plays
