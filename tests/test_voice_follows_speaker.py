"""Our voice is a man's or a woman's after whoever speaks in the video, when that can be told.

The dub tells who speaks once per video, before its first sentence is spoken; the app picks the
voice. A voice the viewer chose by hand for that video is kept.
"""

from __future__ import annotations

from pathlib import Path
import time

import numpy as np
import pytest

from tests.test_audio_wish_follow import VIDEO, _wish
from tests.test_doctor_window_and_tray_state import _make_tray
from tests.test_speaker_gender import RATE, _speech
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube.audio_track_transcriber import YouTubeAudioTrackSession
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue, extract_youtube_video_id
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.model_manager import (
    get_voices_for_language,
    pick_voice_for_gender,
    resolve_voice_profile,
)
from traductor.application.youtube_prebuffer_orchestrator import DubStopped, YoutubePreBufferOrchestrator
from traductor.domain.models import AppConfig, CaptureSink, HeadsetProfile, MediaClockSnapshot

FIRST_URL = "https://www.youtube.com/watch?v=AAA11111111"
NEXT_URL = "https://www.youtube.com/watch?v=BBB22222222"
MAN = _speech(110.0, seconds=20.0)
WOMAN = _speech(210.0, seconds=20.0)
NOBODY = np.random.default_rng(3).normal(0, 0.05, RATE * 20).astype(np.float32)

SENTENCES = [
    RawSubtitleCue(0.5, 3.0, "First sentence of the talk."),
    RawSubtitleCue(4.0, 7.0, "Second sentence of the talk."),
]


class _Router:
    def supports_auto_routing(self) -> bool:
        return True

    def get_default_output_device_id(self) -> str:
        return "out"

    def set_default_output_device(self, _device: str) -> bool:
        return True


class _Playback:
    def play_pcm(self, output_device_id: str, samples: np.ndarray, sample_rate: int, should_abort=None) -> float:
        del output_device_id, should_abort
        time.sleep(0.02)
        return samples.shape[0] / float(sample_rate)

    def stop(self) -> None:
        return None


class _Video:
    """The browser's video, as the system's media clock tells it."""

    def __init__(self) -> None:
        self.url = FIRST_URL

    def pause_media(self) -> bool:
        return True

    def resume_media(self) -> bool:
        return True

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot:
        del include_url
        return MediaClockSnapshot("chrome", "Talk", "Channel", 0.0, 120.0, False, self.url)


class _Transcriber:
    """The audio track of each video: its sentences and its sound."""

    def __init__(self, sound: dict[str, np.ndarray] | None) -> None:
        self._sound = sound
        self.asked_sound: list[tuple[str, float]] = []
        if sound is None:
            self.read_audio = None  # a transcriber that cannot hand the sound over

    def fetch_metadata_and_audio(self, youtube_url: str, source_lang: str = "en") -> YouTubeAudioTrackSession:
        return YouTubeAudioTrackSession(
            video_id=extract_youtube_video_id(youtube_url) or "",
            title="Talk",
            audio_path=Path("never-read.m4a"),
            duration_sec=SENTENCES[-1].end_sec,
            whisper_prompt="",
            protected_terms=[],
            source_lang=source_lang,
        )

    def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
        del session, asr, window_sec
        return [cue for cue in SENTENCES if cue.end_sec > start_sec]

    def read_audio(self, session, start_sec: float, window_sec: float) -> np.ndarray:  # type: ignore[no-redef]
        del window_sec
        self.asked_sound.append((session.video_id, start_sec))
        return self._sound[session.video_id]


class _Mt:
    def translate(self, text: str, source_lang: str = "en", target_lang: str = "es") -> str:
        del source_lang, target_lang
        return text


class _Tts:
    def __init__(self, events: list) -> None:
        self._events = events
        self.scale_of: dict[str, float] = {}

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        self._events.append(("spoken", text))
        self.scale_of[text] = length_scale
        return np.full(16000, 0.2, dtype=np.float32), 16000


def _dub(
    tmp_path: Path,
    sound,
    answer: float | None = None,
    with_speaker: bool = True,
    transcriber: object | None = None,
    events: list | None = None,
    **start: object,
):
    events = [] if events is None else events
    tts = _Tts(events)
    video = _Video()

    def _speaker(gender: str, video_id: str) -> float | None:
        events.append(("speaker", gender, video_id))
        return answer

    def _voice():
        events.append(("voice loaded",))
        return tts

    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Playback(),
        media_transport=video,
        transcript_fetcher=object(),
        mt_provider=_Mt,
        tts_provider=_voice,
        audio_transcriber=transcriber or _Transcriber(sound),
        asr_provider=lambda: object(),  # type: ignore[arg-type,return-value]
        initial_buffer_seconds=60.0,
        lookahead_buffer_seconds=60.0,
        speaker_voice=_speaker if with_speaker else None,
    )
    orch.start(
        youtube_url=FIRST_URL,
        headset=HeadsetProfile("h1", "G432", "out", "Out", "m", "Mic"),
        sink=CaptureSink("sink", "CABLE", "in", "In", "virtual_cable"),
        base_length_scale=1.0,
        **start,  # type: ignore[arg-type]
    )
    return orch, tts, events, video


