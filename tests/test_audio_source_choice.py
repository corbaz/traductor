"""The viewer chooses between our dub and YouTube's own audio track, both ways.

The checks run the real ``youtube_speed_bridge/content.js`` and ``audio_tracks.js`` in a
hand-written fake page (``tests/js/audio_source_choice.js``); each check is one test here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "audio_source_choice.js"
CONTENT = ROOT / "youtube_speed_bridge" / "content.js"
PAGE_SCRIPT = ROOT / "youtube_speed_bridge" / "audio_tracks.js"

CHECKS = [
    "source_switch_is_hidden_without_a_target_track",
    "source_switch_is_shown_with_a_target_track",
    "source_switch_reads_our_dub_and_youtube_audio",
    "youtube_audio_is_the_choice_at_first",
    "idle_with_youtube_audio_chosen_never_changes_the_track",
    "native_marks_youtube_audio_in_the_switch",
    "choosing_our_dub_tells_the_app_at_once",
    "choosing_our_dub_reports_no_track_to_follow",
    "choosing_our_dub_is_remembered",
    "our_dub_gives_the_original_track_back",
    "our_dub_is_marked_in_the_switch",
    "our_dub_never_goes_back_to_youtubes_track_by_itself",
    "choosing_youtube_audio_reports_the_track",
    "choosing_youtube_audio_is_remembered",
    "youtube_audio_selects_youtubes_track",
    "youtube_audio_keeps_reporting_the_track",
    "second_switch_to_our_dub_gives_the_original_back",
    "second_switch_to_our_dub_stays",
    "our_dub_choice_survives_a_page_load",
    "play_with_our_dub_chosen_starts_the_dub",
    "idle_with_our_dub_chosen_never_changes_the_track",
    "idle_leaves_the_viewers_track_alone",
    "dubbing_switches_the_video_to_its_original_track",
    "stopping_gives_the_viewers_track_back",
    "stopping_keeps_our_dub_as_the_choice",
    "youtubes_track_picked_by_hand_is_reported",
    "youtubes_track_picked_by_hand_is_not_overridden",
    "youtubes_track_picked_by_hand_moves_the_switch",
    "voice_controls_can_be_used_while_youtubes_track_plays",
    "choosing_a_voice_sends_the_voice",
    "choosing_a_voice_chooses_our_dub",
    "tab_not_followed_keeps_its_track",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        ["node", str(HARNESS), str(CONTENT), str(PAGE_SCRIPT)],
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
def test_audio_source_choice_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECKS)
