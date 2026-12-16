// 100% local localhost relay between YouTube and Traductor (127.0.0.1:18765).
// Enforces active-tab identity, relays passively captured pot-signed YouTube captions,
// auto-reloads when Traductor updates to a newer version, and updates the toolbar badge.

const BRIDGE_SYNC_URL = "http://127.0.0.1:18765/sync";
const BRIDGE_HEALTH_URL = "http://127.0.0.1:18765/health";
const BRIDGE_CAPTIONS_URL = "http://127.0.0.1:18765/captions";

let reloadScheduled = false;

function getExtVersion() {
  try {
    const m = chrome.runtime.getManifest();
    return String(m.version_name || m.version || "");
  } catch (_e) {
    return "";
  }
}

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

function isYouTubeUrl(url) {
  return (
    typeof url === "string" &&
    (url.startsWith("https://www.youtube.com/") || url.startsWith("https://m.youtube.com/"))
  );
}

function injectIntoSingleTab(tabId) {
  if (!tabId) return;
  chrome.scripting
    .executeScript({
      target: { tabId },
      world: "MAIN",
      files: ["caption_sniffer.js"]
    })
    .catch(() => {});
  chrome.scripting
    .executeScript({
      target: { tabId },
      files: ["content.js"]
    })
    .catch(() => {});
}

function ensureTabHasHud(tabId, url) {
  if (!tabId || !isYouTubeUrl(url)) {
    return;
  }
  try {
    chrome.tabs.sendMessage(tabId, { type: "traductor_tab_activated" }, (resp) => {
      if (chrome.runtime.lastError || !resp || !resp.ok) {
        injectIntoSingleTab(tabId);
      }
    });
  } catch (_err) {
    injectIntoSingleTab(tabId);
  }
}

async function injectIntoOpenYouTubeTabs() {
  try {
    const tabs = await chrome.tabs.query({
      url: ["https://www.youtube.com/*", "https://m.youtube.com/*"]
    });
    for (const tab of tabs) {
      if (tab.id) {
        injectIntoSingleTab(tab.id);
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

// Always ensure the HUD is visible whenever the user switches to ANY YouTube tab!
chrome.tabs.onActivated.addListener(({ tabId }) => {
  chrome.tabs.get(tabId, (tab) => {
    if (!chrome.runtime.lastError && tab && tab.url) {
      ensureTabHasHud(tabId, tab.url);
    }
  });
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if ((changeInfo.status === "complete" || changeInfo.url) && tab && tab.url) {
    ensureTabHasHud(tabId, tab.url);
  }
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

  if (msg.type === "traductor_yt_captions") {
    const payload = msg.payload || {};
    fetch(BRIDGE_CAPTIONS_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    })
      .then((resp) => sendResponse({ ok: resp.ok }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }

  if (msg.type !== "traductor_yt_sync") {
    return false;
  }

  const extVer = getExtVersion();
  const tabId = sender && sender.tab && typeof sender.tab.id === "number" ? sender.tab.id : 0;
  const tabActive = Boolean(sender && sender.tab && sender.tab.active);
  const payload = Object.assign({}, msg.payload || {}, {
    tab_id: tabId,
    tab_active: tabActive,
    ext_version: extVer
  });
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 2000);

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
      const appVer = String(data.app_version || "");
      if (controlling || tabActive || payload.visible) {
        lastState = {
          appReachable: true,
          appVersion: appVer || lastState.appVersion,
          controlling,
          targetRate,
          playbackRate: Number(payload.playbackRate || 1.0),
          title: String(payload.title || ""),
          url: String(payload.url || ""),
          updatedAt: Date.now()
        };
        updateToolbarBadge(true, controlling, targetRate);
      }
      sendResponse({ ok: true, data });

      // Auto-reload unpacked extension once when Traductor ships a strictly newer version_name!
      if (!reloadScheduled && appVer && extVer && appVer > extVer) {
        reloadScheduled = true;
        setTimeout(() => {
          try {
            chrome.runtime.reload();
          } catch (_e) {}
        }, 350);
      }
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
