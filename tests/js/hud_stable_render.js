// Behaviour harness for youtube_speed_bridge/content.js.
// Loads the content script into a small hand-written fake DOM (no npm packages) and
// prints a JSON list of checks: [{ name, ok, detail }]. Exit code 1 when any check fails.
"use strict";

const fs = require("fs");
const path = require("path");
const { makePage, HUD_ID } = require(path.join(__dirname, "fake_page.js"));

const CONTENT_PATH = process.argv[2];
const source = fs.readFileSync(CONTENT_PATH, "utf-8");
const makeEnv = () => makePage(source);


// ---------------------------------------------------------------------------
// Scripted replies
// ---------------------------------------------------------------------------

const VOICES = [
  { id: "v-david", name: "David", gender: "Male" },
  { id: "v-pedro", name: "Pedro", gender: "Male" },
  { id: "v-daniela", name: "Daniela", gender: "Female" }
];

function scriptedReply(i) {
  const busy = i > 0 && i % 9 < 3;
  return {
    session_state: "active",
    controlling: true,
    direction: "en_to_es",
    voice_id: "v-david",
    voice_name: i % 80 < 40 ? "David" : "Pedro",
    voice_gender: "Male",
    subtitle_orig: `Original line ${i % 13}`,
    subtitle_trans: `Linea traducida ${i % 11}`,
    target_rate: 0.85 + (i % 16) / 100,
    busy_message: busy ? `Switching to Pedro ${i % 9}...` : "",
    voices: VOICES
  };
}

function idleReply() {
  return Object.assign(scriptedReply(1), {
    session_state: "idle",
    controlling: false,
    subtitle_orig: "",
    subtitle_trans: "",
    busy_message: "",
    voice_name: "David"
  });
}

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail || "") });
}

function statusNode(env) {
  let hit = null;
  env.walk(env.hud(), (n) => {
    if (n.getAttribute("data-role") === "status") hit = n;
  });
  return hit;
}

function buttons(env) {
  const out = [];
  env.walk(env.hud(), (n) => {
    if (n.getAttribute("data-action") !== null) out.push(n);
  });
  return out;
}

function isDisplayed(hud) {
  return hud._className.split(/\s+/).includes("tr-visible");
}

// ---------------------------------------------------------------------------
// Scenario 1: 200 scripted replies
// ---------------------------------------------------------------------------

