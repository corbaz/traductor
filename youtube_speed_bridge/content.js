// Content script on youtube.com (Browser-First Full Control Pill + Big Bottom-Center Dual Subtitles):
// - Top-right controls: [▶ ON / ■ OFF] | [EN (orig) → ES] | [♂ ♀] | [Voice ▾] | [CC] | [↻] | [status]
// - Bottom-center large toggleable subtitles (Original top + Translated bottom) directly inside YouTube player.
// - STRICT zero-leak freeze (video.muted = true + pause + 0:00 hold) during startup, switching, and tab handoff.
// - The pill is built ONCE; every later render only patches the properties whose wanted value changed,
//   so buttons never flicker, never lose a click to a re-render and the pill never changes size.

(() => {
  if (typeof window.__traductorBridgeCleanup === "function") {
    try {
      window.__traductorBridgeCleanup();
    } catch (_e) {}
  }

  const HUD_ID = "traductor-yt-speed-hud";
  const MENU_ID = "traductor-yt-voice-menu";
  const CC_ID = "traductor-yt-captions-box";
  const STYLE_ID = "traductor-yt-hud-style";

  for (const oldId of [HUD_ID, MENU_ID, CC_ID, STYLE_ID]) {
    const el = document.getElementById(oldId);
    if (el && el.parentElement) {
      el.parentElement.removeChild(el);
    }
  }

  let dubbingThisTab = false;
  let inFlight = false;
  let inFlightSince = 0;
  let consecutiveErrors = 0;
  let appOffline = false;
  let boundVideo = null;
  let unbindVideo = null;
  let lastSeenUrl = "";
  let optimisticBusyUntil = 0;
  let optimisticBusyText = "";
  let lastTriggeredCaptionKey = "";
  let lastTriggeredCaptionAt = 0;
  let voiceMenuOpen = false;
  let dead = false;
  let timerId = null;
  const disposers = [];

  // Strict zero-leak freeze state (prevents video advancing or audio leaking during prepare/tab-switch!)
  let localHoldUntil = 0;
  let localHoldAt = 0;
  let serverHolding = false;
  let mutedByHold = false;

  // User toggle for big bottom-center subtitles (defaults ON)
  let ccEnabled = true;
  try {
    const savedCc = localStorage.getItem("traductor_cc_enabled");
    if (savedCc === "0") {
      ccEnabled = false;
    }
  } catch (_e) {}

  // Where the viewer dragged the subtitles box: its centre and its top, as fractions of the player.
  const CC_POSITION_KEY = "traductor_cc_position";
  let ccPosition = null;
  try {
    const savedPos = JSON.parse(localStorage.getItem(CC_POSITION_KEY) || "null");
    if (savedPos && Number.isFinite(savedPos.x) && Number.isFinite(savedPos.y)) {
      ccPosition = { x: savedPos.x, y: savedPos.y };
    }
  } catch (_e) {}

  let latestState = {
    session_state: "idle",
    owner: true, // false in a tab the app is not following
    direction: "en_to_es",
    voice_id: "es_ES-davefx-medium",
    voice_name: "David",
    voice_gender: "Male",
    subtitle_orig: "",
    subtitle_trans: "",
    voices: [
      { id: "es_ES-davefx-medium", name: "David", gender: "Male" },
      { id: "es_ES-sharvard-medium:0", name: "Pedro", gender: "Male" },
      { id: "es_AR-daniela-high", name: "Daniela HD", gender: "Female" },
      { id: "es_MX-claude-high", name: "Claudia HD", gender: "Female" },
      { id: "es_ES-sharvard-medium:1", name: "Natalia", gender: "Female" }
    ]
  };

  // What the pill should look like, as last told by a render (never reset by focus/visibility events).
  const hudModel = { visible: false, controlling: false, busyMessage: "" };
  const hudFlags = { visible: false, menuOpen: false, running: false, offline: false, busy: false };
  const ui = { hud: null, menu: null, cc: null };

  // ---------------------------------------------------------------------------
  // Patch-only DOM writes: remember the last value written to each node property.
  // ---------------------------------------------------------------------------
  const written = new Map();

  function lastWritten(node) {
    let rec = written.get(node);
    if (!rec) {
      rec = {};
      written.set(node, rec);
    }
    return rec;
  }

  function patchProp(node, prop, value) {
    const rec = lastWritten(node);
    if (rec[prop] === value) {
      return;
    }
    rec[prop] = value;
    node[prop] = value;
  }

  function patchStyle(node, prop, value) {
    const rec = lastWritten(node);
    const key = `style.${prop}`;
    if (rec[key] === value) {
      return;
    }
    rec[key] = value;
    node.style[prop] = value;
  }

  function patchAttr(node, name, value) {
    const rec = lastWritten(node);
    const key = `attr.${name}`;
    if (rec[key] === value) {
      return;
    }
    rec[key] = value;
    node.setAttribute(name, value);
  }

  function makeEl(tag, className, text) {
    const el = document.createElement(tag);
    if (className) {
      patchProp(el, "className", className);
    }
    if (text) {
      patchProp(el, "textContent", text);
    }
    return el;
  }

  function makeButton(className, action, title, text) {
    const btn = makeEl("button", className, text);
    btn.setAttribute("type", "button");
    btn.setAttribute("data-action", action);
    if (title) {
      patchProp(btn, "title", title);
    }
    return btn;
  }

  // ---------------------------------------------------------------------------
  // Lifecycle: every listener/timer this script registers is undone by cleanup().
  // ---------------------------------------------------------------------------
  function listen(target, evt, fn, opts) {
    target.addEventListener(evt, fn, opts);
    disposers.push(() => target.removeEventListener(evt, fn, opts));
  }

  function cleanup() {
    if (dead) {
      return;
    }
    dead = true;
    try {
      if (timerId !== null) {
        clearInterval(timerId);
      }
    } catch (_e) {}
    timerId = null;
    if (typeof unbindVideo === "function") {
      try {
        unbindVideo();
      } catch (_e) {}
      unbindVideo = null;
    }
    boundVideo = null;
    for (const undo of disposers.splice(0)) {
      try {
        undo();
      } catch (_e) {}
    }
    if (window.__traductorBridgeCleanup === cleanup) {
      window.__traductorBridgeCleanup = null;
    }
  }
  window.__traductorBridgeCleanup = cleanup;

  function contextAlive() {
    try {
      return Boolean(chrome && chrome.runtime && chrome.runtime.id);
    } catch (_e) {
      return false;
    }
  }

  function isInvalidatedError(err) {
    const msg = String((err && err.message) || err || "");
    return /context invalidated/i.test(msg);
  }

  // ---------------------------------------------------------------------------

  function isFreezeActive() {
    return serverHolding || Date.now() < localHoldUntil;
  }

  function enforceFreeze(video, sec) {
    if (!video) return;
    if (!video.muted) {
      video.muted = true;
      mutedByHold = true;
    }
    if (!video.paused) {
      video.pause();
    }
    if (typeof sec === "number" && Number.isFinite(sec)) {
      const clamped = Math.max(0, sec);
      if (Math.abs(video.currentTime - clamped) > 0.2) {
        video.currentTime = clamped;
      }
    }
  }

  function releaseFreeze(video) {
    serverHolding = false;
    localHoldUntil = 0;
    if (mutedByHold && video) {
      video.muted = false;
      mutedByHold = false;
    }
  }

  // --- YouTube's own audio track in the target language ---------------------------------
  // The page-world script (audio_tracks.js) reads and selects tracks; this side decides.
  const TRACK_QUERY_MS = 400;
  // A loaded video's track list is trusted as "no such track" this long after the player loaded it.
  const TRACK_SETTLE_MS = 2000;
  // A page whose player cannot list tracks at all (or never answers) is given up after this long.
  const TRACK_LOAD_MS = 6000;
  const TRACK_SELECT_MS = 5000; // our own selection is given this long to show up as current
  let audioReport = null; // last answer of the page-world script
  let audioQueryAt = 0;
  let audioVideoId = "";
  let audioVideoSince = 0;
  let audioReadySince = 0; // when the player first reported this video as loaded
  // Our own selection for one video and language: "landed" once the player shows it as current,
  // "released" once the viewer changes it by hand (or the player never applied it).
  const NO_AUTO_TRACK = { key: "", videoId: "", originalId: "", at: 0, landed: false, released: false };
  let autoTrack = NO_AUTO_TRACK;

  // The viewer's choice on a video that brings its own track in the target language:
  // "youtube" plays that track, "ours" dubs the video with our voices. Kept between visits.
  const AUDIO_SOURCE_KEY = "traductor_audio_source";
  let audioSource = "youtube";
  try {
    if (localStorage.getItem(AUDIO_SOURCE_KEY) === "ours") {
      audioSource = "ours";
    }
  } catch (_e) {}
  // While our dub runs on such a video it plays over the original track: the one we moved the
  // video to, and the viewer's own (previousId) to give back when the dub stops.
  const NO_FORCED_TRACK = { key: "", previousId: "", at: 0, landed: false };
  let forcedTrack = NO_FORCED_TRACK;

  function chooseAudioSource(source) {
    const next = source === "ours" ? "ours" : "youtube";
    if (next === audioSource) {
      return false;
    }
    audioSource = next;
    try {
      localStorage.setItem(AUDIO_SOURCE_KEY, next);
    } catch (_e) {}
    if (next === "youtube") {
      // A fresh choice: YouTube's track is selected again, whatever happened to it before.
      forcedTrack = NO_FORCED_TRACK;
      autoTrack = Object.assign({}, autoTrack, { key: "", landed: false, released: false });
    } else {
      forcedTrack = Object.assign({}, NO_FORCED_TRACK, { previousId: forcedTrack.previousId });
    }
    return true;
  }

  function pageVideoId() {
    try {
      const u = new URL(location.href);
      const v = u.searchParams.get("v");
      if (v) return v;
      const m = u.pathname.match(/^\/shorts\/([A-Za-z0-9_-]{11})/);
      return m ? m[1] : "";
    } catch (_e) {
      return "";
    }
  }

  function targetLang() {
    return latestState.direction === "es_to_en" ? "en" : "es";
  }

  function queryAudioTracks() {
    const now = Date.now();
    if (now - audioQueryAt < TRACK_QUERY_MS) {
      return;
    }
    audioQueryAt = now;
    window.postMessage({ type: "TRADUCTOR_AUDIO_TRACKS_QUERY" }, "*");
  }

  // What this video offers for the target language:
  //   "target"  the track playing is in the target language, or one is there for us to select
  //   "none"    there is no such track, or the viewer chose another one by hand
  //   "unknown" the player has not said yet
  function audioTrackView() {
    const videoId = pageVideoId();
    const lang = targetLang();
    const now = Date.now();
    if (videoId !== audioVideoId) {
      audioVideoId = videoId;
      audioVideoSince = now;
      audioReadySince = 0;
    }
    const view = {
      state: "unknown",
      name: "",
      pending: null,
      restore: null,
      available: false,
      currentIsTarget: false,
      videoId,
      key: `${videoId}:${lang}`
    };
    if (!videoId) {
      return view;
    }
    const r = audioReport;
    if (!r || r.videoId !== videoId || !r.ready) {
      // A player that is only slow to load stays "unknown" however long it takes. "None" is for
      // a page that will never tell: no answer at all, or a player that cannot list tracks.
      const cannotTell = !r || r.videoId !== videoId || !r.api;
      view.state = cannotTell && now - audioVideoSince >= TRACK_LOAD_MS ? "none" : "unknown";
      return view;
    }
    if (!audioReadySince) {
      audioReadySince = now;
    }
    const target = r.tracks.find((t) => t.lang === lang) || null;
    if (!target) {
      view.state = now - audioReadySince >= TRACK_SETTLE_MS ? "none" : "unknown";
      return view;
    }
    view.available = true;
    const current = r.tracks.find((t) => t.id === r.currentId) || null;
    if (audioSource === "ours") {
      const onTarget = Boolean(current) && current.lang === lang;
      if (onTarget && forcedTrack.key === view.key && forcedTrack.landed) {
        // We had moved the video to its original track and the target one plays again: the
        // viewer picked it in YouTube's own menu. Followed, never fought.
        chooseAudioSource("youtube");
      } else {
        view.name = target.name;
        view.state = "none";
        if (!onTarget) {
          if (forcedTrack.key === view.key) {
            forcedTrack.landed = true;
          }
        } else if (forcedTrack.key !== view.key || now - forcedTrack.at >= TRACK_SELECT_MS) {
          view.currentIsTarget = true;
          view.restore =
            r.tracks.find((t) => t.original && t.lang !== lang) ||
            r.tracks.find((t) => t.id === autoTrack.originalId && t.lang !== lang) ||
            r.tracks.find((t) => t.lang !== lang) ||
            null;
        }
        return view;
      }
    }
    if (current && current.lang === lang) {
      if (autoTrack.key === view.key) {
        autoTrack.landed = true;
      }
      view.state = "target";
      view.name = current.name;
      view.currentIsTarget = true;
      return view;
    }
    view.name = target.name;
    if (autoTrack.key !== view.key) {
      view.state = "target";
      view.pending = target;
      return view;
    }
    if (!autoTrack.released && !autoTrack.landed && now - autoTrack.at < TRACK_SELECT_MS) {
      view.state = "target"; // our selection is still taking effect
      return view;
    }
    // Our selection was playing and another track is now: the viewer went back by hand (or the
    // player never applied it). Followed, never overridden.
    autoTrack.released = true;
    view.state = "none";
    return view;
  }

  // Selects the target track once per video when the app says YouTube's own track is in use,
  // and gives the previous track back when the app is switched off.
  function followAudioTrack() {
    const view = audioTrackView();
    const session = latestState.session_state;
    if (audioSource === "ours" && (session === "active" || session === "preparing")) {
      // Our dub over a video that is playing its own dubbed track: back to the original one.
      if (view.restore && latestState.owner) {
        const sameVideo = forcedTrack.key === view.key || autoTrack.videoId === view.videoId;
        forcedTrack = {
          key: view.key,
          // The viewer's own track, unless it was us who had selected the one playing.
          previousId:
            forcedTrack.key === view.key
              ? forcedTrack.previousId
              : sameVideo && autoTrack.key
              ? ""
              : audioReport
              ? String(audioReport.currentId || "")
              : "",
          at: Date.now(),
          landed: false
        };
        autoTrack = NO_AUTO_TRACK;
        window.postMessage({ type: "TRADUCTOR_AUDIO_TRACK_SELECT", trackId: view.restore.id }, "*");
      }
      return;
    }
    if (session === "idle" && forcedTrack.key) {
      const forced = forcedTrack;
      forcedTrack = NO_FORCED_TRACK;
      if (forced.landed && forced.key === view.key && forced.previousId && latestState.owner) {
        window.postMessage({ type: "TRADUCTOR_AUDIO_TRACK_SELECT", trackId: forced.previousId }, "*");
      }
    }
    if (latestState.session_state === "native") {
      // Only the tab the app follows is touched: another tab keeps whatever it is playing.
      if (view.pending && latestState.owner) {
        // The track to give back is the viewer's own: kept when only the direction changed.
        const sameVideo = autoTrack.videoId === view.videoId && Boolean(autoTrack.originalId);
        autoTrack = {
          key: view.key,
          videoId: view.videoId,
          originalId: sameVideo ? autoTrack.originalId : audioReport ? String(audioReport.currentId || "") : "",
          at: Date.now(),
          landed: false,
          released: false
        };
        window.postMessage({ type: "TRADUCTOR_AUDIO_TRACK_SELECT", trackId: view.pending.id }, "*");
      }
      return;
    }
    if (latestState.session_state === "idle" && autoTrack.key) {
      const ours = autoTrack;
      autoTrack = NO_AUTO_TRACK;
      if (!ours.released && ours.key === view.key && view.currentIsTarget && ours.originalId) {
        window.postMessage({ type: "TRADUCTOR_AUDIO_TRACK_SELECT", trackId: ours.originalId }, "*");
      }
    }
  }

  function onPageMessage(event) {
    if (dead || event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_AUDIO_TRACKS") {
      const d = event.data;
      audioReport = {
        videoId: String(d.videoId || ""),
        ready: Boolean(d.ready),
        api: Boolean(d.api),
        tracks: Array.isArray(d.tracks) ? d.tracks.filter((t) => t && t.id) : [],
        currentId: String(d.currentId || "")
      };
      return;
    }
    if (event.data.type !== "TRADUCTOR_CAPTIONS_CAPTURED") {
      return;
    }
    const { videoId, lang, cues } = event.data;
    if (!videoId || !Array.isArray(cues) || cues.length === 0) {
      return;
    }
    if (!contextAlive()) {
      cleanup();
      return;
    }
    try {
      chrome.runtime.sendMessage(
        {
          type: "traductor_yt_captions",
          payload: { video_id: String(videoId), lang: String(lang || "en"), cues }
        },
        () => {
          try {
            void chrome.runtime.lastError;
          } catch (_e) {}
        }
      );
    } catch (err) {
      if (isInvalidatedError(err)) {
        cleanup();
      }
    }
  }
  listen(window, "message", onPageMessage);

  function ensureHudStyles() {
    if (document.getElementById(STYLE_ID)) {
      return;
    }
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      @keyframes traductor-spin {
        from { transform: rotate(0deg); }
        to { transform: rotate(360deg); }
      }
      #${HUD_ID} {
        opacity: 0.88;
        transition: opacity 0.16s ease;
      }
      #${HUD_ID}.tr-visible,
      .ytp-autohide #${HUD_ID}.tr-visible {
        display: inline-flex !important;
        visibility: visible !important;
        opacity: 0.88 !important;
        z-index: 2147483640 !important;
        pointer-events: auto !important;
      }
      #${HUD_ID}:hover, #${HUD_ID}.menu-open,
      .ytp-autohide #${HUD_ID}:hover, .ytp-autohide #${HUD_ID}.menu-open {
        opacity: 1 !important;
        background-color: rgba(15, 23, 42, 0.94) !important;
      }
      #${HUD_ID}.tr-running { border-color: rgba(248, 113, 113, 0.72) !important; }
      #${HUD_ID}.tr-offline { border-color: rgba(148, 163, 184, 0.5) !important; }
      #${HUD_ID} button:disabled {
        opacity: 0.45;
        cursor: default;
      }
      #${HUD_ID} .tr-sep {
        width: 1px;
        height: 15px;
        background: rgba(148, 163, 184, 0.3);
        display: inline-block;
        flex-shrink: 0;
      }
      #${HUD_ID} .tr-power {
        border: 1px solid #34D399;
        background: #10B981;
        color: #052E16;
        border-radius: 999px;
        padding: 2px 9px;
        min-width: 30px;
        justify-content: center;
        font-size: 11px;
        font-weight: 800;
        cursor: pointer;
        line-height: 1.5;
        display: inline-flex;
        align-items: center;
        gap: 4px;
        letter-spacing: 0.02em;
        transition: filter 0.14s ease;
      }
      #${HUD_ID} .tr-power:not(:disabled):hover {
        filter: brightness(1.08);
      }
      #${HUD_ID} .tr-power.running {
        border-color: #FBBF24;
        background: #F59E0B;
        color: #1C1917;
      }
      #${HUD_ID} .tr-stop {
        border: 1px solid #F87171;
        background: #EF4444;
        color: #FFFFFF;
        border-radius: 999px;
        padding: 2px 9px;
        min-width: 30px;
        font-size: 11px;
        font-weight: 800;
        cursor: pointer;
        line-height: 1.5;
        transition: filter 0.14s ease;
      }
      #${HUD_ID} .tr-stop:not(:disabled):hover {
        filter: brightness(1.08);
      }
      #${HUD_ID} .tr-stop:disabled {
        border-color: rgba(148, 163, 184, 0.25);
        background: transparent;
        color: #64748B;
        cursor: default;
      }
      #${HUD_ID} .tr-icon-btn {
        border: 1px solid rgba(148, 163, 184, 0.25);
        background: rgba(30, 41, 59, 0.72);
        color: #E2E8F0;
        border-radius: 999px;
        width: 23px;
        height: 22px;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 11px;
        cursor: pointer;
        padding: 0;
        transition: background-color 0.14s ease, color 0.14s ease;
      }
      #${HUD_ID} .tr-icon-btn:not(:disabled):hover {
        background: rgba(51, 65, 85, 0.98);
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-chip {
        border: 1px solid rgba(148, 163, 184, 0.32);
        background: rgba(30, 41, 59, 0.85);
        color: #E2E8F0;
        border-radius: 999px;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 700;
        cursor: pointer;
        line-height: 1.5;
        white-space: nowrap;
        transition: background-color 0.14s ease, color 0.14s ease;
      }
      #${HUD_ID} .tr-chip.tr-voice {
        max-width: 112px;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      #${HUD_ID} .tr-chip:not(:disabled):hover {
        background: rgba(51, 65, 85, 0.98);
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-chip.cc-on {
        background: rgba(16, 185, 129, 0.22);
        border-color: #34D399;
        color: #34D399;
      }
      #${HUD_ID} .tr-seg {
        display: inline-flex;
        align-items: center;
        background: rgba(15, 23, 42, 0.85);
        border: 1px solid rgba(148, 163, 184, 0.3);
        border-radius: 999px;
        padding: 1px;
        gap: 2px;
      }
      #${HUD_ID} .tr-seg-btn {
        border: none;
        background: transparent;
        color: #94A3B8;
        border-radius: 999px;
        padding: 1px 7px;
        font-size: 11px;
        font-weight: 700;
        cursor: pointer;
        line-height: 1.45;
        transition: background-color 0.14s ease, color 0.14s ease;
      }
      #${HUD_ID} .tr-seg-btn:not(:disabled):hover {
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-seg-btn.active {
        background: #10B981;
        color: #052E16;
      }
      #${HUD_ID} .tr-status {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        box-sizing: border-box;
        min-width: 150px;
        max-width: 150px;
        overflow: hidden;
        flex-shrink: 0;
      }
      #${HUD_ID} .tr-status-text {
        flex: 1 1 auto;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        font-size: 11px;
        color: #94A3B8;
      }
      #${HUD_ID} .tr-status.tr-busy .tr-status-text { color: #FDE68A; }
      #${HUD_ID} .tr-status.tr-offline .tr-status-text { color: #FCA5A5; }
      #${HUD_ID} .tr-spinner {
        width: 12px;
        height: 12px;
        box-sizing: border-box;
        border: 2px solid rgba(251, 191, 36, 0.3);
        border-top-color: #FBBF24;
        border-radius: 50%;
        display: inline-block;
        flex-shrink: 0;
        visibility: hidden;
        animation: traductor-spin 0.75s linear infinite;
      }
      #${HUD_ID} .tr-status.tr-busy .tr-spinner { visibility: visible; }
      #${MENU_ID} {
        position: absolute;
        top: 44px;
        right: 14px;
        z-index: 80;
        min-width: 174px;
        background: rgba(15, 23, 42, 0.97);
        border: 1px solid rgba(52, 211, 153, 0.5);
        border-radius: 10px;
        padding: 5px;
        display: none;
        flex-direction: column;
        gap: 3px;
        box-shadow: 0 10px 26px rgba(0, 0, 0, 0.65);
        backdrop-filter: blur(10px);
        font-family: 'Segoe UI', Roboto, Arial, sans-serif;
      }
      #${MENU_ID} .tr-menu-hdr {
        font-size: 10px;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: #94A3B8;
        padding: 3px 8px 4px 8px;
      }
      #${MENU_ID} .tr-menu-item {
        border: none;
        background: transparent;
        color: #E2E8F0;
        border-radius: 7px;
        padding: 6px 9px;
        font-size: 12px;
        font-weight: 600;
        text-align: left;
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
      }
      #${MENU_ID} .tr-menu-item:hover {
        background: rgba(51, 65, 85, 0.88);
        color: #FFFFFF;
      }
      #${MENU_ID} .tr-menu-item.selected {
        background: rgba(16, 185, 129, 0.2);
        color: #34D399;
      }
      #${CC_ID} {
        position: absolute;
        bottom: 58px;
        left: 50%;
        transform: translateX(-50%);
        max-width: 86%;
        min-width: 280px;
        z-index: 2147483635 !important;
        display: none;
        flex-direction: column;
        align-items: center;
        gap: 4px;
        padding: 10px 20px;
        border-radius: 10px;
        background: rgba(8, 12, 22, 0.84);
        border: 1px solid rgba(148, 163, 184, 0.24);
        box-shadow: 0 8px 26px rgba(0, 0, 0, 0.65);
        backdrop-filter: blur(6px);
        pointer-events: auto;
        cursor: move;
        user-select: none;
        text-align: center;
        font-family: 'Segoe UI', Roboto, Arial, sans-serif;
      }
      #${CC_ID}.tr-cc-visible,
      .ytp-autohide #${CC_ID}.tr-cc-visible {
        display: flex !important;
        visibility: visible !important;
        opacity: 1 !important;
      }
      #${CC_ID} .tr-cc-orig {
        font-size: 20px;
        font-weight: 600;
        line-height: 1.3;
        color: #F8FAFC;
        text-shadow: 0 2px 4px rgba(0, 0, 0, 0.85);
      }
      #${CC_ID} .tr-cc-trans {
        font-size: 23px;
        font-weight: 700;
        line-height: 1.3;
        color: #34D399;
        text-shadow: 0 2px 4px rgba(0, 0, 0, 0.85);
      }
      #${CC_ID} .tr-cc-tag {
        font-size: 11px;
        font-weight: 800;
        letter-spacing: 0.04em;
        opacity: 0.72;
        margin-right: 7px;
        vertical-align: middle;
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function findPlayer() {
    return (
      document.querySelector("#movie_player") ||
      document.querySelector(".html5-video-player")
    );
  }

  function findMainVideo() {
    return (
      document.querySelector("video.html5-main-video") ||
      document.querySelector("video")
    );
  }

  // ---------------------------------------------------------------------------
  // Pill classes: one composed className, written only when it changes.
  // ---------------------------------------------------------------------------
  function applyHudClass() {
    if (!ui.hud) {
      return;
    }
    const parts = ["tr-hud"];
    if (hudFlags.visible) parts.push("tr-visible");
    if (hudFlags.menuOpen) parts.push("menu-open");
    if (hudFlags.running) parts.push("tr-running");
    if (hudFlags.offline) parts.push("tr-offline");
    if (hudFlags.busy) parts.push("tr-busy");
    patchProp(ui.hud, "className", parts.join(" "));
  }

  function closeVoiceMenu() {
    voiceMenuOpen = false;
    hudFlags.menuOpen = false;
    if (ui.menu) {
      patchStyle(ui.menu, "display", "none");
    }
    applyHudClass();
  }

  // ---------------------------------------------------------------------------
  // Captions box (built once; text patched only when it changes)
  // ---------------------------------------------------------------------------
  function ensureCcBox(player) {
    if (!ui.cc) {
      const box = makeEl("div", "");
      box.id = CC_ID;
      const origTag = makeEl("span", "tr-cc-tag");
      const origText = makeEl("span", "");
      const origRow = makeEl("div", "tr-cc-orig");
      origRow.appendChild(origTag);
      origRow.appendChild(origText);
      const transTag = makeEl("span", "tr-cc-tag");
      const transText = makeEl("span", "");
      const transRow = makeEl("div", "tr-cc-trans");
      transRow.appendChild(transTag);
      transRow.appendChild(transText);
      box.appendChild(origRow);
      box.appendChild(transRow);
      ui.cc = { box, origRow, origTag, origText, transRow, transTag, transText };
      patchProp(box, "title", "Drag to move · double-click to put it back");
      makeCcBoxMovable(box);
    }
    if (ui.cc.box.parentElement !== player) {
      player.appendChild(ui.cc.box);
    }
    return ui.cc;
  }

  function placeCcBox() {
    if (!ui.cc) {
      return;
    }
    const box = ui.cc.box;
    if (!ccPosition) {
      patchStyle(box, "left", "");
      patchStyle(box, "top", "");
      patchStyle(box, "bottom", "");
      return;
    }
    const percent = (v) => `${Math.round(v * 1000) / 10}%`;
    patchStyle(box, "left", percent(ccPosition.x));
    patchStyle(box, "top", percent(ccPosition.y));
    patchStyle(box, "bottom", "auto");
  }

  function saveCcPosition() {
    try {
      if (ccPosition) {
        localStorage.setItem(CC_POSITION_KEY, JSON.stringify(ccPosition));
      } else {
        localStorage.removeItem(CC_POSITION_KEY);
      }
    } catch (_e) {}
  }

  // The viewer drags the box wherever it does not get in the way; it never leaves the player.
  function makeCcBoxMovable(box) {
    let drag = null;
    for (const evt of ["click", "mouseup"]) {
      box.addEventListener(evt, (e) => e.stopPropagation());
    }
    box.addEventListener("mousedown", (e) => {
      e.stopPropagation();
      const player = box.parentElement;
      if (dead || e.button !== 0 || !player) {
        return;
      }
      if (typeof e.preventDefault === "function") {
        e.preventDefault();
      }
      const area = player.getBoundingClientRect();
      const rect = box.getBoundingClientRect();
      if (!(area.width > 0 && area.height > 0)) {
        return;
      }
      drag = {
        area,
        width: rect.width,
        height: rect.height,
        centreX: rect.left + rect.width / 2 - e.clientX,
        topY: rect.top - e.clientY
      };
    });
    box.addEventListener("dblclick", (e) => {
      e.stopPropagation();
      drag = null;
      ccPosition = null;
      saveCcPosition();
      placeCcBox();
    });
    listen(document, "mousemove", (e) => {
      if (!drag) {
        return;
      }
      const { area, width, height } = drag;
      const half = Math.min(0.5, width / area.width / 2);
      const lowest = Math.max(0, 1 - height / area.height);
      const x = (e.clientX + drag.centreX - area.left) / area.width;
      const y = (e.clientY + drag.topY - area.top) / area.height;
      const round = (v) => Math.round(v * 1000) / 1000;
      ccPosition = {
        x: round(Math.min(1 - half, Math.max(half, x))),
        y: round(Math.min(lowest, Math.max(0, y)))
      };
      placeCcBox();
    });
    listen(document, "mouseup", () => {
      if (drag) {
        drag = null;
        saveCcPosition();
      }
    });
  }

  function renderSubtitlesBox(visible) {
    const player = findPlayer();
    if (!player) {
      return;
    }
    const cc = ensureCcBox(player);
    placeCcBox();
    const orig = String(latestState.subtitle_orig || "").trim();
    const trans = String(latestState.subtitle_trans || "").trim();
    const shouldShow = visible && ccEnabled && Boolean(orig || trans);
    patchProp(cc.box, "className", shouldShow ? "tr-cc-visible" : "");
    if (!shouldShow) {
      return;
    }
    const srcTag = latestState.direction === "es_to_en" ? "ES" : "EN";
    const tgtTag = latestState.direction === "es_to_en" ? "EN" : "ES";
    patchStyle(cc.origRow, "display", orig ? "" : "none");
    patchStyle(cc.transRow, "display", trans ? "" : "none");
    patchProp(cc.origTag, "textContent", srcTag);
    patchProp(cc.origText, "textContent", orig);
    patchProp(cc.transTag, "textContent", tgtTag);
    patchProp(cc.transText, "textContent", trans);
  }

  // ---------------------------------------------------------------------------
  // Voice menu: item buttons are rebuilt only when the voice list itself changes.
  // ---------------------------------------------------------------------------
  let menuItemsSig = "";
  let menuItems = [];

  function ensureMenuElement(player) {
    if (!ui.menu) {
      const menu = makeEl("div", "");
      menu.id = MENU_ID;
      patchStyle(menu, "display", "none");
      for (const evt of ["click", "mousedown", "mouseup", "dblclick"]) {
        menu.addEventListener(evt, (e) => e.stopPropagation());
      }
      menu.addEventListener("click", (e) => {
        if (dead) return;
        const item = e.target && e.target.closest ? e.target.closest("[data-voice-id]") : null;
        if (!item) return;
        const vid = item.getAttribute("data-voice-id");
        const vname = item.getAttribute("data-voice-name") || "voice";
        closeVoiceMenu();
        if (vid) {
          if (latestState.session_state === "native") {
            chooseAudioSource("ours"); // one of our voices was asked for: our dub it is
          }
          optimisticBusyText = `Switching to ${vname}...`;
          optimisticBusyUntil = Date.now() + 3500;
          paintHud();
          sendSync("voice_select", true, { voice_select: vid });
        }
      });
      ui.menuHeader = makeEl("div", "tr-menu-hdr");
      menu.appendChild(ui.menuHeader);
      ui.menu = menu;
    }
    if (ui.menu.parentElement !== player) {
      player.appendChild(ui.menu);
    }
    return ui.menu;
  }

  function renderVoiceDropdown() {
    const player = findPlayer();
    if (!player) {
      return;
    }
    const menu = ensureMenuElement(player);

    const gender = latestState.voice_gender === "Female" ? "Female" : "Male";
    const langTag = latestState.direction === "es_to_en" ? "English" : "Spanish";
    const allVoices = Array.isArray(latestState.voices) ? latestState.voices : [];
    const filtered = allVoices.filter((v) => v && v.gender === gender);
    const list = filtered.length ? filtered : allVoices;

    patchProp(ui.menuHeader, "textContent", `${langTag} • ${gender}`);

    const sig = list.map((v) => `${v.id || ""}\u0001${v.label || v.name || v.id || ""}`).join("\u0002");
    if (sig !== menuItemsSig) {
      menuItemsSig = sig;
      for (const old of menuItems) {
        menu.removeChild(old.btn);
        written.delete(old.btn);
      }
      menuItems = list.map((v) => {
        const name = String(v.name || v.id || "");
        const btn = makeEl("button", "tr-menu-item");
        btn.setAttribute("type", "button");
        btn.setAttribute("data-voice-id", String(v.id || ""));
        btn.setAttribute("data-voice-name", name);
        // The label also says where the voice comes from ("Dalia · Mexico", "Claudia · offline").
        const label = makeEl("span", "", String(v.label || name));
        const mark = makeEl("span", "");
        btn.appendChild(label);
        btn.appendChild(mark);
        menu.appendChild(btn);
        return { id: v.id, btn, mark };
      });
    }
    for (const item of menuItems) {
      const isSel = item.id === latestState.voice_id;
      patchProp(item.btn, "className", isSel ? "tr-menu-item selected" : "tr-menu-item");
      patchProp(item.mark, "textContent", isSel ? "✓" : "");
    }
    patchStyle(menu, "display", "flex");
    hudFlags.menuOpen = true;
    applyHudClass();
  }

  function onDocClick() {
    if (voiceMenuOpen) {
      closeVoiceMenu();
    }
  }
  listen(document, "click", onDocClick);

  // ---------------------------------------------------------------------------
  // The pill: created once, kept for its whole life.
  // ---------------------------------------------------------------------------
  function buildHud() {
    const hud = document.createElement("div");
    hud.id = HUD_ID;
    Object.assign(hud.style, {
      position: "absolute",
      top: "12px",
      right: "14px",
      zIndex: "75",
      display: "none",
      alignItems: "center",
      gap: "5px",
      padding: "4px 8px",
      borderRadius: "999px",
      backgroundColor: "rgba(15, 23, 42, 0.84)",
      border: "1px solid rgba(52, 211, 153, 0.52)",
      color: "#F8FAFC",
      fontFamily: "'Segoe UI', Roboto, Arial, sans-serif",
      fontSize: "11.5px",
      fontWeight: "600",
      pointerEvents: "auto",
      userSelect: "none",
      boxShadow: "0 4px 16px rgba(0, 0, 0, 0.5)",
      backdropFilter: "blur(8px)"
    });
    ui.hud = hud;

    const power = makeButton("tr-power", "play_pause", "Start live dubbing", "▶");
    const stop = makeButton("tr-stop", "stop", "Stop dubbing & restore audio", "■");
    // Both directions stay on show, so it is plain that there is another one to pick.
    const dirToSpanish = makeButton("tr-seg-btn active", "set_dir", "English video, dubbed in Spanish", "EN → ES");
    dirToSpanish.setAttribute("data-dir", "en_to_es");
    const dirToEnglish = makeButton("tr-seg-btn", "set_dir", "Spanish video, dubbed in English", "ES → EN");
    dirToEnglish.setAttribute("data-dir", "es_to_en");
    const dirSeg = makeEl("span", "tr-seg");
    dirSeg.appendChild(dirToSpanish);
    dirSeg.appendChild(dirToEnglish);
    // Only on a video that brings its own track in the target language: which one is heard.
    const sourceOurs = makeButton("tr-seg-btn", "set_audio", "Dub this video with our voices", "Our dub");
    sourceOurs.setAttribute("data-audio", "ours");
    const sourceYoutube = makeButton(
      "tr-seg-btn active",
      "set_audio",
      "Play YouTube's own audio track in this language",
      "YouTube audio"
    );
    sourceYoutube.setAttribute("data-audio", "youtube");
    const sourceSeg = makeEl("span", "tr-seg");
    sourceSeg.appendChild(sourceOurs);
    sourceSeg.appendChild(sourceYoutube);
    patchStyle(sourceSeg, "display", "none");
    const male = makeButton("tr-seg-btn active", "gender", "Dub with a male voice", "Male voice");
    male.setAttribute("data-gender", "Male");
    const female = makeButton("tr-seg-btn", "gender", "Dub with a female voice", "Female voice");
    female.setAttribute("data-gender", "Female");
    const seg = makeEl("span", "tr-seg");
    seg.appendChild(male);
    seg.appendChild(female);
    const voice = makeButton("tr-chip tr-voice", "toggle_voices", "Choose voice", "David ▾");
    const cc = makeButton("tr-chip cc-on", "toggle_cc", "Hide subtitles", "CC");
    const restart = makeButton("tr-icon-btn", "restart", "Restart from 0:00", "↻");

    const status = makeEl("span", "tr-status");
    const spinner = makeEl("span", "tr-spinner");
    const statusText = makeEl("span", "tr-status-text");
    statusText.setAttribute("data-role", "status");
    status.appendChild(spinner);
    status.appendChild(statusText);

    hud.appendChild(power);
    hud.appendChild(stop);
    hud.appendChild(makeEl("span", "tr-sep"));
    hud.appendChild(dirSeg);
    hud.appendChild(sourceSeg);
    hud.appendChild(seg);
    hud.appendChild(voice);
    hud.appendChild(cc);
    hud.appendChild(restart);
    hud.appendChild(makeEl("span", "tr-sep"));
    hud.appendChild(status);

    ui.parts = {
      power,
      stop,
      dirToSpanish,
      dirToEnglish,
      sourceSeg,
      sourceOurs,
      sourceYoutube,
      male,
      female,
      voice,
      cc,
      restart,
      status,
      statusText
    };

    for (const evt of ["click", "mousedown", "mouseup", "dblclick"]) {
      hud.addEventListener(evt, (e) => e.stopPropagation());
    }
    hud.addEventListener("click", onHudClick);
    return hud;
  }

  function ensureHudElement() {
    ensureHudStyles();
    const player = findPlayer();
    if (!player) {
      return null;
    }
    if (!ui.hud) {
      buildHud();
    }
    // Re-attach (never rebuild) when YouTube replaced #movie_player.
    if (ui.hud.parentElement !== player) {
      player.appendChild(ui.hud);
    }
    return ui.hud;
  }

  function onHudClick(e) {
    if (dead) {
      return;
    }
    const target = e.target && e.target.closest ? e.target.closest("[data-action]") : null;
    if (!target || target.disabled) {
      return;
    }
    const action = target.getAttribute("data-action");
    const video = findMainVideo();

    // While busy or offline the controls keep their place but ignore clicks (play and stop decide for themselves).
    if (action !== "play_pause" && action !== "stop" && (hudFlags.busy || hudFlags.offline)) {
      return;
    }

    const session = latestState.session_state;
    const dubbing = session === "active" || session === "native";
    const isRunning = dubbing || session === "preparing";

    if (action === "play_pause") {
      closeVoiceMenu();
      if (hudFlags.offline || session === "preparing") {
        return;
      }
      if (dubbing) {
        // The dub stays on: this is YouTube's own play and pause, and the dub follows the video.
        if (video && !isFreezeActive()) {
          if (video.paused) {
            const playing = video.play();
            if (playing && typeof playing.catch === "function") {
              playing.catch(() => {});
            }
          } else {
            video.pause();
          }
        }
        paintHud();
        return;
      }
      // A video that brings its own track in the target language is not dubbed: nothing to prepare.
      const ownTrack = audioTrackView().state === "target";
      optimisticBusyText = ownTrack ? "YouTube audio..." : "Preparing 0:00...";
      optimisticBusyUntil = Date.now() + (ownTrack ? 3000 : 8000);
      if (video && !ownTrack) {
        // STRICT ZERO-LEAK: immediately mute, freeze, and rewind to 0:00 in browser!
        localHoldAt = 0;
        localHoldUntil = Date.now() + 20000;
        enforceFreeze(video, 0);
      }
      paintHud();
      sendSync("toggle_power", true, { power_action: "start" });
      return;
    }
    if (action === "stop") {
      closeVoiceMenu();
      if (hudFlags.offline || !(isRunning || hudModel.controlling)) {
        return;
      }
      optimisticBusyText = "Stopping...";
      optimisticBusyUntil = Date.now() + 8000;
      if (video) {
        releaseFreeze(video);
      }
      paintHud();
      sendSync("toggle_power", true, { power_action: "stop" });
      return;
    }
    if (action === "toggle_cc") {
      closeVoiceMenu();
      ccEnabled = !ccEnabled;
      try {
        localStorage.setItem("traductor_cc_enabled", ccEnabled ? "1" : "0");
      } catch (_e) {}
      paintHud();
      renderSubtitlesBox(true);
      return;
    }
    if (action === "restart") {
      closeVoiceMenu();
      optimisticBusyText = "Restarting 0:00...";
      optimisticBusyUntil = Date.now() + 3000;
      if (video) {
        video.currentTime = 0;
      }
      paintHud();
      sendSync("restart_video", true);
      return;
    }
    if (action === "set_dir") {
      closeVoiceMenu();
      const nextDir = target.getAttribute("data-dir") === "es_to_en" ? "es_to_en" : "en_to_es";
      const current = latestState.direction === "es_to_en" ? "es_to_en" : "en_to_es";
      if (nextDir === current) {
        return;
      }
      optimisticBusyText =
        nextDir === "es_to_en" ? "ES (orig) → EN..." : "EN (orig) → ES...";
      optimisticBusyUntil = Date.now() + 6000;
      if (latestState.session_state === "active" && video) {
        localHoldAt = 0;
        localHoldUntil = Date.now() + 20000;
        enforceFreeze(video, 0);
      }
      paintHud();
      sendSync("direction_switch", true, { direction_switch: nextDir });
      return;
    }
    if (action === "set_audio") {
      closeVoiceMenu();
      const wanted = target.getAttribute("data-audio") === "ours" ? "ours" : "youtube";
      const inUse = session === "native" ? "youtube" : isRunning ? "ours" : audioSource;
      chooseAudioSource(wanted);
      if (wanted === inUse) {
        paintHud();
        return;
      }
      if (session === "native" || isRunning) {
        // The app moves between its dub and YouTube's track as soon as it hears of the choice.
        optimisticBusyText = wanted === "ours" ? "Preparing 0:00..." : "YouTube audio...";
        optimisticBusyUntil = Date.now() + (wanted === "ours" ? 8000 : 3000);
        if (wanted === "ours" && video) {
          localHoldAt = 0;
          localHoldUntil = Date.now() + 20000;
          enforceFreeze(video, 0);
        }
      }
      paintHud();
      sendSync("tick", true);
      return;
    }
    if (action === "gender") {
      closeVoiceMenu();
      const chosen = target.getAttribute("data-gender");
      if (chosen === "Male" || chosen === "Female") {
        if (session === "native") {
          chooseAudioSource("ours"); // one of our voices was asked for: our dub it is
        }
        optimisticBusyText = chosen === "Female" ? "Female voice..." : "Male voice...";
        optimisticBusyUntil = Date.now() + 3500;
        paintHud();
        sendSync("gender_switch", true, { gender_switch: chosen });
      }
      return;
    }
    if (action === "toggle_voices") {
      if (voiceMenuOpen) {
        closeVoiceMenu();
      } else {
        voiceMenuOpen = true;
        renderVoiceDropdown();
      }
    }
  }

  // Store what the pill should show and paint it. Callers pass server/optimistic state only.
  function renderHud(visible, controlling, busyMessage) {
    hudModel.visible = visible;
    hudModel.controlling = controlling;
    hudModel.busyMessage = busyMessage || "";
    paintHud();
  }

  // Compute the wanted value of every dynamic property and patch only the ones that differ.
  function paintHud() {
    if (dead) {
      return;
    }
    const hud = ensureHudElement();
    if (!hud) {
      return;
    }
    if (!hudModel.visible) {
      closeVoiceMenu();
      hudFlags.visible = false;
      applyHudClass();
      renderSubtitlesBox(false);
      return;
    }

    const offline = appOffline;
    const activeBusy = offline
      ? ""
      : hudModel.busyMessage || (Date.now() < optimisticBusyUntil ? optimisticBusyText : "");
    const busy = Boolean(activeBusy);
    const native = !offline && latestState.session_state === "native";
    const isRunning =
      !offline && (hudModel.controlling || latestState.session_state === "active" || native);
    const gender = latestState.voice_gender === "Female" ? "Female" : "Male";
    const toEnglish = latestState.direction === "es_to_en";
    const preparing = !offline && latestState.session_state === "preparing";
    const video = findMainVideo();
    // The first button mirrors YouTube's own: a pause while the video plays, a play while it waits.
    const playing = isRunning && !preparing && Boolean(video) && !video.paused;
    const paused = isRunning && !preparing && !busy && !playing;
    const voiceShort = String(latestState.voice_name || "Voice");
    const locked = busy || offline;
    const noVoice = locked || native; // nothing of ours to show or restart on YouTube's own track
    const trackView = audioTrackView();
    const sourceInUse = native ? "youtube" : isRunning || preparing ? "ours" : audioSource;
    const p = ui.parts;

    if (busy) {
      closeVoiceMenu();
    }
    hudFlags.visible = true;
    hudFlags.running = isRunning;
    hudFlags.offline = offline;
    hudFlags.busy = busy;
    applyHudClass();
    patchAttr(
      hud,
      "data-state",
      offline ? "offline" : busy ? "busy" : paused ? "paused" : isRunning ? "running" : "idle"
    );

    patchProp(p.power, "className", playing ? "tr-power running" : "tr-power");
    patchProp(p.power, "textContent", playing ? "⏸" : "▶");
    patchProp(p.power, "title", playing ? "Pause" : isRunning ? "Play" : "Start live dubbing");
    patchProp(p.power, "disabled", offline || preparing || (busy && isRunning));
    patchProp(p.stop, "title", native ? "Go back to the original audio" : "Stop dubbing & restore audio");
    patchProp(p.stop, "disabled", offline || !(isRunning || preparing));

    patchProp(p.dirToSpanish, "className", toEnglish ? "tr-seg-btn" : "tr-seg-btn active");
    patchProp(p.dirToSpanish, "disabled", locked);
    patchProp(p.dirToEnglish, "className", toEnglish ? "tr-seg-btn active" : "tr-seg-btn");
    patchProp(p.dirToEnglish, "disabled", locked);
    patchStyle(p.sourceSeg, "display", trackView.available ? "inline-flex" : "none");
    patchProp(p.sourceOurs, "className", sourceInUse === "ours" ? "tr-seg-btn active" : "tr-seg-btn");
    patchProp(p.sourceOurs, "disabled", locked);
    patchProp(p.sourceYoutube, "className", sourceInUse === "youtube" ? "tr-seg-btn active" : "tr-seg-btn");
    patchProp(p.sourceYoutube, "disabled", locked);
    // The voices stay within reach on YouTube's own track: choosing one chooses our dub.
    patchProp(p.male, "className", gender === "Male" ? "tr-seg-btn active" : "tr-seg-btn");
    patchProp(p.male, "disabled", locked);
    patchProp(p.female, "className", gender === "Female" ? "tr-seg-btn active" : "tr-seg-btn");
    patchProp(p.female, "disabled", locked);
    patchProp(p.voice, "textContent", `${voiceShort} ▾`);
    patchProp(p.voice, "disabled", locked);
    patchProp(p.cc, "className", ccEnabled ? "tr-chip cc-on" : "tr-chip");
    patchProp(p.cc, "title", ccEnabled ? "Hide subtitles" : "Show subtitles");
    patchProp(p.cc, "disabled", noVoice);
    patchProp(p.restart, "disabled", noVoice);

    const nativeText = native && !busy ? `YouTube audio · ${targetLang().toUpperCase()}` : "";
    const statusText = offline ? "App not running" : activeBusy || nativeText;
    const trackName = nativeText ? trackView.name : "";
    patchProp(p.status, "className", `tr-status${busy ? " tr-busy" : ""}${offline ? " tr-offline" : ""}`);
    patchProp(p.statusText, "textContent", statusText);
    patchProp(
      p.statusText,
      "title",
      nativeText ? `Playing YouTube's own audio track${trackName ? `: ${trackName}` : ""}` : statusText
    );

    if (voiceMenuOpen) {
      renderVoiceDropdown();
    }
  }

  function bindVideoEvents(video) {
    if (!video || video === boundVideo) {
      return;
    }
    if (typeof unbindVideo === "function") {
      unbindVideo();
      unbindVideo = null;
    }
    boundVideo = video;
    const undo = [];
    const on = (evtName, fn, opts) => {
      video.addEventListener(evtName, fn, opts);
      undo.push(() => video.removeEventListener(evtName, fn, opts));
    };
    on(
      "play",
      () => {
        if (dead) return;
        // STRICT ZERO-LEAK GUARD 1: block YouTube auto-resuming while preparing!
        if (isFreezeActive()) {
          enforceFreeze(video, localHoldAt);
          return;
        }
        // STRICT ZERO-LEAK GUARD 2: if user switches to a new tab and clicks Play while Traductor
        // is already ACTIVE on another tab, freeze & mute this new tab at 0:00 immediately!
        if (
          document.visibilityState === "visible" &&
          latestState.session_state === "active" &&
          !dubbingThisTab
        ) {
          localHoldAt = 0;
          localHoldUntil = Date.now() + 15000;
          optimisticBusyText = "Loading new video...";
          optimisticBusyUntil = Date.now() + 15000;
          enforceFreeze(video, 0);
          renderHud(true, false, optimisticBusyText);
          sendSync("video_changed", true);
          return;
        }
        paintHud(); // YouTube's own play shows on the pill at once
        sendSync("play", true);
      },
      { passive: true }
    );
    for (const evtName of ["pause", "seeking", "seeked"]) {
      on(
        evtName,
        () => {
          if (!dead) {
            if (evtName === "pause") {
              paintHud(); // YouTube's own pause shows on the pill at once
            }
            sendSync(evtName, true);
          }
        },
        { passive: true }
      );
    }
    unbindVideo = () => {
      for (const fn of undo.splice(0)) {
        try {
          fn();
        } catch (_e) {}
      }
    };
  }

  function isYouTubeVideoPage() {
    const path = location.pathname || "";
    return (
      path.startsWith("/watch") ||
      path.startsWith("/shorts") ||
      path.startsWith("/live") ||
      Boolean(window.__traductorForceHudPreview)
    );
  }

  // One failed reply/attempt. Only after the threshold the pill shows a STEADY "App not running" state.
  function noteSyncFailure(video) {
    consecutiveErrors += 1;
    // Never flicker on a single slow tick — only after 6 consecutive failures (~2s offline)!
    if (consecutiveErrors >= 6) {
      appOffline = true;
      dubbingThisTab = false;
      releaseFreeze(video);
      renderHud(true, false, "");
      renderSubtitlesBox(false);
    }
  }

  function sendSync(eventName, urgent, extraFields) {
    if (dead) {
      return;
    }
    // Extension reloaded/removed: this orphan script must stop everything and never touch the pill again.
    if (!contextAlive()) {
      cleanup();
      return;
    }
    // Recover automatically if a previous Chrome service-worker message stalled
    if (inFlight && Date.now() - inFlightSince > 2200) {
      inFlight = false;
    }
    if (inFlight && !urgent) {
      return;
    }
    const video = findMainVideo();
    if (!isYouTubeVideoPage() || !video) {
      dubbingThisTab = false;
      releaseFreeze(video);
      renderHud(false, false, "");
      return;
    }

    const isVisible = document.visibilityState === "visible";
    // Dormant paused background tabs skip polling to avoid multi-tab interference,
    // WITHOUT destroying the pill DOM so switching back shows it instantaneously!
    if (!isVisible && video.paused && !urgent) {
      dubbingThisTab = false;
      return;
    }

    bindVideoEvents(video);
    const currentUrl = location.href;
    const urlChanged = Boolean(lastSeenUrl && currentUrl !== lastSeenUrl);
    lastSeenUrl = currentUrl;

    // STRICT ZERO-LEAK GUARD 3: SPA playlist click on active tab immediately freezes new video at 0:00!
    if (urlChanged && latestState.session_state === "active") {
      localHoldAt = 0;
      localHoldUntil = Date.now() + 15000;
      optimisticBusyText = "Loading new video...";
      optimisticBusyUntil = Date.now() + 15000;
      enforceFreeze(video, 0);
    }

    queryAudioTracks();
    const trackView = audioTrackView();
    const extra = extraFields || {};
    const effectiveEvent = extra.power_action
      ? "toggle_power"
      : extra.gender_switch
      ? "gender_switch"
      : extra.direction_switch
      ? "direction_switch"
      : extra.voice_select
      ? "voice_select"
      : eventName === "restart_video"
      ? "restart_video"
      : urlChanged
      ? "video_changed"
      : eventName || "tick";

    if (!urgent && !urlChanged) {
      inFlight = true;
      inFlightSince = Date.now();
    }
    const payload = Object.assign(
      {
        event: effectiveEvent,
        power_action: "",
        gender_switch: "",
        direction_switch: "",
        voice_select: "",
        visible: isVisible,
        url: currentUrl,
        title: document.title || "",
        currentTime: Number.isFinite(video.currentTime) ? video.currentTime : 0,
        duration: Number.isFinite(video.duration) ? video.duration : 0,
        paused: Boolean(video.paused),
        playbackRate: Number.isFinite(video.playbackRate) ? video.playbackRate : 1.0,
        audio_track_state: trackView.state,
        audio_track_name: trackView.name
      },
      extra
    );

    try {
      chrome.runtime.sendMessage({ type: "traductor_yt_sync", payload }, (resp) => {
        if (dead) {
          return;
        }
        if (!urgent && !urlChanged) {
          inFlight = false;
        }
        let runtimeError = null;
        try {
          runtimeError = chrome.runtime.lastError;
        } catch (err) {
          runtimeError = err || new Error("Extension context invalidated.");
        }
        if ((runtimeError && isInvalidatedError(runtimeError)) || !contextAlive()) {
          cleanup();
          return;
        }
        if (runtimeError || !resp || !resp.ok || !resp.data) {
          noteSyncFailure(video);
          return;
        }
        consecutiveErrors = 0;
        appOffline = false;

        const data = resp.data;
        latestState = {
          session_state: String(data.session_state || (data.controlling ? "active" : "idle")),
          owner: data.owner !== false,
          direction: data.direction === "es_to_en" ? "es_to_en" : "en_to_es",
          voice_id: String(data.voice_id || latestState.voice_id),
          voice_name: String(data.voice_name || latestState.voice_name),
          voice_gender: data.voice_gender === "Female" ? "Female" : "Male",
          subtitle_orig: String(data.subtitle_orig || ""),
          subtitle_trans: String(data.subtitle_trans || ""),
          voices:
            Array.isArray(data.voices) && data.voices.length > 0
              ? data.voices
              : latestState.voices
        };

        if (data.need_captions && data.need_captions.video_id) {
          const capKey = `${data.need_captions.video_id}:${data.need_captions.lang || "en"}`;
          const nowMs = Date.now();
          if (capKey !== lastTriggeredCaptionKey || nowMs - lastTriggeredCaptionAt > 1600) {
            lastTriggeredCaptionKey = capKey;
            lastTriggeredCaptionAt = nowMs;
            window.postMessage(
              {
                type: "TRADUCTOR_TRIGGER_CAPTIONS",
                videoId: String(data.need_captions.video_id),
                lang: String(data.need_captions.lang || "en")
              },
              "*"
            );
          }
        }
        if (!data.busy_message && optimisticBusyUntil > 0 && Date.now() > optimisticBusyUntil - 2900) {
          optimisticBusyUntil = 0;
        }

        // Strict hold_paused_at enforcement: keep video MUTED + PAUSED at target position until ready!
        if (typeof data.hold_paused_at === "number" && Number.isFinite(data.hold_paused_at)) {
          serverHolding = true;
          localHoldAt = Math.max(0, data.hold_paused_at);
          localHoldUntil = 0;
          enforceFreeze(video, localHoldAt);
        } else {
          if (
            serverHolding ||
            (localHoldUntil > 0 &&
              (data.action === "play" ||
                data.session_state === "idle" ||
                data.session_state === "native" ||
                (data.session_state === "active" && !data.busy_message)))
          ) {
            releaseFreeze(video);
          }
          if (!isFreezeActive()) {
            if (typeof data.seek_to === "number" && Number.isFinite(data.seek_to)) {
              const desired = Math.max(0, data.seek_to);
              if (Math.abs(video.currentTime - desired) > 0.20) {
                video.currentTime = desired;
              }
            }
            if (data.action === "pause" && !video.paused) {
              video.pause();
            } else if (data.action === "play" && video.paused) {
              video.play().catch(() => {});
            }
          }
        }

        followAudioTrack();

        // The video's speed is the viewer's: it is reported to the app, never changed from here.
        if (data.controlling || latestState.session_state === "active") {
          dubbingThisTab = true;
          renderHud(true, true, data.busy_message || "");
          renderSubtitlesBox(true);
        } else {
          dubbingThisTab = false;
          renderHud(true, false, data.busy_message || "");
          renderSubtitlesBox(false);
        }
      });
    } catch (err) {
      if (!urgent && !urlChanged) {
        inFlight = false;
      }
      if (isInvalidatedError(err) || !contextAlive()) {
        cleanup();
        return;
      }
      noteSyncFailure(video);
    }
  }

  // Only make sure the pill is attached to the player and visible; render state is never reset.
  function ensureHudShownNow() {
    if (dead || !isYouTubeVideoPage()) {
      return;
    }
    const video = findMainVideo();
    if (!video) {
      return;
    }
    inFlight = false;
    hudModel.visible = true;
    paintHud();
    sendSync("tick", true);
  }

  function onVisibilityChange() {
    if (dead) {
      return;
    }
    const video = findMainVideo();
    if (document.visibilityState === "hidden") {
      closeVoiceMenu();
      if (dubbingThisTab && video && !video.paused) {
        video.pause();
        sendSync("pause", true);
      }
    } else if (document.visibilityState === "visible") {
      ensureHudShownNow();
    }
  }
  listen(document, "visibilitychange", onVisibilityChange);

  function onWindowFocus() {
    ensureHudShownNow();
  }
  listen(window, "focus", onWindowFocus);

  function onYtNavigateFinish() {
    boundVideo = null;
    ensureHudShownNow();
  }
  listen(window, "yt-navigate-finish", onYtNavigateFinish);

  function onRuntimeMessage(msg, _sender, sendResponse) {
    if (dead) {
      return false;
    }
    if (msg && msg.type === "traductor_tab_activated") {
      ensureHudShownNow();
      sendResponse({ ok: true });
      return false;
    }
    return false;
  }
  if (chrome && chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener(onRuntimeMessage);
    disposers.push(() => chrome.runtime.onMessage.removeListener(onRuntimeMessage));
  }

  timerId = setInterval(() => sendSync("tick", false), 180);
  sendSync("tick", true);
})();
