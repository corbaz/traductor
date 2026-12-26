"""The app's captions are the video's own, also while the viewer reads YouTube's translation.

The checks run the real ``youtube_speed_bridge/caption_sniffer.js`` in a small fake page
(``tests/js/caption_source.js``); each check is one test here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "caption_source.js"
SNIFFER = ROOT / "youtube_speed_bridge" / "caption_sniffer.js"

CHECKS = [
    "a_translation_is_not_passed_off_as_captions_in_that_language",
    "the_translation_shown_is_told_as_what_is_read",
    "what_is_read_is_told_again_when_the_app_asks",
    "the_source_is_fetched_when_the_app_asks_for_it",
    "the_source_reaches_the_app_in_its_own_language",
    "the_source_is_fetched_once",
    "captions_shown_untranslated_are_the_source",
    "a_track_in_spanish_is_what_is_read_too",
    "nothing_is_fetched_for_captions_youtube_never_asked_for",
    "a_translation_into_the_language_is_not_fetched_as_its_source",
    "subtitles_loaded_before_the_extension_are_read_too",
    "an_empty_answer_is_told",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        ["node", str(HARNESS), str(SNIFFER)],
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
def test_caption_source_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECKS)