def _speakers(events: list) -> list[tuple]:
    return [event[1:] for event in events if event[0] == "speaker"]


def _wait(condition, seconds: float = 6.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.03)
    return False


# --- The dub tells who speaks -----------------------------------------------------------------------


def test_who_speaks_is_told_once_before_the_voice_is_loaded_and_anything_is_spoken(tmp_path: Path) -> None:
    orch, _tts, events, _video = _dub(tmp_path, {"AAA11111111": WOMAN})
    try:
        assert _speakers(events) == [("Female", "AAA11111111")]
        told = events.index(("speaker", "Female", "AAA11111111"))
        assert told < events.index(("voice loaded",))
        assert all(event[0] != "spoken" for event in events[:told])
    finally:
        orch.stop()


def test_a_man_speaking_is_told_as_such(tmp_path: Path) -> None:
    orch, _tts, events, _video = _dub(tmp_path, {"AAA11111111": MAN})
    try:
        assert _speakers(events) == [("Male", "AAA11111111")]
    finally:
        orch.stop()


def test_the_pace_of_the_voice_picked_for_the_speaker_is_the_one_spoken_with(tmp_path: Path) -> None:
    orch, tts, _events, _video = _dub(tmp_path, {"AAA11111111": WOMAN}, answer=2.0)
    try:
        chunk = orch._buffered[0]
        assert tts.scale_of[chunk.spanish_text] * chunk.tempo == pytest.approx(2.0)
    finally:
        orch.stop()


def test_the_voice_is_kept_when_the_app_picks_no_other(tmp_path: Path) -> None:
    orch, tts, _events, _video = _dub(tmp_path, {"AAA11111111": WOMAN}, answer=None)
    try:
        chunk = orch._buffered[0]
        assert tts.scale_of[chunk.spanish_text] * chunk.tempo == pytest.approx(1.0)
    finally:
        orch.stop()


def test_nothing_is_told_when_who_speaks_cannot_be_told(tmp_path: Path) -> None:
    orch, tts, events, _video = _dub(tmp_path, {"AAA11111111": NOBODY})
    try:
        assert _speakers(events) == []
        assert tts.scale_of  # and the video is dubbed all the same
    finally:
        orch.stop()


def test_a_dub_without_the_videos_sound_or_without_anyone_to_tell_starts_as_before(tmp_path: Path) -> None:
    for sound, with_speaker in ((None, True), ({"AAA11111111": WOMAN}, False)):
        orch, tts, events, _video = _dub(tmp_path, sound, with_speaker=with_speaker)
        try:
            assert _speakers(events) == []
            assert tts.scale_of
        finally:
            orch.stop()


def test_a_start_called_off_while_the_sound_is_read_tells_nobody_who_speaks(tmp_path: Path) -> None:
    called_off: list[bool] = []

    class _CalledOffWhileReading(_Transcriber):
        def read_audio(self, session, start_sec: float, window_sec: float) -> np.ndarray:  # type: ignore[no-redef]
            called_off.append(True)  # the viewer changes their mind while the sound is read
            return super().read_audio(session, start_sec, window_sec)

    events: list = []
    transcriber = _CalledOffWhileReading({"AAA11111111": WOMAN})
    with pytest.raises(DubStopped):
        _dub(tmp_path, None, transcriber=transcriber, events=events, called_off=lambda: bool(called_off))
    assert _speakers(events) == []
    assert ("voice loaded",) not in events
    assert len(transcriber.asked_sound) == 1  # and the sound is not read a second time


def test_who_speaks_is_told_again_for_the_next_video(tmp_path: Path) -> None:
    orch, _tts, events, video = _dub(tmp_path, {"AAA11111111": WOMAN, "BBB22222222": MAN})
    try:
        video.url = NEXT_URL
        assert _wait(lambda: len(_speakers(events)) == 2)
        assert _speakers(events) == [("Female", "AAA11111111"), ("Male", "BBB22222222")]
        loaded_again = [i for i, event in enumerate(events) if event == ("voice loaded",)]
        assert len(loaded_again) == 1  # no other voice was picked: the one in use goes on
    finally:
        orch.stop()


def test_the_next_video_is_spoken_with_the_voice_picked_for_its_speaker(tmp_path: Path) -> None:
    orch, tts, events, video = _dub(tmp_path, {"AAA11111111": WOMAN, "BBB22222222": MAN}, answer=2.0)
    try:
        video.url = NEXT_URL
        assert _wait(lambda: len([e for e in events if e == ("voice loaded",)]) == 2)
        told = events.index(("speaker", "Male", "BBB22222222"))
        loaded = [i for i, event in enumerate(events) if event == ("voice loaded",)][1]
        assert told < loaded
        assert _wait(lambda: any(e[0] == "spoken" for e in events[loaded:]))
    finally:
        orch.stop()


