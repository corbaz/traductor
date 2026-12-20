"""The extension's background script: the tab's own mute, and reloading itself for a newer app.

The checks run the real ``youtube_speed_bridge/background.js`` against a hand-written fake of the
browser's extension API (``tests/js/background_script.js``); each check is one test here.
"""

from __future__ import annotations

import json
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