(function scenarioScripted() {
  const env = makeEnv();
  env.state.reply = scriptedReply(0);
  env.video.paused = false;
  // The viewer watches at their own speed; the script must leave it alone.
  let ownSpeed = 1.5;
  let speedWrites = 0;
  Object.defineProperty(env.video, "playbackRate", {
    get: () => ownSpeed,
    set: (value) => {
      speedWrites += 1;
      ownSpeed = value;
    }
  });
  env.load();

  const hud0 = env.hud();
  check("pill_exists_after_first_reply", hud0, "no pill element was created");
  if (!hud0) return;
  const nodes0 = env.pillNodes();
  const buttons0 = buttons(env);
  let busyShape = null;
  let idleShape = null;
  let sameChildren = true;
  let pctSeen = false;
  let busySeen = 0;
  let idleSeen = 0;

  for (let i = 1; i < 200; i += 1) {
    env.state.reply = scriptedReply(i);
    env.video.paused = i % 5 === 0;
    env.tick();
    const nodes = env.pillNodes();
    if (nodes.length !== nodes0.length || nodes.some((n, k) => n !== nodes0[k])) sameChildren = false;
    if (env.hud() && /%/.test(env.hud().textContent)) pctSeen = true;
    const shape = env.pillNodes().map((n) => n.tag).join(",");
    if (scriptedReply(i).busy_message) {
      busySeen += 1;
      busyShape = shape;
    } else {
      idleSeen += 1;
      idleShape = shape;
    }
  }
  env.state.reply = idleReply();
  env.tick();
  check(
    "viewer_playback_speed_is_never_changed",
    speedWrites === 0 && ownSpeed === 1.5,
    `playbackRate written ${speedWrites} time(s), now ${ownSpeed}`
  );

  const hudEnd = env.hud();
  const buttonsEnd = hudEnd ? buttons(env) : [];
  check("a_pill_and_buttons_keep_identity", hudEnd === hud0 && buttons0.length === 20 &&
    buttonsEnd.length === buttons0.length && buttons0.every((b, k) => b === buttonsEnd[k]),
    `pill same=${hudEnd === hud0}; buttons start=${buttons0.length} end=${buttonsEnd.length}`);
  check("a_every_pill_node_keeps_identity_over_200_replies", sameChildren, "a pill descendant was replaced");

  const innerWrites = env.log.filter((w) => w.kind === "innerHTML" && (w.node._inPill || w.node._id === HUD_ID));
  check("b_innerhtml_never_assigned_on_pill", innerWrites.length === 0, `${innerWrites.length} innerHTML writes`);

  check("d_children_same_between_busy_and_idle", busySeen > 10 && idleSeen > 10 && busyShape === idleShape,
    `busy=${busyShape} idle=${idleShape}`);
  check("s23_no_speed_percentage_in_pill", !pctSeen, "a % sign was shown in the pill");

  // Style writes on the pill after its first render (no border / opacity swap).
  // Find the index of the first reply render: use a busy->idle transition window.
  env.state.reply = Object.assign(scriptedReply(0), { busy_message: "Preparing 0:00..." });
  env.tick();
  let mark = env.log.length;
  env.state.reply = Object.assign(scriptedReply(0), { busy_message: "" });
  env.tick();
  const styleWrites = env.pillWritesSince(mark).filter((w) => w.kind.startsWith("style."));
  check("s22_no_inline_style_swap_between_busy_and_idle", styleWrites.length === 0,
    styleWrites.map((w) => w.kind).join(","));

  // (c) identical reply => zero writes, in the idle and in the busy state.
  for (const [label, busyText] of [["idle", ""], ["busy", "Switching to Pedro..."]]) {
    const r = Object.assign(scriptedReply(0), { busy_message: busyText });
    env.state.reply = r;
    env.tick();
    env.tick();
    mark = env.log.length;
    env.tick();
    env.tick();
    const writes = env.pillWritesSince(mark);
    check(`c_identical_reply_zero_pill_writes_${label}`, writes.length === 0,
      writes.map((w) => `${w.node.tag}:${w.kind}`).join(","));
  }

  // (e) extension context invalidated.
  const stray = [...env.intervals.values()];
  env.runtime.id = undefined;
  const sentBefore = env.sent.length;
  env.tick();
  mark = env.log.length;
  for (let k = 0; k < 8; k += 1) {
    env.tick();
    for (const fn of stray) fn(); // a timer that somehow still fires must not touch anything
  }
  check("e_timers_cleared_after_context_invalidated", env.intervals.size === 0, `${env.intervals.size} intervals left`);
  check("e_listeners_removed_after_context_invalidated", env.listeners.size === 0, `${env.listeners.size} listeners left`);
  check("e_no_pill_write_after_context_invalidated", env.log.length === mark, `${env.log.length - mark} writes`);
  check("e_no_message_attempt_after_context_invalidated", env.sent.length === sentBefore, "sendMessage kept being used");
})();

// ---------------------------------------------------------------------------
// Scenario 2: app not answering
// ---------------------------------------------------------------------------

