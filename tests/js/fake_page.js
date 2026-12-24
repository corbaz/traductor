// A small hand-written fake YouTube page (no npm packages) for the extension's scripts:
// DOM nodes with a write log, a window message channel, timers driven by hand, and a fake
// chrome.runtime whose reply the test scripts.
"use strict";

const vm = require("vm");

const HUD_ID = "traductor-yt-speed-hud";
const CC_ID = "traductor-yt-captions-box";

// ---------------------------------------------------------------------------
// Fake DOM with a write log
// ---------------------------------------------------------------------------

function makePage(source, options) {
  const opts = options || {};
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
      const cls = /^\.([\w-]+)$/.exec(sel);
      let n = this;
      while (n) {
        if (m && n.getAttribute(m[1]) !== null) return n;
        if (cls && n._className.split(/\s+/).includes(cls[1])) return n;
        n = n.parentElement;
      }
      return null;
    }
    // The first node below this one that the selector fits.
    querySelector(sel) {
      let hit = null;
      for (const c of this.children) {
        walk(c, (n) => {
          if (!hit && matches(n, sel)) hit = n;
        });
      }
      return hit;
    }
    getBoundingClientRect() {
      return this._rect || { left: 0, top: 0, width: 0, height: 0 };
    }
    // Bubbling dispatch of any event, with the fields a handler reads (clientX, button...).
    fire(evt, props) {
      const ev = Object.assign(
        { target: this, _stop: false, defaultPrevented: false, button: 0 },
        props || {},
        {
          stopPropagation() { this._stop = true; },
          preventDefault() { this.defaultPrevented = true; }
        }
      );
      let n = this;
      while (n) {
        for (const fn of [...(n._listeners[evt] || [])]) fn(ev);
        if (ev._stop) break;
        n = n.parentElement;
      }
      return ev;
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
    const m = /^([a-z0-9-]+)?(#[\w-]+)?((?:\.[\w-]+)*)$/i.exec(sel); // a tag may have hyphens (ytd-watch-flexy)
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
    const named = {};
    return {
      _named: named,
      addEventListener(evt, fn) {
        listeners.add(fn);
        (named[evt] = named[evt] || []).push(fn);
      },
      removeEventListener(evt, fn) {
        listeners.delete(fn);
        const arr = named[evt] || [];
        const i = arr.indexOf(fn);
        if (i >= 0) arr.splice(i, 1);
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
    createElementNS: (_ns, tag) => new FakeNode(tag),
    getElementById: (id) => {
      let hit = null;
      walk(root, (n) => {
        if (!hit && n._id === id) hit = n;
      });
      return hit;
    },
    querySelector: (sel) => find(sel),
    querySelectorAll: (sel) => {
      const hits = [];
      walk(root, (n) => {
        if (n !== root && matches(n, sel)) hits.push(n);
      });
      return hits;
    }
  });

  const posted = [];
  const win = Object.assign(trackedTarget(), {
    // Page and content script share the window's message channel, as in the browser.
    postMessage(data) {
      posted.push(data);
      for (const fn of [...(win._named.message || [])]) fn({ source: win, data });
    },
    __traductorForceHudPreview: true
  });
  win.window = win;

  const state = { failing: false, refuseTabMute: false, reply: null, lastError: null };
  const storage = Object.assign({}, opts.storage || {});
  // One per copy of the extension: a copy loaded again gets its own, and the old one's dies.
  function makeRuntime() {
  const runtime = {
    id: "extension-id",
    getManifest: () => ({ version: "1.2.0", version_name: "26.1220.1200" }),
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
      if (state.refuseTabMute && msg && msg.type === "traductor_tab_mute") {
        cb({ ok: false });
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
  return runtime;
  }
  const runtime = makeRuntime();

  const sandbox = {
    window: win,
    document: doc,
    chrome: { runtime },
    navigator: { platform: opts.platform || "Win32" },
    location: { pathname: "/watch", href: "https://www.youtube.com/watch?v=abc123", origin: "https://www.youtube.com" },
    localStorage: {
      getItem: (key) => (Object.prototype.hasOwnProperty.call(storage, key) ? storage[key] : null),
      setItem(key, value) {
        storage[key] = String(value);
      },
      removeItem(key) {
        delete storage[key];
      }
    },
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
    URL,
    console
  };
  if (opts.clock) {
    // A clock the test moves by hand: scripts only read Date.now().
    sandbox.Date = { now: () => opts.clock.now };
  }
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
    posted,
    storage,
    // Events the script listens for on the document itself (a drag goes on outside its box).
    fireDocument(evt, props) {
      const ev = Object.assign({ target: doc, button: 0, preventDefault() {}, stopPropagation() {} }, props || {});
      for (const fn of [...(doc._named[evt] || [])]) fn(ev);
    },
    // Events the script listens for on the window (resize, scroll).
    fireWindow(evt, props) {
      const ev = Object.assign({ target: win, preventDefault() {}, stopPropagation() {} }, props || {});
      for (const fn of [...(win._named[evt] || [])]) fn(ev);
    },
    win,
    location: sandbox.location,
    load() {
      vm.runInContext(source, sandbox, { filename: "content.js" });
    },
    // Runs another script in the same page (for example a MAIN-world script).
    run(text, filename) {
      vm.runInContext(text, sandbox, { filename });
    },
    tick() {
      for (const fn of [...intervals.values()]) fn();
    },
    // How many elements of the page carry this id (an id is meant to be one; a copy of the
    // script that left its pill behind makes two).
    count(id) {
      let n = 0;
      walk(root, (node) => {
        if (node._id === id) n += 1;
      });
      return n;
    },
    // The extension is loaded again (a new version of it) while the page is open: the script
    // already on the page loses its extension (its `chrome.runtime` is dead) and a new copy of
    // it runs in a world of its own, on the same page. `tick()` of what is returned fires the
    // new copy's timers; `env.tick()` still fires the old copy's.
    reloadExtension() {
      runtime.id = undefined;
      win.__traductorBridgeCleanup = undefined; // a new world does not see the old one's globals
      const timers = new Map();
      const world = Object.assign({}, sandbox, {
        chrome: { runtime: makeRuntime() },
        setInterval(fn) {
          const id = nextTimerId++;
          timers.set(id, fn);
          return id;
        },
        clearInterval(id) {
          timers.delete(id);
        }
      });
      vm.createContext(world);
      vm.runInContext(source, world, { filename: "content.js" });
      return {
        intervals: timers,
        tick() {
          for (const fn of [...timers.values()]) fn();
        }
      };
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

module.exports = { makePage, HUD_ID, CC_ID };
