"""Behaviour test: the on-video pill renders once and only patches what changed.

Runs tests/js/hud_stable_render.js under Node, which loads youtube_speed_bridge/content.js into a
hand-written fake DOM and feeds it scripted state replies.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "hud_stable_render.js"
CONTENT = ROOT / "youtube_speed_bridge" / "content.js"

CHECK_NAMES = [
    "pill_exists_after_first_reply",
    "a_pill_and_buttons_keep_identity",
    "a_every_pill_node_keeps_identity_over_200_replies",
    "b_innerhtml_never_assigned_on_pill",
    "c_identical_reply_zero_pill_writes_idle",
    "c_identical_reply_zero_pill_writes_busy",
    "d_children_same_between_busy_and_idle",
    "s22_no_inline_style_swap_between_busy_and_idle",
    "s22_status_slot_shows_busy_text",
    "s22_controls_disabled_look_while_busy",
    "s22_busy_click_on_control_is_ignored",
    "s22_idle_click_still_sends_the_choice",
    "s23_no_speed_percentage_in_pill",
    "viewer_playback_speed_is_never_changed",
    "e_timers_cleared_after_context_invalidated",
    "e_listeners_removed_after_context_invalidated",
    "e_no_pill_write_after_context_invalidated",
    "e_no_message_attempt_after_context_invalidated",
    "g_one_pill_before_the_extension_is_loaded_again",
    "g_one_pill_after_the_extension_is_loaded_again",
    "g_the_old_copy_stops_for_good",
    "g_the_pill_left_is_the_live_one",
    "g_a_pill_left_by_an_earlier_copy_is_taken_away",
    "g_a_work_sign_left_by_an_earlier_copy_is_taken_away",
    "f_pill_stays_displayed_while_app_is_offline",
    "f_status_reads_app_not_running",
    "f_offline_disables_our_voices_only",
    "f_offline_state_is_steady_no_writes",
    "f_returns_to_normal_on_next_good_reply",
    "s23_menu_lists_the_voices_of_the_current_gender",
    "s23_menu_shows_where_each_voice_comes_from",
    "s23_menu_falls_back_to_the_name_without_a_label",
    "s23_picking_a_voice_sends_its_id",
]


@pytest.fixture(scope="module")
def harness_results() -> dict[str, dict]:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        ["node", str(HARNESS), str(CONTENT)],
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
def test_hud_stable_render_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECK_NAMES)
