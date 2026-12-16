// Behaviour harness for the pill's transport, language and voice controls and the movable
// subtitles box of youtube_speed_bridge/content.js.
// Prints a JSON list of checks: [{ name, ok, detail }]. Exit code 1 when any check fails.
"use strict";

const fs = require("fs");
const path = require("path");
const { makePage, CC_ID } = require(path.join(__dirname, "fake_page.js"));

const source = fs.readFileSync(process.argv[2], "utf-8");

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
      subtitle_orig: sessionState === "active" ? "Original line" : "",
      subtitle_trans: sessionState === "active" ? "Linea traducida" : "",
      busy_message: "",
      voices: [{ id: "v-dalia", name: "Dalia", gender: "Female" }]
    },
    extra || {}
  );
}

function start(sessionState, options) {
  const opts = options || {};
  const clock = { now: 1000000 };
  const env = makePage(source, { clock, storage: opts.storage });
  env.clock = clock;
  env.state.reply = reply(sessionState, opts.reply);
  env.load();
  for (let i = 0; i < 3; i += 1) {
    clock.now += 350;
    env.tick();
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

function sentField(env, field, from) {
  return env.sent.slice(from || 0).map((m) => m.payload && m.payload[field]).filter(Boolean);
}

const text = (n) => (n ? n.textContent : "missing");

// 1. Not dubbing: the first button is a play that starts the dub; there is nothing to stop.
(function idle() {
  const env = start("idle");
  const play = node(env, "data-action", "play_pause");
  const stop = node(env, "data-action", "stop");
  check("idle_shows_play", play && /▶/.test(play.textContent), text(play));
  check("idle_has_nothing_to_stop", stop && stop.disabled === true, stop ? `disabled=${stop.disabled}` : "missing");
  const before = env.sent.length;
  if (play) play.click();
  check("idle_play_starts_the_dub", sentField(env, "power_action", before).join(",") === "start",
    sentField(env, "power_action", before).join(","));
})();

// 2. Dubbing and playing: the button is a pause, it pauses the video and the dub stays on.
(function pauseFromThePill() {
  const env = start("active");
  const play = node(env, "data-action", "play_pause");
  check("playing_shows_pause", play && /⏸/.test(play.textContent), text(play));
  const before = env.sent.length;
  if (play) play.click();
  check("pill_pause_pauses_the_video", env.video.paused === true, `paused=${env.video.paused}`);
  check("pill_pause_does_not_stop_the_dub", sentField(env, "power_action", before).length === 0,
    sentField(env, "power_action", before).join(","));
  env.video.fire("pause");
  check("paused_shows_play", /▶/.test(text(play)), text(play));
  if (play) play.click();
  check("pill_play_resumes_the_video", env.video.paused === false, `paused=${env.video.paused}`);
  env.video.fire("play");
  check("resumed_shows_pause_again", /⏸/.test(text(play)), text(play));
})();

// 3. YouTube's own controls: the pill follows them at once, without waiting for the next tick.
(function youtubeControls() {
  const env = start("active");
  const play = node(env, "data-action", "play_pause");
  env.video.pause();
  env.video.fire("pause");
  check("youtube_pause_shows_play_on_the_pill", /▶/.test(text(play)), text(play));
  check("youtube_pause_keeps_the_dub_on", env.hud().getAttribute("data-state") === "paused",
    env.hud().getAttribute("data-state"));
  env.video.play();
  env.video.fire("play");
  check("youtube_play_shows_pause_on_the_pill", /⏸/.test(text(play)), text(play));
})();

// 4. Stop ends the dub for good.
(function stopButton() {
  const env = start("active");
  const stop = node(env, "data-action", "stop");
  check("dubbing_can_be_stopped", stop && stop.disabled === false, stop ? `disabled=${stop.disabled}` : "missing");
  const before = env.sent.length;
  if (stop) stop.click();
  check("stop_ends_the_dub", sentField(env, "power_action", before).join(",") === "stop",
    sentField(env, "power_action", before).join(","));
})();

// 5. Both directions are on show; the one in use is marked and the other one is a click away.
(function directionSwitch() {
  const env = start("idle");
  const toSpanish = node(env, "data-dir", "en_to_es");
  const toEnglish = node(env, "data-dir", "es_to_en");
  check("both_directions_are_shown", toSpanish && toEnglish &&
    toSpanish.textContent === "EN → ES" && toEnglish.textContent === "ES → EN",
    `${text(toSpanish)} | ${text(toEnglish)}`);
  check("direction_in_use_is_marked", toSpanish && toEnglish &&
    /active/.test(toSpanish.className) && !/active/.test(toEnglish.className),
    `${toSpanish && toSpanish.className} | ${toEnglish && toEnglish.className}`);
  let before = env.sent.length;
  if (toSpanish) toSpanish.click();
  check("direction_in_use_does_nothing_when_pressed", sentField(env, "direction_switch", before).length === 0,
    sentField(env, "direction_switch", before).join(","));
  before = env.sent.length;
  if (toEnglish) toEnglish.click();
  check("other_direction_is_asked_for", sentField(env, "direction_switch", before).join(",") === "es_to_en",
    sentField(env, "direction_switch", before).join(","));
})();

// 6. The voice switch says what it chooses in words.
(function genderWords() {
  const env = start("idle");
  const male = node(env, "data-gender", "Male");
  const female = node(env, "data-gender", "Female");
  check("voice_switch_is_written_in_words", male && female &&
    male.textContent === "Male voice" && female.textContent === "Female voice",
    `${text(male)} | ${text(female)}`);
  check("voice_in_use_is_marked", female && /active/.test(female.className), female && female.className);
})();

// 7. The subtitles box is dragged with the mouse, stays where it was left and comes back there.
(function movableSubtitles() {
  const env = start("active");
  const box = env.doc.getElementById(CC_ID);
  env.player._rect = { left: 100, top: 50, width: 1000, height: 500 };
  if (box) box._rect = { left: 400, top: 400, width: 400, height: 60 };
  const down = box ? box.fire("mousedown", { clientX: 600, clientY: 430 }) : null;
  check("grabbing_the_box_does_not_reach_the_video", down && down._stop === true, "mousedown went through");
  env.fireDocument("mousemove", { clientX: 300, clientY: 130 });
  env.fireDocument("mouseup", { clientX: 300, clientY: 130 });
  // Centre moved from x=600 to x=300 (20% of the player), top from 400 to 100 (10%).
  check("box_follows_the_mouse", box && box.style.left === "20%" && box.style.top === "10%" && box.style.bottom === "auto",
    box ? `left=${box.style.left} top=${box.style.top} bottom=${box.style.bottom}` : "no box");
  const saved = env.storage.traductor_cc_position;
  check("box_position_is_kept", saved === JSON.stringify({ x: 0.2, y: 0.1 }), saved);
  env.fireDocument("mousemove", { clientX: 900, clientY: 400 });
  check("box_stays_put_once_released", box && box.style.left === "20%", box && box.style.left);

  const later = start("active", { storage: { traductor_cc_position: JSON.stringify({ x: 0.2, y: 0.1 }) } });
  const again = later.doc.getElementById(CC_ID);
  check("box_comes_back_where_it_was_left", again && again.style.left === "20%" && again.style.top === "10%",
    again ? `left=${again.style.left} top=${again.style.top}` : "no box");

  if (again) again.fire("dblclick", {});
  check("double_click_puts_the_box_back_in_its_place",
    again && again.style.left === "" && again.style.top === "" && later.storage.traductor_cc_position === undefined,
    again ? `left=${again.style.left} top=${again.style.top} saved=${later.storage.traductor_cc_position}` : "no box");
})();

// 8. A box dragged past the edge stays inside the player.
(function boxStaysInside() {
  const env = start("active");
  const box = env.doc.getElementById(CC_ID);
  env.player._rect = { left: 0, top: 0, width: 1000, height: 500 };
  if (box) box._rect = { left: 300, top: 400, width: 400, height: 60 };
  if (box) box.fire("mousedown", { clientX: 500, clientY: 430 });
  env.fireDocument("mousemove", { clientX: -4000, clientY: 9000 });
  env.fireDocument("mouseup", {});
  check("box_never_leaves_the_player", box && box.style.left === "20%" && box.style.top === "88%",
    box ? `left=${box.style.left} top=${box.style.top}` : "no box");
})();

console.log(JSON.stringify(checks));
process.exit(checks.every((c) => c.ok) ? 0 : 1);
