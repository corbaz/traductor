// Behaviour harness for the subtitles: they are YouTube's own, shown in the viewer's language (its
// own track, or its automatic translation), and the pill's switch only turns them on and off, the
// same switch as YouTube's CC button. Loads the page-world scripts and content.js into one fake
// page. Prints a JSON list of checks: [{ name, ok, detail }].
"use strict";

const fs = require("fs");
const path = require("path");
const { makePage, CC_ID } = require(path.join(__dirname, "fake_page.js"));
const { AUDIO, SPANISH, caption, givePlayer } = require(path.join(__dirname, "fake_player.js"));

const contentSource = fs.readFileSync(process.argv[2], "utf-8");
const tracksSource = fs.readFileSync(process.argv[3], "utf-8");
const captionsSource = fs.readFileSync(process.argv[4], "utf-8");
const SUBS_KEY = "traductor_cc_enabled";

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail === undefined ? "" : detail) });
}

function open(spec, options) {
  const opts = options || {};
  const clock = { now: 1000000 };
  const env = makePage(contentSource, { clock, storage: opts.storage || {} });
  const player = givePlayer(env, spec || {});
  env.state.reply = {
    session_state: "idle",
    controlling: false,
    owner: true,
    direction: "en_to_es",
    voice_id: "v-jorge",
    voice_name: "Jorge",
    voice_gender: "Male",
    busy_message: "",
    voices: [{ id: "v-jorge", name: "Jorge", gender: "Male" }]
  };
  env.state.failing = Boolean(opts.offline);
  env.run(tracksSource, "audio_tracks.js");
  env.run(captionsSource, "captions_control.js");
  env.load();
  const s = {
    env,
    player,
    run(ms) {
      for (let left = ms; left > 0; left -= 200) {
        clock.now += 200;
        env.tick();
      }
    },
    button() {
      let hit = null;
      if (env.hud()) {
        env.walk(env.hud(), (n) => {
          if (!hit && n.getAttribute("data-action") === "toggle_cc") hit = n;
        });
      }
      return hit;
    },
    lastShown: () => player.shownCalls[player.shownCalls.length - 1] || {}
  };
  return s;
}

const isOn = (btn) => Boolean(btn) && /\bcc-on\b/.test(String(btn.className));
const englishOnly = () => [caption("en", true)];

(function spanishFromYoutubesOwnTrack() {
  const s = open({ audio: AUDIO.englishWithSpanish(), currentAudio: SPANISH, captions: [caption("en", true), caption("es", true)] });
  s.run(4000);
  check("subtitles_are_shown_in_spanish_from_youtubes_own_track",
    s.player.shownLang() === "es" && s.lastShown().languageCode === "es" && !s.lastShown().translationLanguage,
    `shown=${s.player.shownLang()} call=${JSON.stringify(s.lastShown())}`);
  check("youtubes_track_is_asked_for_once", s.player.shownCalls.length === 1, s.player.shownCalls.length);
  check("the_switch_reads_subtitulos_and_is_on",
    s.button() && s.button().textContent === "Subtítulos" && isOn(s.button()) && !s.button().disabled,
    s.button() ? `${s.button().textContent}/${s.button().className}` : "no switch");

  const written = open({ captions: [caption("es", true), caption("es", false), caption("en", true)] });
  written.run(4000);
  check("a_spanish_track_written_by_a_person_comes_before_an_automatic_one",
    written.lastShown().languageCode === "es" && written.lastShown().kind !== "asr", JSON.stringify(written.lastShown()));

  const already = open({ captions: [caption("es", false)], subsOn: true, shown: caption("es", false) });
  already.run(4000);
  check("spanish_subtitles_already_showing_are_left_alone", already.player.shownCalls.length === 0 && already.player.toggles === 0);
})();

