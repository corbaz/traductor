"""The pill's play/pause and stop buttons and its voice switch.

The checks run the real ``youtube_speed_bridge/content.js`` and page-world scripts in a hand-written fake page
(``tests/js/pill_transport.js``); each check is one test here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "pill_transport.js"
CONTENT = ROOT / "youtube_speed_bridge" / "content.js"
PAGE_SCRIPTS = [ROOT / "youtube_speed_bridge" / name for name in ("audio_tracks.js", "captions_control.js")]

CHECKS = [
    "watching_shows_pause_while_the_video_plays",
    "watching_has_nothing_to_stop",
    "watching_pause_pauses_the_video",
    "play_never_starts_a_dub",
    "playing_shows_pause",
    "pill_pause_pauses_the_video",
    "pill_pause_does_not_stop_the_dub",
    "paused_shows_play",
    "pill_play_resumes_the_video",
    "resumed_shows_pause_again",
    "youtube_pause_shows_play_on_the_pill",
    "youtube_pause_keeps_the_dub_on",
    "youtube_play_shows_pause_on_the_pill",
    "playing_dub_reads_as_running",
    "dubbing_can_be_stopped",
    "stop_ends_the_dub",
    "a_stopped_dub_is_not_started_again",
    "play_waits_while_our_dub_is_prepared",
    "a_dub_being_prepared_can_be_stopped",
    "voice_switch_is_written_in_words",
    "voice_in_use_is_marked",
    "no_subtitles_box_is_drawn_while_dubbing",
    "a_box_left_by_an_earlier_version_is_removed",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        ["node", str(HARNESS), str(CONTENT), *map(str, PAGE_SCRIPTS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("[")]
    assert lines, f"harness printed no result (exit {proc.returncode}): {proc.stderr[-800:]}"
    return {c["name"]: c for c in json.loads(lines[-1])}


@pytest.mark.parametrize("name", CHECKS)
def test_pill_transport_check(harness_results: dict[str, dict], name: str) -> None:
    assert name in harness_results, f"the harness did not report {name}"
    assert harness_results[name]["ok"], harness_results[name]["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECKS)
