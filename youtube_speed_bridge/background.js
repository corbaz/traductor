// 100% local localhost relay between YouTube and Traductor (127.0.0.1:18765).
// Enforces active-tab identity, relays passively captured pot-signed YouTube captions,
// auto-reloads when Traductor updates to a newer version, updates the toolbar badge, and mutes
// the tab whose video our dub replaces.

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

// Once for each version of the app. An extension added from another folder than the app's is still
// the earlier one after reloading, and would go on reloading itself for as long as a video is open.
async function reloadForNewerApp(appVer) {
  if (reloadScheduled) {
    return;
  }
  reloadScheduled = true;
  try {
    const { reloadedFor } = await chrome.storage.local.get("reloadedFor");
    if (reloadedFor !== appVer) {
      await chrome.storage.local.set({ reloadedFor: appVer });
      setTimeout(() => chrome.runtime.reload(), 350);
      return;
    }
  } catch (_e) {}
  reloadScheduled = false;
}

let lastState = {
  appReachable: false,
  appVersion: "",
  controlling: false,
  playbackRate: 1.0,
  title: "",
  url: "",
  updatedAt: 0
};

function updateToolbarBadge(reachable, controlling) {
  if (!chrome.action) {
    return;
  }
  if (!reachable) {
    chrome.action.setBadgeText({ text: "OFF" });
    chrome.action.setBadgeBackgroundColor({ color: "#475569" });
    return;
  }
  if (controlling) {
    chrome.action.setBadgeText({ text: "DUB" });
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

// --- The tab's own mute ---------------------------------------------------------------------
// While our dub replaces a video's sound its tab is muted, as the tab's speaker button does:
// nothing of the video then reaches any sound device, whatever listens to them. Only a tab this
// extension muted is given its sound back; one the viewer muted is theirs.
function mutedByUs(tab) {
  const info = tab && tab.mutedInfo;
  return Boolean(info && info.muted && info.reason === "extension" && info.extensionId === chrome.runtime.id);
}

async function setTabMuted(tabId, muted) {
  const tab = await chrome.tabs.get(tabId);
  const isMuted = Boolean(tab && tab.mutedInfo && tab.mutedInfo.muted);
  if (muted && !isMuted) {
    await chrome.tabs.update(tabId, { muted: true });
  } else if (!muted && mutedByUs(tab)) {
    await chrome.tabs.update(tabId, { muted: false });
  }
}

function injectIntoSingleTab(tabId) {
  if (!tabId) return;
  chrome.scripting
    .executeScript({
      target: { tabId },
      world: "MAIN",
      files: ["caption_sniffer.js", "audio_tracks.js", "captions_control.js", "player_volume.js", "player_speed.js"]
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
  updateToolbarBadge(false, false);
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
  // A tab that leaves YouTube has no pill to ask for its sound back.
  if (changeInfo.url && !isYouTubeUrl(changeInfo.url) && mutedByUs(tab)) {
    chrome.tabs.update(tabId, { muted: false }).catch(() => {});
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
          updateToolbarBadge(true, lastState.controlling);
          sendResponse({ ok: true, injectedTabs: count, state: lastState });
        })
        .catch(() => {
          lastState.appReachable = false;
          updateToolbarBadge(false, false);
          sendResponse({ ok: true, injectedTabs: count, state: lastState });
        });
    });
    return true;
  }

  if (msg.type === "traductor_tab_mute") {
    const tabId = sender && sender.tab && typeof sender.tab.id === "number" ? sender.tab.id : 0;
    if (!tabId) {
      sendResponse({ ok: false });
      return false;
    }
    setTabMuted(tabId, Boolean(msg.muted))
      .then(() => sendResponse({ ok: true }))
      .catch(() => sendResponse({ ok: false }));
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
      const appVer = String(data.app_version || "");
      if (controlling || tabActive || payload.visible) {
        lastState = {
          appReachable: true,
          appVersion: appVer || lastState.appVersion,
          controlling,
          playbackRate: Number(payload.playbackRate || 1.0),
          title: String(payload.title || ""),
          url: String(payload.url || ""),
          updatedAt: Date.now()
        };
        updateToolbarBadge(true, controlling);
      }
      sendResponse({ ok: true, data });

      // Auto-reload unpacked extension once when Traductor ships a strictly newer version_name!
      if (appVer && extVer && appVer > extVer) {
        reloadForNewerApp(appVer);
      }
    })
    .catch(() => {
      clearTimeout(timer);
      lastState.appReachable = false;
      lastState.controlling = false;
      updateToolbarBadge(false, false);
      sendResponse({ ok: false });
    });

  return true;
});