(function whatTheAppIsTold() {
  const ticks = (s) => s.env.sent.filter((m) => m.type === "traductor_yt_sync").map((m) => m.payload);
  const last = (s) => ticks(s)[ticks(s).length - 1];
  const on = open({ captions: englishOnly() });
  on.run(3000);
  check("the_app_is_told_that_there_are_subtitles_to_read", last(on).subtitles_on === true, JSON.stringify(last(on).subtitles_on));
  const off = open({ captions: englishOnly() }, { storage: { [SUBS_KEY]: "0" } });
  off.run(3000);
  check("the_app_is_told_that_they_are_off", last(off).subtitles_on === false, JSON.stringify(last(off).subtitles_on));
  const none = open({ captions: [] });
  none.run(3000);
  check("the_app_is_told_that_there_are_none", last(none).subtitles_on === false, JSON.stringify(last(none).subtitles_on));

  const cues = [{ start_sec: 0, end_sec: 2, text: "Hola" }];
  const vid = String(last(on).url).split("v=")[1].slice(0, 11);
  on.env.win.postMessage({ type: "TRADUCTOR_CAPTIONS_CAPTURED", videoId: vid, lang: "es", translated: true, cues }, "*");
  const told = on.env.sent.filter((m) => m.type === "traductor_yt_captions").map((m) => m.payload);
  check("the_subtitles_read_reach_the_app_as_a_translation",
    told.length === 1 && told[0].lang === "es" && told[0].translated === true && told[0].cues[0].text === "Hola",
    JSON.stringify(told));

  const asked = [];
  on.env.win.addEventListener("message", (e) => {
    if (e.data && e.data.type === "TRADUCTOR_TRIGGER_CAPTIONS") asked.push(e.data);
  });
  on.env.state.reply = Object.assign({}, on.env.state.reply, { need_captions: { video_id: vid, lang: "es", shown: true } });
  on.run(1000);
  check("the_page_is_asked_for_the_subtitles_it_shows",
    asked.length === 1 && asked[0].shown === true && asked[0].lang === "es" && asked[0].videoId === vid, JSON.stringify(asked));
})();

(function translatedByYoutube() {
  const s = open({ audio: AUDIO.single(), captions: englishOnly() });
  s.run(4000);
  const call = s.lastShown();
  check("subtitles_are_translated_into_spanish_by_youtube_when_it_has_no_spanish_track",
    call.languageCode === "en" && call.translationLanguage && call.translationLanguage.languageCode === "es" &&
      s.player.shownLang() === "es",
    JSON.stringify(call));
  check("the_translation_carries_the_language_name_youtube_lists",
    call.translationLanguage && call.translationLanguage.languageName === "Español", JSON.stringify(call));

  const mixed = open({ audio: AUDIO.single(), captions: [caption("fr", false), caption("en", true)] });
  mixed.run(4000);
  check("the_translation_starts_from_the_language_the_video_is_spoken_in",
    mixed.lastShown().languageCode === "en" && mixed.player.shownLang() === "es", JSON.stringify(mixed.lastShown()));

  const fixed = open({ audio: AUDIO.single(), captions: [caption("en", true, false)] });
  fixed.run(12000);
  check("a_track_youtube_cannot_translate_is_left_as_it_is",
    fixed.player.shownCalls.length === 0 && fixed.button() && !isOn(fixed.button()), fixed.player.shownCalls.length);

  const lazy = open({ audio: AUDIO.single(), captions: englishOnly(), moduleLoaded: false });
  lazy.run(4000);
  check("subtitles_are_shown_when_youtubes_captions_were_not_loaded_yet", lazy.player.shownLang() === "es", lazy.player.shownLang());
})();

(function theSwitch() {
  const s = open({ audio: AUDIO.single(), captions: englishOnly() });
  s.run(4000);
  s.button().click();
  check("the_switch_turns_youtubes_subtitles_off",
    s.player.subsOn === false && !isOn(s.button()) && s.env.storage[SUBS_KEY] === "0",
    `on=${s.player.subsOn} class=${s.button().className} kept=${s.env.storage[SUBS_KEY]}`);
  s.run(6000);
  check("switched_off_stays_off", s.player.subsOn === false && !isOn(s.button()));
  s.button().click();
  check("the_switch_turns_them_on_again_in_spanish",
    s.player.shownLang() === "es" && isOn(s.button()) && s.env.storage[SUBS_KEY] === "1",
    `shown=${s.player.shownLang()} kept=${s.env.storage[SUBS_KEY]}`);

  const off = open({ audio: AUDIO.single(), captions: englishOnly(), subsOn: true, shown: caption("en", true) },
    { storage: { [SUBS_KEY]: "0" } });
  off.run(4000);
  check("switched_off_is_kept_for_the_next_video", off.player.subsOn === false && !isOn(off.button()), `on=${off.player.subsOn}`);
  check("switched_off_never_asks_for_a_track", off.player.shownCalls.length === 0, off.player.shownCalls.length);
})();

