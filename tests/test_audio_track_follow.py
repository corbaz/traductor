"""S3: the extension follows YouTube's own audio track in the target language (Node harness)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests" / "js" / "audio_track_follow.js"
CONTENT = ROOT / "youtube_speed_bridge" / "content.js"
PAGE_SCRIPT = ROOT / "youtube_speed_bridge" / "audio_tracks.js"

CHECK_NAMES = [
    "idle_reports_that_the_video_has_a_target_track",
    "idle_reports_the_track_name",
    "idle_never_changes_the_track",
    "native_selects_the_target_track_once",
    "native_keeps_reporting_target",
    "native_pill_says_youtube_audio_is_in_use",
    "native_power_button_reads_as_on",
    "native_does_not_freeze_or_mute_the_video",
    "manual_switch_back_is_reported_as_no_target",
    "manual_switch_back_is_not_overridden",
    "manual_switch_to_target_is_reported",
    "power_off_keeps_a_track_the_viewer_chose",
    "power_off_restores_the_original_track",
    "next_power_on_selects_the_target_again",
    "video_without_target_is_unknown_before_settling",
    "video_without_target_is_none_after_settling",
    "video_without_target_is_never_touched",
    "new_video_is_unknown_until_the_player_loads_it",
    "new_video_gets_the_target_track_selected",
    "power_on_with_a_target_track_leaves_the_video_playing",
    "power_on_still_asks_the_app_to_start",
    "opposite_direction_treats_english_as_the_target",
    "page_without_the_player_api_does_not_throw",
    "page_without_the_player_api_ends_as_none",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    assert PAGE_SCRIPT.exists(), "youtube_speed_bridge/audio_tracks.js is missing"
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


@pytest.mark.parametrize("name", CHECK_NAMES)
def test_audio_track_follow_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_manifest_loads_the_audio_track_script_in_the_page_world() -> None:
    manifest = json.loads((ROOT / "youtube_speed_bridge" / "manifest.json").read_text(encoding="utf-8"))
    main_world = [entry for entry in manifest["content_scripts"] if entry.get("world") == "MAIN"]
    assert any("audio_tracks.js" in entry["js"] for entry in main_world)


def test_every_script_the_manifest_names_ships_with_the_extension() -> None:
    # A manifest naming a missing script makes Chrome refuse the whole extension.
    folder = ROOT / "youtube_speed_bridge"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    named = [script for entry in manifest["content_scripts"] for script in entry["js"]]
    named.append(manifest["background"]["service_worker"])
    named.append(manifest["action"]["default_popup"])

    assert named
    assert [name for name in named if not (folder / name).is_file()] == []
