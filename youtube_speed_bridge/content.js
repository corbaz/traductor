// Content script on youtube.com: the pill over the video.
// - Controls: [▶ / ⏸] [■] | Audio: [Original | Doblado ▾ | Nuestra voz] | [Español | English] (only on
//   a video in Spanish) | [Voz masculina | Voz femenina] | [voice ▾] | [Salida ▾] | Vol [bar] |
//   [Subtítulos] | [↺] | [status]
// - What is heard is chosen here, per video: YouTube's own track in the viewer's language when the
//   video brings one, our voices otherwise. The app is told the choice and follows it.
// - Subtitles are YouTube's own, shown in the viewer's language; the pill only turns them on and off.
// - STRICT zero-leak freeze (video.muted = true + pause + hold) while our dub is being prepared.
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
  const OLD_CC_ID = "traductor-yt-captions-box"; // drawn by earlier versions
  const STYLE_ID = "traductor-yt-hud-style";
  const WORK_ID = "traductor-yt-work"; // the sign over the video while the app works on our voice

  // Whatever a copy of this script left on the page (an earlier version of the extension, loaded
  // again while the page was open) is taken away: every element with one of our ids but `keep`.
  function removeLeftovers(ids, keep) {
    for (const id of ids) {
      for (const el of document.querySelectorAll(`#${id}`)) {
        if (!keep.includes(el) && el.parentElement) {
          el.parentElement.removeChild(el);
        }
      }
    }
  }
  removeLeftovers([HUD_ID, MENU_ID, OLD_CC_ID, STYLE_ID, WORK_ID], []);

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
  let voiceMenuOpen = false; // the pill's menu is open, whichever list it shows
  // What the menu lists: our voices, the outputs the sound can come out of, or the dubbed tracks
  // the video brings.
  let menuMode = "voices";
  let dead = false;
  let timerId = null;
  const disposers = [];

  // Strict zero-leak freeze state (prevents video advancing or audio leaking during prepare/tab-switch!)
  let localHoldUntil = 0;
  let localHoldAt = 0;
  let serverHolding = false;
  let mutedByHold = false;
  let pausedByHold = false;
  let lastBusyText = ""; // what the app last said it was doing
  let shownVersion = ownVersion(); // the app's once it answers: the build that is running
  let outputAsked = { id: "", until: 0 }; // the output just chosen here, shown until the app has taken it
  let volumeAsked = { value: 0, until: 0 }; // the volume just set on the pill's bar (0 to 100), until the player has it
  const VOLUME_ASKED_MS = 1500;
  // The speed just asked for with the pill's arrows, until the player plays at it: quick clicks add up.
  let speedAsked = { value: 0, until: 0 };
  const SPEED_ASKED_MS = 1500;
  const SPEED_STEP = 0.25;
  const SPEED_SLOWEST = 0.25;
  const SPEED_FASTEST = 2;
  // Windows' own sound just asked back here: shown as given until the app has read Windows again.
  let soundAsked = { until: 0 };
  const SOUND_ASKED_MS = 2000;
  let tabMuteAsked = null; // what was last asked of this tab's own mute: true, false, or nothing yet
  let tabMuteFailed = false; // the browser would not mute the tab: the app is told, and uses its own way
  let tabMuteRetryAt = 0; // a request the browser refused is made again, but not on every tick
  const TAB_MUTE_RETRY_MS = 2000;
  let pausedByApp = false; // the app paused the video (it is reading ahead), not the viewer

  // The viewer's subtitles switch: YouTube's own subtitles, on (the default) or off. Kept between
  // visits, and the same switch as YouTube's CC button.
  const SUBS_KEY = "traductor_cc_enabled";
  let subsWanted = true;
  try {
    if (localStorage.getItem(SUBS_KEY) === "0") {
      subsWanted = false;
    }
  } catch (_e) {}

  // The pill put away by the viewer: a small square in the player's corner. Kept between visits.
  const SMALL_KEY = "traductor_pill_small";
  let pillSmall = false;
  try {
    pillSmall = localStorage.getItem(SMALL_KEY) === "1";
  } catch (_e) {}

  let latestState = {
    session_state: "idle",
    owner: true, // false in a tab the app is not following
    direction: "en_to_es",
    voice_id: "es_ES-davefx-medium",
    voice_name: "David",
    voice_backup: "", // who speaks while the chosen online voice cannot be reached
    voice_gender: "Male",
    outputs: [], // where our voice can come out: [{ id, name }], told by the app
    output_id: "",
    output_silenced: false, // Windows itself muted or at no volume: nothing is heard, whatever the bar says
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
  const hudFlags = { visible: false, menuOpen: false, running: false, offline: false, busy: false, under: false };
  const ui = { hud: null, menu: null, work: null };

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
    // A copy that stops draws nothing: its pill, left on the page, would stay where it was and
    // show as a second pill as soon as the live copy's moved.
    if (ui.work && ui.work.parentElement) {
      ui.work.parentElement.setAttribute("data-traductor-work", "off");
    }
    for (const el of [ui.hud, ui.menu, ui.work]) {
      if (el && el.parentElement) {
        el.parentElement.removeChild(el);
      }
    }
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

  // YouTube plays an advertisement in the same <video>, before the video or in the middle of it.
  // It is not the video: it is left to play, and the video is told to the app as stopped where it
  // was, so that our voice does not talk over it nor lose its place.
  let ownPlace = { videoId: "", sec: 0, duration: 0 };
  let adWasShowing = false;
  // What the app asked of the video while an advertisement played, for when it is over. The app
  // asks once and does not repeat it.
  let stopAfterAd = false;
  let seekAfterAd = null;

  function adShowing(video) {
    const player = (video && typeof video.closest === "function" && video.closest(".html5-video-player")) || findPlayer();
    return Boolean(player) && /(^|\s)ad-showing(\s|$)/.test(String(player.className || ""));
  }

  // Where the video itself is, and how long it lasts, also while an advertisement plays.
  function videoPlace(video) {
    const videoId = pageVideoId();
    if (!adShowing(video)) {
      ownPlace = {
        videoId,
        sec: video && Number.isFinite(video.currentTime) ? video.currentTime : 0,
        duration: video && Number.isFinite(video.duration) ? video.duration : 0
      };
    } else if (ownPlace.videoId !== videoId) {
      ownPlace = { videoId, sec: 0, duration: 0 }; // it has not begun yet
    }
    return ownPlace;
  }

  function enforceFreeze(video, sec) {
    if (!video || adShowing(video)) return;
    if (!video.muted) {
      video.muted = true;
      mutedByHold = true;
    }
    if (!video.paused) {
      video.pause();
      pausedByHold = true;
    }
    if (typeof sec === "number" && Number.isFinite(sec)) {
      const clamped = Math.max(0, sec);
      if (Math.abs(video.currentTime - clamped) > 0.2) {
        video.currentTime = clamped;
      }
    }
  }

  // `oursAlone`: the app was dubbing this video already and never held it, so no play comes
  // from it: a video stopped here for our dub goes on by itself.
  function releaseFreeze(video, oursAlone) {
    serverHolding = false;
    localHoldUntil = 0;
    if (mutedByHold && video) {
      video.muted = false;
      mutedByHold = false;
    }
    if (pausedByHold || pausedByApp) {
      const leavingOurDub = choice.audio !== "ours";
      const playOn = leavingOurDub || (pausedByHold && Boolean(oursAlone));
      pausedByHold = false;
      if (leavingOurDub) {
        pausedByApp = false;
      }
      // Our dub is not coming, is left, or was on already: a video that we paused goes on as
      // the viewer had it.
      if (video && video.paused && playOn) {
        const playing = video.play();
        if (playing && typeof playing.catch === "function") {
          playing.catch(() => {});
        }
      }
    }
  }

  // The build stamp of this extension (yy.mmdd.hhmm, Buenos Aires time), shown until the app tells its own.
  function ownVersion() {
    try {
      const manifest = chrome.runtime.getManifest();
      return String(manifest.version_name || manifest.version || "");
    } catch (_e) {
      return "";
    }
  }

  // The video's own sound while our dub replaces it: the whole tab is muted, as the tab's own
  // speaker button does, so nothing of it reaches any sound device. Asked of the background
  // script, which gives the sound back only to a tab this extension muted.
  // How loud the player's own volume bar is set, 0 (muted) to 1: our voice is played that loud,
  // since the tab is muted while it replaces the video's sound. The bar itself is read (what the
  // <video> plays at is lower on videos YouTube evens out), the <video> only when there is no bar.
  // A volume just set on the pill's bar is the one, for the moment the player takes to show it.
  function playerVolume(video) {
    if (Date.now() < volumeAsked.until) {
      return volumeAsked.value / 100;
    }
    if (!video || video.muted) {
      return video ? 0 : 1;
    }
    let shown = NaN;
    try {
      // The bar of this video's own player: a page can hold others (a preview, the miniplayer).
      const player = typeof video.closest === "function" ? video.closest(".html5-video-player") : null;
      const bar =
        (player && typeof player.querySelector === "function" && player.querySelector(".ytp-volume-panel")) ||
        document.querySelector(".ytp-volume-panel");
      const now = bar ? bar.getAttribute("aria-valuenow") : null;
      shown = now === null || now === "" ? NaN : Number(now) / 100;
    } catch (_e) {
      shown = NaN;
    }
    const volume = Number.isFinite(shown) ? shown : Number.isFinite(video.volume) ? video.volume : 1;
    return Math.min(1, Math.max(0, volume));
  }

  // The speed the video plays at, whoever set it: these arrows, YouTube's own menu or its keys.
  function playerSpeed(video) {
    if (Date.now() < speedAsked.until) {
      return speedAsked.value;
    }
    return video && Number.isFinite(video.playbackRate) && video.playbackRate > 0 ? video.playbackRate : 1;
  }

  // The next quarter up or down. A speed between two quarters (1.1) goes to the nearest one that way.
  function nextSpeed(speed, up) {
    const quarters = speed / SPEED_STEP;
    const next = up ? Math.floor(quarters + 1e-6) + 1 : Math.ceil(quarters - 1e-6) - 1;
    return Math.min(SPEED_FASTEST, Math.max(SPEED_SLOWEST, next * SPEED_STEP));
  }

  function speedText(speed) {
    return `${speed.toFixed(2)}x`;
  }

  function followTabMute(wanted) {
    if (wanted === tabMuteAsked || Date.now() < tabMuteRetryAt) {
      return;
    }
    tabMuteAsked = wanted;
    const refused = () => {
      if (tabMuteAsked === wanted) {
        tabMuteAsked = null; // asked again later: a tab left sounding, or left muted, is worse
        tabMuteRetryAt = Date.now() + TAB_MUTE_RETRY_MS;
      }
    };
    try {
      chrome.runtime.sendMessage({ type: "traductor_tab_mute", muted: wanted }, (resp) => {
        let failed = false;
        try {
          failed = Boolean(chrome.runtime.lastError) || !resp || !resp.ok;
        } catch (_e) {
          failed = true;
        }
        if (wanted) {
          tabMuteFailed = failed;
        }
        if (failed) {
          refused();
        }
      });
    } catch (_e) {
      tabMuteFailed = tabMuteFailed || wanted;
      refused();
    }
  }

  // --- What is heard and read on this video ------------------------------------------------
  // The page-world scripts read the player and act on it when asked (audio_tracks.js,
  // captions_control.js); this side decides.
  const VIEWER_LANG = "es"; // the viewer's language: audio and subtitles go to it
  const LANG_NAMES = { es: "Español", en: "English" };
  const IN_LANG = { es: "en español", en: "en inglés" };
  const PLAYER_QUERY_MS = 400;
  // A loaded video's track list is trusted as "no such track" this long after the player loaded it.
  const TRACK_SETTLE_MS = 2000;
  // A page whose player cannot list tracks at all (or never answers) is given up after this long.
  const TRACK_LOAD_MS = 6000;
  const TRACK_SELECT_MS = 5000; // our own selection is given this long to show up as current
  const APP_FOLLOW_MS = 6000; // the app is given this long to follow a choice
  const APP_TURN_MS = 1500; // an app that starts our dub again says so within this (it polls every 450 ms)
  const FROM_START_SEC = 10; // our dub asked for this early in a video starts from 0:00
  const PREPARING_TEXT = "Preparando nuestra voz...";
  let audioReport = null; // last answer of audio_tracks.js
  let playerQueryAt = 0;
  let audioVideoId = "";
  let audioVideoSince = 0;
  let audioReadySince = 0; // when the player first reported this video as loaded
  let appAnswered = false; // the app has answered since this page loaded

  // What is heard on the video on the page:
  //   audio   "original" the video's own audio | "youtube" YouTube's own track in `target` |
  //           "ours" our voices | "" not decided yet
  //   by      "auto" the rule (kept up to date until someone chooses) | "hand" the viewer |
  //           "app" the app started or stopped by itself
  //   target  the language asked for: the viewer's, or English on a video in Spanish
  //   trackId the dubbed track asked for by name, in whatever language ("" = the one in `target`)
  const NO_CHOICE = {
    videoId: "",
    audio: "",
    by: "auto",
    target: VIEWER_LANG,
    trackId: "",
    at: 0,
    dubFrom: 0,
    appSeen: false
  };
  let choice = NO_CHOICE;
  // Our own selection of an audio track for one choice: "landed" once the player shows it (or
  // there was nothing to select). From then on a change of track is the viewer's.
  const NO_TRACK_PICK = { key: "", trackId: "", at: 0, landed: false, seenId: "" };
  let trackPick = NO_TRACK_PICK;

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

  function queryPlayer() {
    const now = Date.now();
    if (now - playerQueryAt < PLAYER_QUERY_MS) {
      return;
    }
    playerQueryAt = now;
    window.postMessage({ type: "TRADUCTOR_AUDIO_TRACKS_QUERY" }, "*");
    window.postMessage({ type: "TRADUCTOR_CAPTIONS_QUERY" }, "*");
  }

  // What the player says about the video on the page. `known` turns true once its answer can be
  // trusted, also when the answer is "this video has no such track".
  function videoFacts() {
    const videoId = pageVideoId();
    const now = Date.now();
    if (videoId !== audioVideoId) {
      audioVideoId = videoId;
      audioVideoSince = now;
      audioReadySince = 0;
    }
    const facts = {
      videoId,
      known: false,
      videoLang: "",
      music: false,
      live: false,
      tracks: [],
      current: null,
      original: null
    };
    if (!videoId) {
      return facts;
    }
    const r = audioReport;
    if (!r || r.videoId !== videoId || !r.ready) {
      // A player that is only slow to load (or showing an advertisement) stays unknown however
      // long it takes. A page that will never tell is taken as a video with nothing to choose.
      const cannotTell = !r || r.videoId !== videoId || !r.api;
      facts.known = cannotTell && now - audioVideoSince >= TRACK_LOAD_MS;
      return facts;
    }
    if (!audioReadySince) {
      audioReadySince = now;
    }
    facts.tracks = r.tracks;
    facts.current = r.tracks.find((t) => t.id === r.currentId) || null;
    facts.original = r.tracks.find((t) => t.original) || null;
    facts.videoLang = r.videoLang;
    facts.music = r.music;
    facts.live = r.live;
    // A track in the viewer's language is good news at once; its absence is believed after a while.
    facts.known = Boolean(trackIn(facts, VIEWER_LANG)) || now - audioReadySince >= TRACK_SETTLE_MS;
    return facts;
  }

  // YouTube's own track in `lang`: one it added to the video, never the video's original audio.
  function trackIn(facts, lang) {
    return facts.tracks.find((t) => t.lang === lang && !t.original) || null;
  }

  // Every track the video brings besides its own audio, the viewer's language first.
  function dubbedTracks(facts) {
    const dubbed = facts.tracks.filter((t) => !t.original);
    return dubbed.filter((t) => t.lang === VIEWER_LANG).concat(dubbed.filter((t) => t.lang !== VIEWER_LANG));
  }

  // How a dubbed track is called on the pill.
  function trackLabel(track) {
    return track ? LANG_NAMES[track.lang] || track.name || "" : "";
  }

  // The direction our dub takes on this video towards `target`; "" when we cannot dub it.
  function dubDirection(facts, target) {
    const from = facts.videoLang;
    if (target === "es") {
      // A video whose language the player does not tell is taken as English (by hand only).
      return from === "es" ? "es_to_es" : from === "en" || !from ? "en_to_es" : "";
    }
    return from === "es" && target === "en" ? "es_to_en" : "";
  }

  function appReady() {
    return appAnswered && !appOffline && latestState.owner;
  }

  // The rule: the video as it is when it is in the viewer's language; YouTube's own track in that
  // language when it brings one; our voices on a spoken video in English; the video as it is otherwise.
  function automaticAudio(facts) {
    if (facts.videoLang === VIEWER_LANG) {
      return "original";
    }
    if (trackIn(facts, VIEWER_LANG)) {
      return "youtube";
    }
    if (facts.videoLang === "en" && !facts.music && !facts.live && appReady()) {
      return "ours";
    }
    return "original";
  }

  function startPosition(video) {
    const at = videoPlace(video).sec;
    return at >= FROM_START_SEC ? at : 0;
  }

  function setChoice(audio, by, target, trackId) {
    const video = findMainVideo();
    const now = Date.now();
    const wasOurs = choice.audio === "ours";
    choice = Object.assign({}, choice, {
      audio,
      by,
      target: target || choice.target,
      trackId: audio === "youtube" ? trackId || "" : "",
      at: now,
      appSeen: false
    });
    if (audio === "ours" && by !== "app") {
      // Our dub is asked for: nothing of the original is heard while it is prepared, and it
      // starts where the video is (from 0:00 on a video that has just begun).
      choice.dubFrom = startPosition(video);
      if (video) {
        localHoldAt = choice.dubFrom;
        localHoldUntil = now + 20000;
        enforceFreeze(video, choice.dubFrom);
      }
      optimisticBusyText = PREPARING_TEXT;
      optimisticBusyUntil = now + 8000;
    } else if (wasOurs && audio !== "ours") {
      optimisticBusyUntil = 0;
      releaseFreeze(video);
    }
  }

  // The viewer's own choice, from the pill. False when it changes nothing.
  function chooseByHand(audio, target, trackId) {
    const nextTarget = target || choice.target;
    const nextTrack = audio === "youtube" ? trackId || "" : "";
    if (choice.audio === audio && choice.target === nextTarget && choice.trackId === nextTrack) {
      choice = Object.assign({}, choice, { by: "hand" }); // theirs now: the rule lets it be
      trackPick = NO_TRACK_PICK; // asked for again: its track is selected again if another one plays
      followAudioChoice(videoFacts());
      return false;
    }
    setChoice(audio, "hand", nextTarget, nextTrack);
    followAudioChoice(videoFacts());
    return true;
  }

  function decideAudio(facts) {
    if (facts.videoId !== choice.videoId) {
      // A new video starts from the rule. Our dub is kept going meanwhile: the app moves on to the
      // next video by itself, and is stopped only when the rule says otherwise for that video.
      const carried = facts.videoId && choice.audio === "ours" ? "ours" : "";
      choice = Object.assign({}, NO_CHOICE, { videoId: facts.videoId, audio: carried, at: Date.now() });
      trackPick = NO_TRACK_PICK;
    }
    if (!facts.videoId || !facts.known || choice.by !== "auto") {
      return;
    }
    const audio = automaticAudio(facts);
    if (audio !== choice.audio) {
      setChoice(audio, "auto", VIEWER_LANG);
    }
  }

  // The app is the one that dubs: when it stops by itself, never starts, or is started from its
  // own window, that is what is heard, and the choice says so.
  function followApp() {
    if (!choice.audio || !appAnswered) {
      return;
    }
    if (appOffline) {
      if (choice.audio === "ours") {
        setChoice("original", "auto"); // the rule picks again, and asks again once the app is back
      }
      return;
    }
    const session = latestState.session_state;
    const dubbing = latestState.owner && (session === "active" || session === "preparing");
    const waited = Date.now() - choice.at >= APP_FOLLOW_MS;
    if (choice.audio === "ours") {
      if (dubbing) {
        choice.appSeen = true;
      } else if (choice.appSeen || waited) {
        setChoice("original", "app");
      }
      return;
    }
    if (dubbing && waited) {
      setChoice("ours", "app");
    }
  }

  function selectAudioTrack(trackId) {
    window.postMessage({ type: "TRADUCTOR_AUDIO_TRACK_SELECT", trackId }, "*");
    reapplySubtitles(); // YouTube changes its subtitles along with the audio track
  }

  // The track the choice needs: YouTube's own for "youtube", the video's original for our dub and
  // for "Original" asked by hand. The rule leaving a video as it is touches nothing.
  function wantedTrack(facts) {
    if (choice.audio === "youtube") {
      const named = choice.trackId ? facts.tracks.find((t) => t.id === choice.trackId) : null;
      return named || trackIn(facts, choice.target);
    }
    if (choice.audio === "ours" || (choice.audio === "original" && choice.by !== "auto")) {
      return facts.original;
    }
    return null;
  }

  // Selects the choice's track once, then follows the player: a track picked in YouTube's own menu
  // becomes the choice, and is never fought. So does a dubbed track the video is found playing
  // with nobody having asked for it here (YouTube keeps the viewer's last pick and starts the
  // next videos, and this one loaded again, with it): what plays is what the pill says.
  function followAudioChoice(facts) {
    if (!facts.known || !choice.audio || !facts.current) {
      return;
    }
    const pickKey = () => `${facts.videoId}:${choice.audio}:${choice.target}:${choice.trackId}`;
    const key = pickKey();
    const now = Date.now();
    const currentId = facts.current.id;
    if (trackPick.key !== key) {
      const wanted = wantedTrack(facts);
      const needed = Boolean(wanted) && wanted.id !== currentId;
      trackPick = { key, trackId: needed ? wanted.id : "", at: now, landed: !needed, seenId: currentId };
      if (needed) {
        selectAudioTrack(wanted.id);
      }
      return;
    }
    if (!trackPick.landed) {
      if (currentId === trackPick.trackId) {
        trackPick.landed = true;
        trackPick.seenId = currentId;
      } else if (now - trackPick.at >= TRACK_SELECT_MS) {
        // The player never applied it: not asked again, and not claimed.
        trackPick.landed = true;
        trackPick.seenId = currentId;
        if (choice.audio === "youtube") {
          setChoice("original", "app");
          trackPick = { key: pickKey(), trackId: "", at: now, landed: true, seenId: currentId };
        }
      }
      return;
    }
    const changed = currentId !== trackPick.seenId;
    if (changed) {
      // Another track plays and we did not ask for it: the viewer picked it in YouTube's own menu.
      trackPick.seenId = currentId;
      reapplySubtitles();
    } else if (choice.audio !== "original" || !facts.original) {
      // Nothing changed. Only "Original" said over a track known not to be the video's own is
      // put right; our voice replaces the video's sound whatever track the player holds.
      return;
    }
    // A dubbed track in any language is "Doblado". Where the video's own audio cannot be told
    // apart, only a track in the language asked for is taken as one.
    const dubbed = !facts.current.original && (Boolean(facts.original) || facts.current.lang === choice.target);
    if (dubbed) {
      const named = wantedTrack(facts);
      if (choice.audio !== "youtube" || !named || named.id !== currentId) {
        setChoice("youtube", "hand", choice.target, currentId);
      }
    } else if (choice.audio === "youtube") {
      setChoice("original", "hand");
    } else {
      return;
    }
    trackPick = { key: pickKey(), trackId: "", at: now, landed: true, seenId: currentId };
  }

  // --- Subtitles: YouTube's own, in the viewer's language ---------------------------------
  const SUBS_RETRY_MS = 1500;
  const SUBS_TRIES = 4; // YouTube may drop a track right after the video loads: asked a few times
  const SUBS_STEADY_MS = 2500; // as wanted for this long: from then on a change is the viewer's
  let subsReport = null; // last answer of captions_control.js
  const NO_SUBS_PICK = { videoId: "", at: 0, tries: 0, okSince: 0, landed: false, seenOn: false };
  let subsPick = NO_SUBS_PICK;
  // Subtitles that came empty, because the player asked for them before YouTube was ready to give
  // them, are loaded again: this long after each empty answer.
  const SUBS_EMPTY_WAITS_MS = [800, 1500, 3000, 6000, 12000];
  const NO_SUBS_EMPTY = { videoId: "", at: 0, tries: 0 };
  let subsEmpty = NO_SUBS_EMPTY; // `at`: when the last one came; 0 with none to answer for

  function subtitlesView() {
    const videoId = pageVideoId();
    const r = subsReport;
    const ready = Boolean(r) && r.videoId === videoId && r.ready;
    return {
      videoId,
      ready,
      on: ready && r.on,
      lang: ready ? r.shownLang : "",
      has: ready && r.tracks.length > 0
    };
  }

  // Whether the viewer reads subtitles on this video, or is about to: not when they are switched
  // off, nor when the player has none to show.
  function subtitlesToRead() {
    const view = subtitlesView();
    return subsWanted && !(view.ready && !view.has);
  }

  function rememberSubtitles(on) {
    subsWanted = Boolean(on);
    try {
      localStorage.setItem(SUBS_KEY, subsWanted ? "1" : "0");
    } catch (_e) {}
  }

  function askSubtitles(on) {
    window.postMessage(
      on
        ? {
            type: "TRADUCTOR_CAPTIONS_SHOW",
            lang: VIEWER_LANG,
            videoLang: audioReport && audioReport.videoId === pageVideoId() ? audioReport.videoLang : ""
          }
        : { type: "TRADUCTOR_CAPTIONS_HIDE" },
      "*"
    );
  }

  function reapplySubtitles() {
    subsPick = Object.assign({}, subsPick, { at: 0, tries: 0, okSince: 0, landed: false });
  }

  function noteEmptySubtitles(videoId, lang) {
    if (videoId !== pageVideoId() || lang !== VIEWER_LANG) {
      return;
    }
    const known = subsEmpty.videoId === videoId ? subsEmpty : NO_SUBS_EMPTY;
    subsEmpty = { videoId, at: known.at || Date.now(), tries: known.tries };
  }

  function reloadEmptySubtitles() {
    if (!subsEmpty.at || subsEmpty.videoId !== pageVideoId() || subsEmpty.tries >= SUBS_EMPTY_WAITS_MS.length) {
      return;
    }
    const view = subtitlesView();
    if (view.on && view.lang === VIEWER_LANG && Date.now() - subsEmpty.at >= SUBS_EMPTY_WAITS_MS[subsEmpty.tries]) {
      subsEmpty = { videoId: subsEmpty.videoId, at: 0, tries: subsEmpty.tries + 1 };
      reapplySubtitles(); // off for a moment meanwhile: not the viewer's doing
      window.postMessage({ type: "TRADUCTOR_CAPTIONS_RELOAD" }, "*");
    }
  }

  // Puts YouTube's subtitles the way the viewer's switch says, then follows YouTube's own CC
  // button: it is the same switch.
  function followSubtitles() {
    const view = subtitlesView();
    if (!view.videoId || !view.ready) {
      return;
    }
    if (subsPick.videoId !== view.videoId) {
      subsPick = Object.assign({}, NO_SUBS_PICK, { videoId: view.videoId });
    }
    if (!view.has) {
      return; // nothing YouTube could show
    }
    const now = Date.now();
    if (subsPick.landed) {
      if (view.on !== subsPick.seenOn) {
        subsPick.seenOn = view.on;
        rememberSubtitles(view.on);
      }
      return;
    }
    const asWanted = subsWanted ? view.on && view.lang === VIEWER_LANG : !view.on;
    if (asWanted) {
      if (!subsPick.okSince) {
        subsPick.okSince = now;
      }
      if (now - subsPick.okSince >= SUBS_STEADY_MS) {
        subsPick.landed = true;
        subsPick.seenOn = view.on;
      }
      return;
    }
    subsPick.okSince = 0;
    if (subsPick.tries >= SUBS_TRIES) {
      // YouTube would not take it: left as it is.
      subsPick.landed = true;
      subsPick.seenOn = view.on;
      return;
    }
    if (now - subsPick.at >= SUBS_RETRY_MS) {
      subsPick.at = now;
      subsPick.tries += 1;
      askSubtitles(subsWanted);
    }
  }

  // --- How the video is laid out: cinema mode, the page's normal player, the full screen ----
  const VIEW_RETRY_MS = 1500; // YouTube is given this long to take a layout before it is asked again
  const VIEW_TRIES = 3;
  const NO_VIEW_LAUNCH = { videoId: "", clickedAt: 0, tries: 0, done: true };
  let viewLaunch = NO_VIEW_LAUNCH; // every video opens in cinema mode, once
  let viewAsked = ""; // a layout asked for on the pill that waits for the full screen to end

  // "theater", "normal", "full", or "" on a page with no such layouts.
  function currentView() {
    if (document.fullscreenElement) {
      return "full";
    }
    const page = document.querySelector("ytd-watch-flexy");
    if (!page) {
      return "";
    }
    return page.getAttribute("theater") !== null ? "theater" : "normal";
  }

  // YouTube's own buttons do the work, so its page and its saved preference stay in step.
  function clickPlayerButton(selector) {
    const button = document.querySelector(selector);
    if (!button || typeof button.click !== "function") {
      return false;
    }
    button.click();
    return true;
  }

  // Cinema mode or the normal player. False while it cannot be done (a full screen, no page yet).
  function setWide(wide) {
    const view = currentView();
    if (view !== "theater" && view !== "normal") {
      return false;
    }
    return (view === "theater") === wide || clickPlayerButton(".ytp-size-button");
  }

  // The viewer's click on the pill's switch.
  function askView(view) {
    viewLaunch = Object.assign({}, viewLaunch, { done: true }); // the layout is theirs now
    const full = Boolean(document.fullscreenElement);
    if (view === "full") {
      viewAsked = "";
      if (!full) {
        clickPlayerButton(".ytp-fullscreen-button");
      }
      return;
    }
    viewAsked = view;
    if (full) {
      // Applied once the full screen has ended.
      if (!clickPlayerButton(".ytp-fullscreen-button") && typeof document.exitFullscreen === "function") {
        document.exitFullscreen();
      }
    }
    followView();
  }

  function followView() {
    const videoId = pageVideoId();
    if (videoId !== viewLaunch.videoId) {
      viewLaunch = { videoId, clickedAt: 0, tries: 0, done: !videoId };
    }
    if (document.fullscreenElement) {
      viewLaunch.done = true; // a video that opens on a full screen stays there
      return;
    }
    if (viewAsked) {
      if (setWide(viewAsked === "theater")) {
        viewAsked = "";
      }
      return;
    }
    if (viewLaunch.done) {
      return;
    }
    const view = currentView();
    if (view === "theater" || viewLaunch.tries >= VIEW_TRIES) {
      viewLaunch.done = true; // from here on the layout is the viewer's: YouTube's own button is not fought
      return;
    }
    const now = Date.now();
    if (view === "normal" && now - viewLaunch.clickedAt >= VIEW_RETRY_MS && clickPlayerButton(".ytp-size-button")) {
      viewLaunch.clickedAt = now;
      viewLaunch.tries += 1;
    }
  }

  // One pass over the video on the page: what is heard, what is read. Runs with or without the app.
  function followVideo() {
    followView();
    queryPlayer();
    const facts = videoFacts();
    decideAudio(facts);
    followApp();
    followAudioChoice(facts);
    followSubtitles();
    reloadEmptySubtitles();
  }

  function onPageMessage(event) {
    if (dead || event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_AUDIO_TRACKS") {
      const d = event.data;
      if (d.version !== 3) {
        return; // an earlier version of audio_tracks.js, still alive in a page that was not reloaded
      }
      audioReport = {
        videoId: String(d.videoId || ""),
        ready: Boolean(d.ready),
        api: Boolean(d.api),
        tracks: Array.isArray(d.tracks) ? d.tracks.filter((t) => t && t.id) : [],
        currentId: String(d.currentId || ""),
        videoLang: String(d.videoLang || ""),
        music: Boolean(d.music),
        live: Boolean(d.live)
      };
      return;
    }
    if (event.data.type === "TRADUCTOR_CAPTIONS_STATE") {
      const d = event.data;
      const before = subtitlesView();
      subsReport = {
        videoId: String(d.videoId || ""),
        ready: Boolean(d.ready),
        on: Boolean(d.on),
        shownLang: String(d.shownLang || ""),
        tracks: Array.isArray(d.tracks) ? d.tracks : []
      };
      const after = subtitlesView();
      if (hudModel.visible && (before.on !== after.on || before.has !== after.has)) {
        paintHud(); // the switch shows YouTube's own state at once
      }
      return;
    }
    if (event.data.type === "TRADUCTOR_CAPTIONS_EMPTY") {
      noteEmptySubtitles(String(event.data.videoId || ""), String(event.data.lang || ""));
      return;
    }
    if (event.data.type !== "TRADUCTOR_CAPTIONS_CAPTURED") {
      return;
    }
    const { videoId, lang, translated, cues } = event.data;
    if (!videoId || !Array.isArray(cues) || cues.length === 0) {
      return;
    }
    if (videoId === subsEmpty.videoId && lang === VIEWER_LANG) {
      subsEmpty = NO_SUBS_EMPTY; // here they are
    }
    if (!contextAlive()) {
      cleanup();
      return;
    }
    try {
      chrome.runtime.sendMessage(
        {
          type: "traductor_yt_captions",
          payload: { video_id: String(videoId), lang: String(lang || "en"), translated: Boolean(translated), cues }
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
      /* YouTube's own subtitles: at the bottom, in the middle, in a calm lilac. */
      .html5-video-player .caption-window {
        left: 50% !important;
        right: auto !important;
        top: auto !important;
        bottom: 2% !important;
        margin-left: 0 !important;
        transform: translateX(-50%) !important;
        text-align: center !important;
      }
      .html5-video-player .ytp-caption-segment {
        color: #C4B5FD !important;
      }
      /* The box that only says a live stream has no chat. YouTube leaves that notice in the page,
         put out with an inline style, when the next stream does have one: that chat stays. */
      ytd-live-chat-frame:has(> ytd-message-renderer:not([hidden]):not([style*="display: none"])) {
        display: none !important;
      }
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
        z-index: 2021 !important; /* over YouTube's top bar (2020), under its menus and dialogs */
        pointer-events: auto !important;
      }
      /* A player scrolled under YouTube's top bar takes the pill with it, and a search being
         typed keeps its list of suggestions on top. */
      #${HUD_ID}.tr-visible.tr-under,
      html:has(#masthead-container input:focus) #${HUD_ID}.tr-visible {
        z-index: 2019 !important;
      }
      #${HUD_ID}, #${HUD_ID} button { white-space: nowrap; }
      #${HUD_ID} button {
        font-family: inherit; /* a button brings a font of its own */
      }
      /* A pill wider than its player: the names of its groups go first (never the mute mark). */
      #${HUD_ID}[data-fit~="compact"] {
        gap: 3px !important;
        padding: 4px 6px !important;
      }
      #${HUD_ID}[data-fit~="compact"] .tr-label:not(.tr-muted) {
        display: none;
      }
      #${HUD_ID} > * { flex-shrink: 0; }
      /* A pill cut short at its right end still shows the button that puts it away. */
      #${HUD_ID} .tr-icon-btn[data-action="shrink"] {
        position: sticky;
        right: 0; /* anything more moves it on a whole pill too, against the version */
        background-color: rgb(30, 41, 59);
      }
      /* The pill put away: a square with a headset on it and nothing else. */
      #${HUD_ID} .tr-open {
        display: none;
        width: 28px;
        height: 28px;
        padding: 0;
        border: none;
        background: transparent;
        color: #34D399;
        cursor: pointer;
        align-items: center;
        justify-content: center;
      }
      #${HUD_ID}.tr-busy .tr-open { color: #FBBF24; }
      #${HUD_ID}.tr-offline .tr-open { color: #FCA5A5; }
      #${HUD_ID}[data-size="small"] {
        gap: 0 !important;
        padding: 0 !important;
        border-radius: 8px !important;
      }
      #${HUD_ID}[data-size="small"] > *:not(.tr-open) {
        display: none !important;
      }
      #${HUD_ID}[data-size="small"] .tr-open { display: inline-flex; }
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
        width: 22px;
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
      #${HUD_ID} .tr-chip.tr-backup {
        border-color: rgba(251, 191, 36, 0.6);
        color: #FDE68A;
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
      #${HUD_ID} .tr-seg-btn.tr-step {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 20px;
        height: 18px;
        padding: 0;
        color: #E2E8F0;
      }
      #${HUD_ID} .tr-seg-btn.tr-step:not(:disabled):hover {
        background: rgba(51, 65, 85, 0.98);
      }
      #${HUD_ID} .tr-speed-now {
        min-width: 32px; /* the same for every speed: the arrows never move under the pointer */
        text-align: center;
        font-size: 11px;
        font-weight: 700;
        font-variant-numeric: tabular-nums;
        line-height: 1.45;
        white-space: nowrap;
        color: #E2E8F0;
      }
      #${HUD_ID} .tr-speed-now.changed {
        color: #34D399;
        cursor: pointer; /* two clicks take the video back to 1.00x */
      }
      #${HUD_ID} .tr-status {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        box-sizing: border-box;
        min-width: 166px; /* the longest thing the app says, and its ring: tests/test_pill_texts.py */
        max-width: 166px;
        overflow: hidden;
        flex-shrink: 0;
      }
      #${HUD_ID} .tr-status-text {
        flex: 1 1 auto;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        text-box: trim-both cap alphabetic; /* centred by its letters; what hangs below has the padding */
        padding: 4px 0;
        font-size: 12px;
        font-weight: 700;
        color: #C4B5FD;
      }
      #${HUD_ID} .tr-label.tr-muted {
        color: #F87171;
        cursor: pointer;
      }
      #${HUD_ID} .tr-volume {
        flex-shrink: 0;
        width: 64px;
        height: 14px;
        margin: 0;
        padding: 0;
        cursor: pointer;
        accent-color: #34D399;
      }
      /* With the pill's 5px gap, 11px on each side: what a line between two groups takes. */
      #${HUD_ID} .tr-version {
        flex-shrink: 0;
        margin: 0 6px;
        text-box: trim-both cap alphabetic; /* centred by its digits, whatever the font leaves around them */
        font-size: 13px;
        font-weight: 700;
        font-variant-numeric: tabular-nums;
        white-space: nowrap;
        color: #34D399;
      }
      #${HUD_ID}[data-fit~="compact"] .tr-version {
        margin: 0 3px;
      }
      /* Narrower still, as beside the list of videos in half a screen: its version goes, and then
         what YouTube's own player has buttons for. */
      #${HUD_ID}[data-fit~="tight"] .tr-version {
        display: none;
      }
      #${HUD_ID}[data-fit~="bare"] [data-role="view"],
      #${HUD_ID}[data-fit~="bare"] [data-role="speed"],
      #${HUD_ID}[data-fit~="bare"] [data-action="toggle_cc"] {
        display: none;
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
        display: none;
        flex-shrink: 0;
        animation: traductor-spin 0.75s linear infinite;
      }
      #${HUD_ID} .tr-status.tr-busy .tr-spinner { display: inline-block; }
      /* The work sign: a ring alone, in the middle of the video. A faint full ring, over it an
         arc that turns, white at its head and fading to nothing behind it, and under both a
         soft dark halo with no edge, so the ring reads on a bright frame as on a dark one. */
      #${WORK_ID} {
        position: absolute;
        left: 50%;
        top: 50%;
        width: 84px;
        height: 84px;
        margin: -42px 0 0 -42px;
        z-index: 45;
        pointer-events: none;
        visibility: hidden;
        opacity: 0;
        transform: scale(0.86);
        transition: opacity 180ms ease-out, transform 240ms cubic-bezier(0.2, 0.8, 0.2, 1), visibility 0s linear 180ms;
        filter: drop-shadow(0 0 2px rgba(2, 6, 23, 0.55)) drop-shadow(0 6px 16px rgba(2, 6, 23, 0.4));
      }
      #${WORK_ID}.tr-on {
        visibility: visible;
        opacity: 1;
        transform: scale(1);
        transition-delay: 0s;
      }
      #${WORK_ID}::after {
        content: "";
        position: absolute;
        inset: -30px;
        z-index: -1;
        border-radius: 50%;
        background-image: radial-gradient(closest-side, rgba(2, 6, 23, 0.4) 0%, rgba(2, 6, 23, 0.24) 48%, rgba(2, 6, 23, 0) 100%);
      }
      #${WORK_ID}::before {
        content: "";
        position: absolute;
        inset: 0;
        box-sizing: border-box;
        border: 7px solid rgba(255, 255, 255, 0.2);
        border-radius: 50%;
      }
      #${WORK_ID} .tr-work-ring {
        position: absolute;
        inset: 0;
        border-radius: 50%;
        background-image: conic-gradient(from 0deg, rgba(196, 181, 253, 0) 0deg, rgba(196, 181, 253, 0) 60deg, #C4B5FD 285deg, #FFFFFF 360deg);
        -webkit-mask: radial-gradient(farthest-side, transparent calc(100% - 7.5px), #000 calc(100% - 7px));
        mask: radial-gradient(farthest-side, transparent calc(100% - 7.5px), #000 calc(100% - 7px));
        animation: traductor-spin 0.95s linear infinite;
        animation-play-state: paused;
      }
      #${WORK_ID}.tr-on .tr-work-ring { animation-play-state: running; }
      /* YouTube's own spinner and its play and pause mark sit in the same place: under our ring
         they are not drawn, or two rings would turn one inside the other. */
      .html5-video-player[data-traductor-work="on"] .ytp-spinner,
      .html5-video-player[data-traductor-work="on"] .ytp-bezel,
      .html5-video-player[data-traductor-work="on"] .ytp-bezel-text-wrapper {
        visibility: hidden !important;
      }
      #${WORK_ID} .tr-work-ring::before {
        content: "";
        position: absolute;
        left: 50%;
        top: 0;
        width: 7px;
        height: 7px;
        margin-left: -3.5px;
        border-radius: 50%;
        background-color: #FFFFFF;
      }
      #${MENU_ID} {
        position: absolute;
        z-index: 2022;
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
      #${MENU_ID} .tr-menu-note {
        padding: 0 8px 5px 8px;
        white-space: pre-line;
        font-size: 11px;
        font-weight: 600;
        line-height: 1.35;
        color: #FDE68A;
      }
      #${MENU_ID} .tr-menu-item {
        font-family: inherit; /* a button does not take it by itself */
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
      #${HUD_ID} .tr-label {
        color: #94A3B8;
        font-size: 10.5px;
        font-weight: 700;
        letter-spacing: 0.03em;
        flex-shrink: 0;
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
    if (hudFlags.under) parts.push("tr-under");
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
        const output = e.target && e.target.closest ? e.target.closest("[data-output-id]") : null;
        if (output) {
          // Only where the sound comes out changes: what is heard on the video stays as it is.
          const chosen = output.getAttribute("data-output-id");
          closeVoiceMenu();
          if (chosen) {
            outputAsked = { id: chosen, until: Date.now() + 4000 };
            latestState.output_id = chosen;
            paintHud();
            sendSync("output_select", true, { output_select: chosen });
          }
          return;
        }
        const track = e.target && e.target.closest ? e.target.closest("[data-track-id]") : null;
        if (track) {
          const chosen = track.getAttribute("data-track-id");
          closeVoiceMenu();
          if (chosen) {
            chooseByHand("youtube", choice.target, chosen);
            tellChoice();
          }
          return;
        }
        const item = e.target && e.target.closest ? e.target.closest("[data-voice-id]") : null;
        if (!item) return;
        const vid = item.getAttribute("data-voice-id");
        const vname = item.getAttribute("data-voice-name") || "voice";
        closeVoiceMenu();
        if (vid) {
          // Only the voice changes: the video goes on as it is until "Nuestra voz" is asked for.
          if (choice.audio === "ours") {
            optimisticBusyText = `Cambiando a ${vname}...`;
            optimisticBusyUntil = Date.now() + 3500;
          }
          paintHud();
          sendSync("voice_select", true, { voice_select: vid });
        }
      });
      ui.menuHeader = makeEl("div", "tr-menu-hdr");
      menu.appendChild(ui.menuHeader);
      // One voice of this computer speaks for several online ones: said where they are chosen.
      ui.menuNote = makeEl("div", "tr-menu-note");
      ui.menuNote.setAttribute("data-role", "voice-backup");
      patchStyle(ui.menuNote, "display", "none");
      menu.appendChild(ui.menuNote);
      ui.menu = menu;
    }
    const host = (ui.hud && ui.hud.parentElement) || hudHost(player);
    if (ui.menu.parentElement !== host) {
      host.appendChild(ui.menu);
    }
    return ui.menu;
  }

  function renderVoiceDropdown() {
    const player = findPlayer();
    if (!player) {
      return;
    }
    const menu = ensureMenuElement(player);

    const listsOutputs = menuMode === "outputs";
    const listsTracks = menuMode === "tracks";
    const facts = listsTracks ? videoFacts() : null;
    const tracks = listsTracks ? dubbedTracks(facts) : [];
    if (listsTracks && tracks.length < 2) {
      closeVoiceMenu(); // another video, with nothing to choose from
      return;
    }
    const gender = latestState.voice_gender === "Female" ? "Female" : "Male";
    const langTag = latestState.direction === "es_to_en" ? "Inglés" : "Español";
    const allVoices = Array.isArray(latestState.voices) ? latestState.voices : [];
    const filtered = allVoices.filter((v) => v && v.gender === gender);
    const list = listsTracks
      ? tracks
      : listsOutputs
      ? latestState.outputs.filter((o) => o && o.id)
      : filtered.length
      ? filtered
      : allVoices;
    const idAttr = listsTracks ? "data-track-id" : listsOutputs ? "data-output-id" : "data-voice-id";
    const heardTrack = listsTracks && choice.audio === "youtube" ? wantedTrack(facts) : null;
    const selectedId = listsTracks ? (heardTrack ? heardTrack.id : "") : listsOutputs ? latestState.output_id : latestState.voice_id;

    patchProp(
      ui.menuHeader,
      "textContent",
      listsTracks
        ? "Pistas dobladas del video"
        : listsOutputs
        ? "El sonido sale por"
        : `${langTag} • ${gender === "Female" ? "Voz femenina" : "Voz masculina"}`
    );

    const backup = listsTracks || listsOutputs ? "" : latestState.voice_backup;
    patchProp(ui.menuNote, "textContent", backup ? `Las voces online no responden:\nhabla ${backup}` : "");
    patchStyle(ui.menuNote, "display", backup ? "block" : "none");

    const sig = `${menuMode}\u0003${list.map((v) => `${v.id || ""}\u0001${v.label || v.name || v.id || ""}`).join("\u0002")}`;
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
        btn.setAttribute(idAttr, String(v.id || ""));
        if (!listsOutputs && !listsTracks) {
          btn.setAttribute("data-voice-name", name);
        }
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
      const isSel = item.id === selectedId;
      patchProp(item.btn, "className", isSel ? "tr-menu-item selected" : "tr-menu-item");
      patchProp(item.mark, "textContent", isSel ? "✓" : "");
    }
    patchStyle(menu, "display", "flex");
    hudFlags.menuOpen = true;
    applyHudClass();
    placeMenu();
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
  function drawnIcon(box, size, path) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [name, value] of [["viewBox", `0 0 ${box} ${box}`], ["width", size], ["height", size], ["aria-hidden", "true"]]) {
      svg.setAttribute(name, value);
    }
    const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
    shape.setAttribute("fill", "currentColor");
    shape.setAttribute("d", path);
    svg.appendChild(shape);
    return svg;
  }

  // The band over the head, then the two ear cups.
  const HEADSET =
    "M12 3a9 9 0 0 0-9 9v6a3 3 0 0 0 3 3h1a2 2 0 0 0 2-2v-4a2 2 0 0 0-2-2H5v-1a7 7 0 0 1 14 0v1h-2a2 2 0 0 0-2 2v4a2 2 0 0 0 2 2h1a3 3 0 0 0 3-3v-6a9 9 0 0 0-9-9z";
  // Drawn, since a written arrow or dash sits below the middle of its circle.
  const AGAIN = "M12 5V1L7 6l5 5V7c3.31 0 6 2.69 6 6s-2.69 6-6 6-6-2.69-6-6H4c0 4.42 3.58 8 8 8s8-3.58 8-8-3.58-8-8-8z";
  const DASH = "M2.75 5.25h6.5a.75.75 0 0 1 0 1.5h-6.5a.75.75 0 0 1 0-1.5z";
  const ARROW_LEFT = "M7.53 2.47a.75.75 0 0 1 0 1.06L5.06 6l2.47 2.47a.75.75 0 1 1-1.06 1.06l-3-3a.75.75 0 0 1 0-1.06l3-3a.75.75 0 0 1 1.06 0z";
  const ARROW_RIGHT = "M4.47 2.47a.75.75 0 0 0 0 1.06L6.94 6 4.47 8.47a.75.75 0 1 0 1.06 1.06l3-3a.75.75 0 0 0 0-1.06l-3-3a.75.75 0 0 0-1.06 0z";

  function buildHud() {
    const hud = document.createElement("div");
    hud.id = HUD_ID;
    Object.assign(hud.style, {
      position: "absolute",
      left: "0px",
      top: "0px",
      width: "max-content",
      overflow: "hidden",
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
    hud.setAttribute("data-fit", "full");
    patchAttr(hud, "data-size", pillSmall ? "small" : "full");
    ui.hud = hud;

    const segment = (...buttons) => {
      const seg = makeEl("span", "tr-seg");
      for (const btn of buttons) {
        seg.appendChild(btn);
      }
      return seg;
    };
    const tagged = (btn, attr, value) => {
      btn.setAttribute(attr, value);
      return btn;
    };

    const power = makeButton("tr-power", "play_pause", "Reproducir", "▶");
    const stop = makeButton("tr-stop", "stop", "Volver al audio original", "■");
    // What is heard. The three stay on show, so it is plain what else there is to pick.
    const audioLabel = makeEl("span", "tr-label", "Audio");
    const audioOriginal = tagged(
      makeButton("tr-seg-btn active", "set_audio", "El audio original del video", "Original"),
      "data-audio",
      "original"
    );
    const audioYoutube = tagged(makeButton("tr-seg-btn", "set_audio", "", "Doblado"), "data-audio", "youtube");
    const audioOurs = tagged(makeButton("tr-seg-btn", "set_audio", "", "Nuestra voz"), "data-audio", "ours");
    // Only on a video in Spanish: the language to hear it in.
    const langSpanish = tagged(
      makeButton("tr-seg-btn active", "set_lang", "Oír este video en español", "Español"),
      "data-lang",
      "es"
    );
    const langEnglish = tagged(
      makeButton("tr-seg-btn", "set_lang", "Oír este video en inglés", "English"),
      "data-lang",
      "en"
    );
    const langSeg = segment(langSpanish, langEnglish);
    patchStyle(langSeg, "display", "none");
    const male = tagged(
      makeButton("tr-seg-btn active", "gender", "Voz masculina para Nuestra voz", "Voz masculina"),
      "data-gender",
      "Male"
    );
    const female = tagged(
      makeButton("tr-seg-btn", "gender", "Voz femenina para Nuestra voz", "Voz femenina"),
      "data-gender",
      "Female"
    );
    const voice = makeButton("tr-chip tr-voice", "toggle_voices", "Elegir la voz", "Voz ▾");
    const output = makeButton("tr-chip", "toggle_outputs", "Elegir por dónde sale el sonido", "Salida ▾");
    // The video's volume: the player's own, set and shown here too. Our voice is as loud as it says.
    const volumeLabel = makeEl("span", "tr-label", "Vol");
    volumeLabel.setAttribute("data-role", "volume-label");
    volumeLabel.addEventListener("click", () => {
      askSoundBack(Math.round(playerVolume(findMainVideo()) * 100));
      paintHud();
    });
    const volume = makeEl("input", "tr-volume");
    volume.setAttribute("type", "range");
    volume.setAttribute("min", "0");
    volume.setAttribute("max", "100");
    volume.setAttribute("step", "1");
    volume.setAttribute("data-role", "volume");
    volume.setAttribute("aria-label", "Volumen");
    volume.addEventListener("input", onVolumeInput);
    volume.addEventListener("change", () => {
      // Let go of the bar: the keyboard is the player's again (space, arrows).
      if (typeof volume.blur === "function") {
        volume.blur();
      }
    });
    for (const evt of ["keydown", "keyup", "keypress"]) {
      volume.addEventListener(evt, (e) => e.stopPropagation()); // while it is held, keys are the bar's
    }
    const cc = makeButton("tr-chip", "toggle_cc", "", "Subtítulos");
    // The video's speed: the player's own, set and shown here too. Our voice keeps up with it.
    const slower = makeButton("tr-seg-btn tr-step", "slower");
    slower.setAttribute("aria-label", "Más lento");
    slower.appendChild(drawnIcon(12, "12", ARROW_LEFT));
    const speedNow = makeEl("span", "tr-speed-now");
    speedNow.setAttribute("data-role", "speed-now");
    speedNow.addEventListener("dblclick", () => {
      if (!dead && playerSpeed(findMainVideo()) !== 1) {
        askSpeed(1);
      }
    });
    const faster = makeButton("tr-seg-btn tr-step", "faster");
    faster.setAttribute("aria-label", "Más rápido");
    faster.appendChild(drawnIcon(12, "12", ARROW_RIGHT));
    // How the video is laid out. It is YouTube's own cinema mode, normal player and full screen.
    const viewTheater = tagged(makeButton("tr-seg-btn", "set_view", "Modo cine", "Cine"), "data-view", "theater");
    const viewNormal = tagged(makeButton("tr-seg-btn", "set_view", "Modo normal", "Normal"), "data-view", "normal");
    const viewFull = tagged(makeButton("tr-seg-btn", "set_view", "Pantalla completa", "Completa"), "data-view", "full");
    const restart = makeButton("tr-icon-btn", "restart", "Volver a empezar desde 0:00");
    restart.appendChild(drawnIcon(24, "14", AGAIN));

    const status = makeEl("span", "tr-status");
    const spinner = makeEl("span", "tr-spinner");
    const statusText = makeEl("span", "tr-status-text");
    statusText.setAttribute("data-role", "status");
    status.appendChild(spinner);
    status.appendChild(statusText);
    const version = makeEl("span", "tr-version");
    version.setAttribute("data-role", "version");
    version.setAttribute("title", "Versión de Traductor (hora de Buenos Aires)");
    const shrink = makeButton("tr-icon-btn", "shrink", "Minimizar");
    shrink.setAttribute("aria-label", "Minimizar");
    shrink.appendChild(drawnIcon(12, "12", DASH));
    const expand = makeButton("tr-open", "expand", "Abrir la barra de Traductor");
    expand.setAttribute("aria-label", "Abrir la barra de Traductor");
    expand.appendChild(drawnIcon(24, "18", HEADSET));

    hud.appendChild(power);
    hud.appendChild(stop);
    hud.appendChild(makeEl("span", "tr-sep"));
    hud.appendChild(audioLabel);
    hud.appendChild(segment(audioOriginal, audioYoutube, audioOurs));
    hud.appendChild(langSeg);
    hud.appendChild(segment(male, female));
    hud.appendChild(voice);
    hud.appendChild(output);
    hud.appendChild(volumeLabel);
    hud.appendChild(volume);
    hud.appendChild(cc);
    hud.appendChild(tagged(segment(slower, speedNow, faster), "data-role", "speed"));
    hud.appendChild(tagged(segment(viewTheater, viewNormal, viewFull), "data-role", "view"));
    hud.appendChild(restart);
    hud.appendChild(makeEl("span", "tr-sep"));
    hud.appendChild(status);
    hud.appendChild(version);
    hud.appendChild(shrink);
    hud.appendChild(expand);

    ui.parts = {
      power,
      stop,
      audioOriginal,
      audioYoutube,
      audioOurs,
      langSeg,
      langSpanish,
      langEnglish,
      male,
      female,
      voice,
      output,
      volumeLabel,
      volume,
      cc,
      slower,
      speedNow,
      faster,
      viewTheater,
      viewNormal,
      viewFull,
      restart,
      status,
      statusText,
      version
    };

    for (const evt of ["click", "mousedown", "mouseup", "dblclick"]) {
      hud.addEventListener(evt, (e) => e.stopPropagation());
    }
    // A click here leaves the keyboard to the player: the space bar pauses the video, as anywhere
    // else on the page, and does not press the same button again. The volume bar is dragged.
    hud.addEventListener("mousedown", (e) => {
      if (e.target !== volume) {
        e.preventDefault();
      }
    });
    hud.addEventListener("click", onHudClick);
    return hud;
  }

  // The sign in the middle of the video while it stands still for our voice: a turning ring and
  // nothing else (what the app is doing is on the pill's line). Built once and kept in the
  // player, so it also shows on a full screen; clicks go through it to the player.
  function paintWorkSign(player, working) {
    if (!ui.work) {
      ui.work = makeEl("div", "tr-work");
      ui.work.id = WORK_ID;
      ui.work.setAttribute("role", "status");
      ui.work.setAttribute("aria-label", "Preparando nuestra voz");
      const ring = makeEl("span", "tr-work-ring");
      ring.setAttribute("data-role", "work-ring");
      ui.work.appendChild(ring);
    }
    if (player && ui.work.parentElement !== player) {
      player.appendChild(ui.work);
    }
    patchProp(ui.work, "className", working ? "tr-work tr-on" : "tr-work");
    const host = ui.work.parentElement;
    if (host) {
      patchAttr(host, "data-traductor-work", working ? "on" : "off");
    }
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
    watchPlayerSize(player);
    placeHud();
    return ui.hud;
  }

  // ---------------------------------------------------------------------------
  // Where the pill sits: across the player's top edge, in the middle, half of it above the edge
  // and half inside. The player cuts whatever leaves its box, so the pill lives in the page; on
  // a full screen nothing shows above the player and the pill goes inside, at the top.
  // ---------------------------------------------------------------------------
  // On a full screen: this far below the player's top edge. macOS brings its menu bar down over the
  // page there (up to 39 px on screens with a notch), so on a Mac the pill sits below that bar.
  const ON_MAC = typeof navigator !== "undefined" && /^Mac/.test(String(navigator.platform || ""));
  const HUD_INSIDE_TOP = ON_MAC ? 48 : 12;
  const HUD_WINDOW_MARGIN = 4;
  const HUD_MIN_SCALE = 0.75; // smaller than this the pill is hard to read: it goes without one more part first
  const HUD_LEAST_SCALE = 0.55; // with nothing left to go without, this small before its end is out of reach
  // What the pill goes without where it has too little room, one thing after another: the names of
  // its groups (`Audio`, `Vol`), its version, and what YouTube's own player has buttons for.
  const HUD_FITS = ["full", "compact", "compact tight", "compact tight bare"];
  // Which of them it is at, how much width each one tried so far saved it, and what was measured.
  let hudFit = { step: 0, saved: [0], measured: "" };

  // Makes the pill fit `room`, the width its player leaves it: first without the names of its
  // groups, then smaller as a whole, without more of its parts before it is too small to read,
  // and smaller still once there is nothing left to go without. Returns how much smaller (1 = full size).
  function fitHud(hud, room) {
    if (pillSmall) {
      patchStyle(hud, "transform", ""); // the square always fits; the pill's own fit is kept for later
      return 1;
    }
    let natural = Number(hud.scrollWidth) || 0; // the content's own width, whatever its size on show
    if (!natural || room <= 0) {
      return 1;
    }
    const measured = () => `${natural} ${hud.querySelector('[data-role="version"]')?.textContent}`;
    if (hudFit.step && hudFit.measured !== measured()) {
      // Its contents changed, and with them what going without each part saves.
      patchAttr(hud, "data-fit", HUD_FITS[0]);
      natural = Number(hud.scrollWidth) || natural;
      hudFit = { step: 0, saved: [0], measured: "" };
    }
    const whole = natural + hudFit.saved[hudFit.step];
    const goTo = (step) => {
      patchAttr(hud, "data-fit", HUD_FITS[step]);
      natural = Number(hud.scrollWidth) || natural;
      hudFit.step = step;
      hudFit.saved[step] = step ? Math.max(0, whole - natural) : 0;
    };
    const fits = (step) => {
      if (hudFit.saved[step] === undefined) {
        goTo(step);
      }
      const width = whole - hudFit.saved[step];
      return step ? width * HUD_MIN_SCALE <= room + HUD_WINDOW_MARGIN : width <= room;
    };
    let step = 0;
    while (step < HUD_FITS.length - 1 && !fits(step)) {
      step += 1;
    }
    if (step !== hudFit.step) {
      goTo(step);
    }
    hudFit.measured = measured();
    // The margin kept at each side takes a few pixels too many: letters made smaller lose their edge.
    const tooWide = natural - room > HUD_WINDOW_MARGIN;
    const least = step < HUD_FITS.length - 1 ? HUD_MIN_SCALE : HUD_LEAST_SCALE;
    const scale = tooWide ? Math.max(least, Math.floor((room / natural) * 1000) / 1000) : 1;
    patchStyle(hud, "transformOrigin", "0 0");
    patchStyle(hud, "transform", scale < 1 ? `scale(${scale})` : "");
    return scale;
  }
  const MENU_GAP = 4;
  let watchedPlayer = null;
  let playerSizeWatch = null;

  function hudHost(player) {
    return document.fullscreenElement ? player : document.body;
  }

  // The window coordinates a host counts the left and top of its children from.
  function hostOrigin(host) {
    if (host === document.body) {
      return { left: -(window.scrollX || 0), top: -(window.scrollY || 0) };
    }
    const box = host.getBoundingClientRect();
    return { left: box.left, top: box.top };
  }

  // Moved (never rebuilt) when YouTube replaces #movie_player or the screen goes full.
  function placeHud() {
    const hud = ui.hud;
    const player = findPlayer();
    if (dead || !hud || !player) {
      return;
    }
    if (!contextAlive()) {
      // The extension was loaded again: another copy of this script has the page now, and this
      // one must not put its pill back beside that copy's.
      cleanup();
      return;
    }
    const host = hudHost(player);
    if (hud.parentElement !== host) {
      host.appendChild(hud);
    }
    const inside = host === player;
    const box = player.getBoundingClientRect();
    const room = inside ? box.width : document.documentElement.clientWidth || 0;
    // As wide as its player at most, also in the page, where the list of videos is beside it.
    const scale = fitHud(hud, Math.min(box.width, room || box.width) - 2 * HUD_WINDOW_MARGIN);
    if (room) {
      // The window's width, counted before the pill is made smaller, so that none of it is cut.
      patchStyle(hud, "maxWidth", `${Math.round((room - 2 * HUD_WINDOW_MARGIN) / scale)}px`);
    }
    const size = hud.getBoundingClientRect();
    if (size.width) {
      // Not on show yet: there is nothing to measure, the next paint places it.
      const origin = hostOrigin(host);
      let left = pillSmall
        ? box.left + box.width - size.width - HUD_WINDOW_MARGIN
        : box.left + (box.width - size.width) / 2;
      if (!inside && room) {
        // A pill wider than its player keeps its first buttons inside the window.
        left = Math.max(HUD_WINDOW_MARGIN, Math.min(left, room - size.width - HUD_WINDOW_MARGIN));
      }
      const top = inside ? box.top + HUD_INSIDE_TOP : box.top - size.height / 2;
      patchStyle(hud, "left", `${Math.round(left - origin.left)}px`);
      patchStyle(hud, "top", `${Math.round(top - origin.top)}px`);
    }
    const topBar = inside ? null : document.querySelector("#masthead-container");
    const barBox = topBar ? topBar.getBoundingClientRect() : null;
    const under = Boolean(barBox) && box.top < barBox.top + barBox.height - 1;
    if (under !== hudFlags.under) {
      hudFlags.under = under;
      if (under) {
        closeVoiceMenu();
      }
      applyHudClass();
    }
    placeMenu();
  }

  // An open list sits right under the chip it belongs to.
  function placeMenu() {
    const menu = ui.menu;
    const hud = ui.hud;
    if (!menu || !hud || !voiceMenuOpen || !hud.parentElement || !ui.parts) {
      return;
    }
    const host = hud.parentElement;
    if (menu.parentElement !== host) {
      host.appendChild(menu);
    }
    const origin = hostOrigin(host);
    const anchor = menuMode === "tracks" ? ui.parts.audioYoutube : menuMode === "outputs" ? ui.parts.output : ui.parts.voice;
    const chip = anchor.getBoundingClientRect();
    const pill = hud.getBoundingClientRect();
    patchStyle(menu, "left", `${Math.round(chip.left - origin.left)}px`);
    patchStyle(menu, "top", `${Math.round(pill.top + pill.height + MENU_GAP - origin.top)}px`);
  }

  // Cinema mode and back change the player's size between two ticks: the pill follows at once.
  function watchPlayerSize(player) {
    if (player === watchedPlayer || typeof ResizeObserver !== "function") {
      return;
    }
    if (!playerSizeWatch) {
      playerSizeWatch = new ResizeObserver(() => placeHud());
      disposers.push(() => playerSizeWatch.disconnect());
    } else {
      playerSizeWatch.disconnect();
    }
    watchedPlayer = player;
    playerSizeWatch.observe(player);
  }
  listen(window, "resize", placeHud);
  listen(window, "scroll", placeHud, { passive: true });
  listen(document, "fullscreenchange", placeHud);

  // Puts the pill away in the player's top right corner, or brings it back.
  function setPillSmall(small) {
    closeVoiceMenu();
    pillSmall = small;
    try {
      localStorage.setItem(SMALL_KEY, small ? "1" : "0");
    } catch (_e) {}
    patchAttr(ui.hud, "data-size", small ? "small" : "full");
    paintHud();
  }

  // The app hears of a choice made in the pill at once, not at the next tick.
  function tellChoice() {
    paintHud();
    sendSync("audio_choice", true);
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

    if (action === "shrink" || action === "expand") {
      setPillSmall(action === "shrink");
      return;
    }
    if (action === "play_pause") {
      // YouTube's own play and pause, whatever is heard: our dub follows the video.
      closeVoiceMenu();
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
    if (action === "stop") {
      closeVoiceMenu();
      chooseByHand("original");
      tellChoice();
      return;
    }
    if (action === "set_audio") {
      const asked = target.getAttribute("data-audio");
      if (asked === "youtube") {
        // Several dubbed tracks: the button opens their list. One only: it is played at once.
        const dubbed = dubbedTracks(videoFacts());
        if (dubbed.length > 1) {
          toggleMenu("tracks");
          return;
        }
        closeVoiceMenu();
        if (dubbed.length === 1) {
          chooseByHand("youtube", choice.target, dubbed[0].id);
          tellChoice();
        }
        return;
      }
      closeVoiceMenu();
      chooseByHand(asked === "ours" ? "ours" : "original");
      tellChoice();
      return;
    }
    if (action === "set_lang") {
      closeVoiceMenu();
      const lang = target.getAttribute("data-lang") === "en" ? "en" : VIEWER_LANG;
      if (lang !== choice.target) {
        // English on a video in Spanish: YouTube's own English track when the video brings one,
        // our English voices otherwise. Back to Spanish is the video as it is.
        const audio = lang === VIEWER_LANG ? "original" : trackIn(videoFacts(), lang) ? "youtube" : "ours";
        chooseByHand(audio, lang);
        tellChoice();
      }
      return;
    }
    if (action === "set_view") {
      closeVoiceMenu();
      const view = target.getAttribute("data-view");
      askView(view === "full" || view === "normal" ? view : "theater");
      paintHud();
      return;
    }
    if (action === "slower" || action === "faster") {
      closeVoiceMenu();
      askSpeed(nextSpeed(playerSpeed(video), action === "faster"));
      return;
    }
    if (action === "toggle_cc") {
      closeVoiceMenu();
      const view = subtitlesView();
      if (!view.ready || !view.has) {
        return;
      }
      const turnOn = !view.on;
      rememberSubtitles(turnOn);
      subsPick = Object.assign({}, NO_SUBS_PICK, { videoId: view.videoId, at: Date.now(), tries: 1 });
      askSubtitles(turnOn);
      paintHud();
      return;
    }

    // While something is being prepared the rest keep their place but wait.
    if (hudFlags.busy) {
      return;
    }
    if (action === "restart") {
      closeVoiceMenu();
      if (adShowing(video)) {
        return; // it would be the advertisement that starts again
      }
      if (video) {
        video.currentTime = 0;
      }
      if (choice.audio === "ours" && !hudFlags.offline) {
        optimisticBusyText = "Desde 0:00...";
        optimisticBusyUntil = Date.now() + 3000;
        paintHud();
        sendSync("restart_video", true);
      }
      return;
    }
    if (action === "gender") {
      closeVoiceMenu();
      const chosen = target.getAttribute("data-gender");
      if (chosen === "Male" || chosen === "Female") {
        // Only the voice changes: the video goes on as it is until "Nuestra voz" is asked for.
        if (choice.audio === "ours") {
          optimisticBusyText = chosen === "Female" ? "Voz femenina..." : "Voz masculina...";
          optimisticBusyUntil = Date.now() + 3500;
        }
        paintHud();
        sendSync("gender_switch", true, { gender_switch: chosen });
      }
      return;
    }
    if (action === "toggle_voices" || action === "toggle_outputs") {
      toggleMenu(action === "toggle_outputs" ? "outputs" : "voices");
    }
  }

  // Opens the list asked for, or closes it when it is the one already open.
  function toggleMenu(wanted) {
    if (voiceMenuOpen && menuMode === wanted) {
      closeVoiceMenu();
      return;
    }
    menuMode = wanted;
    voiceMenuOpen = true;
    renderVoiceDropdown();
  }

  // Another speed asked for on the pill: the player's own is set, by the page-world script, the
  // only one that can ask the player.
  function askSpeed(speed) {
    speedAsked = { value: speed, until: Date.now() + SPEED_ASKED_MS };
    window.postMessage({ type: "TRADUCTOR_SPEED_SET", speed }, "*");
    paintHud();
  }

  // The pill's volume bar was moved: the player's own volume is set (by the page-world script,
  // the only one that can), and our voice follows from the next tick on.
  function onVolumeInput(e) {
    if (dead) {
      return;
    }
    const wanted = Math.round(Number(e && e.target ? e.target.value : NaN));
    if (!Number.isFinite(wanted)) {
      return;
    }
    const percent = Math.min(100, Math.max(0, wanted));
    volumeAsked = { value: percent, until: Date.now() + VOLUME_ASKED_MS };
    window.postMessage({ type: "TRADUCTOR_VOLUME_SET", volume: percent }, "*");
    askSoundBack(percent);
    paintHud();
  }

  // Windows itself plays nothing (the app says so): the bar's volume would be one nobody hears.
  function windowsSilenced() {
    return latestState.output_silenced === true && !appOffline && Date.now() >= soundAsked.until;
  }

  // The viewer asks for sound on a silenced Windows (the bar moved, or the word `Mudo` clicked):
  // the app takes Windows' mute off. Asked once: the bar goes on being dragged meanwhile.
  function askSoundBack(percent) {
    if (dead || !windowsSilenced()) {
      return;
    }
    soundAsked = { until: Date.now() + SOUND_ASKED_MS };
    sendSync("output_sound_on", true, { output_sound_on: String(Math.min(100, Math.max(0, percent || 0))) });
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
      paintWorkSign(null, false);
      return;
    }

    const offline = appOffline;
    const facts = videoFacts();
    const session = latestState.session_state;
    const here = !offline && latestState.owner;
    const preparing = here && session === "preparing";
    const dubbing = here && (hudModel.controlling || session === "active");
    const ours = choice.audio === "ours";
    // The app's last word while it prepares stays until it says the dub is on: its "active"
    // comes a moment after it stops saying what it is doing.
    if (hudModel.busyMessage) {
      lastBusyText = hudModel.busyMessage;
    } else if (!preparing || !ours) {
      lastBusyText = "";
    }
    const activeBusy = offline
      ? ""
      : hudModel.busyMessage ||
        (Date.now() < optimisticBusyUntil ? optimisticBusyText : "") ||
        (ours && preparing ? lastBusyText : "");
    const busy = Boolean(activeBusy);
    const video = findMainVideo();
    // The first button mirrors YouTube's own: a pause while the video plays, a play while it waits.
    const playing = Boolean(video) && !video.paused;
    const frozen = isFreezeActive();
    const gender = latestState.voice_gender === "Female" ? "Female" : "Male";
    const direction = dubDirection(facts, choice.target);
    const canDub = !offline && Boolean(direction) && !facts.live;
    const dubbed = dubbedTracks(facts);
    const heard = choice.audio || "original";
    const youtubeTrack = heard === "youtube" ? wantedTrack(facts) : null; // the dubbed track heard
    const subs = subtitlesView();
    const voiceLocked = busy || !canDub;
    const inLang = IN_LANG[choice.target] || "";
    const p = ui.parts;

    if (busy && menuMode !== "tracks") {
      closeVoiceMenu(); // the dubbed tracks stay within reach while our voice is prepared
    }
    hudFlags.visible = true;
    hudFlags.running = ours && (dubbing || preparing);
    hudFlags.offline = offline;
    hudFlags.busy = busy;
    applyHudClass();
    patchAttr(
      hud,
      "data-state",
      offline ? "offline" : busy ? "busy" : ours && dubbing ? (playing ? "running" : "paused") : "idle"
    );

    patchProp(p.power, "className", playing ? "tr-power running" : "tr-power");
    patchProp(p.power, "textContent", playing ? "⏸" : "▶");
    patchProp(p.power, "title", playing ? "Pausar" : "Reproducir");
    patchProp(p.power, "disabled", frozen || preparing);
    patchProp(p.stop, "disabled", heard === "original");

    const segClass = (on) => (on ? "tr-seg-btn active" : "tr-seg-btn");
    patchProp(p.audioOriginal, "className", segClass(heard === "original"));
    patchProp(p.audioYoutube, "className", segClass(heard === "youtube"));
    patchProp(p.audioYoutube, "textContent", dubbed.length > 1 ? "Doblado ▾" : "Doblado");
    patchProp(p.audioYoutube, "disabled", dubbed.length === 0);
    patchProp(
      p.audioYoutube,
      "title",
      dubbed.length === 0
        ? "Este video no trae pistas dobladas"
        : dubbed.length === 1
        ? `La pista doblada que trae el video: ${dubbed[0].name}`
        : youtubeTrack
        ? `Se oye la pista doblada ${youtubeTrack.name}. Elegir otra de las ${dubbed.length} que trae el video`
        : `Elegir una de las ${dubbed.length} pistas dobladas que trae el video`
    );
    patchProp(p.audioOurs, "className", segClass(ours));
    patchProp(p.audioOurs, "disabled", !canDub);
    patchProp(
      p.audioOurs,
      "title",
      offline
        ? "Abre Traductor en tu PC para usar nuestras voces"
        : facts.live
        ? "No doblamos transmisiones en vivo"
        : !direction
        ? "Solo doblamos videos en inglés o en español"
        : `Doblar este video ${inLang} con nuestras voces`
    );
    patchStyle(p.langSeg, "display", facts.videoLang === "es" ? "inline-flex" : "none");
    patchProp(p.langSpanish, "className", segClass(choice.target !== "en"));
    patchProp(p.langEnglish, "className", segClass(choice.target === "en"));
    // The voices stay within reach whatever is heard: one is chosen ahead, for when our dub is asked for.
    patchProp(p.male, "className", segClass(gender === "Male"));
    patchProp(p.male, "disabled", voiceLocked);
    patchProp(p.female, "className", segClass(gender === "Female"));
    patchProp(p.female, "disabled", voiceLocked);
    patchProp(p.voice, "textContent", `${String(latestState.voice_name || "Voz")} ▾`);
    patchProp(p.voice, "disabled", voiceLocked);
    const backup = offline ? "" : latestState.voice_backup;
    patchProp(p.voice, "className", backup ? "tr-chip tr-voice tr-backup" : "tr-chip tr-voice");
    patchProp(
      p.voice,
      "title",
      backup ? `${latestState.voice_name} no responde por internet: habla ${backup}` : "Elegir la voz"
    );
    const outputInUse = latestState.outputs.find((o) => o && o.id === latestState.output_id);
    patchProp(p.output, "disabled", offline || latestState.outputs.length === 0);
    patchProp(
      p.output,
      "title",
      outputInUse ? `El sonido sale por: ${outputInUse.name}` : "Elegir por dónde sale el sonido"
    );
    // Written only when it differs from what the bar itself shows: a bar being dragged is not fought.
    const silenced = windowsSilenced();
    const shownVolume = silenced ? "0" : String(Math.round(playerVolume(video) * 100));
    if (p.volume.value !== shownVolume) {
      p.volume.value = shownVolume;
    }
    const silencedTitle = "Windows está en silencio: mueve la barra o haz clic en Mudo para dar sonido";
    patchProp(p.volume, "title", silenced ? silencedTitle : `Volumen: ${shownVolume} %`);
    patchProp(p.volumeLabel, "textContent", silenced ? "Mudo" : "Vol");
    patchProp(p.volumeLabel, "className", silenced ? "tr-label tr-muted" : "tr-label");
    patchProp(p.volumeLabel, "title", silenced ? silencedTitle : "");
    patchProp(p.cc, "className", subs.on ? "tr-chip cc-on" : "tr-chip");
    patchProp(p.cc, "disabled", subs.ready && !subs.has);
    patchProp(
      p.cc,
      "title",
      subs.ready && !subs.has
        ? "Este video no tiene subtítulos"
        : subs.on
        ? "Quitar los subtítulos de YouTube"
        : "Poner los subtítulos de YouTube en español"
    );
    const speed = playerSpeed(video);
    patchProp(p.speedNow, "textContent", speedText(speed));
    patchProp(p.speedNow, "className", speed === 1 ? "tr-speed-now" : "tr-speed-now changed");
    patchProp(p.speedNow, "title", speed === 1 ? "Velocidad del video" : "Velocidad del video. Doble clic: volver a 1.00x");
    patchProp(p.slower, "disabled", !video || speed <= SPEED_SLOWEST);
    patchProp(p.slower, "title", speed <= SPEED_SLOWEST ? "Más lento" : `Más lento: ${speedText(nextSpeed(speed, false))}`);
    patchProp(p.faster, "disabled", !video || speed >= SPEED_FASTEST);
    patchProp(p.faster, "title", speed >= SPEED_FASTEST ? "Más rápido" : `Más rápido: ${speedText(nextSpeed(speed, true))}`);
    const view = currentView();
    for (const [name, button] of [["theater", p.viewTheater], ["normal", p.viewNormal], ["full", p.viewFull]]) {
      patchProp(button, "className", segClass(view === name));
      patchProp(button, "disabled", !view);
    }
    patchProp(p.restart, "disabled", busy);

    const heardText =
      heard === "youtube"
        ? `Doblado${youtubeTrack ? ` · ${trackLabel(youtubeTrack)}` : ""}`
        : ours && dubbing
        ? `Nuestra voz${backup ? ` · ${backup}` : ""}`
        : heard === "original"
        ? "Original"
        : "";
    const statusText = offline ? "App apagada" : activeBusy || heardText;
    patchProp(p.status, "className", `tr-status${busy ? " tr-busy" : ""}${offline ? " tr-offline" : ""}`);
    patchProp(p.statusText, "textContent", statusText);
    // The video stands still while the app works on our voice: say so on the video itself.
    paintWorkSign(findPlayer(), busy && Boolean(video) && video.paused);
    patchProp(p.version, "textContent", shownVersion ? `v: ${shownVersion}` : "");
    patchProp(
      p.statusText,
      "title",
      offline
        ? "Abre Traductor en tu PC para usar nuestras voces"
        : !busy && heard === "youtube" && youtubeTrack
        ? `Se oye la pista doblada que trae el video: ${youtubeTrack.name}`
        : statusText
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
    on(
      "ratechange",
      () => {
        if (dead) return;
        if (video.playbackRate === speedAsked.value) {
          speedAsked = { value: 0, until: 0 }; // taken: from here on the player's own speed is shown
        }
        paintHud();
        sendSync("ratechange", true); // our voice takes the new speed at once
      },
      { passive: true }
    );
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
      followTabMute(false); // no dub without the app: the video is heard again
      releaseFreeze(video);
      renderHud(true, false, "");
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
    const video = findMainVideo();
    if (!isYouTubeVideoPage() || !video) {
      dubbingThisTab = false;
      if (tabMuteAsked) {
        followTabMute(false); // no video here any more: nothing of ours to cover
      }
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
    const ad = adShowing(video);
    if (ad && choice.audio === "ours" && !choice.appSeen) {
      // Our voice was asked for in an advertisement: the wait for the app begins when it is over.
      choice.at = Date.now();
      localHoldUntil = choice.at + 20000;
      optimisticBusyText = PREPARING_TEXT;
      optimisticBusyUntil = choice.at + 8000;
    }
    if (ad) {
      if (mutedByHold) {
        video.muted = false;
        mutedByHold = false;
      }
      if (video.paused && (pausedByHold || pausedByApp)) {
        // It took the place of a video that was stopped for our voice.
        const playing = video.play();
        if (playing && typeof playing.catch === "function") {
          playing.catch(() => {});
        }
      }
      pausedByHold = false;
      pausedByApp = false;
    }
    if (adWasShowing && !ad) {
      if (isFreezeActive()) {
        enforceFreeze(video, localHoldAt); // the video itself begins: it waits for our voice
      } else if (choice.audio === "ours") {
        if (seekAfterAd !== null) {
          video.currentTime = seekAfterAd;
        }
        if (stopAfterAd && !video.paused) {
          video.pause();
          pausedByApp = true;
        }
      }
      stopAfterAd = false;
      seekAfterAd = null;
    }
    adWasShowing = ad;
    // What is heard and read on this video is settled here, with or without the app.
    followVideo();
    if (hudModel.visible) {
      paintHud();
    }

    // Recover automatically if a previous Chrome service-worker message stalled
    if (inFlight && Date.now() - inFlightSince > 2200) {
      inFlight = false;
    }
    if (inFlight && !urgent) {
      return;
    }
    const currentUrl = location.href;
    const urlChanged = Boolean(lastSeenUrl && currentUrl !== lastSeenUrl);
    lastSeenUrl = currentUrl;
    if (urlChanged) {
      stopAfterAd = false; // asked of the video before
      seekAfterAd = null;
    }

    // STRICT ZERO-LEAK GUARD: our dub goes on with the next video, frozen at 0:00 until it is ready.
    if (urlChanged && choice.audio === "ours" && latestState.session_state === "active") {
      localHoldAt = 0;
      localHoldUntil = Date.now() + 15000;
      optimisticBusyText = "Cargando el video...";
      optimisticBusyUntil = Date.now() + 15000;
      enforceFreeze(video, 0);
    }

    const extra = extraFields || {};
    const place = videoPlace(video);
    const effectiveEvent = extra.gender_switch
      ? "gender_switch"
      : extra.voice_select
      ? "voice_select"
      : extra.output_select
      ? "output_select"
      : extra.output_sound_on
      ? "output_sound_on"
      : eventName === "restart_video"
      ? "restart_video"
      : urlChanged
      ? "video_changed"
      : ad
      ? "tick" // what is played, paused or skipped is the advertisement
      : eventName || "tick";

    if (!urgent && !urlChanged) {
      inFlight = true;
      inFlightSince = Date.now();
    }
    const facts = videoFacts();
    const youtubeTrack = choice.audio === "youtube" ? wantedTrack(facts) : null;
    const payload = Object.assign(
      {
        event: effectiveEvent,
        gender_switch: "",
        voice_select: "",
        output_select: "",
        output_sound_on: "",
        visible: isVisible,
        // The window in use: of two windows that each play a video, the app follows this one.
        focused: typeof document.hasFocus === "function" ? Boolean(document.hasFocus()) : true,
        url: currentUrl,
        title: document.title || "",
        ad,
        currentTime: place.sec,
        duration: place.duration,
        paused: ad || Boolean(video.paused),
        playbackRate: Number.isFinite(video.playbackRate) ? video.playbackRate : 1.0,
        // What the viewer hears on this video, for the app to follow.
        audio_wish: choice.audio,
        wish_by: choice.audio ? choice.by : "",
        dub_direction: facts.known ? dubDirection(facts, choice.target) : "",
        dub_from: choice.audio === "ours" ? choice.dubFrom : 0,
        mutes_tab: !tabMuteFailed, // this tab silences the video's own sound itself when told to
        subtitles_on: subtitlesToRead(), // our voice says what they say
        volume: playerVolume(video), // our voice is as loud as the player's volume bar says
        video_lang: facts.videoLang,
        audio_track_name: youtubeTrack ? youtubeTrack.name : ""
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
        appAnswered = true;

        const data = resp.data;
        shownVersion = String(data.app_version || shownVersion);
        followTabMute(data.owner !== false && data.mute_original === true);
        latestState = {
          session_state: String(data.session_state || (data.controlling ? "active" : "idle")),
          owner: data.owner !== false,
          direction: data.direction === "es_to_en" ? "es_to_en" : "en_to_es",
          voice_id: String(data.voice_id || latestState.voice_id),
          voice_name: String(data.voice_name || latestState.voice_name),
          voice_backup: String(data.voice_backup || ""),
          voice_gender: data.voice_gender === "Female" ? "Female" : "Male",
          voices:
            Array.isArray(data.voices) && data.voices.length > 0
              ? data.voices
              : latestState.voices,
          outputs: Array.isArray(data.outputs) ? data.outputs : latestState.outputs,
          output_id: outputAsked.id && Date.now() < outputAsked.until ? outputAsked.id : String(data.output_id || ""),
          output_silenced: data.output_silenced === true
        };

        if (data.need_captions && data.need_captions.video_id) {
          const shown = data.need_captions.shown === true;
          const capKey = `${data.need_captions.video_id}:${data.need_captions.lang || "en"}:${shown}`;
          const nowMs = Date.now();
          if (capKey !== lastTriggeredCaptionKey || nowMs - lastTriggeredCaptionAt > 1600) {
            lastTriggeredCaptionKey = capKey;
            lastTriggeredCaptionAt = nowMs;
            window.postMessage(
              {
                type: "TRADUCTOR_TRIGGER_CAPTIONS",
                videoId: String(data.need_captions.video_id),
                lang: String(data.need_captions.lang || "en"),
                shown // the subtitles as they are read, not the captions of the video's language
              },
              "*"
            );
          }
        }
        if (!data.busy_message && optimisticBusyUntil > 0 && Date.now() > optimisticBusyUntil - 2900) {
          optimisticBusyUntil = 0;
        }
        if (!data.busy_message && latestState.session_state === "active" && optimisticBusyText === PREPARING_TEXT) {
          optimisticBusyUntil = 0; // our dub is on: nothing is being prepared any more
        }

        // Strict hold_paused_at enforcement: keep video MUTED + PAUSED at target position until ready!
        if (typeof data.hold_paused_at === "number" && Number.isFinite(data.hold_paused_at)) {
          serverHolding = true;
          localHoldAt = Math.max(0, data.hold_paused_at);
          localHoldUntil = 0;
          enforceFreeze(video, localHoldAt);
        } else {
          // An app that has just been asked for our dub is still idle: the freeze waits for it.
          const appOnItsWay =
            choice.audio === "ours" && !choice.appSeen && Date.now() - choice.at < APP_FOLLOW_MS;
          // An app dubbing already (the page was loaded again) holds nothing and sends no play.
          // It is told from one about to start again, which says so within APP_TURN_MS.
          const heldByApp = serverHolding;
          const appDubbing = latestState.session_state === "active" && !data.busy_message;
          const appDubbingAlready = appDubbing && !heldByApp && Date.now() - choice.at >= APP_TURN_MS;
          if (
            serverHolding ||
            (localHoldUntil > 0 &&
              (data.action === "play" ||
                (latestState.session_state === "idle" && !appOnItsWay) ||
                (appDubbing && (choice.audio !== "ours" || appDubbingAlready))))
          ) {
            releaseFreeze(video, appDubbingAlready && data.action !== "pause");
          }
          if (adShowing(video)) {
            if (typeof data.seek_to === "number" && Number.isFinite(data.seek_to)) {
              seekAfterAd = Math.max(0, data.seek_to);
            }
            if (data.action === "pause" || data.action === "play") {
              stopAfterAd = data.action === "pause";
            }
          } else if (!isFreezeActive()) {
            if (typeof data.seek_to === "number" && Number.isFinite(data.seek_to)) {
              const desired = Math.max(0, data.seek_to);
              if (Math.abs(video.currentTime - desired) > 0.20) {
                video.currentTime = desired;
              }
            }
            if (!video.paused || data.action === "play") {
              pausedByApp = false; // playing, or about to: a pause from here on is the viewer's
            }
            if (data.action === "pause" && !video.paused) {
              video.pause();
              pausedByApp = true;
            } else if (data.action === "play" && video.paused) {
              video.play().catch(() => {});
            }
          }
        }

        // The video's speed is the viewer's (the pill's arrows, YouTube's own menu): it is reported
        // to the app and never changed by itself.
        dubbingThisTab = latestState.owner && Boolean(data.controlling || latestState.session_state === "active");
        renderHud(true, dubbingThisTab, data.busy_message || "");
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
      if (choice.audio === "ours") {
        // Our dub was the choice here: it is asked for again, from where the video was left.
        // What the app was doing when this tab was left is not known any more.
        choice = Object.assign({}, choice, { at: Date.now(), appSeen: false, dubFrom: startPosition(video) });
        latestState = Object.assign({}, latestState, { session_state: "idle" });
      }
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

  timerId = setInterval(() => {
    placeHud(); // the page moved the player (another layout, a banner gone): the pill goes with it
    if (!dead) {
      removeLeftovers([HUD_ID, MENU_ID, WORK_ID], [ui.hud, ui.menu, ui.work]);
    }
    sendSync("tick", false);
  }, 180);
  sendSync("tick", true);
})();