(function scenarioOffline() {
  const env = makeEnv();
  env.state.reply = idleReply();
  env.load();
  const hud = env.hud();
  if (!hud) {
    check("f_pill_exists_before_failures", false, "no pill");
    return;
  }
  const flips = [];
  env.state.failing = true;
  for (let i = 0; i < 12; i += 1) {
    env.tick();
    flips.push(isDisplayed(env.hud()));
  }
  const status = statusNode(env);
  check("f_pill_stays_displayed_while_app_is_offline", flips.every(Boolean), `visible per tick: ${flips.join(",")}`);
  check("f_status_reads_app_not_running", status && status.textContent === "App apagada",
    status ? status.textContent : "no status slot");
  // Our voices need the app; YouTube's side (play, the original audio, subtitles) does not.
  const ours = buttons(env).filter(
    (b) => b.getAttribute("data-audio") === "ours" || ["gender", "toggle_voices"].includes(b.getAttribute("data-action"))
  );
  const youtubeSide = buttons(env).filter(
    (b) => b.getAttribute("data-audio") === "original" || b.getAttribute("data-action") === "play_pause"
  );
  check("f_offline_disables_our_voices_only",
    ours.length === 4 && ours.every((b) => b.disabled) && youtubeSide.length === 2 && youtubeSide.every((b) => !b.disabled),
    buttons(env).map((b) => `${b.textContent}:${b.disabled}`).join(" "));
  const mark = env.log.length;
  env.tick();
  env.tick();
  check("f_offline_state_is_steady_no_writes", env.pillWritesSince(mark).length === 0,
    env.pillWritesSince(mark).map((w) => `${w.node.tag}:${w.kind}`).join(","));

  env.state.failing = false;
  env.state.reply = idleReply();
  env.tick();
  const back = statusNode(env);
  check("f_returns_to_normal_on_next_good_reply",
    isDisplayed(env.hud()) && back && back.textContent === "Original" && // what is heard again
      // Nothing is being dubbed, this page brings no track of YouTube's and the app has told no
      // output yet, and this page has no layout to change: those have nothing to do.
      buttons(env).every(
        (b) =>
          b.disabled ===
          (b.getAttribute("data-audio") === "youtube" ||
            ["stop", "toggle_outputs", "set_view"].includes(b.getAttribute("data-action")))
      ),
    back ? `status="${back.textContent}"` : "no status slot");
})();

// ---------------------------------------------------------------------------
// Scenario 3: busy keeps controls in place, ignores their clicks except power
// ---------------------------------------------------------------------------

(function scenarioBusyClicks() {
  const env = makeEnv();
  env.state.reply = Object.assign(idleReply(), { busy_message: "Preparing 0:00..." });
  env.load();
  if (!env.hud()) {
    check("s22_busy_pill_exists", false, "no pill");
    return;
  }
  const slot = statusNode(env);
  check("s22_status_slot_shows_busy_text", slot && slot.textContent === "Preparing 0:00...",
    slot ? slot.textContent : "no status slot");
  const power = buttons(env)[0];
  const voiceOf = (page, gender) => buttons(page).find((b) => b.getAttribute("data-gender") === gender);
  const dir = voiceOf(env, "Female");
  check("s22_controls_disabled_look_while_busy", dir && dir.disabled === true && power && power.disabled === false,
    `power.disabled=${power && power.disabled} voice.disabled=${dir && dir.disabled}`);
  const before = env.sent.length;
  if (dir) dir.click();
  const dirSent = env.sent.slice(before).some((m) => m.payload && m.payload.event === "gender_switch");
  check("s22_busy_click_on_control_is_ignored", !dirSent, "gender_switch was sent while busy");
  const idleEnv = makeEnv();
  idleEnv.state.reply = idleReply();
  idleEnv.load();
  if (idleEnv.hud()) {
    const idleDir = voiceOf(idleEnv, "Female"); // the voice that is not in use
    const b2 = idleEnv.sent.length;
    if (idleDir) idleDir.click();
    check("s22_idle_click_still_sends_the_choice",
      idleEnv.sent.slice(b2).some((m) => m.payload && m.payload.event === "gender_switch"), "no message sent");
  }
})();

