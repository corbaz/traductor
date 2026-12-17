// Behaviour harness for the viewer's choice between our dub and YouTube's own audio track, on a
// video that brings a track in the target language. Loads audio_tracks.js (page world) and
// content.js (content script) into one fake page. Prints a JSON list of checks: [{ name, ok, detail }].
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
const SOURCE_KEY = "traductor_audio_source";

function givePlayerTracks(env, withSpanish, currentId) {
  const tracks = [track(ENGLISH, "English (United States) original", true, false)];
  if (withSpanish) tracks.push(track(SPANISH, "Spanish (United States)", false, true));
  tracks.push(track("fr-FR.3", "French (France)", false, true));
  const find = (id) => tracks.find((t) => t.getLanguageInfo().id === id);
  const state = { current: find(currentId || ENGLISH), selected: [] };
  Object.assign(env.player, {
    getVideoData: () => ({ video_id: "abc123" }),
    getAvailableAudioTracks: () => tracks,
    getAudioTrack: () => state.current,
    setAudioTrack(t) {
      state.selected.push(t.getLanguageInfo().id);
      state.current = t;
      return true;
    }
  });
  state.choose = (id) => {
    state.current = find(id);
  };
  state.currentId = () => state.current.getLanguageInfo().id;
  return state;
}

function reply(sessionState, extra) {
  return Object.assign(
    {
      session_state: sessionState,
      controlling: sessionState === "active",
      owner: true,
      direction: "en_to_es",
      voice_id: "v-david",
      voice_name: "David",
      voice_gender: "Male",
      subtitle_orig: "",
      subtitle_trans: "",
      busy_message: "",
      voices: [
        { id: "v-david", name: "David", gender: "Male" },
        { id: "v-dalia", name: "Dalia", gender: "Female" }
      ]
    },
    extra || {}
  );
}

