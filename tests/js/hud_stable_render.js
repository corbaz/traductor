// Behaviour harness for youtube_speed_bridge/content.js.
// Loads the content script into a small hand-written fake DOM (no npm packages) and
// prints a JSON list of checks: [{ name, ok, detail }]. Exit code 1 when any check fails.
"use strict";

const fs = require("fs");
const vm = require("vm");

const CONTENT_PATH = process.argv[2];
const HUD_ID = "traductor-yt-speed-hud";
const CC_ID = "traductor-yt-captions-box";
const source = fs.readFileSync(CONTENT_PATH, "utf-8");

// ---------------------------------------------------------------------------
// Fake DOM with a write log
// ---------------------------------------------------------------------------

function makeEnv() {
  const log = []; // { node, kind }
  const listeners = new Set(); // window / document / video / chrome.onMessage registrations
  const intervals = new Map();
  let nextTimerId = 1;
  const sent = [];

  function record(node, kind) {
    log.push({ node, kind });
  }

  function markPill(node) {
    node._inPill = true;
    for (const child of node.children) markPill(child);
  }

  class FakeNode {
    constructor(tag) {
      this.tag = String(tag).toLowerCase();
      this.children = [];
      this.parentElement = null;
      this._id = "";
      this._className = "";
      this._text = "";
      this._title = "";
      this._disabled = false;
      this._attrs = {};
      this._listeners = {};
      this._inPill = false;
      const styleStore = {};
      this.style = new Proxy(styleStore, {
        set: (target, prop, value) => {
          record(this, `style.${String(prop)}`);
          target[prop] = value;
          return true;
        }
      });
      const self = this;
      this.classList = {
        add(...names) {
          const set = new Set(self._className.split(/\s+/).filter(Boolean));
          for (const n of names) set.add(n);
          record(self, "classList.add");
          self._className = [...set].join(" ");
        },
        remove(...names) {
          const set = new Set(self._className.split(/\s+/).filter(Boolean));
          for (const n of names) set.delete(n);
          record(self, "classList.remove");
          self._className = [...set].join(" ");
        },
        contains(name) {
          return self._className.split(/\s+/).includes(name);
        }
      };
    }
    get id() {
      return this._id;
    }
    set id(v) {
      record(this, "id");
      this._id = String(v);
    }
    get className() {
      return this._className;
    }
    set className(v) {
      record(this, "className");
      this._className = String(v);
    }
    get title() {
      return this._title;
    }
    set title(v) {
      record(this, "title");
      this._title = String(v);
    }
    get disabled() {
      return this._disabled;
    }
    set disabled(v) {
      record(this, "disabled");
      this._disabled = Boolean(v);
    }
    get type() {
      return this._attrs.type || "";
    }
    set type(v) {
      record(this, "type");
      this._attrs.type = String(v);
    }
    get textContent() {
      if (this.children.length) return this.children.map((c) => c.textContent).join("");
      return this._text;
    }
    set textContent(v) {
      record(this, "textContent");
      for (const c of this.children) c.parentElement = null;
      this.children = [];
      this._text = String(v);
    }
    get innerHTML() {
      return "";
    }
    set innerHTML(v) {
      record(this, "innerHTML");
      for (const c of this.children) c.parentElement = null;
      this.children = [];
      this._text = String(v);
    }
    setAttribute(name, value) {
      record(this, `attr:${name}`);
      this._attrs[name] = String(value);
    }
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this._attrs, name) ? this._attrs[name] : null;
    }
    removeAttribute(name) {
      record(this, `attr:${name}`);
      delete this._attrs[name];
    }
    appendChild(child) {
      if (child.parentElement) child.parentElement.removeChild(child);
      record(this, "appendChild");
      this.children.push(child);
      child.parentElement = this;
      if (this._inPill || this._id === HUD_ID) markPill(child);
      return child;
    }
    removeChild(child) {
      record(this, "removeChild");
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      child.parentElement = null;
      return child;
    }
    addEventListener(evt, fn) {
      (this._listeners[evt] = this._listeners[evt] || []).push(fn);
    }
    removeEventListener(evt, fn) {
      const arr = this._listeners[evt] || [];
      const i = arr.indexOf(fn);
      if (i >= 0) arr.splice(i, 1);
    }
    closest(sel) {
      const m = /^\[([a-z-]+)\]$/.exec(sel);
      let n = this;
      while (n) {
        if (m && n.getAttribute(m[1]) !== null) return n;
        n = n.parentElement;
      }
      return null;
    }
    // Bubbling dispatch honouring disabled buttons, like a browser.
    click() {
      if (this._disabled) return;
      const ev = { target: this, _stop: false, stopPropagation() { this._stop = true; } };
      let n = this;
      while (n) {
        for (const fn of [...(n._listeners.click || [])]) fn(ev);
        if (ev._stop) break;
        n = n.parentElement;
      }
    }
  }

  function walk(node, fn) {
    fn(node);
    for (const c of node.children) walk(c, fn);
  }

  function matches(node, sel) {
    const m = /^([a-z0-9]+)?(#[\w-]+)?((?:\.[\w-]+)*)$/i.exec(sel);
    if (!m) return false;
    if (m[1] && node.tag !== m[1].toLowerCase()) return false;
    if (m[2] && node._id !== m[2].slice(1)) return false;
    const classes = (m[3] || "").split(".").filter(Boolean);
    const have = node._className.split(/\s+/);
    return classes.every((c) => have.includes(c));
  }

  const root = new FakeNode("html");
  const head = new FakeNode("head");
  const body = new FakeNode("body");
  root.appendChild(head);
  root.appendChild(body);
  const player = new FakeNode("div");
  player._id = "movie_player";
  body.appendChild(player);
  const video = new FakeNode("video");
  video._className = "html5-main-video";
  Object.assign(video, {
    paused: false,
    muted: false,
    playbackRate: 1,
    currentTime: 12,
    duration: 600,
    pause() {
      this.paused = true;
    },
    play() {
      this.paused = false;
      return Promise.resolve();
    }
  });
  video.addEventListener = function (evt, fn) {
    (this._listeners[evt] = this._listeners[evt] || []).push(fn);
    listeners.add(fn);
  };
  video.removeEventListener = function (evt, fn) {
    const arr = this._listeners[evt] || [];
    const i = arr.indexOf(fn);
    if (i >= 0) arr.splice(i, 1);
    listeners.delete(fn);
  };
  player.appendChild(video);

  function find(selector) {
    let hit = null;
    walk(root, (n) => {
      if (!hit && n !== root && matches(n, selector)) hit = n;
    });
    return hit;
  }

  function trackedTarget() {
    return {
      addEventListener(evt, fn) {
        listeners.add(fn);
      },
      removeEventListener(evt, fn) {
        listeners.delete(fn);
      }
    };
  }

  const doc = Object.assign(trackedTarget(), {
    head,
    documentElement: root,
    body,
    visibilityState: "visible",
    title: "Fake video",
    createElement: (tag) => new FakeNode(tag),
    getElementById: (id) => {
      let hit = null;
      walk(root, (n) => {
        if (!hit && n._id === id) hit = n;
      });
      return hit;
    },
    querySelector: (sel) => find(sel)
  });

  const win = Object.assign(trackedTarget(), {
    postMessage() {},
    __traductorForceHudPreview: true
  });
  win.window = win;

  const state = { failing: false, reply: null, lastError: null };
  const runtime = {
    id: "extension-id",
    get lastError() {
      return state.lastError;
    },
    sendMessage(msg, cb) {
      if (!runtime.id) throw new Error("Extension context invalidated.");
      sent.push(msg);
      if (typeof cb !== "function") return;
      if (state.failing) {
        state.lastError = { message: "Could not establish connection. Receiving end does not exist." };
        cb(undefined);
        state.lastError = null;
        return;
      }
      cb({ ok: true, data: state.reply });
    },
    onMessage: {
      addListener(fn) {
        listeners.add(fn);
      },
      removeListener(fn) {
        listeners.delete(fn);
      }
    }
  };

  const sandbox = {
    window: win,
    document: doc,
    chrome: { runtime },
    location: { pathname: "/watch", href: "https://www.youtube.com/watch?v=abc123" },
    localStorage: { getItem: () => null, setItem() {} },
    setInterval(fn, ms) {
      const id = nextTimerId++;
      intervals.set(id, fn);
      return id;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
    setTimeout(fn) {
      return nextTimerId++;
    },
    clearTimeout() {},
    console
  };
  vm.createContext(sandbox);

  const env = {
    log,
    listeners,
    intervals,
    sent,
    state,
    runtime,
    video,
    player,
    doc,
    find,
    walk,
    load() {
      vm.runInContext(source, sandbox, { filename: "content.js" });
    },
    tick() {
      for (const fn of [...intervals.values()]) fn();
    },
    hud() {
      return doc.getElementById(HUD_ID);
    },
    pillNodes() {
      const hud = doc.getElementById(HUD_ID);
      const out = [];
      if (hud) walk(hud, (n) => out.push(n));
      return out;
    },
    pillWritesSince(index) {
      return log.slice(index).filter((w) => w.node._inPill || w.node._id === HUD_ID);
    }
  };
  return env;
}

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
  check("a_pill_and_buttons_keep_identity", hudEnd === hud0 && buttons0.length === 7 &&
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
    const cc = env.log.slice(mark).filter((w) => w.node._id === CC_ID || (w.node.parentElement && w.node.parentElement._id === CC_ID));
    check(`c_identical_reply_zero_caption_box_writes_${label}`, cc.length === 0,
      cc.map((w) => `${w.node.tag}:${w.kind}`).join(","));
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
  check("f_status_reads_app_not_running", status && status.textContent === "App not running",
    status ? status.textContent : "no status slot");
  const power = buttons(env)[0];
  check("f_power_shown_as_off_and_others_disabled",
    power && /ON/.test(power.textContent) && buttons(env).slice(1).every((b) => b.disabled),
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
    isDisplayed(env.hud()) && back && back.textContent === "" && buttons(env).every((b) => !b.disabled),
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
  const [power, dir] = buttons(env);
  check("s22_controls_disabled_look_while_busy", dir && dir.disabled === true && power && power.disabled === false,
    `power.disabled=${power && power.disabled} dir.disabled=${dir && dir.disabled}`);
  const before = env.sent.length;
  if (dir) dir.click();
  const dirSent = env.sent.slice(before).some((m) => m.payload && m.payload.event === "direction_switch");
  check("s22_busy_click_on_control_is_ignored", !dirSent, "direction_switch was sent while busy");
  const idleEnv = makeEnv();
  idleEnv.state.reply = idleReply();
  idleEnv.load();
  if (idleEnv.hud()) {
    const idleDir = buttons(idleEnv)[1];
    const b2 = idleEnv.sent.length;
    if (idleDir) idleDir.click();
    check("s22_idle_click_still_sends_direction_switch",
      idleEnv.sent.slice(b2).some((m) => m.payload && m.payload.event === "direction_switch"), "no message sent");
  }
})();

console.log(JSON.stringify(checks));
process.exit(checks.every((c) => c.ok) ? 0 : 1);
