// Behaviour harness for what is heard on a video: the rule that chooses by itself (YouTube's own
// track in the viewer's language, our voices, or the video as it is), the viewer's own choice in
// the pill, and how the app is told and followed. Loads the page-world scripts and content.js into
// one fake page. Prints a JSON list of checks: [{ name, ok, detail }].
"use strict";

const fs = require("fs");
const path = require("path");
const { makePage } = require(path.join(__dirname, "fake_page.js"));
const { ENGLISH, SPANISH, FRENCH, AUDIO, caption, givePlayer } = require(path.join(__dirname, "fake_player.js"));

const contentSource = fs.readFileSync(process.argv[2], "utf-8");
const tracksSource = fs.readFileSync(process.argv[3], "utf-8");
const captionsSource = fs.readFileSync(process.argv[4], "utf-8");
const volumeSource = fs.readFileSync(process.argv[5], "utf-8");
const speedSource = fs.readFileSync(process.argv[6], "utf-8");

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail === undefined ? "" : detail) });
}

function reply(sessionState, extra) {
  return Object.assign(
    {
      session_state: sessionState,
      controlling: sessionState === "active",
      owner: true,
      direction: "en_to_es",
      voice_id: "v-jorge",
      voice_name: "Jorge",
      voice_gender: "Male",
      busy_message: "",
      voices: [
        { id: "v-jorge", name: "Jorge", gender: "Male" },
        { id: "v-dalia", name: "Dalia", gender: "Female" }
      ]
    },
    extra || {}
  );
}

// One page with one video. `spec` is the player (see fake_player.js); options: session, reply,
// offline, at (the video's position), paused.
function open(spec, options) {
  const opts = options || {};
  const clock = { now: 1000000 };
  const env = makePage(contentSource, { clock, storage: opts.storage || {}, platform: opts.platform });
  const player = givePlayer(env, spec || {});
  env.state.reply = reply(opts.session || "idle", opts.reply);
  env.state.failing = Boolean(opts.offline);
  env.video.currentTime = opts.at === undefined ? 3 : opts.at;
  env.video.paused = Boolean(opts.paused);
  env.run(tracksSource, "audio_tracks.js");
  env.run(captionsSource, "captions_control.js");
  env.run(volumeSource, "player_volume.js");
  env.run(speedSource, "player_speed.js");
  env.load();
  const s = {
    env,
    player,
    clock,
    // Lets `ms` of time go by, the script ticking as it does in the browser.
    run(ms) {
      for (let left = ms; left > 0; left -= 200) {
        clock.now += 200;
        env.tick();
      }
    },
    payload() {
      for (let i = env.sent.length - 1; i >= 0; i -= 1) {
        if (env.sent[i] && env.sent[i].payload && env.sent[i].type === "traductor_yt_sync") return env.sent[i].payload;
      }
      return {};
    },
    wish() {
      env.tick();
      return String(s.payload().audio_wish);
    },
    node(attr, value) {
      let hit = null;
      if (env.hud()) {
        env.walk(env.hud(), (n) => {
          if (!hit && n.getAttribute(attr) === value) hit = n;
        });
      }
      return hit;
    },
    audioButton: (which) => s.node("data-audio", which),
    // The entries of the list that is open, by the attribute that names them.
    listed(attr) {
      const found = [];
      env.walk(env.doc.body, (n) => {
        if (n.getAttribute && n.getAttribute(attr) !== null) found.push(n);
      });
      return found;
    },
    // A dubbed track asked for on the pill: straight from the button, or from its list when the
    // video brings several.
    pickDubbed(trackId) {
      s.audioButton("youtube").click();
      const entry = s.listed("data-track-id").find((n) => n.getAttribute("data-track-id") === (trackId || SPANISH));
      if (entry) entry.click();
    },
    session(state, extra) {
      env.state.reply = reply(state, extra);
    },
    // The viewer opens another video in the same tab.
    navigate(videoId, nextSpec) {
      env.location.href = `https://www.youtube.com/watch?v=${videoId}`;
      player.videoId = videoId;
      player.tracks = nextSpec.audio;
      player.current = player.tracks.find((t) => t.getLanguageInfo().id === nextSpec.currentAudio) || player.tracks[0];
      player.captions = nextSpec.captions || [];
    }
  };
  return s;
}

const isActive = (btn) => Boolean(btn) && /\bactive\b/.test(String(btn.className));
const last = (list) => (list.length ? list[list.length - 1] : undefined);
const englishCaptions = () => [caption("en", true)];
const spanishCaptions = () => [caption("es", true)];

// --- The rule -------------------------------------------------------------------------------

(function englishVideoWithASpanishTrack() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: ENGLISH }, { at: 75 });
  s.run(1000);
  check("english_video_with_a_spanish_track_plays_youtubes_track_by_itself",
    last(s.player.selected) === SPANISH && s.player.currentId() === SPANISH,
    `selected=${JSON.stringify(s.player.selected)}`);
  check("youtubes_track_is_reported_as_chosen_by_the_rule",
    s.wish() === "youtube" && s.payload().wish_by === "auto",
    `${s.payload().audio_wish}/${s.payload().wish_by}`);
  check("the_video_is_not_rewound_nor_stopped_for_youtubes_track",
    s.env.video.currentTime === 75 && !s.env.video.paused && !s.env.video.muted,
    `t=${s.env.video.currentTime} paused=${s.env.video.paused} muted=${s.env.video.muted}`);
  check("youtube_is_marked_in_the_audio_switch",
    isActive(s.audioButton("youtube")) && !isActive(s.audioButton("original")) && !isActive(s.audioButton("ours")));
  s.run(8000);
  check("youtubes_track_is_selected_once", s.player.selected.length === 1, JSON.stringify(s.player.selected));
})();

(function spanishTrackAlreadyPlaying() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(3000);
  check("spanish_track_already_playing_is_left_alone",
    s.player.selected.length === 0 && s.wish() === "youtube", JSON.stringify(s.player.selected));
  check("the_video_language_is_reported", s.payload().video_lang === "en", s.payload().video_lang);
})();

(function englishVideoWithoutASpanishTrack() {
  const early = open({ audio: AUDIO.englishWithFrench() });
  early.run(1200);
  check("our_voices_are_not_asked_before_the_player_settles", early.wish() !== "ours", early.payload().audio_wish);

  const s = open({ audio: AUDIO.englishWithFrench() }, { at: 3 });
  s.run(3000);
  check("english_video_without_a_spanish_track_asks_for_our_voices",
    s.wish() === "ours" && s.payload().wish_by === "auto" && s.payload().dub_direction === "en_to_es",
    `${s.payload().audio_wish}/${s.payload().wish_by}/${s.payload().dub_direction}`);
  check("our_voices_start_from_the_beginning_on_a_video_that_just_began",
    s.env.video.paused && s.env.video.muted && s.env.video.currentTime === 0 && s.payload().dub_from === 0,
    `t=${s.env.video.currentTime} paused=${s.env.video.paused} muted=${s.env.video.muted} from=${s.payload().dub_from}`);
  check("our_voices_are_marked_in_the_audio_switch", isActive(s.audioButton("ours")));
  check("no_track_is_touched_for_our_voices_on_the_original_track", s.player.selected.length === 0);

  const late = open({ audio: AUDIO.englishWithFrench() }, { at: 75 });
  late.run(3000);
  check("our_voices_start_from_where_the_video_is",
    late.env.video.paused && late.env.video.muted && late.env.video.currentTime === 75 && late.wish() === "ours" &&
      late.payload().dub_from === 75,
    `t=${late.env.video.currentTime} from=${late.payload().dub_from}`);

  const single = open({ audio: AUDIO.single(), captions: englishCaptions() });
  single.run(3000);
  check("video_with_one_audio_is_known_as_english_by_its_automatic_captions",
    single.wish() === "ours" && single.payload().video_lang === "en",
    `${single.payload().audio_wish}/${single.payload().video_lang}`);
})();

(function videosLeftAsTheyAre() {
  const music = open({ audio: AUDIO.englishWithFrench(), category: "Music" });
  music.run(3000);
  check("music_video_is_left_with_its_own_audio",
    music.wish() === "original" && !music.env.video.paused && !music.env.video.muted, music.payload().audio_wish);
  check("music_video_can_still_be_dubbed_by_hand", music.audioButton("ours") && !music.audioButton("ours").disabled);

  const live = open({ audio: AUDIO.englishWithFrench(), live: true });
  live.run(3000);
  check("live_stream_is_left_with_its_own_audio", live.wish() === "original", live.payload().audio_wish);
  check("live_stream_cannot_be_dubbed", live.audioButton("ours") && live.audioButton("ours").disabled);

  const spanish = open({ audio: AUDIO.single(), captions: spanishCaptions() });
  spanish.run(3000);
  check("spanish_video_is_left_as_it_is",
    spanish.wish() === "original" && spanish.payload().video_lang === "es" && spanish.player.selected.length === 0 &&
      !spanish.env.video.paused,
    `${spanish.payload().audio_wish}/${spanish.payload().video_lang}`);

  const french = open({ audio: AUDIO.single(), captions: [caption("fr", true)] });
  french.run(3000);
  check("video_in_another_language_is_left_as_it_is", french.wish() === "original", french.payload().audio_wish);
  check("video_in_another_language_cannot_be_dubbed", french.audioButton("ours") && french.audioButton("ours").disabled);

  const unknown = open({ audio: AUDIO.single() });
  unknown.run(3000);
  check("video_whose_language_is_not_told_is_not_dubbed_by_itself", unknown.wish() === "original", unknown.payload().audio_wish);
  unknown.audioButton("ours").click();
  check("video_whose_language_is_not_told_is_dubbed_as_english_by_hand",
    unknown.wish() === "ours" && unknown.payload().dub_direction === "en_to_es",
    `${unknown.payload().audio_wish}/${unknown.payload().dub_direction}`);

  const ad = open({ audio: AUDIO.englishWithSpanish(), currentAudio: ENGLISH, ad: true });
  ad.run(8000);
  check("nothing_is_decided_during_an_advertisement",
    ad.player.selected.length === 0 && ad.wish() === "", `${JSON.stringify(ad.player.selected)}/${ad.payload().audio_wish}`);
  ad.player.setAd(false);
  ad.run(1000);
  check("the_rule_applies_once_the_advertisement_ends", ad.wish() === "youtube", ad.payload().audio_wish);
})();

(function appNotRunning() {
  const s = open({ audio: AUDIO.englishWithFrench() }, { offline: true });
  s.run(5000);
  check("app_not_running_never_asks_for_our_voices",
    s.wish() !== "ours" && !s.env.video.paused && !s.env.video.muted, s.payload().audio_wish);
  check("app_not_running_disables_our_voices", s.audioButton("ours") && s.audioButton("ours").disabled);
  s.env.state.failing = false;
  s.run(1000);
  check("our_voices_are_asked_once_the_app_runs", s.wish() === "ours", s.payload().audio_wish);

  const withTrack = open({ audio: AUDIO.englishWithSpanish(), currentAudio: ENGLISH }, { offline: true });
  withTrack.run(3000);
  check("app_not_running_still_plays_youtubes_track", withTrack.player.currentId() === SPANISH,
    JSON.stringify(withTrack.player.selected));

  const other = open({ audio: AUDIO.englishWithFrench() }, { reply: { owner: false } });
  other.run(5000);
  check("tab_the_app_does_not_follow_never_asks_for_our_voices_by_itself",
    other.wish() === "original" && !other.env.video.paused, other.payload().audio_wish);
})();

// --- The viewer's own choice ------------------------------------------------------------------

(function choosingByHand() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  s.run(1000);
  const before = s.env.sent.length;
  s.audioButton("ours").click();
  const told = s.env.sent.slice(before).map((m) => m.payload).find((p) => p && p.audio_wish === "ours");
  check("choosing_our_voices_tells_the_app_at_once",
    told && told.wish_by === "hand" && told.event === "audio_choice" && told.dub_direction === "en_to_es",
    JSON.stringify(told || {}));
  check("choosing_our_voices_moves_the_video_to_its_original_track", last(s.player.selected) === ENGLISH,
    JSON.stringify(s.player.selected));
  check("choosing_our_voices_freezes_the_video_where_it_is",
    s.env.video.paused && s.env.video.muted && s.env.video.currentTime === 75);
  s.session("preparing", { hold_paused_at: 75, busy_message: "Preparando..." });
  s.run(600);
  s.session("active");
  s.run(8000);
  check("our_voices_stay_chosen_while_the_app_dubs", s.wish() === "ours" && isActive(s.audioButton("ours")),
    s.payload().audio_wish);
  check("our_voices_never_go_back_to_youtubes_track_by_themselves", s.player.currentId() === ENGLISH);

  s.pickDubbed();
  check("going_back_to_youtube_selects_youtubes_track_again",
    last(s.player.selected) === SPANISH && s.wish() === "youtube" && s.payload().wish_by === "hand",
    `${JSON.stringify(s.player.selected)}/${s.payload().audio_wish}`);
  s.session("idle");
  s.run(1000);

  s.audioButton("original").click();
  check("original_selects_the_videos_original_track",
    last(s.player.selected) === ENGLISH && s.wish() === "original" && s.payload().wish_by === "hand",
    `${JSON.stringify(s.player.selected)}/${s.payload().audio_wish}`);
  s.run(10000);
  check("a_choice_made_by_hand_is_kept_against_the_rule",
    s.wish() === "original" && s.player.currentId() === ENGLISH, s.payload().audio_wish);

  s.navigate("def45678901", { audio: AUDIO.englishWithSpanish(), currentAudio: ENGLISH });
  s.run(1500);
  check("a_new_video_starts_from_the_rule_again",
    s.wish() === "youtube" && s.payload().wish_by === "auto" && s.player.currentId() === SPANISH,
    `${s.payload().audio_wish}/${s.payload().wish_by}`);
})();

