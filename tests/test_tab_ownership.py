"""Which browser tab the app follows when two of them are on YouTube at once.

The tab the viewer last acted in (a click on its pill, play, a seek) keeps the app while it
stays in front and the app works for it: another tab that merely plays does not take it away.
"""

from __future__ import annotations

import time

from tests.test_audio_wish_follow import _sync, bridge  # noqa: F401 - `bridge` is the fixture
from traductor.adapters.youtube import speed_bridge

OTHER = "https://www.youtube.com/watch?v=BBB22222222"


def _playing(server, **fields: object) -> dict:
    """The first tab: in front (in its own window) and playing."""
    return _sync(server, tab_id=7, **fields)


def _clicked(server, **fields: object) -> dict:
    """The second tab: in front too, paused."""
    return _sync(server, tab_id=8, url=OTHER, paused=True, **fields)


def test_a_tab_whose_pill_was_clicked_keeps_the_app_from_a_tab_that_only_plays(bridge) -> None:
    assert _playing(bridge)["owner"] is True
    assert _clicked(bridge, event="audio_choice", audio_wish="ours", wish_by="hand", dub_direction="en_to_es")["owner"]
    for _ in range(3):
        assert _playing(bridge)["owner"] is False
        assert _clicked(bridge, audio_wish="ours", wish_by="hand", dub_direction="en_to_es")["owner"] is True
    assert bridge.audio_wish.video_id == "BBB22222222"  # what the app follows is the clicked tab's


def test_the_tab_keeps_the_app_for_as_long_as_the_app_works_for_it(bridge, monkeypatch) -> None:
    monkeypatch.setattr(speed_bridge, "_CLAIM_SEC", 0.05)
    _playing(bridge)
    _clicked(bridge, event="audio_choice")
    bridge.set_hud_state(session_state="active")
    time.sleep(0.12)
    assert _clicked(bridge)["owner"] is True
    assert _playing(bridge)["owner"] is False


def test_a_click_with_nothing_started_holds_the_app_only_for_a_moment(bridge, monkeypatch) -> None:
    monkeypatch.setattr(speed_bridge, "_CLAIM_SEC", 0.05)
    _playing(bridge)
    _clicked(bridge, event="audio_choice")
    time.sleep(0.12)
    _clicked(bridge)  # still in front, but the app does nothing for it
    assert _playing(bridge)["owner"] is True  # the tab that plays is followed again


def test_acting_in_the_other_tab_takes_the_app_at_once(bridge) -> None:
    _playing(bridge)
    _clicked(bridge, event="audio_choice")
    assert _playing(bridge, event="audio_choice")["owner"] is True
    assert _clicked(bridge)["owner"] is False


def test_a_clicked_tab_that_is_no_longer_in_front_gives_the_app_up(bridge) -> None:
    _playing(bridge)
    _clicked(bridge, event="audio_choice")
    assert _clicked(bridge, visible=False, tab_active=False)["owner"] is True  # its own tick: hidden now
    assert _playing(bridge)["owner"] is True
