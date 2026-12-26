"""Online neural voices with the local voice as the automatic fallback, sentence by sentence."""

from __future__ import annotations

import io
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from tests.test_audio_wish_follow import _sync, bridge  # noqa: F401 - `bridge` is the fixture
from traductor.adapters.ml.edge_tts_voice import (
    EdgeNeuralSynthesizer,
    decode_mp3,
    deadline_for,
    rate_for_length_scale,
)
from traductor.application.model_manager import (
    ENGLISH_VOICE_PROFILES,
    SPANISH_VOICE_PROFILES,
    LocalModelManager,
    get_voices_for_language,
    pick_voice_for_gender,
    resolve_voice_profile,
    voice_menu_label,
)

ONLINE_RATE = 24_000
LOCAL_RATE = 22_050


class _LocalVoice:
    """Stands for the local voice: it never fails and remembers how it was asked to speak."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []

    def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        self.calls.append((spanish_text, round(length_scale, 4)))
        return np.full(LOCAL_RATE // 2, 0.25, dtype=np.float32), LOCAL_RATE


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _online(fetch, local: _LocalVoice, **kwargs) -> EdgeNeuralSynthesizer:
    return EdgeNeuralSynthesizer(
        voice_name="es-MX-DaliaNeural",
        fallback=local,
        fallback_length_scale=0.84,
        fetch_mp3=fetch,
        decode=lambda data: (np.full(ONLINE_RATE, 0.5, dtype=np.float32), ONLINE_RATE),
        **kwargs,
    )


def _mp3_of_a_tone(seconds: float) -> bytes:
    import av

    out = io.BytesIO()
    container = av.open(out, mode="w", format="mp3")
    stream = container.add_stream("mp3", rate=ONLINE_RATE, layout="mono")
    t = np.arange(int(ONLINE_RATE * seconds)) / ONLINE_RATE
    tone = (np.sin(2 * np.pi * 220.0 * t) * 0.5 * 32767).astype(np.int16).reshape(1, -1)
    frame = av.AudioFrame.from_ndarray(tone, format="s16", layout="mono")
    frame.sample_rate = ONLINE_RATE
    for packet in stream.encode(frame):
        container.mux(packet)
    for packet in stream.encode(None):
        container.mux(packet)
    container.close()
    return out.getvalue()


# ---------------------------------------------------------------------------
# The pace asked of the service
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("length_scale", "rate"),
    [
        (1.0, "+0%"),
        (1 / 1.30, "+30%"),
        (1 / 0.90, "-10%"),
        (1 / 1.80, "+80%"),
        (0.01, "+100%"),  # never faster than twice
        (50.0, "-50%"),  # never slower than half
        (0.0, "+0%"),  # a broken value is taken as the natural pace
    ],
)
def test_the_pace_is_asked_of_the_online_voice_as_a_percentage(length_scale: float, rate: str) -> None:
    assert rate_for_length_scale(length_scale) == rate


def test_a_sentence_is_spoken_by_the_online_voice_at_the_asked_pace() -> None:
    asked: list[tuple[str, str, str]] = []

    def fetch(text: str, voice: str, rate: str) -> bytes:
        asked.append((text, voice, rate))
        return b"mp3"

    local = _LocalVoice()
    voice = _online(fetch, local)

    pcm, rate = voice.synthesize_spanish("  Hola, ¿qué tal?  ", length_scale=1 / 1.2)

    assert asked == [("Hola, ¿qué tal?", "es-MX-DaliaNeural", "+20%")]
    assert rate == ONLINE_RATE
    assert pcm.dtype == np.float32 and pcm.size > 0
    assert float(np.abs(pcm).max()) == pytest.approx(0.9, abs=0.01)  # same loudness as the local voice
    assert local.calls == []
    assert voice.engine_state() == ("online", "")


def test_nothing_is_sent_for_an_empty_sentence() -> None:
    asked: list[str] = []
    voice = _online(lambda text, v, r: asked.append(text) or b"mp3", _LocalVoice())

    pcm, rate = voice.synthesize_spanish("   ")

    assert pcm.size == 0 and rate == ONLINE_RATE
    assert asked == []


# ---------------------------------------------------------------------------
# The local voice takes over, sentence by sentence
# ---------------------------------------------------------------------------


def test_the_local_voice_speaks_the_sentence_when_the_service_fails() -> None:
    def fetch(text: str, voice: str, rate: str) -> bytes:
        raise OSError("no route to host")

    local = _LocalVoice()
    voice = _online(fetch, local)

    pcm, rate = voice.synthesize_spanish("Hola.", length_scale=1 / 1.25)

    assert rate == LOCAL_RATE and pcm.size == LOCAL_RATE // 2
    # Same pace, in the local voice's own scale (its natural 0.84).
    assert local.calls == [("Hola.", round(0.84 / 1.25, 4))]
    state, reason = voice.engine_state()
    assert state == "fallback"
    assert "no route to host" in reason


def test_the_local_voice_speaks_the_sentence_when_the_service_sends_no_audio() -> None:
    local = _LocalVoice()
    voice = _online(lambda text, v, r: b"", local)

    _, rate = voice.synthesize_spanish("Hola.")

    assert rate == LOCAL_RATE
    assert voice.engine_state()[0] == "fallback"


def test_the_local_voice_speaks_the_sentence_when_the_audio_cannot_be_read() -> None:
    def broken_decode(data: bytes) -> tuple[np.ndarray, int]:
        raise ValueError("not an mp3")

    local = _LocalVoice()
    voice = EdgeNeuralSynthesizer(
        voice_name="es-MX-DaliaNeural",
        fallback=local,
        fetch_mp3=lambda text, v, r: b"garbage",
        decode=broken_decode,
    )

    _, rate = voice.synthesize_spanish("Hola.")

    assert rate == LOCAL_RATE
    assert voice.engine_state()[0] == "fallback"


def test_a_service_that_does_not_answer_in_time_is_not_waited_for() -> None:
    release = threading.Event()

    def fetch(text: str, voice: str, rate: str) -> bytes:
        release.wait(5.0)
        return b"mp3"

    local = _LocalVoice()
    voice = _online(fetch, local, timeout_sec=0.15)

    started = time.monotonic()
    _, rate = voice.synthesize_spanish("Hola.")
    waited = time.monotonic() - started
    release.set()

    assert rate == LOCAL_RATE
    assert waited < 1.0
    assert "time" in voice.engine_state()[1].lower()


def test_after_a_failure_the_service_is_left_alone_for_a_while() -> None:
    clock = _Clock()
    asked: list[str] = []

    def fetch(text: str, voice: str, rate: str) -> bytes:
        asked.append(text)
        raise OSError("offline")

    local = _LocalVoice()
    voice = _online(fetch, local, retry_after_sec=30.0, clock=clock)

    voice.synthesize_spanish("one")  # fails: local voice
    clock.now += 5.0
    voice.synthesize_spanish("two")  # inside the quiet period: the service is not even asked

    assert asked == ["one"]
    assert [text for text, _ in local.calls] == ["one", "two"]
    assert voice.engine_state()[0] == "fallback"


def test_the_service_is_tried_again_without_holding_a_sentence_back() -> None:
    clock = _Clock()
    release = threading.Event()
    asked: list[str] = []

    def fetch(text: str, voice: str, rate: str) -> bytes:
        asked.append(text)
        if len(asked) == 1:
            raise OSError("offline")
        release.wait(5.0)  # the service is slow to come back
        return b"mp3"

    local = _LocalVoice()
    voice = _online(fetch, local, retry_after_sec=30.0, clock=clock, timeout_sec=5.0)
    voice.synthesize_spanish("one")
    clock.now += 31.0

    started = time.monotonic()
    _, rate = voice.synthesize_spanish("two")  # the retry runs aside; the local voice speaks now
    waited = time.monotonic() - started

    assert rate == LOCAL_RATE and waited < 0.5
    deadline = time.monotonic() + 2.0
    while len(asked) < 2 and time.monotonic() < deadline:  # the retry starts on its own thread
        time.sleep(0.01)
    assert asked == ["one", "two"]
    _, rate = voice.synthesize_spanish("three")  # still being tried: nothing new is asked
    assert rate == LOCAL_RATE and asked == ["one", "two"]

    release.set()
    voice._probe.join(2.0)
    assert voice.engine_state() == ("online", "")
    _, rate = voice.synthesize_spanish("four")
    assert rate == ONLINE_RATE and asked == ["one", "two", "four"]


def test_a_service_that_stays_down_is_tried_less_and_less_often() -> None:
    clock = _Clock()
    asked: list[float] = []

    def fetch(text: str, voice: str, rate: str) -> bytes:
        asked.append(clock.now)
        raise OSError("offline")

    voice = _online(fetch, _LocalVoice(), retry_after_sec=30.0, max_retry_after_sec=100.0, clock=clock)
    voice.synthesize_spanish("first")
    for _ in range(400):  # 400 s of sentences, one a second
        clock.now += 1.0
        voice.synthesize_spanish("next")
        if voice._probe is not None:
            voice._probe.join(2.0)

    gaps = [round(b - a) for a, b in zip(asked, asked[1:])]
    assert gaps[:3] == [30, 60, 100]  # 30 s, then twice that, then the longest allowed
    assert set(gaps[2:]) == {100}


def test_longer_sentences_are_given_longer_to_arrive() -> None:
    assert deadline_for("") == 6.0
    assert deadline_for("a" * 100) == 10.0
    assert deadline_for("a" * 5000) == 15.0  # never waited for longer than this


def test_the_real_decoder_reads_the_service_audio_format() -> None:
    pcm, rate = decode_mp3(_mp3_of_a_tone(1.0))

    assert rate == ONLINE_RATE
    assert pcm.dtype == np.float32 and pcm.ndim == 1
    assert 0.9 < pcm.size / rate < 1.2
    assert 0.3 < float(np.abs(pcm).max()) <= 1.0


def test_silence_around_the_online_audio_is_trimmed() -> None:
    def decode(data: bytes) -> tuple[np.ndarray, int]:
        quiet = np.zeros(ONLINE_RATE // 2, dtype=np.float32)
        return np.concatenate([quiet, np.full(ONLINE_RATE, 0.4, dtype=np.float32), quiet]), ONLINE_RATE

    voice = EdgeNeuralSynthesizer(
        voice_name="es-MX-DaliaNeural",
        fallback=_LocalVoice(),
        fetch_mp3=lambda text, v, r: b"mp3",
        decode=decode,
    )

    pcm, rate = voice.synthesize_spanish("Hola.")

    assert 0.95 < pcm.size / rate < 1.1


# ---------------------------------------------------------------------------
# The catalogue
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["es", "en"])
def test_online_voices_come_first_and_each_has_a_local_voice_of_its_language_and_gender(language: str) -> None:
    voices = get_voices_for_language(language)
    online = [v for v in voices if v.online_voice]
    local = [v for v in voices if not v.online_voice]

    assert online and local
    assert list(voices) == online + local
    assert {v.gender for v in online} == {"Male", "Female"}
    for profile in online:
        fallback = resolve_voice_profile(profile.fallback_voice_id, target_lang=language)
        assert fallback.voice_id == profile.fallback_voice_id
        assert not fallback.online_voice
        assert (fallback.language, fallback.gender) == (language, profile.gender)
        assert profile.language == language
        assert profile.onnx_model_id == ""
    assert len({v.voice_id for v in voices}) == len(voices)


def test_the_voices_the_user_asked_for_are_in_the_spanish_list() -> None:
    names = {v.persona_name for v in get_voices_for_language("es") if v.online_voice}

    assert {"Jorge", "Dalia", "Alonso", "Tomás"} <= names


def test_local_voices_resolve_exactly_as_before() -> None:
    assert resolve_voice_profile("es_MX-claude-high").persona_name == "Claudia"
    assert resolve_voice_profile("es_ES-sharvard-medium:1").persona_name == "Natalia"
    assert resolve_voice_profile("en_US-ryan-high").persona_name == "Ryan"
    assert resolve_voice_profile("no-such-voice") == SPANISH_VOICE_PROFILES[0]
    assert resolve_voice_profile("no-such-voice", target_lang="en") == ENGLISH_VOICE_PROFILES[0]
    assert not SPANISH_VOICE_PROFILES[0].online_voice
    assert not ENGLISH_VOICE_PROFILES[0].online_voice


def test_an_online_voice_is_found_by_its_id() -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")

    assert resolve_voice_profile(dalia.voice_id) == dalia
    assert dalia.online_voice == "es-MX-DaliaNeural"


def test_switching_gender_stays_with_the_kind_of_voice_in_use() -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")

    from_online = pick_voice_for_gender("Male", target_lang="es", current_voice_id=dalia.voice_id)
    from_local = pick_voice_for_gender("Female", target_lang="es", current_voice_id="es_ES-davefx-medium")

    assert from_online.online_voice and from_online.gender == "Male"
    assert not from_local.online_voice and from_local.gender == "Female"


def test_the_menu_says_where_each_voice_comes_from() -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")

    # An online voice sends each sentence to its service: the menu says so before it is chosen.
    assert voice_menu_label(dalia) == "Dalia · online (Mexico)"
    assert voice_menu_label(resolve_voice_profile("es_MX-claude-high")) == "Claudia · offline"


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


class _FakePiper:
    loaded: list[str] = []

    def __init__(self, voice_onnx_path: Path, speaker_id: int | None = None) -> None:
        self.name = voice_onnx_path.stem
        _FakePiper.loaded.append(self.name)

    def synthesize_spanish(self, spanish_text: str, length_scale: float = 1.0) -> tuple[np.ndarray, int]:
        return np.zeros(10, dtype=np.float32), LOCAL_RATE


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalModelManager:
    from traductor.application import model_manager as mm

    _FakePiper.loaded = []
    monkeypatch.setattr(mm, "PiperSpanishSynthesizer", _FakePiper)
    monkeypatch.setattr(mm, "download_voice", lambda model_id, folder: None)
    mgr = LocalModelManager(cache_root=tmp_path)
    for profile in SPANISH_VOICE_PROFILES + ENGLISH_VOICE_PROFILES:
        (tmp_path / "piper" / f"{profile.onnx_model_id}.onnx").write_bytes(b"x")
        (tmp_path / "piper" / f"{profile.onnx_model_id}.onnx.json").write_text("{}", encoding="utf-8")
    return mgr


def test_an_online_voice_is_loaded_with_its_local_voice_ready(manager: LocalModelManager) -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")
    fallback = resolve_voice_profile(dalia.fallback_voice_id)

    tts = manager.get_tts(dalia.voice_id)

    assert isinstance(tts, EdgeNeuralSynthesizer)
    assert _FakePiper.loaded == [fallback.onnx_model_id]  # ready before the network is ever needed
    assert manager.get_tts(dalia.voice_id) is tts
    assert manager.voice_engine_state(dalia.voice_id) == ("online", "")


def test_the_engine_of_an_online_voice_is_known_however_many_voices_were_loaded_since(
    manager: LocalModelManager,
) -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")
    tts = manager.get_tts(dalia.voice_id)
    tts._fetch = lambda text, voice, rate: (_ for _ in ()).throw(OSError("offline"))
    tts.synthesize_spanish("Hola.")
    for profile in SPANISH_VOICE_PROFILES + ENGLISH_VOICE_PROFILES:
        manager.get_tts(profile.voice_id)

    assert manager.voice_engine_state(dalia.voice_id)[0] == "fallback"
    assert manager.get_tts(dalia.voice_id) is tts


def test_asking_who_speaks_never_waits_for_a_voice_being_loaded(manager: LocalModelManager) -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")
    answers: list[tuple[str, str]] = []

    with manager._lock:  # a voice is being downloaded or loaded
        asker = threading.Thread(target=lambda: answers.append(manager.voice_engine_state(dalia.voice_id)))
        asker.start()
        asker.join(1.0)
        answered_in_time = not asker.is_alive()
    asker.join(2.0)

    assert answered_in_time
    assert answers == [("online", "")]


def test_a_local_voice_is_loaded_as_before(manager: LocalModelManager) -> None:
    tts = manager.get_tts("es_MX-claude-high")

    assert isinstance(tts, _FakePiper)
    assert tts.name == "es_MX-claude-high"
    assert manager.voice_engine_state("es_MX-claude-high") == ("local", "")


def test_the_engine_of_a_voice_not_loaded_yet_is_told_from_its_kind(manager: LocalModelManager) -> None:
    dalia = next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")

    assert manager.voice_engine_state(dalia.voice_id) == ("online", "")
    assert _FakePiper.loaded == []


# ---------------------------------------------------------------------------
# What the user is told: the voice menu and the Doctor
# ---------------------------------------------------------------------------


def _dalia():
    return next(v for v in get_voices_for_language("es") if v.persona_name == "Dalia")


def test_the_doctor_says_which_engine_speaks() -> None:
    from traductor.ui.tray_app import voice_engine_text

    claudia = resolve_voice_profile("es_MX-claude-high")

    assert voice_engine_text(claudia, "local", "") == "Voice: Claudia (offline, on this computer)"
    assert voice_engine_text(_dalia(), "online", "") == (
        "Voice: Dalia (online, Microsoft; offline backup: Claudia)"
    )
    assert voice_engine_text(_dalia(), "fallback", "no route to host") == (
        "Voice: Claudia (offline backup; Dalia is not reachable: no route to host)"
    )


def test_the_doctor_row_carries_the_engine_of_the_selected_voice() -> None:
    from tests.test_doctor_window_and_tray_state import _make_tray
    from traductor.domain.models import AppConfig

    tray = _make_tray(AppConfig(spanish_voice=_dalia().voice_id))
    tray._model_manager = MagicMock()
    tray._model_manager.inspect_cache_health.return_value = (True, "Ready (5 local voices + NLLB)")
    tray._model_manager.voice_engine_state.return_value = ("fallback", "timed out")
    tray._speed_bridge.is_connected = False

    tray._refresh_doctor_panel()

    tray._model_manager.voice_engine_state.assert_called_once_with(_dalia().voice_id)
    shown = tray._window.set_doctor_results.call_args.kwargs
    assert shown["models_ok"] is True
    assert shown["models_msg"] == (
        "Ready (5 local voices + NLLB) · Voice: Claudia (offline backup; Dalia is not reachable: timed out)"
    )


def test_the_pill_is_sent_every_voice_with_its_menu_label() -> None:
    from tests.test_doctor_window_and_tray_state import _make_tray
    from traductor.domain.models import AppConfig

    tray = _make_tray(AppConfig(spanish_voice=_dalia().voice_id))

    tray._sync_hud_bridge_state()

    sent = tray._speed_bridge.set_hud_state.call_args.kwargs
    assert sent["voice_id"] == _dalia().voice_id and sent["voice_name"] == "Dalia"
    by_name = {v["name"]: v for v in sent["voices"]}
    assert by_name["Dalia"] == {"id": _dalia().voice_id, "name": "Dalia", "gender": "Female", "label": "Dalia · online (Mexico)"}
    assert by_name["Claudia"]["label"] == "Claudia · offline"
    assert [v["name"] for v in sent["voices"]][:2] == ["Dalia", "Jorge"]


# ---------------------------------------------------------------------------
# Several voices that sound the same: one stands in for them, and the pill says so
# ---------------------------------------------------------------------------


def test_the_service_is_checked_against_the_computers_own_certificates() -> None:
    """A company's network that inspects what goes through signs it with its own certificate, which
    the computer trusts and the list that ships with Python packages does not: the browser reached
    these voices and Traductor did not, so one local voice said all of them."""
    asked = """