(function stopButton() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  const stop = s.node("data-action", "stop");
  check("stop_is_enabled_while_something_else_than_the_original_is_heard", stop && !stop.disabled);
  stop.click();
  check("stop_goes_back_to_the_original_audio",
    s.wish() === "original" && last(s.player.selected) === ENGLISH && isActive(s.audioButton("original")),
    s.payload().audio_wish);
  s.env.tick();
  check("stop_is_disabled_on_the_original_audio", stop.disabled);
})();

(function youtubesOwnMenu() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  s.audioButton("ours").click();
  s.session("active");
  s.run(1000);
  const selections = s.player.selected.length;
  s.player.choose(SPANISH); // the viewer, in YouTube's own menu
  s.run(1000);
  check("youtubes_track_picked_in_youtubes_own_menu_is_followed",
    s.wish() === "youtube" && s.payload().wish_by === "hand" && isActive(s.audioButton("youtube")),
    s.payload().audio_wish);
  check("a_track_picked_in_youtubes_own_menu_is_never_fought",
    s.player.selected.length === selections && s.player.currentId() === SPANISH, JSON.stringify(s.player.selected));
  s.session("idle");
  s.run(1000);
  s.player.choose(ENGLISH);
  s.run(1000);
  check("the_original_picked_in_youtubes_own_menu_is_followed",
    s.wish() === "original" && s.player.selected.length === selections, s.payload().audio_wish);

  const deaf = open({ audio: AUDIO.englishWithSpanish(), currentAudio: ENGLISH, deafToAudio: true });
  deaf.run(12000);
  check("a_track_the_player_never_applies_is_asked_once", deaf.player.selected.length === 1,
    JSON.stringify(deaf.player.selected));
  check("a_track_the_player_never_applies_is_not_claimed", deaf.wish() === "original", deaf.payload().audio_wish);
})();

(function voicesAreOnlyChosen() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  const female = s.node("data-gender", "Female");
  check("voice_controls_can_be_used_while_youtubes_track_plays", female && !female.disabled);
  const before = s.env.sent.length;
  female.click();
  const told = s.env.sent.slice(before).map((m) => m.payload).find((p) => p && p.gender_switch);
  check("choosing_a_gender_sends_it_and_leaves_what_is_heard",
    told && told.gender_switch === "Female" && told.audio_wish === "youtube", JSON.stringify(told || {}));
  s.run(1000);
  check("choosing_a_gender_does_not_stop_the_video",
    !s.env.video.paused && s.wish() === "youtube" && isActive(s.audioButton("youtube")) &&
      (s.node("data-role", "status") || {}).textContent === "Doblado \u00b7 Espa\u00f1ol",
    `paused=${s.env.video.paused} wish=${s.payload().audio_wish} status=${(s.node("data-role", "status") || {}).textContent}`);
  s.audioButton("ours").click();
  check("our_voice_starts_only_from_its_own_button", s.wish() === "ours" && s.payload().wish_by === "hand", s.payload().audio_wish);

  const v = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  v.run(1000);
  v.node("data-action", "toggle_voices").click();
  let item = null;
  v.env.walk(v.env.doc.body, (n) => {
    if (!item && n.getAttribute("data-voice-id") === "v-jorge") item = n;
  });
  const sentBefore = v.env.sent.length;
  if (item) item.click();
  const voiceTold = v.env.sent.slice(sentBefore).map((m) => m.payload).find((p) => p && p.voice_select);
  check("choosing_a_voice_sends_it_and_leaves_what_is_heard",
    voiceTold && voiceTold.voice_select === "v-jorge" && voiceTold.audio_wish === "youtube", JSON.stringify(voiceTold || {}));
  v.run(1000);
  check("choosing_a_voice_does_not_stop_the_video", !v.env.video.paused && v.wish() === "youtube",
    `paused=${v.env.video.paused} wish=${v.payload().audio_wish}`);

  // While our voice is the one heard, another voice is a change in the dub that is running.
  const d = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  d.run(3000);
  d.audioButton("ours").click();
  d.session("active");
  d.run(1000);
  const wishBefore = d.wish();
  d.node("data-gender", "Female").click();
  const saidNow = (d.node("data-role", "status") || {}).textContent;
  check("a_gender_chosen_while_our_voice_is_heard_changes_the_running_dub",
    wishBefore === "ours" && d.wish() === "ours" && saidNow === "Voz femenina...", `${wishBefore} -> ${d.payload().audio_wish} "${saidNow}"`);

  const none = open({ audio: AUDIO.single() }, { offline: true });
  none.run(3000);
  check("doblado_is_disabled_on_a_video_with_no_dubbed_track",
    none.audioButton("youtube") && none.audioButton("youtube").disabled &&
      none.audioButton("youtube").title === "Este video no trae pistas dobladas",
    none.audioButton("youtube") && none.audioButton("youtube").title);
  check("original_is_always_within_reach", none.audioButton("original") && !none.audioButton("original").disabled);
})();

// --- A video in Spanish -----------------------------------------------------------------------

(function spanishVideo() {
  const english = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  english.run(1000);
  const hidden = english.node("data-lang", "en");
  check("language_switch_is_hidden_on_a_video_that_is_not_in_spanish",
    hidden && hidden.parentElement.style.display === "none", hidden ? hidden.parentElement.style.display : "not built");

  const s = open({ audio: AUDIO.spanishWithEnglish() });
  s.run(3000);
  const toEnglish = s.node("data-lang", "en");
  const toSpanish = s.node("data-lang", "es");
  check("language_switch_is_shown_on_a_video_in_spanish",
    toEnglish && toEnglish.parentElement.style.display !== "none" && isActive(toSpanish) && !isActive(toEnglish));
  check("language_switch_reads_espanol_and_english",
    toSpanish && toSpanish.textContent === "Español" && toEnglish.textContent === "English",
    `${toSpanish && toSpanish.textContent}/${toEnglish && toEnglish.textContent}`);
  check("nothing_starts_by_itself_on_a_video_in_spanish", s.wish() === "original" && s.player.selected.length === 0);
  toEnglish.click();
  check("english_on_a_spanish_video_plays_youtubes_english_track",
    last(s.player.selected) === "en-US.7" && s.wish() === "youtube" && isActive(toEnglish),
    `${JSON.stringify(s.player.selected)}/${s.payload().audio_wish}`);
  s.audioButton("ours").click();
  check("our_english_voices_can_be_chosen_over_youtubes_english_track",
    s.wish() === "ours" && s.payload().dub_direction === "es_to_en" && last(s.player.selected) === "es-419.2",
    `${s.payload().audio_wish}/${s.payload().dub_direction}`);
  s.session("active");
  s.run(600);
  toSpanish.click();
  check("back_to_spanish_gives_the_video_back",
    s.wish() === "original" && s.player.currentId() === "es-419.2" && isActive(toSpanish), s.payload().audio_wish);

  const plain = open({ audio: AUDIO.single(), captions: spanishCaptions() });
  plain.run(3000);
  plain.node("data-lang", "en").click();
  check("english_on_a_spanish_video_without_a_track_asks_for_our_english_voices",
    plain.wish() === "ours" && plain.payload().dub_direction === "es_to_en" && plain.payload().wish_by === "hand",
    `${plain.payload().audio_wish}/${plain.payload().dub_direction}`);

  const same = open({ audio: AUDIO.single(), captions: spanishCaptions() });
  same.run(3000);
  same.audioButton("ours").click();
  check("our_spanish_voice_can_replace_the_real_one_on_a_spanish_video",
    same.wish() === "ours" && same.payload().dub_direction === "es_to_es" && same.env.video.muted,
    `${same.payload().audio_wish}/${same.payload().dub_direction}`);
})();

// --- The app is followed ------------------------------------------------------------------------

(function appIsFollowed() {
  const never = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  never.run(1000);
  never.audioButton("ours").click();
  never.run(1000);
  check("the_video_stays_frozen_while_the_app_is_on_its_way",
    never.env.video.paused && never.env.video.muted && never.wish() === "ours");
  never.run(7000);
  check("an_app_that_never_starts_gives_the_choice_back", never.wish() === "original", never.payload().audio_wish);
  check("an_app_that_never_starts_lets_the_video_go_on",
    !never.env.video.muted && !never.env.video.paused, `muted=${never.env.video.muted} paused=${never.env.video.paused}`);
  never.run(10000);
  check("an_app_that_never_starts_is_not_asked_again", never.wish() === "original", never.payload().audio_wish);

  const stops = open({ audio: AUDIO.englishWithFrench() });
  stops.run(3000);
  stops.session("active");
  stops.run(1000);
  stops.session("idle");
  stops.run(600);
  check("the_app_stopping_by_itself_is_followed", stops.wish() === "original" && stops.payload().wish_by === "app",
    `${stops.payload().audio_wish}/${stops.payload().wish_by}`);
  stops.run(10000);
  check("the_app_stopping_by_itself_is_not_started_again", stops.wish() === "original", stops.payload().audio_wish);

  const starts = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  starts.run(8000);
  starts.session("active");
  starts.run(600);
  check("the_app_starting_by_itself_is_followed",
    starts.wish() === "ours" && starts.payload().wish_by === "app" && isActive(starts.audioButton("ours")),
    `${starts.payload().audio_wish}/${starts.payload().wish_by}`);

  const next = open({ audio: AUDIO.englishWithFrench() });
  next.run(3000);
  next.session("active");
  next.run(1000);
  next.navigate("def45678901", { audio: AUDIO.englishWithFrench() });
  next.env.tick();
  check("the_next_video_keeps_our_voices_going", next.wish() === "ours", next.payload().audio_wish);
  next.run(4000);
  check("the_next_video_without_a_spanish_track_stays_on_our_voices", next.wish() === "ours", next.payload().audio_wish);
  next.navigate("ghi45678901", { audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  next.run(1500);
  check("the_next_video_with_a_spanish_track_goes_to_youtubes_track", next.wish() === "youtube", next.payload().audio_wish);

  const back = open({ audio: AUDIO.englishWithFrench() }, { at: 75 });
  back.run(3000);
  back.session("active");
  back.run(1000);
  // The viewer looks at another tab: this one is paused and stops reporting; the app moves on.
  back.env.doc.visibilityState = "hidden";
  back.env.fireDocument("visibilitychange");
  back.run(3000);
  back.session("idle");
  back.env.video.currentTime = 120;
  back.env.doc.visibilityState = "visible";
  back.env.fireDocument("visibilitychange");
  back.run(1000);
  check("coming_back_to_the_tab_asks_for_our_voices_again_from_where_it_is",
    back.wish() === "ours" && back.payload().dub_from === 120, `${back.payload().audio_wish}/${back.payload().dub_from}`);
})();

// --- The pill -----------------------------------------------------------------------------------

(function pillCopy() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  const texts = ["original", "youtube", "ours"].map((k) => (s.audioButton(k) ? s.audioButton(k).textContent : ""));
  check("audio_switch_reads_original_doblado_nuestra_voz",
    texts.join("|") === "Original|Doblado \u25be|Nuestra voz", texts.join("|"));
  const male = s.node("data-gender", "Male");
  const female = s.node("data-gender", "Female");
  check("gender_switch_reads_voz_masculina_voz_femenina",
    male && female && male.textContent === "Voz masculina" && female.textContent === "Voz femenina");
  check("the_old_direction_switch_is_gone", s.node("data-dir", "en_to_es") === null && s.node("data-dir", "es_to_en") === null);
  const power = s.node("data-action", "play_pause");
  power.click();
  check("play_pause_is_youtubes_own_whatever_is_heard", s.env.video.paused === true && power.textContent === "▶",
    `paused=${s.env.video.paused} text=${power.textContent}`);
  power.click();
  check("play_pause_plays_again", s.env.video.paused === false && power.textContent === "⏸");
  const status = s.node("data-role", "status");
  check("status_names_youtubes_track", status && /Doblado/.test(status.textContent) && /Español/.test(status.textContent),
    status ? status.textContent : "no status");
})();

// Leaving our dub: a video the app had paused (to read ahead) plays on; one the viewer paused stays.
function dubbing(at) {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at });
  s.run(3000);
  s.audioButton("ours").click();
  s.session("preparing", { hold_paused_at: at, busy_message: "Preparando..." });
  s.run(600);
  s.session("active", { action: "play" });
  s.run(200);
  s.session("active");
  s.run(1000);
  return s;
}

(function leavingOurDubWhileTheAppHasTheVideoPaused() {
  const s = dubbing(75);
  check("our_dub_plays_once_it_is_ready", !s.env.video.paused && !s.env.video.muted,
    `paused=${s.env.video.paused} muted=${s.env.video.muted}`);
  s.session("active", { action: "pause", busy_message: "Leyendo lo que sigue..." });
  s.run(200);
  s.session("active", { busy_message: "Leyendo lo que sigue..." });
  s.run(600);
  const pausedByApp = s.env.video.paused;
  s.pickDubbed();
  s.session("idle");
  s.run(800);
  check("a_video_the_app_had_paused_plays_on_when_our_dub_is_left",
    pausedByApp && !s.env.video.paused && !s.env.video.muted,
    `app paused=${pausedByApp} paused=${s.env.video.paused} muted=${s.env.video.muted}`);
})();

(function leavingOurDubWhileTheViewerHasTheVideoPaused() {
  const s = dubbing(75);
  s.node("data-action", "play_pause").click(); // the viewer's own pause
  s.run(600);
  s.pickDubbed();
  s.session("idle");
  s.run(800);
  check("a_video_the_viewer_paused_stays_paused_when_our_dub_is_left", s.env.video.paused && !s.env.video.muted,
    `paused=${s.env.video.paused} muted=${s.env.video.muted}`);
})();