(function youtubesOwnButton() {
  const s = open({ audio: AUDIO.single(), captions: englishOnly() });
  s.run(6000);
  const calls = s.player.shownCalls.length;
  s.player.viewerTurnsSubtitles(false);
  s.run(3000);
  check("youtubes_own_button_turning_them_off_is_followed",
    s.player.subsOn === false && !isOn(s.button()) && s.env.storage[SUBS_KEY] === "0" && s.player.shownCalls.length === calls,
    `on=${s.player.subsOn} kept=${s.env.storage[SUBS_KEY]} calls=${s.player.shownCalls.length}/${calls}`);
  s.player.viewerTurnsSubtitles(true);
  s.run(3000);
  check("youtubes_own_button_turning_them_on_is_followed",
    isOn(s.button()) && s.env.storage[SUBS_KEY] === "1", `class=${s.button().className} kept=${s.env.storage[SUBS_KEY]}`);

  const picked = open({ audio: AUDIO.single(), captions: [caption("en", true), caption("es", true)] });
  picked.run(6000);
  const before = picked.player.shownCalls.length;
  picked.player.viewerPicksSubtitles("en");
  picked.run(6000);
  check("a_language_picked_in_youtubes_own_menu_is_not_fought",
    picked.player.shownLang() === "en" && picked.player.shownCalls.length === before,
    `shown=${picked.player.shownLang()} calls=${picked.player.shownCalls.length}/${before}`);
})();

(function youtubeAnsweringWithNothing() {
  const s = open({ audio: AUDIO.single(), captions: englishOnly() });
  s.run(4000);
  const vid = s.player.videoId;
  const nothing = (videoId, lang) => s.env.win.postMessage({ type: "TRADUCTOR_CAPTIONS_EMPTY", videoId, lang }, "*");
  nothing("other123456", "es");
  nothing(vid, "en");
  s.run(5000);
  check("an_empty_answer_about_something_else_is_let_be", s.player.reloads === 0, s.player.reloads);
  nothing(vid, "es");
  s.run(200);
  const atOnce = s.player.reloads;
  s.run(1500);
  check("subtitles_that_came_empty_are_loaded_again_in_a_moment",
    atOnce === 0 && s.player.reloads === 1 && s.player.shownLang() === "es" && s.lastShown().translationLanguage.languageCode === "es" &&
      isOn(s.button()) && s.env.storage[SUBS_KEY] !== "0",
    `${atOnce}/${s.player.reloads} shown=${s.player.shownLang()} kept=${s.env.storage[SUBS_KEY]}`);
  s.env.win.postMessage({ type: "TRADUCTOR_CAPTIONS_CAPTURED", videoId: vid, lang: "es", translated: true, cues: [{ start_sec: 0, end_sec: 1, text: "Hola" }] }, "*");
  s.run(20000);
  check("and_not_once_more_when_they_come", s.player.reloads === 1, s.player.reloads);

  // The player says "off" for a moment while it loads them: that is not the viewer's doing.
  const blink = open({ audio: AUDIO.single(), captions: englishOnly() });
  blink.run(6000);
  blink.env.win.postMessage({ type: "TRADUCTOR_CAPTIONS_EMPTY", videoId: blink.player.videoId, lang: "es" }, "*");
  while (blink.player.reloads === 0 && blink.env.sent.length < 500) blink.run(200);
  blink.player.viewerTurnsSubtitles(false);
  blink.run(4000);
  check("loading_them_again_never_turns_the_switch_off",
    blink.player.reloads === 1 && blink.player.shownLang() === "es" && isOn(blink.button()) && blink.env.storage[SUBS_KEY] !== "0",
    `reloads=${blink.player.reloads} shown=${blink.player.shownLang()} kept=${blink.env.storage[SUBS_KEY]}`);

  const never = open({ audio: AUDIO.single(), captions: englishOnly() });
  never.run(4000);
  for (let n = 0; n < 60; n += 1) {
    never.env.win.postMessage({ type: "TRADUCTOR_CAPTIONS_EMPTY", videoId: never.player.videoId, lang: "es" }, "*");
    never.run(1000);
  }
  check("subtitles_that_never_come_are_asked_for_a_few_times_only", never.player.reloads >= 3 && never.player.reloads <= 6, never.player.reloads);

  const off = open({ audio: AUDIO.single(), captions: englishOnly() }, { storage: { [SUBS_KEY]: "0" } });
  off.run(4000);
  off.env.win.postMessage({ type: "TRADUCTOR_CAPTIONS_EMPTY", videoId: off.player.videoId, lang: "es" }, "*");
  off.run(10000);
  check("subtitles_switched_off_are_not_loaded_again", off.player.reloads === 0, off.player.reloads);
})();

