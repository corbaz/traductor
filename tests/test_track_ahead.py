"""The audio track of a video is at hand before our voice is asked for.

The app fetches it as soon as the tab shows a video our voices can dub; a track is downloaded
once, whoever asks for it, and the folder that keeps the tracks does not grow for ever.
"""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock

import pytest

from tests.test_audio_wish_follow import VIDEO, _tray, _wish
from traductor.adapters.youtube.audio_track_transcriber import (
    YouTubeAudioTrackSession,
    YoutubeAudioTrackTranscriber,
)

URL = "https://www.youtube.com/watch?v=AAA11111111"


# --- The track is fetched before our voice is asked for ----------------------------------------------


def _fetched_ahead(tray) -> list[tuple]:
    thread = tray._track_ahead_thread
    if thread is not None:
        thread.join(timeout=3.0)
        assert not thread.is_alive()
    return [
        (call.args[0], call.kwargs.get("source_lang"))
        for call in tray._yt_audio_transcriber.fetch_metadata_and_audio.call_args_list
    ]


def _watching(wish, monkeypatch=None):
    tray = _tray(wish, monkeypatch)
    tray._yt_audio_transcriber = MagicMock()
    return tray


@pytest.mark.parametrize("audio", ["youtube", "original"])
def test_the_track_of_a_video_our_voices_can_dub_is_fetched_as_the_tab_shows_it(audio: str) -> None:
    tray = _watching(_wish(audio))
    tray._follow_audio_wish()
    assert _fetched_ahead(tray) == [(f"https://www.youtube.com/watch?v={VIDEO}", "en")]
    tray._start_dubbing.assert_not_called()  # fetching ahead starts nothing


def test_the_track_fetched_is_the_one_of_the_language_spoken() -> None:
    tray = _watching(_wish("original", direction="es_to_en"))
    tray._follow_audio_wish()
    assert _fetched_ahead(tray) == [(f"https://www.youtube.com/watch?v={VIDEO}", "es")]


def test_a_video_our_voices_cannot_dub_has_nothing_fetched() -> None:
    tray = _watching(_wish("original", direction=""))
    tray._follow_audio_wish()
    assert _fetched_ahead(tray) == []


def test_our_voice_asked_for_fetches_nothing_ahead_the_start_does_it() -> None:
    tray = _watching(_wish("ours", by="hand"))
    tray._follow_audio_wish()
    assert _fetched_ahead(tray) == []
    tray._start_dubbing.assert_called_once()


def test_the_same_video_is_fetched_ahead_once() -> None:
    tray = _watching(_wish("youtube"))
    tray._follow_audio_wish()
    tray._follow_audio_wish()
    tray._speed_bridge.audio_wish = _wish("original")  # same video, another choice
    tray._follow_audio_wish()
    assert _fetched_ahead(tray) == [(f"https://www.youtube.com/watch?v={VIDEO}", "en")]


def test_the_next_video_is_fetched_ahead_too() -> None:
    tray = _watching(_wish("youtube"))
    tray._follow_audio_wish()
    _fetched_ahead(tray)
    tray._speed_bridge.audio_wish = _wish("youtube", video="BBB22222222")
    tray._follow_audio_wish()
    assert [url for url, _lang in _fetched_ahead(tray)] == [
        f"https://www.youtube.com/watch?v={VIDEO}",
        "https://www.youtube.com/watch?v=BBB22222222",
    ]


def test_of_videos_passed_through_quickly_only_the_last_is_fetched_after_the_one_in_hand() -> None:
    tray = _watching(_wish("youtube"))
    in_hand, release = threading.Event(), threading.Event()

    def _slow(url: str, source_lang: str = "en"):
        del source_lang
        if url.endswith(VIDEO):
            in_hand.set()
            release.wait(3.0)

    tray._yt_audio_transcriber.fetch_metadata_and_audio.side_effect = _slow
    tray._follow_audio_wish()
    assert in_hand.wait(2.0)
    for video in ("BBB22222222", "CCC33333333", "DDD44444444"):
        tray._speed_bridge.audio_wish = _wish("youtube", video=video)
        tray._follow_audio_wish()
    release.set()
    assert [url[-11:] for url, _lang in _fetched_ahead(tray)] == [VIDEO, "DDD44444444"]