(function leavingOurDubAfterTheViewerPlayedOverTheAppsPause() {
  const s = dubbing(75);
  s.session("active", { action: "pause" });
  s.run(200);
  s.session("active");
  s.run(400);
  const play = s.node("data-action", "play_pause");
  play.click(); // the viewer plays on over the app's pause...
  s.run(600);
  play.click(); // ...and then pauses: this pause is theirs
  s.run(600);
  s.pickDubbed();
  s.session("idle");
  s.run(800);
  check("a_pause_of_the_viewers_after_the_apps_stays_when_our_dub_is_left", s.env.video.paused,
    `paused=${s.env.video.paused}`);
})();

// A video with captions written by people only (no automatic ones): its language is that of the
// caption track YouTube holds as the audio's own.
(function languageOfAVideoWithoutAutomaticCaptions() {
  const written = () => [caption("de", false), caption("en", false)];
  const english = open({ audio: AUDIO.single(), captions: written(), ownCaption: 1 });
  english.run(3000);
  check("a_video_without_automatic_captions_is_in_the_language_of_its_audios_own_captions",
    english.payload().video_lang === "en" && english.wish() === "ours",
    `${english.payload().video_lang}/${english.payload().audio_wish}`);
  const untold = open({ audio: AUDIO.single(), captions: written() });
  untold.run(8000);
  check("a_video_whose_language_nothing_tells_is_left_as_it_is",
    !untold.payload().video_lang && untold.wish() === "original",
    `${untold.payload().video_lang}/${untold.payload().audio_wish}`);
  const dubbed = open({ audio: AUDIO.englishWithFrench(), captions: written(), ownCaption: 0 });
  dubbed.run(3000);
  check("the_original_audio_track_still_tells_the_language_first",
    dubbed.payload().video_lang === "en", dubbed.payload().video_lang);
})();

// The page is loaded again while the app is already dubbing this video: the app holds nothing and
// sends no play, so a video the pill stopped for our dub goes on by itself.
(function pageLoadedAgainWhileTheAppDubs() {
  const english = () => ({ audio: AUDIO.single(), captions: [caption("en", true)] });
  const s = open(english(), { session: "active", at: 0 });
  s.run(5000);
  check("a_page_loaded_again_while_the_app_dubs_plays_on_with_our_voices",
    s.wish() === "ours" && !s.env.video.paused && !s.env.video.muted,
    `${s.payload().audio_wish} paused=${s.env.video.paused} muted=${s.env.video.muted}`);
  const still = open(english(), { session: "active", at: 40, paused: true });
  still.run(5000);
  check("a_page_loaded_again_with_the_video_paused_stays_paused",
    still.wish() === "ours" && still.env.video.paused && !still.env.video.muted,
    `${still.payload().audio_wish} paused=${still.env.video.paused} muted=${still.env.video.muted}`);
  // The usual start: the app holds the video while it prepares, and its own play starts it.
  const usual = open(english(), { at: 0 });
  usual.run(1000);
  usual.session("preparing", { hold_paused_at: 0, busy_message: "Preparando..." });
  usual.run(1000);
  usual.session("active");
  usual.run(400);
  check("a_video_the_app_held_waits_for_the_apps_own_play", usual.env.video.paused && !usual.env.video.muted,
    `paused=${usual.env.video.paused} muted=${usual.env.video.muted}`);
  usual.session("active", { action: "play" });
  usual.run(200);
  check("the_apps_play_starts_the_video_it_held", !usual.env.video.paused);
})();

// Between the last thing the app says while it prepares and its word that the dub is on, the pill
// keeps what it showed: no blink back to "nothing going on".
(function noBlinkBetweenPreparingAndDubbing() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  s.run(3000);
  s.audioButton("ours").click();
  s.session("preparing", { hold_paused_at: 75, busy_message: "Preparando la voz..." });
  s.run(9000);
  const shown = () => `${s.env.hud().getAttribute("data-state")}/${s.node("data-role", "status").textContent}`;
  const before = shown();
  s.session("preparing", { action: "play" }); // the app starts the video; its "active" comes a moment later
  s.run(200);
  s.session("preparing");
  s.run(200);
  check("the_pill_keeps_its_message_until_the_app_says_the_dub_is_on",
    before === "busy/Preparando la voz..." && shown() === before, `${before} -> ${shown()}`);
  s.session("active");
  s.run(400);
  check("the_pill_shows_our_voice_once_the_dub_is_on", shown() === "running/Nuestra voz", shown());
  s.audioButton("original").click();
  s.session("idle");
  s.run(600);
  check("the_kept_message_is_gone_once_our_dub_is_left", s.env.hud().getAttribute("data-state") === "idle", shown());
})();

// The video's own sound during our dub is silenced by muting its tab, when the app says so.
(function theTabIsMutedWhileOurDubReplacesTheVideosSound() {
  const mutes = (s) => s.env.sent.filter((m) => m && m.type === "traductor_tab_mute").map((m) => m.muted);
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  s.run(3000);
  check("the_pill_tells_the_app_its_tab_can_be_muted", s.payload().mutes_tab === true, s.payload().mutes_tab);
  check("a_tab_with_nothing_of_ours_is_asked_to_sound", mutes(s).join() === "false", mutes(s).join());
  s.audioButton("ours").click();
  s.session("preparing", { hold_paused_at: 75, busy_message: "Preparando...", mute_original: true });
  s.run(600);
  s.session("active", { mute_original: true });
  s.run(3000);
  check("the_tab_is_muted_once_while_our_dub_is_on", mutes(s).join() === "false,true", mutes(s).join());
  s.pickDubbed();
  s.session("idle");
  s.run(800);
  check("the_tab_sounds_again_when_our_dub_is_left", mutes(s).join() === "false,true,false", mutes(s).join());

  const listening = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  listening.run(1000);
  listening.audioButton("ours").click();
  listening.session("active"); // the app listens to the tab's sound: it must keep sounding
  listening.run(3000);
  check("the_tab_is_left_sounding_when_the_app_listens_to_it", !mutes(listening).includes(true), mutes(listening).join());

  const gone = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  gone.run(1000);
  gone.audioButton("ours").click();
  gone.session("active", { mute_original: true });
  gone.run(2000);
  gone.env.state.failing = true; // the app is closed in the middle of the dub
  gone.run(9000);
  check("the_tab_sounds_again_when_the_app_is_gone", mutes(gone).slice(-1)[0] === false, mutes(gone).join());

  const other = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { reply: { owner: false } });
  other.session("active", { owner: false, mute_original: true });
  other.run(3000);
  check("a_tab_the_app_does_not_follow_is_never_muted", !mutes(other).includes(true), mutes(other).join());
})();

// The build version, always in sight on the pill.
(function thePillShowsTheVersion() {
  const shown = (s) => {
    const node = s.node("data-role", "version");
    return node ? node.textContent : "(none)";
  };
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { reply: { app_version: "26.1220.1345" } });
  s.run(1000);
  check("the_pill_shows_the_version_of_the_app", shown(s) === "v: 26.1220.1345", shown(s));
  const off = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { offline: true });
  off.run(4000);
  check("the_pill_shows_its_own_version_without_the_app", shown(off) === "v: 26.1220.1200", shown(off));
})();

// Where our voice comes out: the outputs the app offers, chosen from the pill.
(function theOutputIsChosenOnThePill() {
  const OUTPUTS = [
    { id: "g432", name: "Altavoces (G432 Gaming Headset)" },
    { id: "tv", name: "Beyond TV (High Definition Audio Device)" }
  ];
  const items = (s, attr) => {
    const found = [];
    s.env.walk(s.env.doc.body, (n) => {
      if (n.getAttribute && n.getAttribute(attr) !== null) found.push(n);
    });
    return found;
  };
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { reply: { outputs: OUTPUTS, output_id: "g432" } });
  s.run(1000);
  const chip = s.node("data-action", "toggle_outputs");
  check("the_pill_has_an_output_chip", chip && !chip.disabled && chip.textContent === "Salida ▾", chip && chip.textContent);
  check("the_output_chip_says_which_output_is_in_use",
    chip && chip.title === "El sonido sale por: Altavoces (G432 Gaming Headset)", chip && chip.title);
  chip.click();
  const listed = items(s, "data-output-id");
  check("the_menu_lists_every_output_and_marks_the_one_in_use",
    listed.map((n) => n.textContent).join("|") === "Altavoces (G432 Gaming Headset)✓|Beyond TV (High Definition Audio Device)",
    listed.map((n) => n.textContent).join("|"));
  check("the_output_menu_shows_no_voices", items(s, "data-voice-id").length === 0, items(s, "data-voice-id").length);
  const wishBefore = s.wish();
  const before = s.env.sent.length;
  listed[1].click();
  const told = s.env.sent.slice(before).map((m) => m.payload).find((p) => p && p.output_select);
  check("choosing_an_output_tells_the_app", told && told.output_select === "tv" && told.event === "output_select", JSON.stringify(told || {}));
  check("choosing_an_output_leaves_what_is_heard_as_it_was", told && told.audio_wish === wishBefore && s.wish() === wishBefore,
    `${wishBefore} -> ${s.wish()}`);
  s.run(600);
  check("an_output_is_asked_for_once", s.payload().output_select === "", s.payload().output_select);

  s.node("data-action", "toggle_voices").click();
  check("the_voice_menu_still_lists_voices_only",
    items(s, "data-voice-id").length > 0 && items(s, "data-output-id").length === 0,
    `${items(s, "data-voice-id").length} voices, ${items(s, "data-output-id").length} outputs`);

  const none = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  none.run(1000);
  const off = none.node("data-action", "toggle_outputs");
  check("the_output_chip_is_off_while_the_app_offers_no_output", off && off.disabled === true, off && off.disabled);
})();

// YouTube's subtitles: at the bottom, in the middle, in a calm lilac.
(function youtubesSubtitlesAreCentredAndLilac() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(600);
  const style = s.env.doc.getElementById("traductor-yt-hud-style");
  const css = style ? String(style.textContent).replace(/\s+/g, " ") : "";
  const rule = (selector) => {
    const at = css.indexOf(selector);
    return at < 0 ? "" : css.slice(at, css.indexOf("}", at));
  };
  const box = rule(".html5-video-player .caption-window");
  check("youtubes_subtitles_sit_at_the_bottom_in_the_middle",
    box.includes("left: 50% !important") && box.includes("transform: translateX(-50%) !important") &&
      box.includes("bottom: 2% !important") && box.includes("top: auto !important") && box.includes("text-align: center !important"),
    box || "(no rule)");
  const text = rule(".html5-video-player .ytp-caption-segment");
  check("youtubes_subtitles_are_lilac", text.includes("color: #C4B5FD !important"), text || "(no rule)");
  // Only while the notice is on show: on the next stream it stays in the page, put out, beside a working chat.
  const noChat = rule('ytd-live-chat-frame:has(> ytd-message-renderer:not([hidden]):not([style*="display: none"]))');
  check("the_box_of_a_stream_without_chat_is_hidden", noChat.includes("display: none !important"), noChat || "(no rule)");
})();

// The audio track is never changed in the middle of a seek. Probed on the real player: its
// <video> is emptied in the middle of the seek, which then never ends for the player (its clock
// stays put while the video plays on, and it stops loading some twenty seconds later) or is lost.
(function theTrackWaitsForASeekInFlight() {
  const fireOnVideo = (s, evt) => {
    for (const fn of [...(s.env.video._listeners[evt] || [])]) fn({ type: evt, target: s.env.video });
  };
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  const before = s.player.selected.length;
  s.env.video.seeking = true;
  s.audioButton("original").click();
  s.run(600);
  check("a_track_is_not_changed_while_a_seek_is_in_flight",
    s.player.selected.length === before && s.player.currentId() === SPANISH, JSON.stringify(s.player.selected));
  s.env.video.seeking = false;
  fireOnVideo(s, "seeked");
  check("the_track_changes_as_soon_as_the_seek_has_ended",
    s.player.selected.length === before + 1 && last(s.player.selected) === ENGLISH && s.player.currentId() === ENGLISH,
    JSON.stringify(s.player.selected));
  fireOnVideo(s, "seeked");
  s.run(1200);
  check("a_track_that_waited_for_a_seek_is_changed_once", s.player.selected.length === before + 1,
    JSON.stringify(s.player.selected));

  // A track the viewer picks in YouTube's own menu while ours waits is theirs: it stands.
  const menu = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  menu.run(1000);
  menu.env.video.seeking = true;
  menu.audioButton("original").click();
  menu.run(300);
  menu.player.choose("fr-FR.3");
  menu.run(300);
  menu.env.video.seeking = false;
  fireOnVideo(menu, "seeked");
  menu.run(1200);
  check("a_track_the_viewer_picks_during_the_wait_is_kept",
    menu.player.currentId() === "fr-FR.3" && menu.player.selected.length === 0,
    `current=${menu.player.currentId()} selected=${JSON.stringify(menu.player.selected)}`);

  // A seek that never ends does not keep the track from changing for ever.
  const stuck = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  stuck.run(1000);
  stuck.env.video.seeking = true;
  stuck.audioButton("original").click();
  stuck.run(800);
  const early = stuck.player.selected.length;
  stuck.run(3000);
  check("a_seek_that_never_ends_is_not_waited_for_ever",
    early === 0 && last(stuck.player.selected) === ENGLISH && stuck.player.currentId() === ENGLISH,
    `early=${early} selected=${JSON.stringify(stuck.player.selected)}`);
})();

// The tab tells whether its window is the one in use (two windows may each play a video).
(function thePillSaysWhetherItsWindowIsInUse() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(600);
  check("a_tab_tells_its_window_is_in_use", s.payload().focused === true, JSON.stringify(s.payload().focused));
  s.env.doc.hasFocus = () => false;
  s.run(600);
  check("a_tab_tells_its_window_is_not_in_use", s.payload().focused === false, JSON.stringify(s.payload().focused));
})();

