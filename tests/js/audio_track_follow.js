// Behaviour harness for the audio-track follow-up: youtube_speed_bridge/audio_tracks.js (page
// world) and content.js (content script) loaded into one fake page, talking over the window's
// message channel as they do in the browser. Prints a JSON list of checks: [{ name, ok, detail }].
"use strict";

const fs = require("fs");
const path = require("path");
const { makePage } = require(path.join(__dirname, "fake_page.js"));

const contentSource = fs.readFileSync(process.argv[2], "utf-8");
const pageSource = fs.readFileSync(process.argv[3], "utf-8");

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail || "") });
}

function track(id, name, original, dubbed) {
  return { getLanguageInfo: () => ({ id, name, isDefault: original, isAutoDubbed: dubbed }) };
}

const ENGLISH = "en-US.4";
const SPANISH = "es-US.10";

// A player that offers the original English track, YouTube's Spanish dub and a French one.
function givePlayerTracks(env, videoId, withSpanish) {
  const tracks = [track(ENGLISH, "English (United States) original", true, false)];
  if (withSpanish) tracks.push(track(SPANISH, "Spanish (United States)", false, true));
  tracks.push(track("fr-FR.3", "French (France)", false, true));
  const state = { current: tracks[0], selected: [], videoId };
  Object.assign(env.player, {
    getVideoData: () => ({ video_id: state.videoId }),
    getAvailableAudioTracks: () => tracks,
    getAudioTrack: () => state.current,
    setAudioTrack(t) {
      state.selected.push(t.getLanguageInfo().id);
      state.current = t;
      return true;
    }
  });
  state.choose = (id) => {
    state.current = tracks.find((t) => t.getLanguageInfo().id === id);
  };
  return state;
}

function reply(sessionState, direction) {
  return {
    session_state: sessionState,
    controlling: sessionState === "active",
    direction: direction || "en_to_es",
    voice_id: "v-david",
    voice_name: "David",
    voice_gender: "Male",
    subtitle_orig: "",
    subtitle_trans: "",
    busy_message: "",
    voices: [{ id: "v-david", name: "David", gender: "Male" }]
  };
}

function start(sessionState, options) {
  const clock = { now: 1000000 };
  const env = makePage(contentSource, { clock });
  env.clock = clock;
  const opts = options || {};
  const player = opts.noPlayerApi ? null : givePlayerTracks(env, "abc123", opts.withSpanish !== false);
  env.state.reply = reply(sessionState, opts.direction);
  env.run(pageSource, "audio_tracks.js");
  env.load();
  return { env, player };
}

function ticks(env, count, stepMs) {
  for (let i = 0; i < count; i += 1) {
    env.clock.now += stepMs || 350;
    env.tick();
  }
}

function lastPayload(env) {
  for (let i = env.sent.length - 1; i >= 0; i -= 1) {
    if (env.sent[i] && env.sent[i].payload) return env.sent[i].payload;
  }
  return {};
}

function node(env, attr, value) {
  let hit = null;
  if (env.hud()) {
    env.walk(env.hud(), (n) => {
      if (!hit && n.getAttribute(attr) === value) hit = n;
    });
  }
  return hit;
}

// 1. While the app is idle the tracks are reported and nothing is changed.
(function idleReportsOnly() {
  const { env, player } = start("idle");
  ticks(env, 4);
  const p = lastPayload(env);
  check("idle_reports_that_the_video_has_a_target_track", p.audio_track_state === "target",
    `audio_track_state=${p.audio_track_state}`);
  check("idle_reports_the_track_name", p.audio_track_name === "Spanish (United States)", p.audio_track_name);
  check("idle_never_changes_the_track", player.selected.length === 0, player.selected.join(","));
})();

