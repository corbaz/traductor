"""What is heard on a video: YouTube's own track in the viewer's language, our voices, or the video as it is.

The checks run the real ``youtube_speed_bridge/content.js`` with the page-world scripts
(``audio_tracks.js``, ``captions_control.js``) in a hand-written fake page
(``tests/js/audio_choice.js``); each check is one test here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "js" / "audio_choice.js"
SCRIPTS = [ROOT / "youtube_speed_bridge" / name for name in ("content.js", "audio_tracks.js", "captions_control.js", "player_volume.js")]

CHECKS = [
    "english_video_with_a_spanish_track_plays_youtubes_track_by_itself",
    "youtubes_track_is_reported_as_chosen_by_the_rule",
    "the_video_is_not_rewound_nor_stopped_for_youtubes_track",
    "youtube_is_marked_in_the_audio_switch",
    "youtubes_track_is_selected_once",
    "spanish_track_already_playing_is_left_alone",
    "the_video_language_is_reported",
    "our_voices_are_not_asked_before_the_player_settles",
    "english_video_without_a_spanish_track_asks_for_our_voices",
    "our_voices_start_from_the_beginning_on_a_video_that_just_began",
    "our_voices_are_marked_in_the_audio_switch",
    "no_track_is_touched_for_our_voices_on_the_original_track",
    "our_voices_start_from_where_the_video_is",
    "video_with_one_audio_is_known_as_english_by_its_automatic_captions",
    "music_video_is_left_with_its_own_audio",
    "music_video_can_still_be_dubbed_by_hand",
    "live_stream_is_left_with_its_own_audio",
    "live_stream_cannot_be_dubbed",
    "spanish_video_is_left_as_it_is",
    "video_in_another_language_is_left_as_it_is",
    "video_in_another_language_cannot_be_dubbed",
    "video_whose_language_is_not_told_is_not_dubbed_by_itself",
    "video_whose_language_is_not_told_is_dubbed_as_english_by_hand",
    "nothing_is_decided_during_an_advertisement",
    "the_rule_applies_once_the_advertisement_ends",
    "app_not_running_never_asks_for_our_voices",
    "app_not_running_disables_our_voices",
    "our_voices_are_asked_once_the_app_runs",
    "app_not_running_still_plays_youtubes_track",
    "tab_the_app_does_not_follow_never_asks_for_our_voices_by_itself",
    "choosing_our_voices_tells_the_app_at_once",
    "choosing_our_voices_moves_the_video_to_its_original_track",
    "choosing_our_voices_freezes_the_video_where_it_is",
    "our_voices_stay_chosen_while_the_app_dubs",
    "our_voices_never_go_back_to_youtubes_track_by_themselves",
    "going_back_to_youtube_selects_youtubes_track_again",
    "original_selects_the_videos_original_track",
    "a_choice_made_by_hand_is_kept_against_the_rule",
    "a_new_video_starts_from_the_rule_again",
    "stop_is_enabled_while_something_else_than_the_original_is_heard",
    "stop_goes_back_to_the_original_audio",
    "stop_is_disabled_on_the_original_audio",
    "youtubes_track_picked_in_youtubes_own_menu_is_followed",
    "a_track_picked_in_youtubes_own_menu_is_never_fought",
    "the_original_picked_in_youtubes_own_menu_is_followed",
    "a_track_the_player_never_applies_is_asked_once",
    "a_track_the_player_never_applies_is_not_claimed",
    "voice_controls_can_be_used_while_youtubes_track_plays",
    "choosing_a_gender_sends_it_and_chooses_our_voices",
    "choosing_a_voice_sends_it_and_chooses_our_voices",
    "youtube_is_disabled_without_a_track_in_the_language",
    "original_is_always_within_reach",
    "language_switch_is_hidden_on_a_video_that_is_not_in_spanish",
    "language_switch_is_shown_on_a_video_in_spanish",
    "language_switch_reads_espanol_and_english",
    "nothing_starts_by_itself_on_a_video_in_spanish",
    "english_on_a_spanish_video_plays_youtubes_english_track",
    "our_english_voices_can_be_chosen_over_youtubes_english_track",
    "back_to_spanish_gives_the_video_back",
    "english_on_a_spanish_video_without_a_track_asks_for_our_english_voices",
    "our_spanish_voice_can_replace_the_real_one_on_a_spanish_video",
    "the_video_stays_frozen_while_the_app_is_on_its_way",
    "an_app_that_never_starts_gives_the_choice_back",
    "an_app_that_never_starts_lets_the_video_go_on",
    "an_app_that_never_starts_is_not_asked_again",
    "the_app_stopping_by_itself_is_followed",
    "the_app_stopping_by_itself_is_not_started_again",
    "the_app_starting_by_itself_is_followed",
    "the_next_video_keeps_our_voices_going",
    "the_next_video_without_a_spanish_track_stays_on_our_voices",
    "the_next_video_with_a_spanish_track_goes_to_youtubes_track",
    "coming_back_to_the_tab_asks_for_our_voices_again_from_where_it_is",
    "audio_switch_reads_original_doblado_nuestra_voz",
    "gender_switch_reads_voz_masculina_voz_femenina",
    "the_old_direction_switch_is_gone",
    "play_pause_is_youtubes_own_whatever_is_heard",
    "play_pause_plays_again",
    "status_names_youtubes_track",
    "our_dub_plays_once_it_is_ready",
    "a_video_the_app_had_paused_plays_on_when_our_dub_is_left",
    "a_video_the_viewer_paused_stays_paused_when_our_dub_is_left",
    "a_pause_of_the_viewers_after_the_apps_stays_when_our_dub_is_left",
    "a_video_without_automatic_captions_is_in_the_language_of_its_audios_own_captions",
    "a_video_whose_language_nothing_tells_is_left_as_it_is",
    "the_original_audio_track_still_tells_the_language_first",
    "a_page_loaded_again_while_the_app_dubs_plays_on_with_our_voices",
    "a_page_loaded_again_with_the_video_paused_stays_paused",
    "a_video_the_app_held_waits_for_the_apps_own_play",
    "the_apps_play_starts_the_video_it_held",
    "the_pill_keeps_its_message_until_the_app_says_the_dub_is_on",
    "the_pill_shows_our_voice_once_the_dub_is_on",
    "the_kept_message_is_gone_once_our_dub_is_left",
    "the_pill_tells_the_app_its_tab_can_be_muted",
    "a_tab_with_nothing_of_ours_is_asked_to_sound",
    "the_tab_is_muted_once_while_our_dub_is_on",
    "the_tab_sounds_again_when_our_dub_is_left",
    "the_tab_is_left_sounding_when_the_app_listens_to_it",
    "the_tab_sounds_again_when_the_app_is_gone",
    "a_tab_the_app_does_not_follow_is_never_muted",
    "the_pill_shows_the_version_of_the_app",
    "the_pill_shows_its_own_version_without_the_app",
    "the_pill_has_an_output_chip",
    "the_output_chip_says_which_output_is_in_use",
    "the_menu_lists_every_output_and_marks_the_one_in_use",
    "the_output_menu_shows_no_voices",
    "choosing_an_output_tells_the_app",
    "choosing_an_output_leaves_what_is_heard_as_it_was",
    "an_output_is_asked_for_once",
    "the_voice_menu_still_lists_voices_only",
    "the_output_chip_is_off_while_the_app_offers_no_output",
    "youtubes_subtitles_sit_at_the_bottom_in_the_middle",
    "youtubes_subtitles_are_lilac",
    "a_track_is_not_changed_while_a_seek_is_in_flight",
    "the_track_changes_as_soon_as_the_seek_has_ended",
    "a_track_that_waited_for_a_seek_is_changed_once",
    "a_track_the_viewer_picks_during_the_wait_is_kept",
    "a_seek_that_never_ends_is_not_waited_for_ever",
    "a_tab_tells_its_window_is_in_use",
    "a_tab_tells_its_window_is_not_in_use",
    "a_refused_tab_mute_is_told_to_the_app",
    "a_refused_tab_mute_is_asked_again_now_and_then",
    "a_tab_muted_at_last_is_told_to_the_app",
    "a_tab_muted_at_last_is_not_asked_again",
    "the_pill_says_original_once_our_voice_is_stopped",
    "the_pill_says_doblado_when_youtubes_track_is_heard_again",
    "the_version_is_green",
    "the_version_is_larger",
    "the_audio_buttons_are_named",
    "the_tab_tells_the_volume_the_bar_shows",
    "the_tab_tells_a_volume_just_changed",
    "a_muted_player_is_told_as_no_volume",
    "without_the_bar_the_videos_own_volume_is_told",
    "the_pill_has_a_volume_bar",
    "the_pills_volume_bar_shows_the_players_volume",
    "moving_the_pills_volume_bar_sets_the_players_volume",
    "our_voice_follows_the_pills_volume_bar_at_once",
    "the_pills_volume_bar_stays_where_it_was_put",
    "the_volume_asked_for_stays_once_the_player_has_it",
    "the_pills_volume_bar_follows_the_players",
    "a_muted_player_shows_no_volume_on_the_pill",
    "moving_the_bar_of_a_muted_player_gives_its_sound_back",
    "keys_pressed_on_the_volume_bar_do_not_reach_the_player",
    "a_volume_the_player_did_not_take_is_not_kept_on_show",
    "the_volume_is_read_from_the_followed_videos_own_player",
    "the_pill_sits_across_the_players_top_edge_in_the_middle",
    "nothing_pins_the_pill_to_the_players_right_side",
    "the_pill_is_centred_on_the_player_not_on_the_window",
    "the_pill_stays_in_the_middle_when_the_window_is_made_wider",
    "a_pill_wider_than_its_player_stays_inside_the_window",
    "the_pill_is_never_wider_than_the_window",
    "at_rest_the_pill_shows_over_youtubes_top_bar",
    "a_scrolled_pill_keeps_its_place_on_the_player",
    "a_scrolled_pill_passes_behind_youtubes_top_bar",
    "on_a_full_screen_the_pill_goes_inside_the_player_at_the_top",
    "leaving_the_full_screen_puts_the_pill_back_across_the_edge",
    "a_list_opens_right_under_its_chip",
    "the_pill_says_doblado_while_youtubes_track_is_heard",
    "the_dubbed_button_says_which_track_it_is",
    "the_pill_says_original_for_the_videos_own_sound",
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
def test_audio_choice_check(harness_results: dict[str, dict], name: str) -> None:
    result = harness_results.get(name)
    assert result is not None, f"harness did not run check {name!r}"
    assert result["ok"], result["detail"]


def test_every_check_of_the_harness_is_a_test_here(harness_results: dict[str, dict]) -> None:
    assert sorted(harness_results) == sorted(CHECKS)