// A tab the browser would not mute is asked again, now and then, until it is muted.
(function aRefusedTabMuteIsAskedAgain() {
  const asked = (s) => s.env.sent.filter((m) => m && m.type === "traductor_tab_mute" && m.muted === true).length;
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  s.run(1000);
  s.env.state.refuseTabMute = true;
  s.audioButton("ours").click();
  s.session("active", { mute_original: true });
  s.run(7000);
  check("a_refused_tab_mute_is_told_to_the_app", s.payload().mutes_tab === false, s.payload().mutes_tab);
  check("a_refused_tab_mute_is_asked_again_now_and_then", asked(s) >= 2 && asked(s) <= 5, asked(s));
  s.env.state.refuseTabMute = false;
  s.run(3000);
  const once = asked(s);
  check("a_tab_muted_at_last_is_told_to_the_app", s.payload().mutes_tab === true, s.payload().mutes_tab);
  s.run(5000);
  check("a_tab_muted_at_last_is_not_asked_again", asked(s) === once, asked(s) + " after " + once);
})();

// The pill always says what is heard, also once our voice has been stopped.
(function thePillSaysWhatIsHeardOnceOurVoiceIsStopped() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 75 });
  const said = () => s.node("data-role", "status").textContent;
  s.run(1000);
  s.audioButton("ours").click();
  s.session("active", { mute_original: true });
  s.run(1000);
  s.node("data-action", "stop").click();
  s.session("idle");
  s.run(1000);
  check("the_pill_says_original_once_our_voice_is_stopped", said() === "Original", said());
  s.pickDubbed();
  s.run(1500);
  check("the_pill_says_doblado_when_youtubes_track_is_heard_again", said() === "Doblado \u00b7 Espa\u00f1ol", said());
})();

// The build version: green, and a size larger than it was.
(function theVersionIsGreenAndLarger() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(600);
  const style = s.env.doc.getElementById("traductor-yt-hud-style");
  const css = style ? String(style.textContent).replace(/\s+/g, " ") : "";
  const at = css.indexOf(".tr-version {");
  const rule = at < 0 ? "" : css.slice(at, css.indexOf("}", at));
  check("the_version_is_green", rule.includes("color: #34D399;"), rule || "(no rule)");
  check("the_version_is_larger", rule.includes("font-size: 13px;") && rule.includes("font-weight: 700;"), rule || "(no rule)");
})();

// The tab tells how loud the player's own volume bar is set, for our voice to follow it.
(function theTabTellsThePlayersVolume() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.env.video.volume = 0.535; // what the element plays at: YouTube evens out loud videos
  const bar = s.env.doc.createElement("div");
  bar.className = "ytp-volume-panel";
  bar.setAttribute("aria-valuenow", "60");
  s.env.doc.body.appendChild(bar);
  s.run(600);
  check("the_tab_tells_the_volume_the_bar_shows", s.payload().volume === 0.6, JSON.stringify(s.payload().volume));
  bar.setAttribute("aria-valuenow", "25");
  s.run(600);
  check("the_tab_tells_a_volume_just_changed", s.payload().volume === 0.25, JSON.stringify(s.payload().volume));
  s.env.video.muted = true;
  s.run(600);
  check("a_muted_player_is_told_as_no_volume", s.payload().volume === 0, JSON.stringify(s.payload().volume));

  const bare = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  bare.env.video.volume = 0.8;
  bare.run(600);
  check("without_the_bar_the_videos_own_volume_is_told", bare.payload().volume === 0.8, JSON.stringify(bare.payload().volume));
})();

// The pill has a volume bar of its own: it sets the player's volume and shows it.
(function thePillHasAVolumeBar() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const bar = s.env.doc.createElement("div");
  bar.className = "ytp-volume-panel";
  bar.setAttribute("aria-valuenow", "60");
  s.env.doc.body.appendChild(bar);
  s.run(600);
  const slider = s.node("data-role", "volume");
  const shape = slider
    ? [slider.tag, slider.getAttribute("type"), slider.getAttribute("min"), slider.getAttribute("max")].join(" ")
    : "no bar";
  check("the_pill_has_a_volume_bar", shape === "input range 0 100", shape);
  if (!slider) return;
  check("the_pills_volume_bar_shows_the_players_volume", slider.value === "60" && slider.title === "Volumen: 60 %",
    `${slider.value} / ${slider.title}`);

  // The viewer drags it.
  slider.value = "25";
  slider.fire("input");
  check("moving_the_pills_volume_bar_sets_the_players_volume", last(s.player.volumeCalls) === 25,
    JSON.stringify(s.player.volumeCalls));
  s.run(200); // the player's own bar still says 60
  check("our_voice_follows_the_pills_volume_bar_at_once", s.payload().volume === 0.25, JSON.stringify(s.payload().volume));
  check("the_pills_volume_bar_stays_where_it_was_put", slider.value === "25" && slider.title === "Volumen: 25 %",
    `${slider.value} / ${slider.title}`);
  bar.setAttribute("aria-valuenow", "25"); // the player has taken it
  s.run(3000);
  check("the_volume_asked_for_stays_once_the_player_has_it", slider.value === "25" && s.payload().volume === 0.25,
    `${slider.value} / ${s.payload().volume}`);

  // The viewer moves the player's own bar: the pill's follows.
  bar.setAttribute("aria-valuenow", "80");
  s.run(600);
  check("the_pills_volume_bar_follows_the_players", slider.value === "80" && slider.title === "Volumen: 80 %",
    `${slider.value} / ${slider.title}`);

  // A muted player shows no volume; moving the pill's bar gives its sound back.
  s.env.video.muted = true;
  s.player.muted = true;
  s.run(600);
  check("a_muted_player_shows_no_volume_on_the_pill", slider.value === "0", slider.value);
  slider.value = "40";
  slider.fire("input");
  check("moving_the_bar_of_a_muted_player_gives_its_sound_back", s.player.muted === false && last(s.player.volumeCalls) === 40,
    `${s.player.muted} / ${JSON.stringify(s.player.volumeCalls)}`);

  // Keys pressed on the bar are the bar's: the player's shortcuts (arrows seek) do not get them.
  const key = slider.fire("keydown", { key: "ArrowLeft" });
  check("keys_pressed_on_the_volume_bar_do_not_reach_the_player", key._stop === true, String(key._stop));
})();

// The video's speed, right after `Subtítulos`: an arrow down, the speed, an arrow up.
(function thePillHasTheVideosSpeed() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40 });
  s.run(600);
  const slower = s.node("data-action", "slower");
  const faster = s.node("data-action", "faster");
  const now = s.node("data-role", "speed-now");
  if (!slower || !faster || !now) {
    check("the_speed_is_right_after_the_subtitles", false, "no such control");
    return;
  }
  const group = s.node("data-role", "speed");
  const parts = s.env.hud().children;
  check("the_speed_is_right_after_the_subtitles",
    parts[parts.indexOf(group) - 1] === s.node("data-action", "toggle_cc") &&
      group.children[0] === slower && group.children[1] === now && group.children[2] === faster,
    group.children.map((n) => n.getAttribute("data-action") || n.getAttribute("data-role")).join(","));
  const told = () => `${now.textContent} | ${slower.title} ${Boolean(slower.disabled)} | ${faster.title} ${Boolean(faster.disabled)}`;
  check("the_speed_starts_at_the_videos_own", told() === "1.00x | Más lento: 0.75x false | Más rápido: 1.25x false", told());
  check("each_arrow_is_drawn_and_has_a_name",
    [slower, faster].every((b) => b.children.some((n) => n.tag === "svg")) &&
      slower.getAttribute("aria-label") === "Más lento" && faster.getAttribute("aria-label") === "Más rápido",
    `${slower.getAttribute("aria-label")} / ${faster.getAttribute("aria-label")}`);

  const seen = [];
  for (let i = 0; i < 6; i += 1) {
    faster.click();
    seen.push(now.textContent);
  }
  check("faster_goes_up_by_a_quarter_until_twice",
    seen.join(" ") === "1.25x 1.50x 1.75x 2.00x 2.00x 2.00x" && JSON.stringify(s.player.speedCalls) === "[1.25,1.5,1.75,2]",
    `${seen.join(" ")} / ${JSON.stringify(s.player.speedCalls)}`);
  check("at_twice_only_slower_is_left", faster.disabled === true && !slower.disabled, told());

  seen.length = 0;
  s.player.speedCalls.length = 0;
  for (let i = 0; i < 9; i += 1) {
    slower.click();
    seen.push(now.textContent);
  }
  check("slower_goes_down_by_a_quarter_until_a_quarter",
    seen.join(" ") === "1.75x 1.50x 1.25x 1.00x 0.75x 0.50x 0.25x 0.25x 0.25x" &&
      JSON.stringify(s.player.speedCalls) === "[1.75,1.5,1.25,1,0.75,0.5,0.25]",
    `${seen.join(" ")} / ${JSON.stringify(s.player.speedCalls)}`);
  check("at_a_quarter_only_faster_is_left", slower.disabled === true && !faster.disabled, told());

  // YouTube's own menu moves the video: the pill shows it at once, and goes on from there.
  s.player.playAt(1.5);
  check("the_speed_set_in_youtubes_menu_shows_at_once", now.textContent === "1.50x", told());
  check("the_app_is_told_a_new_speed_at_once", s.payload().playbackRate === 1.5, JSON.stringify(s.payload().playbackRate));
  s.player.playAt(1.1);
  faster.click();
  const up = now.textContent;
  s.player.playAt(1.1);
  slower.click();
  check("a_speed_between_two_steps_goes_to_the_next_one_that_way", up === "1.25x" && now.textContent === "1.00x",
    `${up} ${now.textContent}`);
  s.player.playAt(3);
  const beyond = told();
  slower.click();
  check("a_speed_beyond_twice_is_shown_and_comes_back_to_twice",
    beyond.startsWith("3.00x") && /true$/.test(beyond) && now.textContent === "2.00x", `${beyond} -> ${now.textContent}`);

  // Two clicks on the number take the video back to its own speed; at that speed they do nothing.
  s.player.playAt(1.75);
  s.player.speedCalls.length = 0;
  let reachedThePlayer = 0;
  s.env.player.addEventListener("dblclick", () => { reachedThePlayer += 1; });
  now.fire("dblclick");
  check("two_clicks_on_the_number_bring_the_video_back_to_its_own_speed",
    JSON.stringify(s.player.speedCalls) === "[1]" && now.textContent === "1.00x" && s.env.video.playbackRate === 1 && reachedThePlayer === 0,
    `${JSON.stringify(s.player.speedCalls)} ${now.textContent} ${reachedThePlayer}`);
  now.fire("dblclick");
  check("at_its_own_speed_two_clicks_on_the_number_do_nothing", s.player.speedCalls.length === 1, JSON.stringify(s.player.speedCalls));
  const atOwn = now.title;
  s.player.playAt(0.5);
  check("the_number_says_what_two_clicks_do", atOwn === "Velocidad del video" && now.title === "Velocidad del video. Doble clic: volver a 1.00x",
    `${atOwn} | ${now.title}`);

  // It is the viewer's: nothing else moves it.
  s.player.speedCalls.length = 0;
  s.run(4000);
  check("the_speed_only_changes_when_it_is_asked_to", s.player.speedCalls.length === 0, JSON.stringify(s.player.speedCalls));

  // Within reach while our voice is prepared, and with the app off.
  const busy = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40, session: "preparing", reply: { busy_message: "Leyendo el comienzo..." } });
  busy.run(600);
  busy.node("data-action", "faster").click();
  const off = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40, offline: true });
  off.run(3000);
  off.node("data-action", "slower").click();
  check("the_speed_is_within_reach_while_our_voice_is_prepared_and_without_the_app",
    JSON.stringify(busy.player.speedCalls) === "[1.25]" && JSON.stringify(off.player.speedCalls) === "[0.75]",
    `${JSON.stringify(busy.player.speedCalls)} / ${JSON.stringify(off.player.speedCalls)}`);
})();

// Several online voices sound the same when Microsoft's service is not answering: one voice of this
// computer stands in for them all. The pill says whose voice is heard.
(function anotherVoiceStandsIn() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40 });
  s.run(3000);
  s.audioButton("ours").click();
  s.session("active");
  s.run(600);
  const chip = s.node("data-action", "toggle_voices");
  const line = () => String(s.node("data-role", "status").textContent);
  const note = () => {
    const menu = s.env.doc.getElementById("traductor-yt-voice-menu");
    let hit = null;
    if (menu) s.env.walk(menu, (n) => { if (n.getAttribute("data-role") === "voice-backup") hit = n; });
    return hit && hit.style.display !== "none" ? String(hit.textContent) : "";
  };
  chip.click();
  check("a_voice_that_speaks_itself_is_said_as_always",
    line() === "Nuestra voz" && chip.title === "Elegir la voz" && chip.className === "tr-chip tr-voice" && note() === "",
    `${line()} | ${chip.title} | ${chip.className} | ${note()}`);
  s.session("active", { voice_backup: "David", outputs: [{ id: "g432", name: "G432" }], output_id: "g432" });
  s.run(600);
  check("the_pill_says_whose_voice_stands_in",
    line() === "Nuestra voz · David" && chip.textContent === "Jorge ▾" && /tr-backup/.test(chip.className) &&
      chip.title === "Jorge no responde por internet: habla David",
    `${line()} | ${chip.textContent} | ${chip.className} | ${chip.title}`);
  check("the_list_of_voices_says_why_they_sound_the_same", note() === "Las voces online no responden:\nhabla David", note() || "(nothing)");
  const css = String((s.env.doc.getElementById("traductor-yt-hud-style") || {}).textContent || "");
  check("the_lists_are_written_in_the_pills_own_letters",
    /\.tr-menu-item \{[^}]*font-family: inherit;/.test(css) && /\.tr-menu-note \{[^}]*white-space: pre-line;/.test(css), "(no such rule)");
  s.node("data-action", "toggle_outputs").click();
  const inOutputs = note();
  s.session("active");
  s.run(600);
  chip.click();
  check("the_note_goes_with_the_list_of_outputs_and_when_the_voice_is_back",
    inOutputs === "" && note() === "" && line() === "Nuestra voz" && chip.className === "tr-chip tr-voice",
    `${inOutputs} | ${note()} | ${line()} | ${chip.className}`);
})();

