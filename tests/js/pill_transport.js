// Behaviour harness for the pill's play/pause and stop buttons and its voice switch
// (youtube_speed_bridge/content.js with the page-world scripts, in one fake page).
// Prints a JSON list of checks: [{ name, ok, detail }]. Exit code 1 when any check fails.
"use strict";

const fs = require("fs");
const path = require("path");
const { makePage, CC_ID } = require(path.join(__dirname, "fake_page.js"));
const { AUDIO, caption, givePlayer } = require(path.join(__dirname, "fake_player.js"));

const source = fs.readFileSync(process.argv[2], "utf-8");
const tracksSource = fs.readFileSync(process.argv[3], "utf-8");
const captionsSource = fs.readFileSync(process.argv[4], "utf-8");

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail || "") });
}

function reply(sessionState, extra) {
  return Object.assign(
    {
      session_state: sessionState,
      controlling: sessionState === "active",
      owner: true,
      direction: "en_to_es",
      voice_id: "v-dalia",
      voice_name: "Dalia",
      voice_gender: "Female",
      busy_message: "",
      voices: [{ id: "v-dalia", name: "Dalia", gender: "Female" }]
    },
    extra || {}
  );
}

function run(env, ms) {
  for (let left = ms; left > 0; left -= 200) {
    env.clock.now += 200;
    env.tick();
  }
}