# --- The app picks the voice ------------------------------------------------------------------------


def _voices(lang: str, gender: str) -> list[str]:
    return [voice.voice_id for voice in get_voices_for_language(lang) if voice.gender == gender]


def _tray_with(spanish_voice: str, video: str = VIDEO, **config: object):
    tray = _make_tray(AppConfig(spanish_voice=spanish_voice, **config))  # type: ignore[arg-type]
    tray._speed_bridge.audio_wish = _wish("ours", video=video)
    return tray


def test_a_woman_speaking_gets_a_womans_voice_and_its_pace() -> None:
    man = _voices("es", "Male")[0]
    tray = _tray_with(man)

    pace = tray._voice_for_speaker("Female", VIDEO)

    picked = resolve_voice_profile(tray._config.spanish_voice, target_lang="es")
    assert picked.gender == "Female" and picked.language == "es"
    assert pace == picked.natural_length_scale
    tray._config_store.save_config.assert_called_with(tray._config)
    assert tray._speed_bridge.set_hud_state.call_args.kwargs["gender"] == "Female"  # the pill shows it


def test_the_voice_in_use_is_kept_when_it_is_already_of_the_speakers_kind() -> None:
    man = _voices("es", "Male")[-1]
    tray = _tray_with(man)

    assert tray._voice_for_speaker("Male", VIDEO) is None

    assert tray._config.spanish_voice == man
    tray._config_store.save_config.assert_not_called()


def test_a_video_in_spanish_dubbed_into_english_gets_an_english_voice() -> None:
    tray = _tray_with(_voices("es", "Male")[0], direction="es_to_en", english_voice=_voices("en", "Male")[0])
    tray._video_direction = "es_to_en"

    tray._voice_for_speaker("Female", VIDEO)

    picked = resolve_voice_profile(tray._config.english_voice, target_lang="en")
    assert picked.gender == "Female" and picked.language == "en"
    assert tray._config.spanish_voice == _voices("es", "Male")[0]


def test_a_gender_chosen_by_hand_on_this_video_is_kept() -> None:
    tray = _tray_with(_voices("es", "Female")[0])
    tray._on_speaker_gender_detected_ui("Male")  # the viewer's click in the pill
    chosen = tray._config.spanish_voice

    assert tray._voice_for_speaker("Female", VIDEO) is None
    assert tray._config.spanish_voice == chosen


def test_a_voice_chosen_by_hand_on_this_video_is_kept() -> None:
    tray = _tray_with(_voices("es", "Female")[0])
    man = _voices("es", "Male")[-1]
    tray._on_hud_command_ui("voice_select", man)

    assert tray._voice_for_speaker("Female", VIDEO) is None
    assert tray._config.spanish_voice == man


def test_the_next_video_follows_its_speaker_again() -> None:
    tray = _tray_with(_voices("es", "Female")[0])
    tray._on_speaker_gender_detected_ui("Male")  # chosen by hand, for this video

    tray._voice_for_speaker("Female", "BBB22222222")

    assert resolve_voice_profile(tray._config.spanish_voice, target_lang="es").gender == "Female"


def test_the_viewers_own_voice_of_that_kind_is_the_one_picked() -> None:
    women = _voices("es", "Female")
    man = _voices("es", "Male")[0]
    default_pick = pick_voice_for_gender("Female", target_lang="es", current_voice_id=man).voice_id
    hers = next(voice for voice in women if voice != default_pick)
    tray = _tray_with(man)

    tray._on_hud_command_ui("voice_select", hers)  # once, by hand
    tray._on_hud_command_ui("voice_select", man)
    assert tray._config.voice_by_gender == {"es:Female": hers, "es:Male": man}

    tray._voice_for_speaker("Female", "BBB22222222")  # another video, a woman speaking
    assert tray._config.spanish_voice == hers

    tray._on_hud_command_ui("voice_select", man)
    tray._on_speaker_gender_detected_ui("Female")  # and the pill's own "female voice" brings her back
    assert tray._config.spanish_voice == hers


def test_a_voice_remembered_that_no_longer_exists_is_not_picked() -> None:
    man = _voices("es", "Male")[0]
    tray = _tray_with(man, voice_by_gender={"es:Female": "es_XX-gone-voice"})

    tray._voice_for_speaker("Female", VIDEO)

    picked = resolve_voice_profile(tray._config.spanish_voice, target_lang="es")
    assert picked.gender == "Female" and picked.voice_id in _voices("es", "Female")


def test_the_voices_remembered_survive_the_config_file(tmp_path: Path) -> None:
    store = JsonConfigStore(tmp_path)
    store.save_config(AppConfig(voice_by_gender={"es:Female": "es_AR-daniela-high"}))
    assert store.load_config().voice_by_gender == {"es:Female": "es_AR-daniela-high"}
    assert AppConfig().voice_by_gender == {}