// Two quick clicks go two steps, though the player has not taken the first one yet; and a speed
// it does not take (a live stream at its end) is not kept on show.
(function aSpeedThePlayerHasNotTaken() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH, deafToSpeed: true }, { at: 40 });
  s.run(600);
  const faster = s.node("data-action", "faster");
  const now = s.node("data-role", "speed-now");
  if (!faster || !now) {
    check("two_quick_clicks_go_two_steps", false, "no such control");
    check("a_speed_the_player_did_not_take_is_not_kept_on_show", false, "no such control");
    return;
  }
  faster.click();
  faster.click();
  check("two_quick_clicks_go_two_steps", now.textContent === "1.50x" && JSON.stringify(s.player.speedCalls) === "[1.25,1.5]",
    `${now.textContent} ${JSON.stringify(s.player.speedCalls)}`);
  s.run(3000);
  check("a_speed_the_player_did_not_take_is_not_kept_on_show", now.textContent === "1.00x", now.textContent);
})();

// A click on the pill does not take the keyboard from the player: space pauses, it does not press again.
(function theKeyboardStaysWithThePlayer() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40 });
  s.run(600);
  const button = s.node("data-action", "faster") || s.node("data-action", "toggle_cc");
  const slider = s.node("data-role", "volume");
  check("a_click_on_the_pill_leaves_the_keyboard_to_the_player",
    button.fire("mousedown").defaultPrevented === true && slider.fire("mousedown").defaultPrevented === false,
    `button=${button.fire("mousedown").defaultPrevented} bar=${slider.fire("mousedown").defaultPrevented}`);
})();

// Windows itself silenced (its speaker muted, or its volume at nothing): the pill's bar showed a
// volume nobody could hear. It says so, and gives the sound back.
(function windowsItselfSilenced() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const bar = s.env.doc.createElement("div");
  bar.className = "ytp-volume-panel";
  bar.setAttribute("aria-valuenow", "70");
  s.env.doc.body.appendChild(bar);
  s.run(600);
  const slider = s.node("data-role", "volume");
  const label = s.node("data-role", "volume-label");
  check("the_pills_volume_bar_has_a_name", Boolean(slider && label), "no bar or no name beside it");
  if (!slider || !label) return;
  const named = () => `${label.textContent} [${label.className}] ${slider.value} "${slider.title}"`;
  const marked = () => /\btr-muted\b/.test(String(label.className));
  const asked = () => s.env.sent.map((m) => (m && m.payload && m.payload.output_sound_on) || "").filter(Boolean);
  check("a_windows_that_sounds_shows_the_players_volume",
    slider.value === "70" && label.textContent === "Vol" && !marked(), named());

  s.session("idle", { output_silenced: true });
  s.run(600);
  check("a_silenced_windows_shows_no_volume_on_the_pill", slider.value === "0", named());
  check("a_silenced_windows_is_named_on_the_pill",
    label.textContent === "Mudo" && marked() && /Windows/.test(slider.title) && /Windows/.test(label.title), named());
  check("a_silenced_windows_leaves_the_players_own_volume_alone",
    s.player.volumeCalls.length === 0 && s.payload().volume === 0.7 && asked().length === 0,
    `${JSON.stringify(s.player.volumeCalls)} / ${s.payload().volume} / ${JSON.stringify(asked())}`);

  // The viewer drags the bar: Windows gets its sound back, and the player the volume asked for.
  slider.value = "40";
  slider.fire("input");
  check("moving_the_bar_of_a_silenced_windows_asks_for_its_sound_back",
    JSON.stringify(asked()) === '["40"]' && last(s.player.volumeCalls) === 40,
    `${JSON.stringify(asked())} / ${JSON.stringify(s.player.volumeCalls)}`);
  slider.value = "45";
  slider.fire("input"); // still dragging
  bar.setAttribute("aria-valuenow", "45");
  check("the_sound_is_asked_back_once_while_the_bar_is_dragged", asked().length === 1, JSON.stringify(asked()));
  s.run(400); // the app has not read Windows again yet
  check("the_bar_stays_where_it_was_put_while_windows_gets_its_sound_back",
    slider.value === "45" && label.textContent === "Vol" && !marked(), named());
  s.session("idle", { output_silenced: false });
  s.run(3000);
  check("once_windows_sounds_the_bar_shows_the_players_volume_again",
    slider.value === "45" && label.textContent === "Vol" && !marked() && slider.title === "Volumen: 45 %", named());

  // Silenced again: a click on the word gives the sound back too, at the player's volume.
  s.session("idle", { output_silenced: true });
  s.run(600);
  label.click();
  check("a_click_on_the_mute_mark_asks_for_the_sound_back", JSON.stringify(asked()) === '["40","45"]', JSON.stringify(asked()));
  s.session("idle", { output_silenced: false });
  s.run(3000);
  label.click();
  check("a_click_on_the_name_of_a_bar_that_sounds_asks_nothing", asked().length === 2, JSON.stringify(asked()));

  // The app is off: what it last said of Windows is not shown as if it were known.
  s.session("idle", { output_silenced: true });
  s.run(600);
  s.env.state.failing = true;
  s.run(6000);
  check("a_silenced_windows_is_not_shown_when_the_app_is_off", label.textContent === "Vol" && !marked(), named());
})();

// A page with more than one player (a preview, the miniplayer): the bar read is the followed video's.
(function theVolumeIsReadFromTheFollowedVideosPlayer() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const other = s.env.doc.createElement("div"); // another player's bar, first in the page
  other.className = "ytp-volume-panel";
  other.setAttribute("aria-valuenow", "90");
  s.env.doc.body.children.unshift(other);
  other.parentElement = s.env.doc.body;
  s.env.player.className = "html5-video-player";
  const own = s.env.doc.createElement("div");
  own.className = "ytp-volume-panel";
  own.setAttribute("aria-valuenow", "40");
  s.env.player.appendChild(own);
  s.run(600);
  check("the_volume_is_read_from_the_followed_videos_own_player", s.payload().volume === 0.4, JSON.stringify(s.payload().volume));
})();

// A player that does not take the volume asked for: the pill's bar says what the player plays at.
(function aVolumeThePlayerDoesNotTakeIsNotShown() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const bar = s.env.doc.createElement("div");
  bar.className = "ytp-volume-panel";
  bar.setAttribute("aria-valuenow", "60");
  s.env.doc.body.appendChild(bar);
  s.run(600);
  const slider = s.node("data-role", "volume");
  if (!slider) {
    check("a_volume_the_player_did_not_take_is_not_kept_on_show", false, "no bar");
    return;
  }
  slider.value = "10";
  slider.fire("input");
  s.run(3000); // the player's bar never moved
  check("a_volume_the_player_did_not_take_is_not_kept_on_show", slider.value === "60" && s.payload().volume === 0.6,
    `${slider.value} / ${s.payload().volume}`);
})();

// --- A dubbed track in any language --------------------------------------------------------

// The viewer picks another language in YouTube's own menu: that is "Doblado" too, and "Original"
// takes the video back to its own audio.
(function anyDubbedTrackPickedInYoutubesMenuIsDoblado() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  const said = () => (s.node("data-role", "status") || {}).textContent;
  const asked = s.player.selected.length;
  s.player.choose(FRENCH); // the viewer, in YouTube's own menu
  s.run(1000);
  check("another_language_picked_in_youtubes_menu_is_doblado",
    s.wish() === "youtube" && s.payload().wish_by === "hand" && isActive(s.audioButton("youtube")) &&
      !isActive(s.audioButton("original")),
    `${s.payload().audio_wish}/${s.payload().wish_by}`);
  check("the_pill_names_the_dubbed_track_that_is_heard", said() === "Doblado \u00b7 Franc\u00e9s (FR)", said());
  check("the_app_is_told_which_dubbed_track_is_heard", s.payload().audio_track_name === "Franc\u00e9s (FR)",
    s.payload().audio_track_name);
  check("a_language_picked_in_youtubes_menu_is_never_fought",
    s.player.selected.length === asked && s.player.currentId() === FRENCH, JSON.stringify(s.player.selected));
  s.audioButton("original").click();
  s.run(600);
  check("original_takes_the_video_back_from_a_language_picked_in_youtubes_menu",
    s.wish() === "original" && last(s.player.selected) === ENGLISH && s.player.currentId() === ENGLISH &&
      isActive(s.audioButton("original")),
    `${s.payload().audio_wish} ${JSON.stringify(s.player.selected)}`);

  // The same from a video left as it is: nothing in Spanish, the viewer picks French.
  const plain = open({ audio: AUDIO.englishWithFrench() }, { offline: true });
  plain.run(3000);
  plain.player.choose(FRENCH);
  plain.run(1000);
  check("a_dubbed_track_picked_on_a_video_left_as_it_is_is_doblado",
    plain.wish() === "youtube" && isActive(plain.audioButton("youtube")), plain.payload().audio_wish);
  plain.audioButton("original").click();
  plain.run(600);
  check("original_is_within_reach_after_a_dubbed_track_was_picked",
    plain.wish() === "original" && plain.player.currentId() === ENGLISH, `${plain.payload().audio_wish} ${plain.player.currentId()}`);
})();

// What plays is what the pill says, however it came to play: a video that starts on a dubbed track
// nobody asked for here (YouTube keeps the viewer's last pick and starts the next videos with it)
// is "Doblado" from the start, not only when the pill sees the track change.
(function thePillSaysTheTrackThatPlays() {
  const EN_DUB = "en-US.7";
  const ES_OWN = "es-419.2";
  const said = (s) => (s.node("data-role", "status") || {}).textContent;
  const state = (s) => `${s.payload().audio_wish}/${s.payload().wish_by} "${said(s)}" plays ${s.player.currentId()} asked ${JSON.stringify(s.player.selected)}`;

  // A video in Spanish that YouTube starts on its English track.
  const s = open({ audio: AUDIO.spanishWithEnglish(), currentAudio: EN_DUB });
  s.run(4000);
  check("a_video_that_starts_on_a_dubbed_track_is_doblado",
    s.wish() === "youtube" && isActive(s.audioButton("youtube")) && !isActive(s.audioButton("original")) &&
      said(s) === "Doblado \u00b7 English",
    state(s));
  check("a_dubbed_track_the_video_starts_on_is_left_playing",
    s.player.selected.length === 0 && s.player.currentId() === EN_DUB, state(s));
  check("the_app_is_told_the_dubbed_track_the_video_started_on",
    s.payload().wish_by === "hand" && s.payload().audio_track_name === "Ingl\u00e9s (US)",
    `${s.payload().wish_by} / ${s.payload().audio_track_name}`);
  s.run(9000);
  check("a_video_that_started_dubbed_stays_doblado",
    s.wish() === "youtube" && s.player.selected.length === 0 && s.player.currentId() === EN_DUB, state(s));
  s.audioButton("original").click();
  s.run(600);
  check("original_takes_back_a_video_that_started_dubbed",
    s.wish() === "original" && s.player.currentId() === ES_OWN && isActive(s.audioButton("original")) && said(s) === "Original",
    state(s));
  s.run(9000);
  check("a_video_taken_back_to_its_own_audio_stays_original",
    s.wish() === "original" && s.player.currentId() === ES_OWN, state(s));

  // The viewer picks the track in YouTube's own menu as the video opens, before the pill has
  // had its first look at the player.
  const early = open({ audio: AUDIO.spanishWithEnglish() });
  early.run(200);
  early.player.choose(EN_DUB);
  early.run(4000);
  check("a_track_picked_in_youtubes_menu_as_the_video_opens_is_doblado",
    early.wish() === "youtube" && isActive(early.audioButton("youtube")) && said(early) === "Doblado \u00b7 English",
    state(early));

  // The next video, opened in the same tab, starts dubbed too.
  const next = open({ audio: AUDIO.single() });
  next.run(4000);
  next.navigate("nextVideo01", { audio: AUDIO.spanishWithEnglish(), currentAudio: EN_DUB });
  next.run(5000);
  check("the_next_video_that_starts_on_a_dubbed_track_is_doblado",
    next.wish() === "youtube" && isActive(next.audioButton("youtube")) && next.player.selected.length === 0,
    state(next));

  // A video left as it is (nothing in the viewer's language) that starts on its dubbed track.
  const plain = open({ audio: AUDIO.englishWithFrench(), currentAudio: FRENCH }, { offline: true });
  plain.run(4000);
  check("a_video_left_as_it_is_that_starts_dubbed_is_doblado",
    plain.wish() === "youtube" && said(plain) !== "Original" && plain.player.selected.length === 0, state(plain));

  // The rule still holds: with a track in the viewer's language, that one is played, whatever
  // track YouTube started the video on.
  const ruled = open({ audio: AUDIO.englishWithSpanish(), currentAudio: FRENCH });
  ruled.run(2000);
  check("the_rule_still_plays_the_viewers_language_on_a_video_started_on_another_dubbed_track",
    ruled.wish() === "youtube" && ruled.payload().wish_by === "auto" && ruled.player.currentId() === SPANISH &&
      said(ruled) === "Doblado \u00b7 Espa\u00f1ol",
    state(ruled));

  // A video on its own audio says Original and nothing is asked of the player.
  const own = open({ audio: AUDIO.spanishWithEnglish() });
  own.run(9000);
  check("a_video_on_its_own_audio_stays_original",
    own.wish() === "original" && own.payload().wish_by === "auto" && own.player.selected.length === 0 &&
      isActive(own.audioButton("original")),
    state(own));
})();