import traductor.__main__  # as the app starts: nothing it brings may have settled on a list already
from traductor.adapters.network_trust import trust_the_computers_certificates
import requests, ssl, truststore
assert trust_the_computers_certificates() is True
import edge_tts.communicate, urllib3.util.ssl_
for context in (edge_tts.communicate.SSL_CTX, ssl.create_default_context(), urllib3.util.ssl_.create_urllib3_context()):
    assert isinstance(context, truststore.SSLContext), context
    assert context.verify_mode == ssl.CERT_REQUIRED  # one the computer does not trust is refused
assert edge_tts.communicate.SSL_CTX.check_hostname is True
"""
    # In a Python of its own: it holds for everything that connects afterwards.
    done = subprocess.run([sys.executable, "-c", asked], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_a_computer_without_that_check_keeps_the_packages_own_list(monkeypatch: pytest.MonkeyPatch) -> None:
    from traductor.adapters.network_trust import trust_the_computers_certificates

    monkeypatch.setitem(sys.modules, "truststore", None)  # not to be had, as on an old macOS
    assert trust_the_computers_certificates() is False


def test_the_app_trusts_the_computers_certificates_before_anything_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    from traductor import __main__ as entry

    order: list[str] = []
    monkeypatch.setattr(entry, "trust_the_computers_certificates", lambda: order.append("trust"))
    monkeypatch.setattr(entry, "JsonConfigStore", MagicMock())
    monkeypatch.setattr(entry, "AudioRouteGuard", MagicMock())
    monkeypatch.setattr(entry, "create_os_audio_router", MagicMock())
    monkeypatch.setattr(entry, "_run_preload_models", lambda *_: order.append("models") or 0)

    assert entry.main(["--preload-models"]) == 0
    assert order == ["trust", "models"]


def test_the_app_leaves_word_when_it_cannot_use_the_computers_certificates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from traductor import __main__ as entry

    for name in ("JsonConfigStore", "AudioRouteGuard", "create_os_audio_router"):
        monkeypatch.setattr(entry, name, MagicMock())
    monkeypatch.setattr(entry, "_run_preload_models", lambda *_: 0)

    monkeypatch.setattr(entry, "trust_the_computers_certificates", lambda: True)
    entry.main(["--preload-models"])
    assert capsys.readouterr().err == ""
    monkeypatch.setattr(entry, "trust_the_computers_certificates", lambda: False)
    entry.main(["--preload-models"])
    assert "certificates" in capsys.readouterr().err  # in the log, for whoever looks into it


def test_the_pill_is_told_who_stands_in_for_an_online_voice() -> None:
    from tests.test_doctor_window_and_tray_state import _make_tray
    from traductor.domain.models import AppConfig

    tray = _make_tray(AppConfig(spanish_voice=_dalia().voice_id))
    tray._model_manager = MagicMock()
    told = tray._speed_bridge.set_hud_state

    tray._model_manager.voice_engine_state.return_value = ("online", "")
    tray._follow_voice_backup()
    told.assert_called_once_with(voice_backup="")
    tray._model_manager.voice_engine_state.return_value = ("fallback", "timed out")
    tray._follow_voice_backup()
    told.assert_called_with(voice_backup="Claudia")
    tray._follow_voice_backup()
    assert told.call_count == 2  # told when it changes, not each time it is read
    tray._model_manager.voice_engine_state.return_value = ("online", "")
    tray._follow_voice_backup()
    told.assert_called_with(voice_backup="")


def test_the_tab_is_told_who_stands_in(bridge) -> None:
    assert _sync(bridge)["voice_backup"] == ""
    bridge.set_hud_state(voice_backup="David")
    assert _sync(bridge)["voice_backup"] == "David"
    background = _sync(bridge, tab_id=8, tab_active=False, visible=False, paused=True)
    assert background["owner"] is False and background["voice_backup"] == "David"