// "watching": a video in Spanish, heard as it is. "dubbing": an English video with no Spanish
// track, which our voices dub, the app active and the video playing.
function start(kind, options) {
  const opts = options || {};
  const clock = { now: 1000000 };
  const env = makePage(source, { clock, storage: opts.storage });
  env.clock = clock;
  if (opts.before) opts.before(env);
  givePlayer(
    env,
    kind === "watching"
      ? { audio: AUDIO.single(), captions: [caption("es", true)] }
      : { audio: AUDIO.englishWithFrench(), captions: [caption("en", true)] }
  );
  env.state.reply = reply("idle");
  env.run(tracksSource, "audio_tracks.js");
  env.run(captionsSource, "captions_control.js");
  env.load();
  run(env, 3000);
  if (kind !== "watching") {
    env.state.reply = reply(kind === "preparing" ? "preparing" : "active",
      kind === "preparing" ? { hold_paused_at: 0, busy_message: "Preparando..." } : { action: "play" });
    run(env, 400);
    if (kind === "dubbing") env.state.reply = reply("active");
    run(env, 400);
  }
  return env;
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

function wishes(env, from) {
  return env.sent.slice(from || 0).map((m) => m.payload && m.payload.audio_wish).filter((w) => w !== undefined);
}

const text = (n) => (n ? n.textContent : "missing");

// 1. Nothing dubbed: the first button is YouTube's own play and pause; there is nothing to stop.
(function watching() {
  const env = start("watching");
  const play = node(env, "data-action", "play_pause");
  const stop = node(env, "data-action", "stop");
  check("watching_shows_pause_while_the_video_plays", play && /⏸/.test(play.textContent), text(play));
  check("watching_has_nothing_to_stop", stop && stop.disabled === true, stop ? `disabled=${stop.disabled}` : "missing");
  const before = env.sent.length;
  if (play) play.click();
  check("watching_pause_pauses_the_video", env.video.paused === true && /▶/.test(text(play)),
    `paused=${env.video.paused} text=${text(play)}`);
  if (play) play.click();
  run(env, 1000);
  check("play_never_starts_a_dub", wishes(env, before).every((w) => w === "original") && env.video.paused === false,
    wishes(env, before).join(","));
})();

// 2. Dubbing and playing: the button is a pause, it pauses the video and the dub stays on.
(function pauseFromThePill() {
  const env = start("dubbing");
  const play = node(env, "data-action", "play_pause");
  check("playing_shows_pause", play && /⏸/.test(play.textContent), text(play));
  const before = env.sent.length;
  if (play) play.click();
  check("pill_pause_pauses_the_video", env.video.paused === true, `paused=${env.video.paused}`);
  run(env, 600);
  check("pill_pause_does_not_stop_the_dub", wishes(env, before).every((w) => w === "ours"), wishes(env, before).join(","));
  env.video.fire("pause");
  check("paused_shows_play", /▶/.test(text(play)), text(play));
  if (play) play.click();
  check("pill_play_resumes_the_video", env.video.paused === false, `paused=${env.video.paused}`);
  env.video.fire("play");
  check("resumed_shows_pause_again", /⏸/.test(text(play)), text(play));
})();

// 3. YouTube's own controls: the pill follows them at once, without waiting for the next tick.
(function youtubeControls() {
  const env = start("dubbing");
  const play = node(env, "data-action", "play_pause");
  env.video.pause();
  env.video.fire("pause");
  check("youtube_pause_shows_play_on_the_pill", /▶/.test(text(play)), text(play));
  check("youtube_pause_keeps_the_dub_on", env.hud().getAttribute("data-state") === "paused",
    env.hud().getAttribute("data-state"));
  env.video.play();
  env.video.fire("play");
  check("youtube_play_shows_pause_on_the_pill", /⏸/.test(text(play)), text(play));
  check("playing_dub_reads_as_running", env.hud().getAttribute("data-state") === "running",
    env.hud().getAttribute("data-state"));
})();

// 4. Stop ends the dub for good: the video's own audio again.
(function stopButton() {
  const env = start("dubbing");
  const stop = node(env, "data-action", "stop");
  check("dubbing_can_be_stopped", stop && stop.disabled === false, stop ? `disabled=${stop.disabled}` : "missing");
  const before = env.sent.length;
  if (stop) stop.click();
  const told = env.sent.slice(before).map((m) => m.payload).find((p) => p && p.audio_wish === "original");
  check("stop_ends_the_dub", told && told.wish_by === "hand" && told.event === "audio_choice", JSON.stringify(told || {}));
  env.state.reply = reply("idle");
  run(env, 12000);
  check("a_stopped_dub_is_not_started_again", wishes(env, before).every((w) => w === "original"),
    wishes(env, before).join(","));
})();

// 5. While our dub is being prepared the video waits: there is nothing to play yet.
(function preparing() {
  const env = start("preparing");
  const play = node(env, "data-action", "play_pause");
  const stop = node(env, "data-action", "stop");
  check("play_waits_while_our_dub_is_prepared",
    play && play.disabled === true && env.video.paused === true && env.video.muted === true,
    `disabled=${play && play.disabled} paused=${env.video.paused} muted=${env.video.muted}`);
  check("a_dub_being_prepared_can_be_stopped", stop && stop.disabled === false);
})();

// 6. The voice switch says what it chooses in words.
(function genderWords() {
  const env = start("watching");
  const male = node(env, "data-gender", "Male");
  const female = node(env, "data-gender", "Female");
  check("voice_switch_is_written_in_words", male && female &&
    male.textContent === "Voz masculina" && female.textContent === "Voz femenina",
    `${text(male)} | ${text(female)}`);
  check("voice_in_use_is_marked", female && /active/.test(female.className), female && female.className);
})();

// 7. No subtitles box of ours: the subtitles are YouTube's.
(function noBoxOfOurs() {
  const env = start("dubbing");
  check("no_subtitles_box_is_drawn_while_dubbing", env.doc.getElementById(CC_ID) === null);
  const upgraded = start("dubbing", {
    before(page) {
      const old = page.doc.createElement("div");
      old.id = CC_ID; // left on the page by an earlier version of the script
      page.player.appendChild(old);
    }
  });
  check("a_box_left_by_an_earlier_version_is_removed", upgraded.doc.getElementById(CC_ID) === null);
})();

console.log(JSON.stringify(checks));
process.exit(checks.every((c) => c.ok) ? 0 : 1);
