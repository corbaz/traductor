"""Our voice says what the subtitles on the screen say.

The viewer reads YouTube's subtitles in Spanish while our voice said the app's own reading of the
sound in its own translation: alike, never the same. The voice reads the subtitles themselves.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from tests.test_audio_wish_follow import HEADSET, SINK, _Mt, _Router
from tests.test_fast_start import _Track
from tests.test_voice_speed import RATE, _Bridge, _Fetcher, _Speaker, _tone, _Video
from traductor.adapters.persistence.config_store import JsonConfigStore
from traductor.adapters.youtube import speed_bridge as speed_bridge_module
from traductor.adapters.youtube.speed_bridge import YoutubeSpeedBridgeServer
from traductor.adapters.youtube.subtitle_sentences import sentences_from_subtitles
from traductor.adapters.youtube.transcript_fetcher import RawSubtitleCue
from traductor.application import youtube_prebuffer_orchestrator as orchestrator_module
from traductor.application.audio_route_guard import AudioRouteGuard
from traductor.application.youtube_prebuffer_orchestrator import YoutubePreBufferOrchestrator

VIDEO = "FFF66666666"
URL = f"https://www.youtube.com/watch?v={VIDEO}"

# As YouTube gives them: each line stays on the screen while the next one is already being said.
SUBTITLES = [
    RawSubtitleCue(0.2, 3.9, "Este es cada concepto,"),
    RawSubtitleCue(2.0, 5.4, "explicado en lenguaje sencillo. Empezamos"),
    RawSubtitleCue(4.0, 7.3, "por las reglas permanentes y los"),
    RawSubtitleCue(5.6, 9.0, "chequeos. Si has visto un par"),
    RawSubtitleCue(7.4, 11.0, "de videos y aún te sientes perdido, es normal."),
]


def _words(text: str) -> list[str]:
    return re.sub(r"\s+", " ", text).strip().split(" ")


# --- The subtitles, made into sentences -------------------------------------------------------


def test_every_word_of_the_subtitles_is_said_once_and_in_order() -> None:
    sentences = sentences_from_subtitles(SUBTITLES)

    said = [word for s in sentences for word in _words(s.english_text)]
    assert said == [word for cue in SUBTITLES for word in _words(cue.text)]
    assert [s.index for s in sentences] == list(range(len(sentences)))


def test_whole_sentences_are_said_whatever_line_they_begin_in() -> None:
    sentences = sentences_from_subtitles(SUBTITLES)

    assert [s.english_text for s in sentences] == [
        "Este es cada concepto, explicado en lenguaje sencillo.",
        "Empezamos por las reglas permanentes y los chequeos.",
        "Si has visto un par de videos y aún te sientes perdido, es normal.",
    ]
    # Each one when its first word is on the screen, and over when the next one begins.
    assert sentences[0].start_sec == pytest.approx(0.2, abs=0.01)
    assert 2.0 < sentences[1].start_sec < 4.0
    assert 5.6 < sentences[2].start_sec < 7.4
    assert all(a.end_sec <= b.start_sec + 0.01 for a, b in zip(sentences, sentences[1:], strict=False))


def test_what_is_not_speech_is_not_said() -> None:
    cues = [
        RawSubtitleCue(0.0, 2.0, "[Música]"),
        RawSubtitleCue(2.0, 4.0, ">> Hola a todos. [Aplausos]"),
        RawSubtitleCue(4.0, 6.0, "-¿Cómo están?"),
        RawSubtitleCue(6.0, 8.0, "♪ ♪"),
        RawSubtitleCue(8.0, 10.0, "[ __ ] bien, a -5 grados. -Con el sufijo -ito."),
    ]
    assert [s.english_text for s in sentences_from_subtitles(cues)] == [
        "Hola a todos.",
        "¿Cómo están?",
        "bien, a -5 grados.",
        "Con el sufijo -ito.",
    ]


def test_invisible_marks_are_not_given_to_the_voice() -> None:
    cues = [RawSubtitleCue(0.0, 3.0, "Es la serie Llama, y \u200b\u200beste es \ufeffel modelo.")]
    assert [s.english_text for s in sentences_from_subtitles(cues)] == ["Es la serie Llama, y este es el modelo."]


def test_a_word_said_twice_is_read_twice() -> None:
    cues = [RawSubtitleCue(0.0, 2.0, "Hola, hola, hola,"), RawSubtitleCue(2.0, 4.0, "hola, bienvenidos todos.")]
    assert sentences_from_subtitles(cues)[0].english_text == "Hola, hola, hola, hola, bienvenidos todos."


def test_subtitles_without_full_stops_are_said_in_breaths_that_do_not_end_on_a_loose_word() -> None:
    line = "hace poco di una charla de treinta minutos sobre los modelos de lenguaje y la gente"
    cues = [RawSubtitleCue(n * 4.0, n * 4.0 + 5.0, line) for n in range(6)]
    sentences = sentences_from_subtitles(cues)

    assert [w for s in sentences for w in _words(s.english_text)] == _words(" ".join([line] * 6))
    assert max(s.end_sec - s.start_sec for s in sentences) <= 8.5
    assert not [s.english_text for s in sentences if _words(s.english_text)[-1] in {"de", "los", "la", "y", "una"}]


def test_a_silence_of_the_video_is_not_talked_over() -> None:
    cues = [RawSubtitleCue(0.0, 2.0, "Mira esto"), RawSubtitleCue(9.0, 11.0, "y ahora esto otro.")]
    sentences = sentences_from_subtitles(cues)

    assert [(s.start_sec, s.english_text) for s in sentences] == [(0.0, "Mira esto"), (9.0, "y ahora esto otro.")]


def test_a_shortened_word_does_not_break_the_sentence() -> None:
    cues = [RawSubtitleCue(0.0, 3.0, "El Sr. Pérez vino a vernos ayer.")]
    assert [s.english_text for s in sentences_from_subtitles(cues)] == ["El Sr. Pérez vino a vernos ayer."]


def test_no_subtitles_give_no_sentences() -> None:
    assert sentences_from_subtitles([]) == []
    assert sentences_from_subtitles([RawSubtitleCue(0.0, 2.0, "[Música]")]) == []


# --- How they reach the app -------------------------------------------------------------------


def _told(text: str = "Hola") -> list[dict[str, object]]:
    return [{"start_sec": 0.0, "end_sec": 2.0, "text": text}]


def _tick(bridge: YoutubeSpeedBridgeServer, **more: object) -> dict[str, object]:
    return bridge._handle_sync_tick({"url": URL, "tab_id": 1, "visible": True, "currentTime": 1.0, "duration": 60.0, **more})


def test_a_translation_is_what_is_read_and_never_the_source() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    bridge._handle_captions_upload({"video_id": VIDEO, "lang": "es", "translated": True, "cues": _told()})

    assert [cue.text for cue in bridge.shown_subtitles(VIDEO, "es")] == ["Hola"]
    assert bridge.get_cached_browser_captions(VIDEO, "es") is None
    assert bridge.shown_subtitles("GGG77777777", "es") is None


def test_a_spanish_track_is_both() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    bridge._handle_captions_upload({"video_id": VIDEO, "lang": "es", "translated": False, "cues": _told()})

    assert [cue.text for cue in bridge.shown_subtitles(VIDEO, "es")] == ["Hola"]
    assert [cue.text for cue in bridge.get_cached_browser_captions(VIDEO, "es")] == ["Hola"]


def test_captions_in_another_language_are_not_taken_for_english() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    bridge._handle_captions_upload({"video_id": VIDEO, "lang": "de", "cues": _told("Guten Tag")})

    assert bridge.get_cached_browser_captions(VIDEO, "en") is None


def test_the_subtitles_shown_are_asked_for_and_waited_for() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert _tick(bridge)["need_captions"] is None
    got: list[object] = []
    asking = threading.Thread(target=lambda: got.append(bridge.request_shown_subtitles(VIDEO, "es", timeout_sec=5.0)))
    asking.start()
    deadline = time.monotonic() + 3.0
    need = None
    while need is None and time.monotonic() < deadline:
        need = _tick(bridge)["need_captions"]
    assert need == {"video_id": VIDEO, "lang": "es", "shown": True}

    # The captions of the video's own language, seen meanwhile, are not the answer.
    bridge._handle_captions_upload({"video_id": VIDEO, "lang": "en", "cues": _told("Hello")})
    assert _tick(bridge)["need_captions"] == need
    bridge._handle_captions_upload({"video_id": VIDEO, "lang": "es", "translated": True, "cues": _told()})
    asking.join(timeout=3.0)

    assert [cue.text for cue in got[0]] == ["Hola"]
    assert _tick(bridge)["need_captions"] is None


def test_whether_the_viewer_reads_subtitles_is_known() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.subtitles_on is False
    _tick(bridge, subtitles_on=True)
    assert bridge.subtitles_on is True
    _tick(bridge)  # an extension from before this field
    assert bridge.subtitles_on is False


def test_whether_an_advertisement_plays_is_known() -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    assert bridge.ad_showing is False
    _tick(bridge, ad=True, paused=True)
    assert bridge.ad_showing is True
    _tick(bridge)
    assert bridge.ad_showing is False


def test_an_advertisement_is_not_waited_for_once_its_tab_is_gone(monkeypatch) -> None:
    bridge = YoutubeSpeedBridgeServer(port=0)
    _tick(bridge, ad=True, paused=True)
    now = time.monotonic()
    monkeypatch.setattr(speed_bridge_module.time, "monotonic", lambda: now + 10.0)
    assert bridge.ad_showing is False


# --- A whole dub ------------------------------------------------------------------------------


class _Reading(_Bridge):
    """The browser's side with YouTube's subtitles on the screen, or about to be."""

    def __init__(self, video: _Video, shown=None, on: bool = True) -> None:
        super().__init__(video)
        self.shown, self.subtitles_on, self.asked = shown, on, 0

    def shown_subtitles(self, video_id: str, lang: str = "es"):
        assert lang == "es"
        return self.shown if video_id == VIDEO else None

    def request_shown_subtitles(self, video_id: str, lang: str = "es", timeout_sec: float = 0.0):
        self.asked += 1
        return self.shown_subtitles(video_id, lang)


class _Says:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    def synthesize_spanish(self, text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        self.spoken.append(text)
        return _tone(max(0.5, len(text) * 0.055) * length_scale), RATE


def _no_model():
    raise AssertionError("nothing has to be read nor translated")


def _dub(monkeypatch, tmp_path: Path, bridge_of, until: float, *, own=(), viewer=(), speed=1.0, **more):
    """Dubs the video until that second; what was said and at which second of the video."""
    video = _Video(monkeypatch, duration_sec=60.0, speed=speed)
    bridge = bridge_of(video)
    video.viewer = [(at, lambda act=act: act(bridge)) for at, act in viewer]
    said: list[tuple[float, str]] = []
    more.setdefault("mt_provider", _no_model)
    more.setdefault("tts_provider", _Says)
    direction = more.pop("direction", "en_to_es")
    orch = YoutubePreBufferOrchestrator(
        route_guard=AudioRouteGuard(_Router(), JsonConfigStore(tmp_path)),
        playback_stream=_Speaker(video),
        media_transport=video,
        transcript_fetcher=_Fetcher(list(own)),
        speed_bridge=bridge,
        on_translation=lambda event: said.append((video.position_sec, event.translated_text)),
        initial_buffer_seconds=5.0,
        **more,
    )
    try:
        orch.start(youtube_url=URL, headset=HEADSET, sink=SINK, direction=direction)
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and video.position_sec < until:
            time.sleep(0.01)
        assert video.position_sec >= until, f"the video stopped at {video.position_sec:.1f}"
    finally:
        orch.stop()
    return said, bridge


@pytest.mark.parametrize("direction", ["en_to_es", "es_to_es"])
def test_our_voice_says_the_subtitles_on_the_screen(monkeypatch, tmp_path: Path, direction: str) -> None:
    said, _ = _dub(monkeypatch, tmp_path, lambda v: _Reading(v, SUBTITLES), 13.0, direction=direction)

    assert _words(" ".join(text for _, text in said)) == _words(" ".join(cue.text for cue in SUBTITLES))


@pytest.mark.parametrize("speed", [0.5, 1.25, 2.0])
def test_it_stays_with_the_subtitles_at_every_speed(monkeypatch, tmp_path: Path, speed: float) -> None:
    said, _ = _dub(monkeypatch, tmp_path, lambda v: _Reading(v, SUBTITLES), 13.0, speed=speed)

    shown_at = [s.start_sec for s in sentences_from_subtitles(SUBTITLES)]
    assert [at for at, _ in said] == pytest.approx(shown_at, abs=0.6)


OWN = [RawSubtitleCue(n * 5.0, n * 5.0 + 4.0, f"This is sentence number {n}.") for n in range(8)]


@pytest.mark.parametrize("shown", [None, []])
def test_without_subtitles_to_read_it_goes_on_with_its_own_translation(monkeypatch, tmp_path: Path, shown) -> None:
    monkeypatch.setattr(orchestrator_module, "_SUBTITLES_WAIT_SEC", 0.2)
    said, bridge = _dub(
        monkeypatch, tmp_path, lambda v: _Reading(v, shown), 9.0, own=OWN, mt_provider=lambda: _Mt()
    )
    assert [text for _, text in said][:2] == ["ES: This is sentence number 0.", "ES: This is sentence number 1."]
    assert bridge.asked >= 1


def test_subtitles_are_waited_for_until_the_advertisement_is_over(monkeypatch, tmp_path: Path) -> None:
    """YouTube loads those of the video when its advertisement ends, however long that takes."""
    monkeypatch.setattr(orchestrator_module, "_SUBTITLES_WAIT_SEC", 0.15)

    class _AfterAnAdvertisement(_Reading):
        messages: list[str] = []

        @property
        def ad_showing(self) -> bool:
            if self.asked >= 20:
                self.shown = SUBTITLES
            return self.asked < 20

        def set_hud_state(self, **told) -> None:
            self.messages.append(told.get("busy_message") or "")

    said, bridge = _dub(monkeypatch, tmp_path, lambda v: _AfterAnAdvertisement(v, None), 4.0)
    assert said[0][1] == "Este es cada concepto, explicado en lenguaje sencillo."
    assert "Esperando el anuncio..." in bridge.messages


def test_subtitles_switched_off_are_not_waited_for(monkeypatch, tmp_path: Path) -> None:
    said, bridge = _dub(
        monkeypatch, tmp_path, lambda v: _Reading(v, None, on=False), 4.0, own=OWN, mt_provider=lambda: _Mt()
    )
    assert said[0][1] == "ES: This is sentence number 0."
    assert bridge.asked == 0


def test_subtitles_that_appear_in_the_middle_are_read_from_there_on(monkeypatch, tmp_path: Path) -> None:
    late = [RawSubtitleCue(n * 4.0, n * 4.0 + 4.0, f"Esta es la línea {n} de la pantalla.") for n in range(12)]

    def _switched_on(bridge: _Reading) -> None:
        bridge.shown = late

    said, _ = _dub(
        monkeypatch,
        tmp_path,
        lambda v: _Reading(v, None, on=False),
        30.0,
        own=OWN,
        viewer=[(6.0, _switched_on)],
        mt_provider=lambda: _Mt(),
    )
    texts = [text for _, text in said]
    first = next(n for n, text in enumerate(texts) if text.startswith("Esta"))
    assert texts[:first] == [f"ES: This is sentence number {n}." for n in range(first)] and first == 2
    # From the next line shown on, none skipped and none said twice.
    lines = [int(re.search(r"\d+", text)[0]) for text in texts[first:]]
    assert lines == list(range(lines[0], lines[0] + len(lines))) and lines[0] in (2, 3) and len(lines) >= 4
    assert all(at == pytest.approx(int(re.search(r"\d+", t)[0]) * 4.0, abs=0.8) for at, t in said[first + 1 :])


def test_subtitles_that_appear_while_the_sound_is_being_read_are_not_kept_waiting(monkeypatch, tmp_path: Path) -> None:
    late = [RawSubtitleCue(n * 4.0, n * 4.0 + 4.0, f"Esta es la línea {n} de la pantalla.") for n in range(12)]
    bridges: list[_Reading] = []
    moments: dict[str, float] = {}

    class _SlowReading(_Track):
        """Reads the first sentences at once, and takes long over what follows."""

        def transcribe_window(self, session, asr, start_sec: float, window_sec: float = 28.0):
            if start_sec < 4.0:
                return OWN[:1]
            time.sleep(1.5)  # our voice has said what there was: the video waits for more
            bridges[0].shown = late
            moments.setdefault("shown", time.monotonic())
            time.sleep(5.0)
            return []

    def _bridge_of(video: _Video) -> _Reading:
        bridges.append(_Reading(video, None, on=False))
        return bridges[0]

    class _Heard(_Says):
        def synthesize_spanish(self, text: str, length_scale: float = 1.0):
            if text.startswith("Esta"):
                moments.setdefault("read", time.monotonic())
            return super().synthesize_spanish(text, length_scale)

    said, _ = _dub(
        monkeypatch,
        tmp_path,
        _bridge_of,
        12.0,
        mt_provider=lambda: _Mt(),
        audio_transcriber=_SlowReading([]),
        asr_provider=lambda: object(),
        tts_provider=_Heard,
    )
    assert said[0][1] == "ES: This is sentence number 0." and said[1][1].startswith("Esta es la línea")
    assert moments["read"] - moments["shown"] < 1.0


def test_the_same_subtitles_told_again_change_nothing(monkeypatch, tmp_path: Path) -> None:
    def _told_again(bridge: _Reading) -> None:
        bridge.shown = list(SUBTITLES)

    said, _ = _dub(
        monkeypatch, tmp_path, lambda v: _Reading(v, SUBTITLES), 13.0, viewer=[(3.0, _told_again), (6.0, _told_again)]
    )
    assert _words(" ".join(text for _, text in said)) == _words(" ".join(cue.text for cue in SUBTITLES))


def test_a_video_dubbed_into_english_does_not_read_spanish(monkeypatch, tmp_path: Path) -> None:
    said, bridge = _dub(
        monkeypatch,
        tmp_path,
        lambda v: _Reading(v, SUBTITLES),
        4.0,
        own=OWN,
        mt_provider=lambda: _Mt(),
        direction="es_to_en",
    )
    assert said[0][1].startswith("ES: ")  # what the stand-in translator answers
    assert bridge.asked == 0