(function youtubeNotTakingIt() {
  const dropped = open({ audio: AUDIO.single(), captions: englishOnly() });
  dropped.run(1000);
  dropped.player.viewerTurnsSubtitles(false); // YouTube drops the track right after the video loads
  dropped.run(4000);
  check("a_track_youtube_drops_right_after_loading_is_asked_for_again",
    dropped.player.shownLang() === "es" && dropped.env.storage[SUBS_KEY] !== "0",
    `shown=${dropped.player.shownLang()} kept=${dropped.env.storage[SUBS_KEY]}`);

  const deaf = open({ audio: AUDIO.single(), captions: englishOnly(), deafToCaptions: true });
  deaf.run(30000);
  check("a_player_that_never_takes_it_is_asked_a_few_times_only",
    deaf.player.shownCalls.length >= 2 && deaf.player.shownCalls.length <= 4, deaf.player.shownCalls.length);
  check("subtitles_not_showing_are_not_claimed", !isOn(deaf.button()));
})();

(function nothingToShowOrNotNow() {
  const none = open({ audio: AUDIO.single(), captions: [] });
  none.run(6000);
  check("video_without_subtitles_disables_the_switch",
    none.button() && none.button().disabled && !isOn(none.button()) && none.player.shownCalls.length === 0);
  check("video_without_subtitles_says_so", /no tiene subtítulos/i.test(String(none.button().title)), none.button().title);

  const ad = open({ audio: AUDIO.single(), captions: englishOnly(), ad: true });
  ad.run(6000);
  check("subtitles_are_not_touched_during_an_advertisement", ad.player.shownCalls.length === 0 && ad.player.toggles === 0);
  ad.player.setAd(false);
  ad.run(3000);
  check("subtitles_are_shown_once_the_advertisement_ends", ad.player.shownLang() === "es", ad.player.shownLang());

  const offline = open({ audio: AUDIO.single(), captions: englishOnly() }, { offline: true });
  offline.run(6000);
  check("subtitles_are_shown_with_the_app_not_running", offline.player.shownLang() === "es" && isOn(offline.button()),
    offline.player.shownLang());
})();

(function noBoxOfOurs() {
  const s = open({ audio: AUDIO.single(), captions: englishOnly() });
  s.env.state.reply.session_state = "active";
  s.env.state.reply.controlling = true;
  s.env.state.reply.subtitle_orig = "Hello there";
  s.env.state.reply.subtitle_trans = "Hola";
  s.run(4000);
  let drawn = false;
  s.env.walk(s.env.doc.documentElement, (n) => {
    if (n._id === CC_ID || /Hello there|Hola/.test(String(n.textContent || ""))) drawn = true;
  });
  check("no_subtitles_of_ours_are_drawn", !drawn);
  check("no_subtitles_box_is_left_in_the_script", !/tr-cc-orig|tr-cc-trans|renderSubtitlesBox/.test(contentSource));
})();

process.stdout.write(JSON.stringify(checks));