// "Doblado" lists the dubbed tracks the video brings, the viewer's language first.
(function dobladoListsTheDubbedTracks() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(1000);
  const said = () => (s.node("data-role", "status") || {}).textContent;
  const button = s.audioButton("youtube");
  check("doblado_shows_it_opens_a_list_when_the_video_brings_several_tracks", button.textContent === "Doblado \u25be", button.textContent);
  const asked = s.player.selected.length;
  button.click();
  const entries = s.listed("data-track-id");
  check("the_list_names_every_dubbed_track_and_marks_the_one_heard",
    entries.map((n) => n.textContent).join("|") === "Espa\u00f1ol (US)\u2713|Franc\u00e9s (FR)",
    entries.map((n) => n.textContent).join("|"));
  check("opening_the_list_changes_nothing_that_is_heard",
    s.player.selected.length === asked && s.player.currentId() === SPANISH, JSON.stringify(s.player.selected));
  const french = entries.find((n) => n.getAttribute("data-track-id") === FRENCH);
  if (!french) {
    for (const name of ["a_track_chosen_in_the_list_is_played", "the_pill_names_the_track_chosen_in_the_list",
      "the_list_closes_once_a_track_is_chosen", "a_track_chosen_in_the_list_stays"]) {
      check(name, false, "no French entry in the list");
    }
    return;
  }
  french.click();
  s.run(600);
  check("a_track_chosen_in_the_list_is_played",
    last(s.player.selected) === FRENCH && s.player.currentId() === FRENCH && s.wish() === "youtube" &&
      s.payload().wish_by === "hand",
    `${JSON.stringify(s.player.selected)} ${s.payload().audio_wish}`);
  check("the_pill_names_the_track_chosen_in_the_list", said() === "Doblado \u00b7 Franc\u00e9s (FR)", said());
  const menu = s.env.doc.getElementById("traductor-yt-voice-menu");
  check("the_list_closes_once_a_track_is_chosen", menu && menu.style.display === "none", menu && menu.style.display);
  s.run(6000);
  check("a_track_chosen_in_the_list_stays", s.player.currentId() === FRENCH && s.wish() === "youtube", s.player.currentId());
})();

// One dubbed track only: the button plays it at once, whatever its language.
(function oneDubbedTrackIsPlayedFromTheButton() {
  const s = open({ audio: AUDIO.englishWithFrench() }, { offline: true });
  s.run(3000);
  const button = s.audioButton("youtube");
  check("doblado_is_offered_for_a_track_in_another_language", button && !button.disabled && button.textContent === "Doblado",
    button && `${button.textContent} disabled=${button.disabled}`);
  button.click();
  s.run(600);
  check("the_only_dubbed_track_is_played_from_the_button",
    last(s.player.selected) === FRENCH && s.wish() === "youtube" && s.listed("data-track-id").length === 0,
    `${JSON.stringify(s.player.selected)} ${s.payload().audio_wish}`);
})();

// --- How the video is laid out: cinema mode, normal, full screen -------------------------------

// YouTube's page and the two buttons of its player that change the layout. `theater` is how the
// page is found; `deaf` a size button that changes nothing.
function withLayout(s, options) {
  const opts = options || {};
  const doc = s.env.doc;
  const page = doc.createElement("ytd-watch-flexy");
  if (opts.theater) page.setAttribute("theater", "");
  doc.body.appendChild(page);
  const layout = { page, sizeClicks: 0, fullClicks: 0 };
  const size = doc.createElement("button");
  size.className = "ytp-size-button";
  size.addEventListener("click", () => {
    layout.sizeClicks += 1;
    if (opts.deaf) return;
    if (page.getAttribute("theater") === null) page.setAttribute("theater", "");
    else page.removeAttribute("theater");
  });
  s.env.player.appendChild(size);
  const full = doc.createElement("button");
  full.className = "ytp-fullscreen-button";
  full.addEventListener("click", () => {
    layout.fullClicks += 1;
    doc.fullscreenElement = doc.fullscreenElement ? null : s.env.player;
    s.env.fireDocument("fullscreenchange");
  });
  s.env.player.appendChild(full);
  layout.size = size;
  layout.wide = () => page.getAttribute("theater") !== null;
  layout.shown = () =>
    ["theater", "normal", "full"].filter((v) => isActive(s.node("data-view", v))).join(",");
  return layout;
}

// Every video opens in cinema mode.
(function everyVideoOpensInCinemaMode() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const layout = withLayout(s, { theater: false });
  s.run(600);
  check("a_video_opens_in_cinema_mode", layout.wide() && layout.sizeClicks === 1, `wide=${layout.wide()} clicks=${layout.sizeClicks}`);
  check("the_view_switch_marks_cinema_mode", layout.shown() === "theater", layout.shown());
  layout.size.click(); // the viewer, with YouTube's own button
  s.run(8000);
  check("a_layout_the_viewer_goes_back_to_is_not_fought", !layout.wide() && layout.sizeClicks === 2,
    `wide=${layout.wide()} clicks=${layout.sizeClicks}`);
  check("the_view_switch_follows_youtubes_own_button", layout.shown() === "normal", layout.shown());
  s.navigate("def45678901", { audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(600);
  check("the_next_video_opens_in_cinema_mode_again", layout.wide() && layout.sizeClicks === 3,
    `wide=${layout.wide()} clicks=${layout.sizeClicks}`);

  const already = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const wide = withLayout(already, { theater: true });
  already.run(8000);
  check("a_page_already_in_cinema_mode_is_left_alone", wide.wide() && wide.sizeClicks === 0, `clicks=${wide.sizeClicks}`);

  const stuck = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const deaf = withLayout(stuck, { deaf: true });
  stuck.run(30000);
  check("a_page_that_does_not_take_cinema_mode_is_not_asked_for_ever", deaf.sizeClicks >= 1 && deaf.sizeClicks <= 3,
    `clicks=${deaf.sizeClicks}`);

  const big = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const onFull = withLayout(big, { theater: false });
  big.env.doc.fullscreenElement = big.env.player;
  big.run(8000);
  check("a_video_that_opens_on_a_full_screen_is_left_there", onFull.sizeClicks === 0 && onFull.fullClicks === 0,
    `size=${onFull.sizeClicks} full=${onFull.fullClicks}`);
})();

// The pill's switch: Cine | Normal | Completa, at the left of the restart button.
(function theViewSwitch() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  const layout = withLayout(s, { theater: true });
  s.run(600);
  const button = (view) => s.node("data-view", view);
  const names = ["theater", "normal", "full"].map((v) => (button(v) ? button(v).textContent : "?")).join("|");
  check("the_view_switch_reads_cine_normal_completa", names === "Cine|Normal|Completa", names);
  const row = s.env.hud().children;
  const restart = s.node("data-action", "restart");
  const seg = button("theater") ? button("theater").parentElement : null;
  check("the_view_switch_is_at_the_left_of_the_restart_button",
    Boolean(seg) && row.indexOf(seg) >= 0 && row.indexOf(seg) === row.indexOf(restart) - 1,
    `switch at ${row.indexOf(seg)}, restart at ${row.indexOf(restart)}`);
  if (!button("normal")) {
    for (const name of ["normal_puts_the_page_back_to_its_normal_player", "cine_puts_the_page_in_cinema_mode",
      "completa_puts_the_player_on_the_full_screen", "on_the_full_screen_the_switch_marks_completa",
      "normal_leaves_the_full_screen_for_the_normal_player", "the_view_switch_does_not_change_what_is_heard"]) {
      check(name, false, "no view switch");
    }
    return;
  }
  const wishBefore = s.wish();
  button("normal").click();
  s.run(400);
  check("normal_puts_the_page_back_to_its_normal_player", !layout.wide() && layout.shown() === "normal",
    `wide=${layout.wide()} shown=${layout.shown()}`);
  button("theater").click();
  s.run(400);
  check("cine_puts_the_page_in_cinema_mode", layout.wide() && layout.shown() === "theater", `wide=${layout.wide()} shown=${layout.shown()}`);
  button("full").click();
  s.run(400);
  check("completa_puts_the_player_on_the_full_screen",
    s.env.doc.fullscreenElement === s.env.player && layout.fullClicks === 1, `full clicks=${layout.fullClicks}`);
  check("on_the_full_screen_the_switch_marks_completa", layout.shown() === "full", layout.shown());
  button("normal").click();
  s.run(600);
  check("normal_leaves_the_full_screen_for_the_normal_player",
    !s.env.doc.fullscreenElement && !layout.wide() && layout.shown() === "normal",
    `full=${Boolean(s.env.doc.fullscreenElement)} wide=${layout.wide()} shown=${layout.shown()}`);
  check("the_view_switch_does_not_change_what_is_heard", s.wish() === wishBefore, `${wishBefore} -> ${s.payload().audio_wish}`);

  const bare = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }); // a page with no such layout
  bare.run(600);
  check("the_view_switch_is_off_where_there_is_no_layout_to_change",
    ["theater", "normal", "full"].every((v) => bare.node("data-view", v) && bare.node("data-view", v).disabled));
})();

// What is heard is said in colour, beside the version.
(function theStatusIsSaidInColour() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(600);
  const style = s.env.doc.getElementById("traductor-yt-hud-style");
  const css = style ? String(style.textContent) : "";
  const rule = (/\.tr-status-text \{([^}]*)\}/.exec(css) || [])[1] || "";
  check("what_is_heard_is_said_in_colour", rule.includes("color: #C4B5FD;") && rule.includes("font-weight: 700;"), rule || "(no rule)");
})();

// --- Where the pill sits ----------------------------------------------------------------------

const THEATER = { left: 0, top: 56, width: 1854, height: 1043 }; // the player right under YouTube's top bar
const PILL = { width: 1100, height: 32 };

// A page whose player and pill have a size, as in the browser. Options: windowWidth, topBar, platform.
function seated(playerBox, options) {
  const opts = options || {};
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { reply: opts.reply, platform: opts.platform, storage: opts.storage });
  s.env.doc.documentElement.clientWidth = opts.windowWidth || 1854;
  s.env.player._rect = playerBox;
  if (opts.topBar) {
    const bar = s.env.doc.createElement("div");
    bar.id = "masthead-container";
    bar._rect = { left: 0, top: 0, width: opts.windowWidth || 1854, height: 56 };
    s.env.doc.body.appendChild(bar);
  }
  s.run(400); // the pill is built
  s.env.hud()._rect = Object.assign({ left: 0, top: 0 }, PILL);
  s.run(400);
  return s;
}

// Where the pill is: what holds it, then its left and top.
function seat(s) {
  const hud = s.env.hud();
  const holder = hud.parentElement === s.env.doc.body ? "page" : hud.parentElement === s.env.player ? "player" : "?";
  return `${holder} ${hud.style.position} ${hud.style.left} ${hud.style.top}`;
}

// Half of the pill above the player's top edge and half inside, in the middle of the player.
(function thePillSitsAcrossThePlayersTopEdge() {
  const s = seated(THEATER);
  check("the_pill_sits_across_the_players_top_edge_in_the_middle", seat(s) === "page absolute 377px 40px", seat(s));
  check("nothing_pins_the_pill_to_the_players_right_side", !s.env.hud().style.right, String(s.env.hud().style.right));
  const beside = seated({ left: 16, top: 68, width: 1300, height: 731 }); // the player beside the list of videos
  check("the_pill_is_centred_on_the_player_not_on_the_window", seat(beside) === "page absolute 116px 52px", seat(beside));
})();

// The window is made wider: the pill is in the middle again at once, not at the next tick.
(function thePillStaysInTheMiddleOfAWiderWindow() {
  const s = seated(THEATER);
  s.env.doc.documentElement.clientWidth = 2400;
  s.env.player._rect = { left: 0, top: 56, width: 2400, height: 1350 };
  s.env.fireWindow("resize");
  check("the_pill_stays_in_the_middle_when_the_window_is_made_wider", seat(s) === "page absolute 650px 40px", seat(s));
})();

// A player narrower than the pill: the pill keeps its first buttons inside the window.
(function aNarrowPlayerKeepsThePillInTheWindow() {
  const s = seated({ left: 16, top: 68, width: 640, height: 360 }, { windowWidth: 1280 });
  check("a_pill_wider_than_its_player_stays_inside_the_window", seat(s) === "page absolute 4px 52px", seat(s));
  check("the_pill_is_never_wider_than_the_window", s.env.hud().style.maxWidth === "1272px", String(s.env.hud().style.maxWidth));
})();

