// 100% local localhost relay between YouTube and Traductor (127.0.0.1:18765).
// Automatically injects content.js into already-open YouTube tabs on install/startup
// and updates the browser toolbar badge with live video speed (e.g. "90%").

const BRIDGE_SYNC_URL = "http://127.0.0.1:18765/sync";
const BRIDGE_HEALTH_URL = "http://127.0.0.1:18765/health";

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

chrome.runtime.onInstalled.addListener(() => {
  updateToolbarBadge(false, false, 1.0);
  injectIntoOpenYouTubeTabs();
});

chrome.runtime.onStartup.addListener(() => {
  injectIntoOpenYouTubeTabs();
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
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

  const payload = msg.payload || {};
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
