"""The extension's background script: the tab's own mute, and reloading itself for a newer app.

The checks run the real ``youtube_speed_bridge/background.js`` against a hand-written fake of the
browser's extension API (``tests/js/background_script.js``); each check is one test here.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "background_script.js"
SCRIPT = ROOT / "youtube_speed_bridge" / "background.js"

CHECKS = [
    "a_tab_is_muted_when_its_pill_asks",
    "a_tab_already_muted_is_not_muted_again",
    "a_tab_this_extension_muted_gets_its_sound_back",
    "a_tab_the_viewer_muted_stays_muted",
    "a_tab_another_extension_muted_stays_muted",
    "a_tab_that_leaves_youtube_is_not_left_muted",
    "a_tab_that_goes_to_another_video_keeps_what_its_pill_asked",
    "the_extension_reloads_itself_for_a_newer_app",
    "the_extension_reloads_itself_for_an_app_stamped_the_new_way",
    "the_extension_stays_for_an_app_of_its_own_version",
    "the_extension_stays_for_an_older_app",
    "an_extension_that_reloading_does_not_update_is_not_reloaded_without_end",
    "it_is_tried_again_for_the_next_version",
    "so_it_is_when_the_script_has_not_ended_in_between",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        ["node", str(HARNESS), str(SCRIPT)],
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
def test_background_script_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECKS)


# The scripts that live in YouTube's page stay there when the extension updates itself: an open page
# takes a new one only if it has another name (`__traductor...V<n>`), so one that changes is renamed.
PAGE_SCRIPTS = {
    "caption_sniffer.js": ("__traductorCaptionSnifferV5", "1a9bf70895d3"),
    "audio_tracks.js": ("__traductorAudioTracksV3", "de08df926050"),
    "captions_control.js": ("__traductorCaptionsControlV2", "de0c17816887"),
    "player_volume.js": ("__traductorPlayerVolumeV1", "8659af16bd3f"),
    "player_speed.js": ("__traductorPlayerSpeedV1", "77da5c5e8aad"),
}


@pytest.mark.parametrize("name", PAGE_SCRIPTS)
def test_a_page_script_that_changes_takes_a_new_name(name):
    source = (ROOT / "youtube_speed_bridge" / name).read_text(encoding="utf-8")
    guard = re.search(r"window\.(__traductor\w+V\d+) = true", source).group(1)
    known = (guard, hashlib.sha256(source.encode()).hexdigest()[:12])

    assert known == PAGE_SCRIPTS[name], (
        "The file changed: give its guard the next number, so that pages already open take it, "
        f"and write it here as {known}"
    )