// The pill fits its player: beside the list of videos the player is narrower than the window, and
// a pill as wide as in cinema mode ran past its sides. It first drops the names of its groups
// (`Audio`, `Vol`), then is made smaller as a whole, and never too small to read.
(function thePillFitsItsPlayer() {
  // As wide as the pill's content is: whole, without the names of its groups, without its version
  // either, and without what YouTube's own player has buttons for.
  const sized = (s, full, compact, tight = 1200, bare = 850) => {
    const widths = { full, compact, "compact tight": tight, "compact tight bare": bare };
    Object.defineProperty(s.env.hud(), "scrollWidth", {
      configurable: true,
      get() {
        return widths[this.getAttribute("data-fit")];
      }
    });
    s.run(400);
    return s;
  };
  const fit = (s) => {
    const hud = s.env.hud();
    return `${hud.getAttribute("data-fit")} ${hud.style.transform || "full-size"} max ${hud.style.maxWidth}`;
  };
  const BESIDE_THE_LIST = { left: 24, top: 80, width: 1260, height: 709 };

  const roomy = sized(seated(THEATER), 1390, 1300);
  check("a_pill_that_fits_its_player_is_left_as_it_is", fit(roomy) === "full full-size max 1846px", fit(roomy));

  const snug = sized(seated({ left: 24, top: 80, width: 1320, height: 743 }, { windowWidth: 1536 }), 1390, 1300);
  check("a_pill_wider_than_its_player_drops_the_names_of_its_groups_first",
    fit(snug) === "compact full-size max 1528px", fit(snug));

  const narrow = sized(seated(BESIDE_THE_LIST, { windowWidth: 1536 }), 1390, 1300);
  check("a_pill_still_wider_than_its_player_is_made_smaller_to_fit_it",
    fit(narrow).startsWith("compact scale(0.963)") && narrow.env.hud().style.transformOrigin === "0 0",
    `${fit(narrow)} origin ${narrow.env.hud().style.transformOrigin}`);
  check("a_pill_made_smaller_is_not_cut_short_at_the_window", narrow.env.hud().style.maxWidth === "1587px",
    String(narrow.env.hud().style.maxWidth));

  // The player is made wide again (cinema mode): the pill takes its full size back.
  narrow.env.player._rect = { left: 0, top: 56, width: 1536, height: 864 };
  narrow.env.fireWindow("resize");
  check("the_pill_takes_its_full_size_back_on_a_wide_player", fit(narrow) === "full full-size max 1528px", fit(narrow));
  // A little more room than the short pill needs, not enough for the full one: it stays short.
  narrow.env.player._rect = { left: 24, top: 80, width: 1380, height: 776 };
  narrow.env.fireWindow("resize");
  narrow.env.player._rect = { left: 24, top: 80, width: 1320, height: 743 };
  narrow.env.fireWindow("resize");
  narrow.env.player._rect = { left: 24, top: 80, width: 1380, height: 776 };
  narrow.env.fireWindow("resize");
  check("the_pill_does_not_take_its_names_back_where_they_would_not_fit", fit(narrow) === "compact full-size max 1528px", fit(narrow));

  // A pixel or two too wide is not worth a pill made smaller (its letters lose their edge).
  const almost = sized(seated({ left: 24, top: 80, width: 1305, height: 734 }, { windowWidth: 1536 }), 1390, 1300);
  check("a_pill_a_few_pixels_too_wide_is_not_made_smaller", fit(almost) === "compact full-size max 1528px", fit(almost));

  const tiny = sized(seated({ left: 16, top: 68, width: 640, height: 360 }, { windowWidth: 1280 }), 1390, 1300);
  check("a_pill_with_nothing_left_to_go_without_is_made_smaller_still",
    fit(tiny).startsWith("compact tight bare scale(0.743)"), fit(tiny));
  tiny.env.player._rect = { left: 16, top: 68, width: 400, height: 225 };
  tiny.env.fireWindow("resize");
  check("the_pill_is_never_made_too_small_to_use", fit(tiny).startsWith("compact tight bare scale(0.55)"), fit(tiny));

  // Beside the list of videos in a window that is not wide: 1300px made as small as it may be are
  // 975. It is the version that goes, not the end of the pill.
  const half = sized(seated({ left: 24, top: 80, width: 960, height: 540 }, { windowWidth: 1400 }), 1390, 1300);
  check("a_pill_that_would_be_too_small_to_read_goes_without_its_version",
    fit(half).startsWith("compact tight scale(0.793)"), fit(half));
  half.env.player._rect = { left: 24, top: 80, width: 700, height: 394 };
  half.env.fireWindow("resize");
  check("a_pill_with_less_room_still_goes_without_what_youtube_has_buttons_for",
    fit(half).startsWith("compact tight bare scale(0.814)"), fit(half));
  half.env.player._rect = { left: 24, top: 80, width: 1260, height: 709 };
  half.env.fireWindow("resize");
  check("a_pill_takes_back_what_it_went_without", fit(half).startsWith("compact scale(0.963)"), fit(half));
  // What it goes without got wider since it was measured (a longer version): it is measured again.
  const longer = sized(seated({ left: 24, top: 80, width: 960, height: 540 }, { windowWidth: 1400 }), 1390, 1300);
  longer.env.player._rect = { left: 24, top: 80, width: 1260, height: 709 };
  longer.env.fireWindow("resize");
  longer.env.player._rect = { left: 24, top: 80, width: 960, height: 540 };
  sized(longer, 1490, 1400, 1200, 850);
  longer.env.fireWindow("resize");
  check("a_pill_whose_contents_changed_is_measured_again",
    fit(longer).startsWith("compact tight scale(0.793)"), fit(longer));
  half.env.player._rect = { left: 0, top: 56, width: 1400, height: 788 };
  half.env.fireWindow("resize");
  const settled = fit(half);
  half.env.fireWindow("resize");
  check("a_pill_with_room_again_is_whole", settled === "full full-size max 1392px" && fit(half) === settled, `${settled} | ${fit(half)}`);

  const style = roomy.env.doc.getElementById("traductor-yt-hud-style");
  const css = style ? String(style.textContent) : "";
  check("the_names_dropped_are_the_groups_names_never_the_mute_mark",
    /\[data-fit~="compact"\] \.tr-label:not\(\.tr-muted\) \{\s*display: none;/.test(css), "(no such rule)");
  check("what_goes_next_is_the_version_then_youtubes_own_buttons",
    /\[data-fit~="tight"\] \.tr-version \{\s*display: none;/.test(css) &&
    /\[data-fit~="bare"\] \[data-role="view"\],\s*#traductor-yt-speed-hud\[data-fit~="bare"\] \[data-role="speed"\],\s*#traductor-yt-speed-hud\[data-fit~="bare"\] \[data-action="toggle_cc"\] \{\s*display: none;/.test(css),
    "(no such rule)");
  const view = roomy.node("data-role", "view");
  check("the_group_that_lays_the_video_out_can_go_as_a_whole",
    Boolean(view) && view.children.length === 3 && view.children.every((n) => n.getAttribute("data-action") === "set_view"),
    view ? String(view.children.length) : "no group");
  check("the_status_is_in_line_with_the_buttons_whatever_its_font",
    /\.tr-status-text \{[^}]*text-box: trim-both cap alphabetic;[^}]*padding: 4px 0;/.test(css), "(no such rule)");
  const again = roomy.node("data-action", "restart");
  check("the_button_that_starts_again_has_its_arrow_drawn_and_not_written",
    Boolean(again) && again.children.some((n) => n.tag === "svg") && !String(again.textContent).trim(), again ? String(again.textContent) : "no button");
  check("the_whole_pill_is_written_in_one_font", /#traductor-yt-speed-hud button \{\s*font-family: inherit;/.test(css), "(no such rule)");
  check("the_status_has_room_for_the_longest_thing_the_app_says",
    /\.tr-status \{[^}]*min-width: 166px;[^}]*max-width: 166px;/.test(css) && /\.tr-spinner \{[^}]*display: none;/.test(css),
    "(no such rule)");
})();

// The page is scrolled: the pill goes up with its player and passes behind YouTube's top bar.
(function aScrolledPlayerTakesThePillBehindTheTopBar() {
  const s = seated(THEATER, { topBar: true });
  const under = () => /\btr-under\b/.test(String(s.env.hud().className));
  check("at_rest_the_pill_shows_over_youtubes_top_bar", !under(), s.env.hud().className);
  s.env.win.scrollY = 300;
  s.env.player._rect = { left: 0, top: -244, width: 1854, height: 1043 };
  s.env.fireWindow("scroll");
  check("a_scrolled_pill_keeps_its_place_on_the_player", seat(s) === "page absolute 377px 40px", seat(s));
  check("a_scrolled_pill_passes_behind_youtubes_top_bar", under(), s.env.hud().className);
})();

// A full screen has nothing above the player: the pill goes inside, at the top, in the middle.
(function onAFullScreenThePillGoesInside() {
  const s = seated(THEATER);
  s.env.doc.fullscreenElement = s.env.player;
  s.env.player._rect = { left: 0, top: 0, width: 1920, height: 1080 };
  s.env.fireDocument("fullscreenchange");
  check("on_a_full_screen_the_pill_goes_inside_the_player_at_the_top", seat(s) === "player absolute 410px 12px", seat(s));
  s.env.doc.fullscreenElement = null;
  s.env.player._rect = THEATER;
  s.env.fireDocument("fullscreenchange");
  check("leaving_the_full_screen_puts_the_pill_back_across_the_edge", seat(s) === "page absolute 377px 40px", seat(s));
})();

// On a Mac the system's menu bar comes down over a full screen, and a pill at the very top is behind it.
(function onAMacsFullScreenThePillLeavesRoomForTheMenuBar() {
  const s = seated(THEATER, { platform: "MacIntel" });
  check("on_a_mac_the_pill_sits_across_the_edge_as_on_windows", seat(s) === "page absolute 377px 40px", seat(s));
  s.env.doc.fullscreenElement = s.env.player;
  s.env.player._rect = { left: 0, top: 0, width: 1920, height: 1080 };
  s.env.fireDocument("fullscreenchange");
  check("on_a_macs_full_screen_the_pill_clears_the_menu_bar", seat(s) === "player absolute 410px 48px", seat(s));
})();

// A button at the version's right puts the pill away: a small square with a headset on it stays at
// the player's top right corner, and brings the pill back when it is clicked.
(function thePillIsPutAwayInACorner() {
  const SMALL_KEY = "traductor_pill_small";
  const SQUARE = { width: 30, height: 30 };
  const sized = (s) => {
    s.env.hud().getBoundingClientRect = function () {
      return Object.assign({ left: 0, top: 0 }, this.getAttribute("data-size") === "small" ? SQUARE : PILL);
    };
    s.run(400);
    return s;
  };
  const size = (s) => s.env.hud().getAttribute("data-size");
  const press = (s, action) => {
    const button = s.node("data-action", action);
    if (button) button.click();
  };

  const s = sized(seated(THEATER, {
    reply: { outputs: [{ id: "tv", name: "TV" }, { id: "g432", name: "G432" }], output_id: "tv" }
  }));
  const parts = s.env.hud().children;
  const at = parts.findIndex((n) => n.getAttribute("data-role") === "version");
  const next = at >= 0 ? parts[at + 1] : null;
  check("the_button_that_puts_the_pill_away_is_right_after_the_version",
    Boolean(next) && next.getAttribute("data-action") === "shrink", next ? String(next.getAttribute("data-action")) : "nothing");
  check("the_button_that_puts_the_pill_away_is_called_minimizar",
    Boolean(next) && next.title === "Minimizar" && next.getAttribute("aria-label") === "Minimizar", next ? next.title : "nothing");
  check("the_minimizar_button_has_its_dash_drawn_and_not_written",
    Boolean(next) && next.children.some((n) => n.tag === "svg") && !String(next.textContent).trim(), next ? String(next.textContent) : "nothing");
  check("the_pill_starts_whole", size(s) === "full" && seat(s) === "page absolute 377px 40px", `${size(s)} ${seat(s)}`);

  press(s, "toggle_outputs");
  press(s, "shrink");
  check("the_pill_put_away_sits_at_the_players_top_right_corner",
    size(s) === "small" && seat(s) === "page absolute 1820px 41px", `${size(s)} ${seat(s)}`);
  const menu = s.env.doc.getElementById("traductor-yt-voice-menu");
  check("the_pill_put_away_takes_its_open_list_with_it", Boolean(menu) && menu.style.display === "none",
    menu ? String(menu.style.display) : "no list");
  s.run(2000);
  check("the_pill_put_away_stays_so", size(s) === "small" && seat(s) === "page absolute 1820px 41px", `${size(s)} ${seat(s)}`);

  const square = s.node("data-action", "expand");
  const drawing = square ? square.children.find((n) => n.tag === "svg") : null;
  check("the_square_has_a_headset_on_it_and_says_what_it_does",
    Boolean(drawing) && drawing.children.length > 0 && /Abrir/.test(String(square.title)), square ? square.title : "no square");
  const css = String((s.env.doc.getElementById("traductor-yt-hud-style") || {}).textContent || "");
  check("the_square_shows_nothing_but_the_headset",
    /\[data-size="small"\] > \*:not\(\.tr-open\) \{\s*display: none !important;/.test(css), "(no such rule)");
  check("the_headset_is_not_shown_on_the_whole_pill", /#traductor-yt-speed-hud \.tr-open \{[^}]*display: none;/.test(css), "(no such rule)");

  check("a_pill_cut_short_keeps_the_button_that_puts_it_away",
    /\[data-action="shrink"\] \{[^}]*position: sticky;[^}]*right: 0;/.test(css), "(no such rule)");
  // The gap between any two parts is 5px; with these, 11px: what a line between two groups takes.
  check("the_version_stands_apart_from_the_status_and_from_minimizar",
    /\.tr-version \{[^}]*margin: 0 6px;[^}]*text-box: trim-both cap alphabetic;/.test(css) && /\[data-fit~="compact"\] \.tr-version \{\s*margin: 0 3px;/.test(css), "(no such rule)");

  // On a full screen it goes inside, and on a Mac under the menu bar, as the pill does.
  s.env.doc.fullscreenElement = s.env.player;
  s.env.player._rect = { left: 0, top: 0, width: 1920, height: 1080 };
  s.env.fireDocument("fullscreenchange");
  check("on_a_full_screen_the_square_is_inside_at_the_top_right", seat(s) === "player absolute 1886px 12px", seat(s));
  s.env.doc.fullscreenElement = null;
  s.env.player._rect = THEATER;
  s.env.fireDocument("fullscreenchange");

  press(s, "expand");
  check("the_square_brings_the_pill_back_where_it_was",
    size(s) === "full" && seat(s) === "page absolute 377px 40px", `${size(s)} ${seat(s)}`);
  check("the_pill_brought_back_is_remembered", s.env.storage[SMALL_KEY] === "0", String(s.env.storage[SMALL_KEY]));

  press(s, "shrink");
  const kept = s.env.storage[SMALL_KEY];
  const again = sized(seated(THEATER, { storage: { [SMALL_KEY]: "1" } }));
  check("a_pill_put_away_is_still_away_on_the_next_video",
    kept === "1" && size(again) === "small" && seat(again) === "page absolute 1820px 41px", `kept=${kept} ${size(again)} ${seat(again)}`);

  // Beside the list of videos the pill is made smaller to fit: the square never is.
  const narrow = seated({ left: 24, top: 80, width: 640, height: 360 }, { windowWidth: 1280 });
  Object.defineProperty(narrow.env.hud(), "scrollWidth", {
    configurable: true,
    get() {
      return this.getAttribute("data-size") === "small" ? 28 : this.getAttribute("data-fit") === "full" ? 1390 : 1300;
    }
  });
  sized(narrow);
  const before = narrow.env.hud().style.transform;
  press(narrow, "shrink");
  const away = `${narrow.env.hud().style.transform || "full-size"} ${seat(narrow)}`;
  press(narrow, "expand");
  check("the_square_is_never_made_smaller_and_the_pill_keeps_its_fit",
    before === "scale(0.55)" && away === "full-size page absolute 630px 65px" && narrow.env.hud().style.transform === before,
    `${before} | ${away} | ${narrow.env.hud().style.transform}`);
})();

// A list opens right under the chip it belongs to, wherever the pill is.
(function aListOpensUnderItsChip() {
  const s = seated(THEATER, {
    reply: { outputs: [{ id: "tv", name: "TV" }, { id: "g432", name: "G432" }], output_id: "tv" }
  });
  s.env.hud()._rect = Object.assign({ left: 377, top: 40 }, PILL);
  const chip = s.node("data-action", "toggle_outputs");
  chip._rect = { left: 1010, top: 46, width: 62, height: 20 };
  chip.click();
  const menu = s.env.doc.getElementById("traductor-yt-voice-menu");
  const where = menu ? `${menu.parentElement === s.env.doc.body ? "page" : "?"} ${menu.style.left} ${menu.style.top}` : "no list";
  check("a_list_opens_right_under_its_chip", where === "page 1010px 76px", where);
})();

// --- What the three sounds are called ----------------------------------------------------------

// "Original" is the video as it was uploaded, "Doblado" a track YouTube brings in the viewer's
// language, "Nuestra voz" our own dub.
(function theSoundsAreCalledOriginalDobladoNuestraVoz() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH });
  s.run(600);
  const said = () => (s.node("data-role", "status") || {}).textContent;
  const names = ["original", "youtube", "ours"].map((a) => s.audioButton(a).textContent).join("|");
  check("the_audio_buttons_are_named", names === "Original|Doblado \u25be|Nuestra voz", names);
  check("the_pill_says_doblado_while_youtubes_track_is_heard", said() === "Doblado · Español", said());
  check("the_dubbed_button_says_which_track_it_is",
    /pista doblada/.test(String(s.audioButton("youtube").title)), s.audioButton("youtube").title);
  s.audioButton("original").click();
  s.run(600);
  check("the_pill_says_original_for_the_videos_own_sound", said() === "Original", said());
})();