(function scenarioVoiceMenuLabels() {
  const env = makeEnv();
  env.state.reply = Object.assign(idleReply(), {
    voice_gender: "Female",
    voice_id: "edge:es-MX-DaliaNeural",
    voice_name: "Dalia",
    voices: [
      { id: "edge:es-MX-DaliaNeural", name: "Dalia", gender: "Female", label: "Dalia · Mexico" },
      { id: "es_MX-claude-high", name: "Claudia", gender: "Female", label: "Claudia · offline" },
      { id: "v-daniela", name: "Daniela", gender: "Female" },
      { id: "v-david", name: "David", gender: "Male", label: "David · offline" }
    ]
  });
  env.load();
  env.tick();
  const voiceBtn = buttons(env).find((b) => b.getAttribute("data-action") === "toggle_voices");
  if (!voiceBtn) {
    check("s23_voice_button_exists", false, "no voice button");
    return;
  }
  voiceBtn.click();
  const items = [];
  env.walk(env.doc.body, (n) => {
    if (n.getAttribute && n.getAttribute("data-voice-id") !== null) items.push(n);
  });
  const texts = items.map((n) => {
    let text = "";
    env.walk(n, (c) => {
      if (c !== n && c.textContent && !text) text = c.textContent;
    });
    return text;
  });
  check("s23_menu_lists_the_voices_of_the_current_gender", items.length === 3, `items=${items.length}`);
  check("s23_menu_shows_where_each_voice_comes_from",
    texts[0] === "Dalia · Mexico" && texts[1] === "Claudia · offline", JSON.stringify(texts));
  check("s23_menu_falls_back_to_the_name_without_a_label", texts[2] === "Daniela", JSON.stringify(texts));
  const before = env.sent.length;
  if (items[1]) items[1].click();
  const picked = env.sent.slice(before).find((m) => m.payload && m.payload.event === "voice_select");
  check("s23_picking_a_voice_sends_its_id", picked && picked.payload.voice_select === "es_MX-claude-high",
    picked ? JSON.stringify(picked.payload.voice_select) : "nothing sent");
})();

// ---------------------------------------------------------------------------
// Scenario: the extension is loaded again while the page is open (the app came back with a new
// version). The copy of the script already on the page must leave nothing behind: its pill used
// to stay, still, where it was, and showed as a second pill as soon as the live one moved (another
// layout, a full screen).
// ---------------------------------------------------------------------------
(function extensionLoadedAgain() {
  const WORK_ID = "traductor-yt-work";
  const env = makeEnv();
  env.state.reply = idleReply();
  env.load();
  env.tick();
  env.tick();
  check("g_one_pill_before_the_extension_is_loaded_again", env.count(HUD_ID) === 1, `${env.count(HUD_ID)} pills`);

  const next = env.reloadExtension();
  next.tick();
  env.tick(); // the old copy's timer fires once more before it learns it has no extension left
  next.tick();
  next.tick();
  check("g_one_pill_after_the_extension_is_loaded_again", env.count(HUD_ID) === 1, `${env.count(HUD_ID)} pills`);
  check("g_the_old_copy_stops_for_good", env.intervals.size === 0, `${env.intervals.size} timers left`);

  // The pill left on the page is the new copy's: it goes on saying what the app says.
  env.state.reply = Object.assign(idleReply(), { busy_message: "Leyendo lo que sigue..." });
  next.tick();
  next.tick();
  const said = env.hud() ? String(statusNode(env).textContent) : "(no pill)";
  check("g_the_pill_left_is_the_live_one", said === "Leyendo lo que sigue...", said);

  // What a copy of an earlier version left behind (it never took its own pill away): the live
  // copy takes it away, wherever it sits.
  const strayPill = env.doc.createElement("div");
  strayPill.id = HUD_ID;
  env.player.appendChild(strayPill);
  const straySign = env.doc.createElement("div");
  straySign.id = WORK_ID;
  env.doc.body.appendChild(straySign);
  next.tick();
  check("g_a_pill_left_by_an_earlier_copy_is_taken_away",
    env.count(HUD_ID) === 1 && strayPill.parentElement === null, `${env.count(HUD_ID)} pills`);
  check("g_a_work_sign_left_by_an_earlier_copy_is_taken_away",
    env.count(WORK_ID) <= 1 && straySign.parentElement === null, `${env.count(WORK_ID)} signs`);
})();

console.log(JSON.stringify(checks));
process.exit(checks.every((c) => c.ok) ? 0 : 1);
