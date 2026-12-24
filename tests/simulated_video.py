"""A video whose time goes by with the dub and not with the machine's clock.

Speeding a real clock up makes a test measure how punctual the machine is: at ten times the speed,
0.4 s lost by a busy machine is a video 4 s ahead, and a sentence is passed over. Here the video
moves by exactly what the dub waits for and says, so the outcome is the same on every machine.
"""

from __future__ import annotations

import threading
import time

from traductor.application import youtube_prebuffer_orchestrator as orchestrator
from traductor.domain.models import MediaClockSnapshot

_PLAYER_THREAD = "traductor-yt-sync-player"


class SimulatedVideo:
    """The browser's video, for the orchestrator's `media_transport`."""

    def __init__(self, monkeypatch, *, title: str, duration_sec: float, source_url: str | None = None) -> None:
        self.position_sec = 0.0
        self.is_playing = True
        self.events: list[str] = []
        self._title = title
        self._duration_sec = duration_sec
        self._source_url = source_url
        monkeypatch.setattr(orchestrator, "time", _DubTime(self))

    def advance(self, seconds: float) -> None:
        if self.is_playing:
            self.position_sec += seconds

    def pause_media(self) -> bool:
        self.is_playing = False
        self.events.append("pause_video")
        return True

    def resume_media(self) -> bool:
        self.is_playing = True
        self.events.append("resume_video")
        return True

    def get_media_clock(self, include_url: bool = False) -> MediaClockSnapshot:
        del include_url
        return MediaClockSnapshot(
            app_id="Chrome",
            title=self._title,
            artist="Channel",
            position_sec=self.position_sec,
            duration_sec=self._duration_sec,
            is_playing=self.is_playing,
            source_url=self._source_url,
        )


class _DubTime:
    """The orchestrator's `time`: what its player waits for is time of the video."""

    def __init__(self, video: SimulatedVideo) -> None:
        self._video = video

    def __getattr__(self, name: str):
        return getattr(time, name)

    def sleep(self, seconds: float) -> None:
        if threading.current_thread().name != _PLAYER_THREAD:
            time.sleep(seconds)
            return
        self._video.advance(seconds)
        time.sleep(0.001)  # the thread that prepares the sentences has its turn
