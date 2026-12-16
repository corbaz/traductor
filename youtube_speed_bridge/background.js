// 100% local localhost relay between YouTube and Traductor (127.0.0.1:18765).
// Enforces active-tab identity, extracts authenticated YouTube captions directly from
// the logged-in player (preventing HTTP 429), and updates the toolbar badge.

const BRIDGE_SYNC_URL = "http://127.0.0.1:18765/sync";
const BRIDGE_HEALTH_URL = "http://127.0.0.1:18765/health";
const BRIDGE_CAPTIONS_URL = "http://127.0.0.1:18765/captions";

const inFlightCaptionKeys = new Set();

let lastState = {
  appReachable: false,
  appVersion: "",
  controlling: false,
  targetRate: 1.0,
  playbackRate: 1.0,
  title: "",
  url: "",
  updatedAt: 0
};

function updateToolbarBadge(reachable, controlling, rate) {
  if (!chrome.action) {
    return;
  }
  if (!reachable) {
    chrome.action.setBadgeText({ text: "OFF" });
    chrome.action.setBadgeBackgroundColor({ color: "#475569" });
    return;
  }
  if (controlling) {
    const pct = `${Math.round((rate || 1.0) * 100)}%`;
    chrome.action.setBadgeText({ text: pct });
    chrome.action.setBadgeBackgroundColor({ color: "#10B981" });
    return;
  }
  chrome.action.setBadgeText({ text: "ON" });
  chrome.action.setBadgeBackgroundColor({ color: "#0284C7" });
}

async function injectIntoOpenYouTubeTabs() {
  try {
    const tabs = await chrome.tabs.query({
      url: ["https://www.youtube.com/*", "https://m.youtube.com/*"]
    });
    for (const tab of tabs) {
      if (tab.id) {
        chrome.scripting
          .executeScript({
            target: { tabId: tab.id },
            files: ["content.js"]
          })
          .catch(() => {});
      }
    }
    return tabs.length;
  } catch (_err) {
    return 0;
  }
}

// Executed in YouTube's MAIN world using the user's logged-in browser session (zero HTTP 429!)
async function extractYouTubeCaptionsInPage(targetVid, targetLang) {
  try {
    const normLang = String(targetLang || "en").toLowerCase().startsWith("es") ? "es" : "en";
    let tracks = null;

    const player = document.getElementById("movie_player");
    if (player && typeof player.getPlayerResponse === "function") {
      const pr = player.getPlayerResponse();
      if (
        pr &&
        pr.videoDetails &&
        pr.videoDetails.videoId === targetVid &&
        pr.captions &&
        pr.captions.playerCaptionsTracklistRenderer &&
        Array.isArray(pr.captions.playerCaptionsTracklistRenderer.captionTracks)
      ) {
        tracks = pr.captions.playerCaptionsTracklistRenderer.captionTracks;
      }
    }

    if (
      !tracks &&
      window.ytInitialPlayerResponse &&
      window.ytInitialPlayerResponse.videoDetails &&
      window.ytInitialPlayerResponse.videoDetails.videoId === targetVid &&
      window.ytInitialPlayerResponse.captions &&
      window.ytInitialPlayerResponse.captions.playerCaptionsTracklistRenderer
    ) {
      tracks = window.ytInitialPlayerResponse.captions.playerCaptionsTracklistRenderer.captionTracks;
    }

    if (!tracks || !tracks.length) {
      const pageResp = await fetch(`https://www.youtube.com/watch?v=${encodeURIComponent(targetVid)}`, {
        credentials: "include"
      });
      if (pageResp.ok) {
        const htmlText = await pageResp.text();
        const marker = '"captionTracks":[';
        const idx = htmlText.indexOf(marker);
        if (idx >= 0) {
          let depth = 0;
          let end = -1;
          for (let i = idx + marker.length - 1; i < htmlText.length; i++) {
            const ch = htmlText[i];
            if (ch === "[") depth++;
            else if (ch === "]") {
              depth--;
              if (depth === 0) {
                end = i + 1;
                break;
              }
            }
          }
          if (end > idx) {
            tracks = JSON.parse(htmlText.slice(idx + marker.length - 1, end));
          }
        }
      }
    }

    if (!Array.isArray(tracks) || !tracks.length) {
      return [];
    }

    const matchLang = (t) =>
      String(t.languageCode || "").toLowerCase() === normLang ||
      String(t.languageCode || "").toLowerCase().startsWith(`${normLang}-`);

    let chosen =
      tracks.find((t) => matchLang(t) && t.kind !== "asr") ||
      tracks.find((t) => matchLang(t)) ||
      tracks[0];

    if (!chosen || !chosen.baseUrl) {
      return [];
    }

    let url = chosen.baseUrl;
    if (!matchLang(chosen) && !url.includes("tlang=")) {
      url += `&tlang=${normLang}`;
    }
    if (!url.includes("fmt=")) {
      url += "&fmt=json3";
    }

    const capResp = await fetch(url, { credentials: "include" });
    if (!capResp.ok) {
      return [];
    }
    const data = await capResp.json();
    const events = Array.isArray(data && data.events) ? data.events : [];
    const cues = [];
    for (const ev of events) {
      if (!ev || !Array.isArray(ev.segs) || typeof ev.tStartMs !== "number") {
        continue;
      }
      const text = ev.segs
        .map((s) => (s && typeof s.utf8 === "string" ? s.utf8 : ""))
        .join("")
        .replace(/\s+/g, " ")
        .trim();
      if (!text) {
        continue;
      }
      const startSec = Math.max(0, ev.tStartMs / 1000.0);
      const durMs = typeof ev.dDurationMs === "number" && ev.dDurationMs > 0 ? ev.dDurationMs : 2000;
      cues.push({
        start_sec: startSec,
        end_sec: startSec + Math.max(0.25, durMs / 1000.0),
        text
      });
    }
    return cues;
  } catch (_err) {
    return [];
  }
}