function start(sessionState, options) {
  const opts = options || {};
  const clock = { now: 1000000 };
  const storage = {};
  if (opts.source) storage[SOURCE_KEY] = opts.source;
  const env = makePage(contentSource, { clock, storage });
  env.clock = clock;
  const player = givePlayerTracks(env, opts.withSpanish !== false, opts.current);
  env.state.reply = reply(sessionState, opts.reply);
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

function sourceButton(env, which) {
  return node(env, "data-audio", which);
}

function isActive(btn) {
  return Boolean(btn) && /\bactive\b/.test(String(btn.className));
}

function shown(btn) {
  return Boolean(btn) && Boolean(btn.parentElement) && btn.parentElement.style.display !== "none";
}

// 1. The switch is there only when the video brings a track in the target language.
(function switchOnlyWithATargetTrack() {
  const without = start("idle", { withSpanish: false });
  ticks(without.env, 10);
  const hiddenBtn = sourceButton(without.env, "ours");
  check("source_switch_is_hidden_without_a_target_track", hiddenBtn && !shown(hiddenBtn),
    hiddenBtn ? `display=${hiddenBtn.parentElement.style.display}` : "no switch built");

  const { env, player } = start("idle");
  ticks(env, 4);
  const ours = sourceButton(env, "ours");
  const youtube = sourceButton(env, "youtube");
  check("source_switch_is_shown_with_a_target_track", shown(ours) && shown(youtube), "switch not shown");
  check("source_switch_reads_our_dub_and_youtube_audio",
    ours && youtube && ours.textContent === "Our dub" && youtube.textContent === "YouTube audio",
    `${ours && ours.textContent} | ${youtube && youtube.textContent}`);
  check("youtube_audio_is_the_choice_at_first", isActive(youtube) && !isActive(ours), "wrong side marked");
  check("idle_with_youtube_audio_chosen_never_changes_the_track", player.selected.length === 0,
    player.selected.join(","));
})();

// 2. YouTube's track in use: choosing our dub tells the app at once, and the original track comes back.
(function fromYoutubeToOurDub() {
  const { env, player } = start("native");
  ticks(env, 4);
  check("native_marks_youtube_audio_in_the_switch", isActive(sourceButton(env, "youtube")), "not marked");
  const sentBefore = env.sent.length;
  sourceButton(env, "ours").click();
  check("choosing_our_dub_tells_the_app_at_once", env.sent.length > sentBefore, "nothing sent on the click");
  check("choosing_our_dub_reports_no_track_to_follow", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
  check("choosing_our_dub_is_remembered", env.storage[SOURCE_KEY] === "ours", String(env.storage[SOURCE_KEY]));
  env.state.reply = reply("preparing");
  ticks(env, 3);
  env.state.reply = reply("active");
  ticks(env, 6);
  check("our_dub_gives_the_original_track_back", player.currentId() === ENGLISH, player.selected.join(","));
  check("our_dub_is_marked_in_the_switch",
    isActive(sourceButton(env, "ours")) && !isActive(sourceButton(env, "youtube")), "wrong side marked");
  const selectedSoFar = player.selected.length;
  ticks(env, 30);
  check("our_dub_never_goes_back_to_youtubes_track_by_itself",
    player.selected.length === selectedSoFar && lastPayload(env).audio_track_state === "none",
    `${player.selected.join(",")} state=${lastPayload(env).audio_track_state}`);

  // 3. And back: YouTube's audio is chosen while our dub runs.
  sourceButton(env, "youtube").click();
  check("choosing_youtube_audio_reports_the_track", lastPayload(env).audio_track_state === "target",
    lastPayload(env).audio_track_state);
  check("choosing_youtube_audio_is_remembered", env.storage[SOURCE_KEY] === "youtube",
    String(env.storage[SOURCE_KEY]));
  env.state.reply = reply("native");
  ticks(env, 4);
  check("youtube_audio_selects_youtubes_track", player.currentId() === SPANISH, player.selected.join(","));
  check("youtube_audio_keeps_reporting_the_track", lastPayload(env).audio_track_state === "target",
    lastPayload(env).audio_track_state);

  // 4. And to our dub once more, by way of the idle moment the app goes through.
  sourceButton(env, "ours").click();
  env.state.reply = reply("idle");
  ticks(env, 2);
  env.state.reply = reply("active");
  ticks(env, 6);
  check("second_switch_to_our_dub_gives_the_original_back", player.currentId() === ENGLISH,
    player.selected.join(","));
  check("second_switch_to_our_dub_stays", lastPayload(env).audio_track_state === "none",
    lastPayload(env).audio_track_state);
})();

// 5. Our dub chosen earlier: pressing play prepares the dub like on any other video.
(function playWithOurDubChosen() {
  const { env, player } = start("idle", { source: "ours" });
  ticks(env, 4);
  check("our_dub_choice_survives_a_page_load",
    isActive(sourceButton(env, "ours")) && lastPayload(env).audio_track_state === "none",
    `state=${lastPayload(env).audio_track_state}`);
  node(env, "data-action", "play_pause").click();
  const sentStart = env.sent.some((m) => m.payload && m.payload.power_action === "start");
  check("play_with_our_dub_chosen_starts_the_dub",
    sentStart && env.video.paused === true && env.video.currentTime === 0,
    `start=${sentStart} paused=${env.video.paused} t=${env.video.currentTime}`);
  check("idle_with_our_dub_chosen_never_changes_the_track", player.selected.length === 0,
    player.selected.join(","));
})();

// 6. The viewer's own Spanish track is playing (YouTube remembered it): our dub runs on the original,
//    and the viewer's track comes back when the dub is stopped.
(function viewersOwnTargetTrack() {
  const { env, player } = start("idle", { source: "ours", current: SPANISH });
  ticks(env, 4);
  check("idle_leaves_the_viewers_track_alone", player.selected.length === 0, player.selected.join(","));
  env.state.reply = reply("preparing");
  ticks(env, 3);
  env.state.reply = reply("active");
  ticks(env, 4);
  check("dubbing_switches_the_video_to_its_original_track",
    player.selected.join(",") === ENGLISH, player.selected.join(","));
  env.state.reply = reply("idle");
  ticks(env, 4);
  check("stopping_gives_the_viewers_track_back",
    player.selected.join(",") === `${ENGLISH},${SPANISH}`, player.selected.join(","));
  check("stopping_keeps_our_dub_as_the_choice", env.storage[SOURCE_KEY] === "ours", String(env.storage[SOURCE_KEY]));
})();

// 7. While our dub runs, the viewer picks YouTube's track in YouTube's own menu: followed, not fought.
(function byHandInYoutubesMenu() {
  const { env, player } = start("active", { source: "ours", current: SPANISH });
  ticks(env, 6);
  const before = player.selected.length;
  player.choose(SPANISH);
  ticks(env, 4);
  check("youtubes_track_picked_by_hand_is_reported", lastPayload(env).audio_track_state === "target",
    lastPayload(env).audio_track_state);
  check("youtubes_track_picked_by_hand_is_not_overridden",
    player.selected.length === before && player.currentId() === SPANISH, player.selected.join(","));
  env.state.reply = reply("native");
  ticks(env, 3);
  check("youtubes_track_picked_by_hand_moves_the_switch",
    isActive(sourceButton(env, "youtube")) && player.selected.length === before, player.selected.join(","));
})();

// 8. Choosing one of our voices while YouTube's track plays chooses our dub.
(function voiceChoiceMeansOurDub() {
  const { env } = start("native");
  ticks(env, 4);
  const female = node(env, "data-gender", "Female");
  const voice = node(env, "data-action", "toggle_voices");
  check("voice_controls_can_be_used_while_youtubes_track_plays",
    female && female.disabled === false && voice && voice.disabled === false,
    `female.disabled=${female && female.disabled} voice.disabled=${voice && voice.disabled}`);
  female.click();
  const sentGender = env.sent.some((m) => m.payload && m.payload.gender_switch === "Female");
  check("choosing_a_voice_sends_the_voice", sentGender, "no gender_switch sent");
  ticks(env, 1);
  check("choosing_a_voice_chooses_our_dub",
    env.storage[SOURCE_KEY] === "ours" && lastPayload(env).audio_track_state === "none",
    `stored=${env.storage[SOURCE_KEY]} state=${lastPayload(env).audio_track_state}`);
})();

// 9. A tab the app is not following keeps whatever it is playing.
(function backgroundTab() {
  const { env, player } = start("active", { source: "ours", current: SPANISH, reply: { owner: false } });
  env.state.reply = reply("active", { owner: false });
  ticks(env, 8);
  check("tab_not_followed_keeps_its_track", player.selected.length === 0, player.selected.join(","));
})();

process.stdout.write(JSON.stringify(checks) + "\n");
process.exit(checks.every((c) => c.ok) ? 0 : 1);