// 2. Told that YouTube's own track is in use, the target track is selected once and shown.
(function nativeSelectsOnce() {
  const { env, player } = start("native");
  ticks(env, 6);
  check("native_selects_the_target_track_once",
    player.selected.length === 1 && player.selected[0] === SPANISH, player.selected.join(","));
  const p = lastPayload(env);
  check("native_keeps_reporting_target", p.audio_track_state === "target", p.audio_track_state);
  const status = node(env, "data-role", "status");
  const power = node(env, "data-action", "toggle_power");
  check("native_pill_says_youtube_audio_is_in_use",
    status && /^YouTube audio/.test(status.textContent), status ? status.textContent : "no status slot");
  check("native_power_button_reads_as_on", power && /OFF/.test(power.textContent),
    power ? power.textContent : "no power button");
  check("native_does_not_freeze_or_mute_the_video",
    env.video.paused === false && env.video.muted === false && env.video.currentTime === 12,
    `paused=${env.video.paused} muted=${env.video.muted} t=${env.video.currentTime}`);

  // 3. The viewer goes back to the original by hand: followed, never overridden.
  player.choose(ENGLISH);
  ticks(env, 4);
  check("manual_switch_back_is_reported_as_no_target", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
  check("manual_switch_back_is_not_overridden", player.selected.length === 1, player.selected.join(","));

  // 4. And picks Spanish again by hand while the app dubs: reported as target.
  env.state.reply = reply("active");
  player.choose(SPANISH);
  ticks(env, 3);
  check("manual_switch_to_target_is_reported", lastPayload(env).audio_track_state === "target",
    lastPayload(env).audio_track_state);

  // 5. Power off after the viewer chose the track by hand: their choice stays.
  env.state.reply = reply("idle");
  ticks(env, 3);
  check("power_off_keeps_a_track_the_viewer_chose", player.selected.length === 1, player.selected.join(","));
})();

// 6. Power off after an automatic selection gives the original track back.
(function powerOffRestores() {
  const { env, player } = start("native");
  ticks(env, 4);
  env.state.reply = reply("idle");
  ticks(env, 4);
  check("power_off_restores_the_original_track",
    player.selected.length === 2 && player.selected[1] === ENGLISH, player.selected.join(","));
  // And a later power-on selects it again.
  env.state.reply = reply("native");
  ticks(env, 4);
  check("next_power_on_selects_the_target_again",
    player.selected.length === 3 && player.selected[2] === SPANISH, player.selected.join(","));
})();

// 7. A video without a track in the target language: unknown at first, then none; never touched.
(function noTargetTrack() {
  const { env, player } = start("native", { withSpanish: false });
  ticks(env, 2, 300);
  check("video_without_target_is_unknown_before_settling", lastPayload(env).audio_track_state === "unknown",
    lastPayload(env).audio_track_state);
  ticks(env, 8, 350);
  check("video_without_target_is_none_after_settling", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
  check("video_without_target_is_never_touched", player.selected.length === 0, player.selected.join(","));
})();

// 8. A new video: unknown until the player has loaded it, then selected again.
(function newVideo() {
  const { env, player } = start("native");
  ticks(env, 4);
  env.location.href = "https://www.youtube.com/watch?v=def456";
  ticks(env, 2);
  check("new_video_is_unknown_until_the_player_loads_it", lastPayload(env).audio_track_state === "unknown",
    lastPayload(env).audio_track_state);
  player.videoId = "def456";
  player.choose(ENGLISH);
  ticks(env, 4);
  check("new_video_gets_the_target_track_selected",
    player.selected.length === 2 && player.selected[1] === SPANISH, player.selected.join(","));
})();

// 9. Pressing ON when YouTube's track exists does not rewind, pause or mute the video.
(function powerOnWithoutFreeze() {
  const { env } = start("idle");
  ticks(env, 3);
  const power = node(env, "data-action", "toggle_power");
  if (power) power.click();
  check("power_on_with_a_target_track_leaves_the_video_playing",
    env.video.paused === false && env.video.muted === false && env.video.currentTime === 12,
    `paused=${env.video.paused} muted=${env.video.muted} t=${env.video.currentTime}`);
  const sentStart = env.sent.some((m) => m.payload && m.payload.power_action === "start");
  check("power_on_still_asks_the_app_to_start", sentStart, "no start message");
})();

// 10. The opposite direction looks for an English track.
(function oppositeDirection() {
  const { env, player } = start("native", { direction: "es_to_en" });
  ticks(env, 4);
  check("opposite_direction_treats_english_as_the_target",
    lastPayload(env).audio_track_state === "target" && player.selected.length === 0,
    `${lastPayload(env).audio_track_state} ${player.selected.join(",")}`);
})();

// 11. A page whose player has no audio-track API: nothing throws, state stays unknown then none.
(function noPlayerApi() {
  let threw = "";
  let env = null;
  try {
    env = start("native", { noPlayerApi: true }).env;
    ticks(env, 20);
  } catch (err) {
    threw = String(err && err.stack ? err.stack : err);
  }
  check("page_without_the_player_api_does_not_throw", !threw, threw);
  check("page_without_the_player_api_ends_as_none",
    env && lastPayload(env).audio_track_state === "none", env ? lastPayload(env).audio_track_state : "no env");
})();

// 12. A player that is slow to load the video is never read as "no such track".
(function slowPlayerLoad() {
  const { env, player } = start("native");
  ticks(env, 3);
  env.location.href = "https://www.youtube.com/watch?v=slow789";
  ticks(env, 40, 350); // 14 s with the player still on the previous video
  check("slow_load_stays_unknown", lastPayload(env).audio_track_state === "unknown",
    lastPayload(env).audio_track_state);
  player.videoId = "slow789";
  player.choose(ENGLISH);
  ticks(env, 3);
  check("slow_load_then_selects_the_target", lastPayload(env).audio_track_state === "target" &&
    player.selected[player.selected.length - 1] === SPANISH, `${lastPayload(env).audio_track_state} ${player.selected.join(",")}`);
})();

// 13. The wait before "no such track" starts when the player has loaded the video, not at the URL change.
(function settleStartsAtFirstReadyReport() {
  const { env, player } = start("native", { withSpanish: false });
  ticks(env, 3);
  env.location.href = "https://www.youtube.com/watch?v=late0001";
  ticks(env, 20, 350); // 7 s loading
  player.videoId = "late0001";
  ticks(env, 2, 350);
  check("no_target_is_unknown_right_after_the_player_loads", lastPayload(env).audio_track_state === "unknown",
    lastPayload(env).audio_track_state);
  ticks(env, 8, 350);
  check("no_target_is_none_once_the_loaded_list_settled", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
})();

// 14. The page-world script missing altogether: reported as none, so the app dubs.
(function pageScriptMissing() {
  const clock = { now: 1000000 };
  const env = makePage(contentSource, { clock });
  env.clock = clock;
  givePlayerTracks(env, "abc123", true);
  env.state.reply = reply("native");
  env.load(); // audio_tracks.js is never run
  ticks(env, 4, 350);
  check("missing_page_script_is_unknown_at_first", lastPayload(env).audio_track_state === "unknown",
    lastPayload(env).audio_track_state);
  ticks(env, 20, 350);
  check("missing_page_script_ends_as_none", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
})();

// 15. A selection the player is slow to apply is waited for, not taken for the viewer's choice.
(function slowSelection() {
  const { env, player } = start("idle");
  let held = null;
  env.player.setAudioTrack = (t) => {
    player.selected.push(t.getLanguageInfo().id);
    held = t; // the player takes its time
    return true;
  };
  env.state.reply = reply("native");
  ticks(env, 9, 350); // 3.15 s
  check("slow_selection_is_still_reported_as_target", lastPayload(env).audio_track_state === "target",
    lastPayload(env).audio_track_state);
  check("slow_selection_is_asked_only_once", player.selected.length === 1, player.selected.join(","));
  if (!held) {
    check("slow_selection_was_asked", false, "the target track was never selected");
    return;
  }
  player.choose(held.getLanguageInfo().id);
  ticks(env, 3);
  check("slow_selection_lands_as_target", lastPayload(env).audio_track_state === "target",
    lastPayload(env).audio_track_state);
  // Once it has landed, the viewer going back is seen at once.
  player.choose(ENGLISH);
  ticks(env, 2);
  check("switch_back_after_it_landed_is_seen_at_once", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
})();

// 16. A selection that never lands is given up, so the app can dub.
(function selectionNeverLands() {
  const { env, player } = start("idle");
  env.player.setAudioTrack = (t) => {
    player.selected.push(t.getLanguageInfo().id);
    return false;
  };
  env.state.reply = reply("native");
  ticks(env, 20, 350); // 7 s
  check("failed_selection_ends_as_none", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
  check("failed_selection_is_not_retried", player.selected.length === 1, player.selected.join(","));
})();

// 17. Changing direction while YouTube's track is in use keeps the viewer's own track for power off.
(function directionChangeKeepsTheOriginal() {
  const tracks = (env) => {
    const list = [
      track("fr-FR.3", "French (France) original", true, false),
      track(SPANISH, "Spanish (United States)", false, true),
      track(ENGLISH, "English (United States)", false, true)
    ];
    const state = { current: list[0], selected: [], videoId: "abc123" };
    Object.assign(env.player, {
      getVideoData: () => ({ video_id: state.videoId }),
      getAvailableAudioTracks: () => list,
      getAudioTrack: () => state.current,
      setAudioTrack(t) {
        state.selected.push(t.getLanguageInfo().id);
        state.current = t;
        return true;
      }
    });
    return state;
  };
  const clock = { now: 1000000 };
  const env = makePage(contentSource, { clock });
  env.clock = clock;
  const player = tracks(env);
  env.state.reply = reply("native", "en_to_es");
  env.run(pageSource, "audio_tracks.js");
  env.load();
  ticks(env, 4);
  env.state.reply = reply("native", "es_to_en");
  ticks(env, 4);
  check("direction_change_selects_the_new_target", player.selected.join(",") === `${SPANISH},${ENGLISH}`,
    player.selected.join(","));
  env.state.reply = reply("idle", "es_to_en");
  ticks(env, 4);
  check("power_off_after_a_direction_change_restores_the_viewers_track",
    player.selected[player.selected.length - 1] === "fr-FR.3", player.selected.join(","));
})();

// 18. A tab the app is not following never has its track changed.
(function backgroundTabIsLeftAlone() {
  const { env, player } = start("idle");
  env.state.reply = Object.assign(reply("native"), { owner: false });
  ticks(env, 6);
  check("tab_not_followed_is_never_switched", player.selected.length === 0, player.selected.join(","));
  env.state.reply = Object.assign(reply("native"), { owner: true });
  ticks(env, 3);
  check("tab_followed_is_switched", player.selected.join(",") === SPANISH, player.selected.join(","));
})();

process.stdout.write(JSON.stringify(checks) + "\n");
process.exit(checks.every((c) => c.ok) ? 0 : 1);