def test_a_track_that_cannot_be_fetched_ahead_changes_nothing() -> None:
    tray = _watching(_wish("youtube"))
    tray._yt_audio_transcriber.fetch_metadata_and_audio.side_effect = RuntimeError("no network")
    tray._follow_audio_wish()
    assert len(_fetched_ahead(tray)) == 1
    tray._speed_bridge.audio_wish = _wish("ours", by="hand")
    tray._follow_audio_wish()
    tray._start_dubbing.assert_called_once()  # our voice still starts when asked for


def test_nothing_is_fetched_ahead_while_a_dub_is_running() -> None:
    from tests.test_audio_wish_follow import _dubbing

    tray = _watching(_wish("ours", by="app", video="BBB22222222"))
    _dubbing(tray)
    tray._follow_audio_wish()
    assert _fetched_ahead(tray) == []


# --- One download per track, and a folder that does not grow for ever --------------------------------


class _YoutubeDl:
    """Stands in for yt-dlp: writes a track of ``size`` bytes after ``delay`` seconds."""

    downloads: list[str] = []
    size = 100
    delay = 0.0
    failing = False

    def __init__(self, opts: dict) -> None:
        self._opts = opts
        type(self).asked_with = opts

    def __enter__(self) -> "_YoutubeDl":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def extract_info(self, url: str, download: bool = True) -> dict:
        assert download
        type(self).downloads.append(url)
        time.sleep(type(self).delay)
        if type(self).failing:
            raise OSError("offline")
        Path(str(self._opts["outtmpl"]).replace("%(ext)s", "m4a")).write_bytes(b"x" * type(self).size)
        return {"title": "Talk", "tags": [], "chapters": [], "duration": 60.0}


@pytest.fixture
def youtube(monkeypatch):
    import sys
    import types

    _YoutubeDl.downloads, _YoutubeDl.size, _YoutubeDl.delay, _YoutubeDl.failing = [], 100, 0.0, False
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=_YoutubeDl))
    return _YoutubeDl


def _old_track(folder: Path, name: str, size: int, days_ago: float) -> Path:
    path = folder / name
    path.write_bytes(b"x" * size)
    when = time.time() - days_ago * 86400
    os.utime(path, (when, when))
    return path


def test_two_who_ask_for_the_same_track_at_once_download_it_once(tmp_path: Path, youtube) -> None:
    youtube.delay = 0.25
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path)
    got: list[YouTubeAudioTrackSession] = []
    askers = [
        threading.Thread(target=lambda: got.append(tracks.fetch_metadata_and_audio(URL, source_lang="en")))
        for _ in range(2)
    ]
    for asker in askers:
        asker.start()
    for asker in askers:
        asker.join(timeout=5.0)
    assert len(youtube.downloads) == 1
    assert len(got) == 2 and got[0] is got[1]
    assert got[0].audio_path.read_bytes() == b"x" * 100


def test_tracks_of_different_videos_do_not_wait_for_each_other(tmp_path: Path, youtube, monkeypatch) -> None:
    both_inside = threading.Barrier(2)
    met: list[bool] = []
    real_download = youtube.extract_info

    def _meet_then_download(self, url: str, download: bool = True) -> dict:
        try:
            both_inside.wait(timeout=3.0)  # passes only when the two downloads are under way at once
            met.append(True)
        except threading.BrokenBarrierError:
            met.append(False)
        return real_download(self, url, download)

    monkeypatch.setattr(youtube, "extract_info", _meet_then_download)
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path)
    urls = [URL, "https://www.youtube.com/watch?v=BBB22222222"]
    askers = [threading.Thread(target=tracks.fetch_metadata_and_audio, args=(url,)) for url in urls]
    for asker in askers:
        asker.start()
    for asker in askers:
        asker.join(timeout=8.0)
    assert met == [True, True]
    assert sorted(youtube.downloads) == sorted(urls)


def test_a_track_asked_for_again_is_not_downloaded_again(tmp_path: Path, youtube) -> None:
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path)
    first = tracks.fetch_metadata_and_audio(URL)
    assert tracks.fetch_metadata_and_audio(URL) is first
    assert len(youtube.downloads) == 1


def test_a_download_that_fails_lets_the_next_asker_try_again(tmp_path: Path, youtube) -> None:
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path)
    youtube.failing = True
    with pytest.raises(OSError):
        tracks.fetch_metadata_and_audio(URL)
    youtube.failing = False
    assert tracks.fetch_metadata_and_audio(URL).audio_path.exists()
    assert len(youtube.downloads) == 2


