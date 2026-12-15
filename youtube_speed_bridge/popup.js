function refreshPopup() {
  chrome.runtime.sendMessage({ type: "traductor_ensure_injected" }, (resp) => {
    const badge = document.getElementById("statusBadge");
    const metric = document.getElementById("rateMetric");
    const detail = document.getElementById("detailText");
    const versionEl = document.getElementById("versionText");

    if (!resp || !resp.state || !resp.state.appReachable) {
      badge.textContent = "APP CLOSED";
      badge.className = "badge";
      metric.textContent = "100%";
      detail.textContent = "Start the Traductor desktop app to enable automatic speed coordination.";
      if (versionEl) versionEl.textContent = "App version: offline";
      return;
    }

    const st = resp.state;
    const pct = Math.round((st.controlling ? st.targetRate : st.playbackRate || 1.0) * 100);
    metric.textContent = `${pct}%`;
    if (versionEl) {
      versionEl.textContent = st.appVersion ? `App version: ${st.appVersion}` : "App version: active";
    }

    if (st.controlling) {
      badge.textContent = "DUBBING LIVE";
      badge.className = "badge ok";
      detail.textContent = st.title
        ? `Syncing "${st.title.slice(0, 42)}" with natural Spanish speech.`
        : "Actively pacing YouTube video for unhurried Spanish voice.";
    } else {
      badge.textContent = "READY";
      badge.className = "badge standby";
      detail.textContent = "Connected to Traductor (127.0.0.1). Open a YouTube video and click START in the app.";
    }
  });
}

document.getElementById("openYtBtn").addEventListener("click", async () => {
  const tabs = await chrome.tabs.query({ url: ["https://www.youtube.com/*"] });
  if (tabs.length > 0 && tabs[0].id) {
    await chrome.tabs.update(tabs[0].id, { active: true });
    refreshPopup();
  } else {
    await chrome.tabs.create({ url: "https://www.youtube.com" });
  }
});

refreshPopup();
setInterval(refreshPopup, 800);
