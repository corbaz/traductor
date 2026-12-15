// Content script on youtube.com: pushes INSTANT DOM events (pause, play, seeking, seeked)
// for <40ms audio cut/resume/jump + subtle ~88%-100% playback speed and live on-video HUD!

(() => {
  if (window.__traductorSpeedBridgeActive) {
    return;
  }
  window.__traductorSpeedBridgeActive = true;

  const HUD_ID = "traductor-yt-speed-hud";
  let wasControlledByTraductor = false;
  let inFlight = false;
  let boundVideo = null;
  let lastSeenUrl = "";

  function findMainVideo() {
    return (
      document.querySelector("video.html5-main-video") ||
      document.querySelector("video")
    );
  }

  function ensureHudElement() {
    const player =
      document.querySelector("#movie_player") ||
      document.querySelector(".html5-video-player");
    if (!player) {
      return null;
    }
    let hud = document.getElementById(HUD_ID);
    if (!hud) {
      hud = document.createElement("div");
      hud.id = HUD_ID;
      Object.assign(hud.style, {
        position: "absolute",
        top: "14px",
        right: "16px",
        zIndex: "65",
        display: "none",
        alignItems: "center",
        gap: "7px",
        padding: "5px 11px",
        borderRadius: "999px",
        backgroundColor: "rgba(15, 23, 42, 0.84)",
        border: "1px solid rgba(52, 211, 153, 0.45)",
        color: "#F8FAFC",
        fontFamily: "'Segoe UI', Roboto, Arial, sans-serif",
        fontSize: "12px",
        fontWeight: "600",
        letterSpacing: "0.2px",
        pointerEvents: "none",
        boxShadow: "0 4px 12px rgba(0, 0, 0, 0.45)",
        backdropFilter: "blur(6px)",
        transition: "opacity 0.2s ease, border-color 0.2s ease"
      });
      player.appendChild(hud);
    } else if (hud.parentElement !== player) {
      player.appendChild(hud);
    }
    return hud;
  }

  function renderHud(visible, controlling, rate, paused) {
    const hud = ensureHudElement();
    if (!hud) {
      return;
    }
    if (!visible) {
      hud.style.display = "none";
      return;
    }
    const pct = Math.round((rate || 1.0) * 100);
    hud.style.display = "inline-flex";
    if (controlling && paused) {
      hud.style.opacity = "0.90";
      hud.style.borderColor = "rgba(251, 191, 36, 0.75)";
      hud.innerHTML =
        `<span style="width:8px;height:8px;border-radius:50%;background:#FBBF24;display:inline-block;"></span>` +
        `<span>Traductor Sync &bull; <strong style="color:#FBBF24">Paused</strong></span>`;
    } else if (controlling) {
      hud.style.opacity = "0.96";
      hud.style.borderColor = "rgba(16, 185, 129, 0.85)";
      hud.innerHTML =
        `<span style="width:8px;height:8px;border-radius:50%;background:#10B981;box-shadow:0 0 8px #10B981;display:inline-block;"></span>` +
        `<span>Traductor Sync &bull; Video <strong style="color:#34D399">${pct}%</strong></span>`;
    } else {
      hud.style.opacity = "0.72";
      hud.style.borderColor = "rgba(56, 189, 248, 0.45)";
      hud.innerHTML =
        `<span style="width:7px;height:7px;border-radius:50%;background:#38BDF8;display:inline-block;"></span>` +
        `<span style="color:#CBD5E1">Traductor Bridge Ready (${pct}%)</span>`;
    }
  }

  function restoreNormalSpeed(video) {
    if (wasControlledByTraductor && video) {
      if (Math.abs(video.playbackRate - 1.0) > 0.005) {
        video.playbackRate = 1.0;
      }
      wasControlledByTraductor = false;
    }
  }

  function bindVideoEvents(video) {
    if (!video || video === boundVideo) {
      return;
    }
    boundVideo = video;
    for (const evtName of ["pause", "play", "seeking", "seeked"]) {
      video.addEventListener(
        evtName,
        () => {
          sendSync(evtName, true);
        },
        { passive: true }
      );
    }
  }

  function sendSync(eventName, urgent) {
    if (inFlight && !urgent) {
      return;
    }
    const path = location.pathname || "";
    const isVideoRoute = path.startsWith("/watch") || path.startsWith("/shorts");
    const video = findMainVideo();
    if (!isVideoRoute || !video) {
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, false);
      return;
    }

    bindVideoEvents(video);
    const currentUrl = location.href;
    const urlChanged = Boolean(lastSeenUrl && currentUrl !== lastSeenUrl);
    lastSeenUrl = currentUrl;
    const effectiveEvent = urlChanged ? "video_changed" : (eventName || "tick");

    if (!urgent && !urlChanged) {
      inFlight = true;
    }
    const payload = {
      event: effectiveEvent,
      url: currentUrl,
      title: document.title || "",
      currentTime: Number.isFinite(video.currentTime) ? video.currentTime : 0,
      duration: Number.isFinite(video.duration) ? video.duration : 0,
      paused: Boolean(video.paused),
      playbackRate: Number.isFinite(video.playbackRate) ? video.playbackRate : 1.0
    };

    try {
      chrome.runtime.sendMessage({ type: "traductor_yt_sync", payload }, (resp) => {
        if (!urgent && !urlChanged) {
          inFlight = false;
        }
        if (chrome.runtime.lastError || !resp || !resp.ok || !resp.data) {
          restoreNormalSpeed(video);
          renderHud(false, false, 1.0, false);
          return;
        }

        const data = resp.data;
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

        if (data.controlling) {
          const target = Math.max(0.85, Math.min(1.0, Number(data.target_rate || 1.0)));
          wasControlledByTraductor = true;
          if (Math.abs(video.playbackRate - target) > 0.005) {
            video.playbackRate = target;
          }
          renderHud(true, true, video.playbackRate, Boolean(video.paused));
        } else {
          restoreNormalSpeed(video);
          renderHud(true, false, video.playbackRate, Boolean(video.paused));
        }
      });
    } catch (_err) {
      if (!urgent) {
        inFlight = false;
      }
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, false);
    }
  }

  setInterval(() => sendSync("tick", false), 180);
  sendSync("tick", true);
})();
