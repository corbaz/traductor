"""The subtitles are YouTube's own, in the viewer's language; the pill only turns them on and off.

The checks run the real ``youtube_speed_bridge/content.js`` with the page-world scripts
(``audio_tracks.js``, ``captions_control.js``) in a hand-written fake page
(``tests/js/youtube_subtitles.js``); each check is one test here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "youtube_subtitles.js"
SCRIPTS = [ROOT / "youtube_speed_bridge" / name for name in ("content.js", "audio_tracks.js", "captions_control.js")]

CHECKS = [
    "subtitles_are_shown_in_spanish_from_youtubes_own_track",
    "youtubes_track_is_asked_for_once",
    "the_switch_reads_subtitulos_and_is_on",
    "a_spanish_track_written_by_a_person_comes_before_an_automatic_one",
    "spanish_subtitles_already_showing_are_left_alone",
    "the_app_is_told_that_there_are_subtitles_to_read",
    "the_app_is_told_that_they_are_off",
    "the_app_is_told_that_there_are_none",
    "the_subtitles_read_reach_the_app_as_a_translation",
    "the_page_is_asked_for_the_subtitles_it_shows",
    "subtitles_are_translated_into_spanish_by_youtube_when_it_has_no_spanish_track",
    "the_translation_carries_the_language_name_youtube_lists",
    "the_translation_starts_from_the_language_the_video_is_spoken_in",
    "a_track_youtube_cannot_translate_is_left_as_it_is",
    "subtitles_are_shown_when_youtubes_captions_were_not_loaded_yet",
    "the_switch_turns_youtubes_subtitles_off",
    "switched_off_stays_off",
    "the_switch_turns_them_on_again_in_spanish",
    "switched_off_is_kept_for_the_next_video",
    "switched_off_never_asks_for_a_track",
    "youtubes_own_button_turning_them_off_is_followed",
    "youtubes_own_button_turning_them_on_is_followed",
    "a_language_picked_in_youtubes_own_menu_is_not_fought",
    "an_empty_answer_about_something_else_is_let_be",
    "subtitles_that_came_empty_are_loaded_again_in_a_moment",
    "and_not_once_more_when_they_come",
    "loading_them_again_never_turns_the_switch_off",
    "subtitles_that_never_come_are_asked_for_a_few_times_only",
    "subtitles_switched_off_are_not_loaded_again",
    "a_track_youtube_drops_right_after_loading_is_asked_for_again",
    "a_player_that_never_takes_it_is_asked_a_few_times_only",
    "subtitles_not_showing_are_not_claimed",
    "video_without_subtitles_disables_the_switch",
    "video_without_subtitles_says_so",
    "subtitles_are_not_touched_during_an_advertisement",
    "subtitles_are_shown_once_the_advertisement_ends",
    "subtitles_are_shown_with_the_app_not_running",
    "no_subtitles_of_ours_are_drawn",
    "no_subtitles_box_is_left_in_the_script",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        ["node", str(HARNESS), *map(str, SCRIPTS)],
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
def test_youtube_subtitles_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECKS)
