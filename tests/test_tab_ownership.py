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


# --- Two windows, each with a video playing: nobody has acted in either ---------------------------


def _other_playing(server, **fields: object) -> dict:
    """A second tab that plays in front of its own window."""
    return _sync(server, tab_id=8, url=OTHER, **fields)


def test_two_tabs_that_only_play_do_not_take_the_app_from_each_other(bridge) -> None:
    assert _playing(bridge, focused=True)["owner"] is True
    for _ in range(4):
        assert _other_playing(bridge, focused=False)["owner"] is False
        assert _playing(bridge, focused=True)["owner"] is True


def test_with_no_window_in_use_the_tab_that_had_the_app_keeps_it(bridge) -> None:
    assert _playing(bridge, focused=False)["owner"] is True
    for _ in range(4):
        assert _other_playing(bridge, focused=False)["owner"] is False
        assert _playing(bridge, focused=False)["owner"] is True


def test_the_window_the_viewer_moves_to_gets_the_app(bridge) -> None:
    assert _playing(bridge, focused=True)["owner"] is True
    assert _other_playing(bridge, focused=False)["owner"] is False
    assert _playing(bridge, focused=False)["owner"] is True  # the viewer left this window...
    assert _other_playing(bridge, focused=True)["owner"] is True  # ...for this one
    assert _playing(bridge, focused=False)["owner"] is False


def test_a_tab_that_does_not_say_whether_it_is_in_use_does_not_take_the_app(bridge) -> None:
    """An extension from before `focused`: equal tabs wait for the other to stop or go quiet."""
    assert _playing(bridge)["owner"] is True
    for _ in range(3):
        assert _other_playing(bridge)["owner"] is False
        assert _playing(bridge)["owner"] is True


def test_a_video_that_starts_by_itself_in_a_window_not_in_use_does_not_take_a_running_dub(bridge) -> None:
    assert _clicked(bridge, event="audio_choice", audio_wish="ours", wish_by="hand", dub_direction="en_to_es")["owner"]
    bridge.set_hud_state(session_state="active")
    assert _other_playing(bridge, focused=True)["owner"] is True
    # The other window plays its next video by itself: nobody did that.
    for event in ("video_changed", "play", "seeked"):
        assert _playing(bridge, event=event, focused=False)["owner"] is False
        assert _other_playing(bridge, focused=True)["owner"] is True


def test_play_pressed_in_the_window_in_use_takes_the_app_from_a_running_dub(bridge) -> None:
    assert _clicked(bridge, event="audio_choice", audio_wish="ours", wish_by="hand", dub_direction="en_to_es")["owner"]
    bridge.set_hud_state(session_state="active")
    assert _other_playing(bridge, focused=False)["owner"] is True  # the viewer left that window
    assert _playing(bridge, event="play", focused=True)["owner"] is True