async function fetchAndPushTabCaptions(tabId, videoId, lang) {
  const key = `${videoId}:${lang}`;
  if (!tabId || !videoId || inFlightCaptionKeys.has(key)) {
    return;
  }
  inFlightCaptionKeys.add(key);
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: extractYouTubeCaptionsInPage,
      args: [videoId, lang || "en"]
    });
    const cues = results && results[0] && Array.isArray(results[0].result) ? results[0].result : [];
    if (cues.length > 0) {
      await fetch(BRIDGE_CAPTIONS_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_id: videoId, lang: lang || "en", cues })
      });
    }
  } catch (_err) {
    // Fallback paths in Traductor will handle any unexpected failure
  } finally {
    setTimeout(() => inFlightCaptionKeys.delete(key), 1500);
  }
}

chrome.runtime.onInstalled.addListener(() => {
  updateToolbarBadge(false, false, 1.0);
  injectIntoOpenYouTubeTabs();
});

chrome.runtime.onStartup.addListener(() => {
  injectIntoOpenYouTubeTabs();
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg) {
    return false;
  }

  if (msg.type === "traductor_ensure_injected") {
    injectIntoOpenYouTubeTabs().then((count) => {
      fetch(BRIDGE_HEALTH_URL)
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error("offline"))))
        .then((h) => {
          lastState.appReachable = true;
          lastState.appVersion = String(h.version || "");
          lastState.targetRate = Number(h.target_rate || 1.0);
          updateToolbarBadge(true, lastState.controlling, lastState.targetRate);
          sendResponse({ ok: true, injectedTabs: count, state: lastState });
        })
        .catch(() => {
          lastState.appReachable = false;
          updateToolbarBadge(false, false, 1.0);
          sendResponse({ ok: true, injectedTabs: count, state: lastState });
        });
    });
    return true;
  }

  if (msg.type !== "traductor_yt_sync") {
    return false;
  }

  const tabId = sender && sender.tab && typeof sender.tab.id === "number" ? sender.tab.id : 0;
  const tabActive = Boolean(sender && sender.tab && sender.tab.active);
  const payload = Object.assign({}, msg.payload || {}, {
    tab_id: tabId,
    tab_active: tabActive
  });
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 800);

  fetch(BRIDGE_SYNC_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: controller.signal
  })
    .then((resp) => (resp.ok ? resp.json() : Promise.reject(new Error("bad_status"))))
    .then((data) => {
      clearTimeout(timer);
      const controlling = Boolean(data.controlling);
      const targetRate = Number(data.target_rate || 1.0);
      if (controlling || tabActive || payload.visible) {
        lastState = {
          appReachable: true,
          appVersion: String(data.app_version || lastState.appVersion || ""),
          controlling,
          targetRate,
          playbackRate: Number(payload.playbackRate || 1.0),
          title: String(payload.title || ""),
          url: String(payload.url || ""),
          updatedAt: Date.now()
        };
        updateToolbarBadge(true, controlling, targetRate);
      }
      if (data.need_captions && data.need_captions.video_id && tabId > 0) {
        fetchAndPushTabCaptions(
          tabId,
          String(data.need_captions.video_id),
          String(data.need_captions.lang || "en")
        );
      }
      sendResponse({ ok: true, data });
    })
    .catch(() => {
      clearTimeout(timer);
      lastState.appReachable = false;
      lastState.controlling = false;
      updateToolbarBadge(false, false, 1.0);
      sendResponse({ ok: false });
    });

  return true;
});