def test_the_tracks_used_longest_ago_go_once_the_folder_is_over_its_size(tmp_path: Path, youtube) -> None:
    oldest = _old_track(tmp_path, "OLD11111111_en.m4a", 100, days_ago=3)
    older = _old_track(tmp_path, "OLD22222222_en.m4a", 100, days_ago=2)
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=250)
    fresh = tracks.fetch_metadata_and_audio(URL).audio_path
    assert not oldest.exists()
    assert older.exists() and fresh.exists()


def test_a_folder_under_its_size_loses_nothing(tmp_path: Path, youtube) -> None:
    kept = [_old_track(tmp_path, f"OLD{n}1111111_en.m4a", 100, days_ago=n) for n in (1, 2, 3)]
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=1000)
    tracks.fetch_metadata_and_audio(URL)
    assert all(path.exists() for path in kept)


def test_the_track_just_asked_for_stays_even_when_it_alone_is_over_the_size(tmp_path: Path, youtube) -> None:
    old = _old_track(tmp_path, "OLD11111111_en.m4a", 100, days_ago=3)
    youtube.size = 500
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=250)
    fresh = tracks.fetch_metadata_and_audio(URL).audio_path
    assert fresh.exists() and not old.exists()


def test_a_track_asked_for_again_counts_as_used_now(tmp_path: Path, youtube) -> None:
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=250)
    first = tracks.fetch_metadata_and_audio(URL).audio_path
    long_ago = time.time() - 5 * 86400
    os.utime(first, (long_ago, long_ago))
    other = _old_track(tmp_path, "OLD11111111_en.m4a", 100, days_ago=1)
    tracks.fetch_metadata_and_audio(URL)  # used again: now the most recent of the folder
    tracks.fetch_metadata_and_audio("https://www.youtube.com/watch?v=BBB22222222")
    assert first.exists() and not other.exists()


def test_a_track_is_dated_when_it_was_downloaded_not_when_youtube_last_changed_it(tmp_path: Path, youtube) -> None:
    # yt-dlp dates a file after the server's copy unless told not to; a track just downloaded
    # would then look like the one used longest ago, and be the first to go.
    YoutubeAudioTrackTranscriber(cache_dir=tmp_path).fetch_metadata_and_audio(URL)
    assert youtube.asked_with["updatetime"] is False


def test_a_track_a_dub_is_reading_counts_as_used_now(tmp_path: Path, youtube, monkeypatch) -> None:
    from traductor.adapters.youtube import audio_track_transcriber as module

    monkeypatch.setattr(module, "decode_audio_slice_16k", lambda *_a, **_k: "sound")
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=250)
    dubbed = tracks.fetch_metadata_and_audio(URL)
    long_ago = time.time() - 5 * 86400
    os.utime(dubbed.audio_path, (long_ago, long_ago))
    other = _old_track(tmp_path, "OLD11111111_en.m4a", 100, days_ago=1)
    assert tracks.read_audio(dubbed, 30.0, 22.0) == "sound"  # the dub reads on: its track is in use
    tracks.fetch_metadata_and_audio("https://www.youtube.com/watch?v=BBB22222222")
    assert dubbed.audio_path.exists() and not other.exists()


def test_a_folder_that_cannot_be_looked_through_does_not_fail_the_fetch(tmp_path: Path, youtube, monkeypatch) -> None:
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=250)
    listing = Path.iterdir

    def _refused(self):
        if self == tmp_path:
            raise PermissionError("folder locked")
        return listing(self)

    monkeypatch.setattr(Path, "iterdir", _refused)
    assert tracks.fetch_metadata_and_audio(URL).audio_path.exists()  # the track is there: the dub starts


def test_only_tracks_are_ever_removed_from_the_folder(tmp_path: Path, youtube) -> None:
    note = _old_track(tmp_path, "notes.txt", 400, days_ago=9)
    partial = _old_track(tmp_path, "OLD11111111_en.m4a.part", 400, days_ago=9)
    tracks = YoutubeAudioTrackTranscriber(cache_dir=tmp_path, cache_limit_bytes=250)
    tracks.fetch_metadata_and_audio(URL)
    assert note.exists() and partial.exists()