// --- The work sign over the video ---------------------------------------------------------------
// While our voice is prepared the video stands still. A turning ring in the middle of it says
// that the app is working; it carries no words (what is being done is on the pill's line).
(function theWorkSign() {
  const WORK = "traductor-yt-work";
  const sign = (s) => s.env.doc.getElementById(WORK);
  const shown = (s) => Boolean(sign(s)) && /\btr-on\b/.test(String(sign(s).className));
  const ring = (s) => {
    let hit = null;
    if (sign(s)) {
      s.env.walk(sign(s), (n) => {
        if (!hit && n.getAttribute && n.getAttribute("data-role") === "work-ring") hit = n;
      });
    }
    return hit;
  };
  const words = (s) => (sign(s) ? String(sign(s).textContent) : "");
  const pill = (s) => String((s.node("data-role", "status") || {}).textContent);

  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40 });
  s.run(3000);
  check("the_work_sign_is_not_shown_when_nothing_is_prepared", !shown(s));

  s.audioButton("ours").click();
  check("the_work_sign_shows_at_once_when_our_voice_is_asked_for", shown(s), `shown=${shown(s)}`);
  check("the_work_sign_is_inside_the_player", Boolean(sign(s)) && sign(s).parentElement === s.env.player,
    sign(s) && sign(s).parentElement && sign(s).parentElement.id);
  check("the_work_sign_has_a_turning_ring", Boolean(ring(s)));
  const first = sign(s);
  // YouTube's own spinner and its play and pause mark sit in the same place: while our ring is
  // on they are not drawn, or two rings would turn one inside the other.
  const alone = () => s.env.player.getAttribute("data-traductor-work");
  const whileOn = alone();

  const steps = ["Descargando el audio...", "Leyendo el comienzo...", "Preparando la voz..."];
  const seen = steps.map((step) => {
    s.session("preparing", { hold_paused_at: 40, busy_message: step });
    s.run(600);
    return { shown: shown(s), words: words(s), pill: pill(s) };
  });
  check("the_work_sign_stays_through_every_step", seen.every((x) => x.shown), JSON.stringify(seen));
  check("the_work_sign_has_no_words", seen.every((x) => x.words === ""), JSON.stringify(seen.map((x) => x.words)));
  check("the_pill_says_each_step_the_app_is_at", seen.map((x) => x.pill).join("|") === steps.join("|"),
    seen.map((x) => x.pill).join("|"));

  s.session("active", { action: "play" });
  s.run(200);
  s.session("active");
  s.env.video.paused = false;
  s.run(1000);
  check("the_work_sign_goes_once_our_voice_is_on", !shown(s) && pill(s) === "Nuestra voz", `shown=${shown(s)} ${pill(s)}`);
  check("the_work_sign_is_built_once", sign(s) === first);
  const css0 = String((s.env.doc.getElementById("traductor-yt-hud-style") || {}).textContent || "");
  const hidden = (/\[data-traductor-work="on"\] \.ytp-spinner[^{]*\{([^}]*)\}/.exec(css0) || [])[1] || "";
  check("youtubes_own_spinner_is_not_drawn_under_the_work_sign",
    whileOn === "on" && alone() === "off" && /\.ytp-bezel/.test(css0) && hidden.includes("visibility: hidden"),
    `on=${whileOn} after=${alone()} rule=${hidden || "(none)"}`);

  // A sentence that is late: the app pauses the video and says it is reading on.
  s.env.video.paused = true;
  s.session("active", { busy_message: "Leyendo lo que sigue..." });
  s.run(600);
  check("the_work_sign_shows_while_a_late_sentence_is_waited_for",
    shown(s) && words(s) === "" && pill(s) === "Leyendo lo que sigue...", `shown=${shown(s)} "${words(s)}" ${pill(s)}`);
  s.session("active");
  s.env.video.paused = false;
  s.run(600);
  check("the_work_sign_goes_when_the_video_plays_on", !shown(s));

  // The app says it is busy while the video plays (a voice being changed): nothing covers it.
  s.session("active", { busy_message: "Cambiando a Dalia..." });
  s.run(600);
  check("the_work_sign_never_covers_a_video_that_plays", !shown(s) && pill(s) === "Cambiando a Dalia...", `shown=${shown(s)} ${pill(s)}`);

  const style = s.env.doc.getElementById("traductor-yt-hud-style");
  const css = style ? String(style.textContent) : "";
  const rule = (/#traductor-yt-work \{([^}]*)\}/.exec(css) || [])[1] || "";
  check("the_work_sign_lets_clicks_through_to_the_player", rule.includes("pointer-events: none;"), rule || "(no rule)");
  check("the_work_sign_is_a_ring_alone_with_no_plate_behind_it",
    !/background/.test(rule) && !/padding/.test(rule) && /\.tr-work-ring \{[^}]*traductor-spin/.test(css), rule || "(no rule)");

  // The app is off: there is nothing at work.
  const off = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40, offline: true, paused: true });
  off.run(3000);
  check("the_work_sign_is_not_shown_when_the_app_is_off", !shown(off));

  // Our voice given up while it was being prepared: the sign goes with it.
  const back = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH }, { at: 40 });
  back.run(3000);
  back.audioButton("ours").click();
  back.session("preparing", { hold_paused_at: 40, busy_message: "Leyendo el comienzo..." });
  back.run(600);
  const wasShown = shown(back);
  back.pickDubbed(SPANISH);
  back.session("idle");
  back.run(1000);
  check("the_work_sign_goes_when_our_voice_is_given_up", wasShown && !shown(back), `was=${wasShown} now=${shown(back)}`);
})();

// --- An advertisement plays in the same <video>: it is not the video -------------------------

(function anAdvertisementInTheMiddle() {
  const s = open({ audio: AUDIO.single(), captions: englishCaptions() }, { at: 300, session: "active" });
  s.run(4000);
  s.audioButton("ours").click();
  s.run(1000);
  const before = s.payload();
  s.player.setAd(true);
  Object.assign(s.env.video, { currentTime: 0, duration: 15 });
  s.run(600);
  s.env.video.currentTime = 5;
  s.session("active", { action: "pause" });
  s.run(600);
  const during = s.payload();
  check("in_an_advertisement_the_video_is_told_as_stopped_where_it_was",
    during.ad === true && during.paused === true && during.currentTime === 300 && during.duration === 600 &&
      during.audio_wish === "ours" && !before.ad && before.currentTime === 300,
    JSON.stringify([before.currentTime, during.ad, during.paused, during.currentTime, during.duration, during.audio_wish]));
  check("an_advertisement_is_left_to_play",
    s.env.video.paused === false && s.env.video.currentTime === 5, `paused=${s.env.video.paused} at=${s.env.video.currentTime}`);
  s.session("active", { action: "play" });
  s.run(200);
  s.player.setAd(false);
  Object.assign(s.env.video, { currentTime: 300.4, duration: 600 });
  s.session("active");
  s.run(600);
  const after = s.payload();
  check("after_the_advertisement_the_video_is_told_again",
    after.ad === false && after.paused === false && after.currentTime === 300.4, JSON.stringify([after.ad, after.paused, after.currentTime]));
})();

(function anAdvertisementBeforeTheNextVideo() {
  const s = open({ audio: AUDIO.single(), captions: englishCaptions() }, { at: 300, session: "active" });
  s.run(4000);
  s.audioButton("ours").click();
  s.run(1000);
  s.navigate("next1234567", { audio: AUDIO.single(), captions: englishCaptions() });
  s.player.setAd(true);
  Object.assign(s.env.video, { currentTime: 2, duration: 20, paused: false });
  s.session("active", { hold_paused_at: 0, busy_message: "Leyendo los subtítulos..." });
  s.run(3000);
  const during = s.payload();
  check("an_advertisement_before_the_video_is_not_taken_for_it",
    during.ad === true && during.currentTime === 0 && during.paused === true && s.env.video.paused === false,
    JSON.stringify([during.ad, during.currentTime, during.paused, s.env.video.paused]));
  s.player.setAd(false);
  Object.assign(s.env.video, { currentTime: 0.1, duration: 600 });
  s.run(400);
  check("the_video_after_it_waits_for_our_voice", s.env.video.paused === true, `paused=${s.env.video.paused}`);
})();

(function theAppStoppingTheVideoInAnAdvertisement() {
  const after = (replies) => {
    const s = open({ audio: AUDIO.single(), captions: englishCaptions() }, { at: 300, session: "active" });
    s.run(4000);
    s.audioButton("ours").click();
    s.run(1000);
    s.player.setAd(true);
    s.env.video.currentTime = 3;
    s.run(400);
    for (const reply of replies) {
      s.session("active", reply); // told once: the app does not repeat it
      s.run(200);
    }
    s.session("active");
    s.run(1000);
    const adPlays = s.env.video.paused === false && s.env.video.currentTime === 3;
    s.player.setAd(false);
    s.env.video.currentTime = 300;
    s.run(400);
    return { adPlays, paused: s.env.video.paused, at: s.env.video.currentTime };
  };
  const stopped = after([{ action: "pause", seek_to: 298 }]);
  check("a_video_the_app_stopped_in_an_advertisement_is_stopped_after_it",
    stopped.adPlays && stopped.paused === true && stopped.at === 298, JSON.stringify(stopped));
  const letGo = after([{ action: "pause" }, { action: "play" }]);
  check("one_it_let_go_meanwhile_plays_on", letGo.adPlays && letGo.paused === false, JSON.stringify(letGo));
})();

(function anAdvertisementThatFindsTheVideoHeld() {
  const s = open({ audio: AUDIO.single(), captions: englishCaptions() }, { at: 0.1 });
  s.run(4000);
  s.audioButton("ours").click();
  s.session("preparing", { hold_paused_at: 0, busy_message: "Leyendo los subtítulos..." });
  s.run(1000);
  const held = s.env.video.paused && s.env.video.muted;
  s.player.setAd(true); // it takes the place of the video we had stopped
  s.run(400);
  check("an_advertisement_that_finds_the_video_held_goes_on",
    held && s.env.video.paused === false && s.env.video.muted === false, `held=${held} paused=${s.env.video.paused} muted=${s.env.video.muted}`);
  s.env.video.pause(); // by the viewer
  s.run(1000);
  check("one_the_viewer_pauses_stays_so", s.env.video.paused === true);
  s.player.setAd(false);
  s.env.video.play();
  s.run(400);
  check("and_the_video_is_held_again_after_it", s.env.video.paused && s.env.video.muted, `paused=${s.env.video.paused} muted=${s.env.video.muted}`);
})();

(function ourVoiceAskedForInAnAdvertisement() {
  const s = open({ audio: AUDIO.single(), captions: englishCaptions(), ad: true }, { at: 8 });
  s.run(3000);
  s.audioButton("ours").click();
  s.run(40000); // two advertisements in a row
  check("our_voice_asked_for_in_an_advertisement_waits_for_the_video",
    s.payload().audio_wish === "ours" && s.payload().dub_from === 0 && s.env.video.paused === false,
    JSON.stringify([s.payload().audio_wish, s.payload().dub_from, s.env.video.paused]));
  s.player.setAd(false);
  s.env.video.currentTime = 0.2;
  s.run(200);
  check("and_nothing_of_the_video_is_heard_before_it", s.env.video.paused === true, `paused=${s.env.video.paused}`);
  s.run(3000);
  check("and_then_it_is_asked_for", s.payload().audio_wish === "ours" && s.payload().dub_direction === "en_to_es",
    JSON.stringify([s.payload().audio_wish, s.payload().dub_direction]));
})();

process.stdout.write(JSON.stringify(checks));
