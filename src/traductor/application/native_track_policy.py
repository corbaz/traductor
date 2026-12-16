"""Dub a video, or leave it to its own audio track in the target language.

Some videos bring their own dubbed audio track. When the one in the target language is playing
(or is there to be selected), the app does not dub: it would only talk over a better dub.

Modes:
    ``idle``    switched off
    ``dub``     the app is dubbing (or preparing to)
    ``native``  the video's own track in the target language is in use

Track states, as the browser tab reports them:
    ``target``   that track is playing, or is available and about to be selected
    ``none``     the video has no such track, or the viewer chose another one by hand
    ``unknown``  not known (no browser, an older extension, a video still loading)
"""

from __future__ import annotations

MODES = ("idle", "dub", "native")
TRACK_STATES = ("target", "none", "unknown")


def next_mode(mode: str, track_state: str) -> str:
    """The mode to be in, given the current one and what the video offers.

    Nothing starts by itself from ``idle``, and ``unknown`` never changes anything: only a
    definite answer moves between dubbing and the video's own track.
    """
    if mode == "dub" and track_state == "target":
        return "native"
    if mode == "native" and track_state == "none":
        return "dub"
    return mode if mode in MODES else "idle"
