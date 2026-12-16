// Content script on youtube.com: pushes INSTANT DOM events (pause, play, seeking, video_changed),
// renders an interactive on-video HUD with clickable Male/Female voice switch & animated spinner,
// and coordinates subtle ~88%-100% playback speed with Traductor (127.0.0.1:18765).

(() => {
  if (window.__traductorSpeedBridgeActive) {
    return;
  }
  window.__traductorSpeedBridgeActive = true;

  const HUD_ID = "traductor-yt-speed-hud";
  const STYLE_ID = "traductor-yt-hud-style";
  let wasControlledByTraductor = false;
  let inFlight = false;
  let boundVideo = null;
  let lastSeenUrl = "";
  let optimisticBusyUntil = 0;
  let optimisticBusyText = "";
  let lastHudSignature = "";
  let lastTriggeredCaptionKey = "";
  let lastTriggeredCaptionAt = 0;

  // Forward passively captured pot-signed YouTube captions from caption_sniffer.js -> background -> Traductor
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.type !== "TRADUCTOR_CAPTIONS_CAPTURED") {
      return;
    }
    const { videoId, lang, cues } = event.data;
    if (!videoId || !Array.isArray(cues) || cues.length === 0) {
      return;
    }
    try {
      chrome.runtime.sendMessage(
        {
          type: "traductor_yt_captions",
          payload: { video_id: String(videoId), lang: String(lang || "en"), cues }
        },
        () => {
          void chrome.runtime.lastError;
        }
      );
    } catch (_err) {}
  });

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
      #${HUD_ID} .tr-btn {
        border: 1px solid rgba(148, 163, 184, 0.35);
        background: rgba(30, 41, 59, 0.9);
        color: #CBD5E1;
        border-radius: 999px;
        padding: 2px 9px;
        font-size: 11px;
        font-weight: 700;
        cursor: pointer;
        line-height: 1.5;
        transition: all 0.15s ease;
      }
      #${HUD_ID} .tr-btn:hover {
        background: rgba(51, 65, 85, 0.98);
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-btn.active {
        background: #10B981;
        border-color: #34D399;
        color: #052E16;
      }
      #${HUD_ID} .tr-spinner {
        width: 12px;
        height: 12px;
        border: 2px solid rgba(251, 191, 36, 0.3);
        border-top-color: #FBBF24;
        border-radius: 50%;
        display: inline-block;
        animation: traductor-spin 0.75s linear infinite;
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function findMainVideo() {
    return (
      document.querySelector("video.html5-main-video") ||
      document.querySelector("video")
    );
  }

  function ensureHudElement() {
    ensureHudStyles();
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
        zIndex: "70",
        display: "none",
        alignItems: "center",
        gap: "7px",
        padding: "5px 10px",
        borderRadius: "999px",
        backgroundColor: "rgba(15, 23, 42, 0.88)",
        border: "1px solid rgba(52, 211, 153, 0.5)",
        color: "#F8FAFC",
        fontFamily: "'Segoe UI', Roboto, Arial, sans-serif",
        fontSize: "12px",
        fontWeight: "600",
        pointerEvents: "auto",
        userSelect: "none",
        boxShadow: "0 4px 14px rgba(0, 0, 0, 0.5)",
        backdropFilter: "blur(6px)",
        transition: "opacity 0.2s ease, border-color 0.2s ease"
      });
      // Prevent clicks on the Traductor pill from toggling YouTube's play/pause click overlay
      for (const evt of ["click", "mousedown", "mouseup", "dblclick"]) {
        hud.addEventListener(evt, (e) => e.stopPropagation());
      }
      hud.addEventListener("click", (e) => {
        const btn = e.target && e.target.closest ? e.target.closest("[data-gender]") : null;
        if (!btn) {
          return;
        }
        const chosen = btn.getAttribute("data-gender");
        if (chosen === "Male" || chosen === "Female") {
          optimisticBusyText = chosen === "Female" ? "Switching to Female voice..." : "Switching to Male voice...";
          optimisticBusyUntil = Date.now() + 3500;
          lastHudSignature = "";
          renderHud(true, true, 1.0, false, chosen, optimisticBusyText);
          sendSync("gender_switch", true, chosen);
        }
      });
      player.appendChild(hud);
    } else if (hud.parentElement !== player) {
      player.appendChild(hud);
    }
    return hud;
  }

  function renderHud(visible, controlling, rate, paused, voiceGender, busyMessage) {
    const hud = ensureHudElement();
    if (!hud) {
      return;
    }
    if (!visible) {
      hud.style.display = "none";
      lastHudSignature = "hidden";
      return;
    }
    const activeBusy =
      busyMessage || (Date.now() < optimisticBusyUntil ? optimisticBusyText : "");
    const pct = Math.round((rate || 1.0) * 100);
    const gender = voiceGender === "Female" ? "Female" : "Male";
    const sig = `${controlling}|${pct}|${paused}|${gender}|${activeBusy}`;
    if (sig === lastHudSignature) {
      return;
    }
    lastHudSignature = sig;
    hud.style.display = "inline-flex";

    if (activeBusy) {
      hud.style.opacity = "0.98";
      hud.style.borderColor = "rgba(251, 191, 36, 0.85)";
      hud.innerHTML =
        `<span class="tr-spinner"></span>` +
        `<span style="color:#FDE68A">${activeBusy}</span>`;
      return;
    }

    const maleCls = gender === "Male" ? "tr-btn active" : "tr-btn";
    const femCls = gender === "Female" ? "tr-btn active" : "tr-btn";
    const switchHtml =
      `<span style="width:1px;height:14px;background:rgba(148,163,184,0.3);display:inline-block;"></span>` +
      `<button type="button" class="${maleCls}" data-gender="Male">&#9794; Male</button>` +
      `<button type="button" class="${femCls}" data-gender="Female">&#9792; Female</button>`;

    if (controlling && paused) {
      hud.style.opacity = "0.94";
      hud.style.borderColor = "rgba(251, 191, 36, 0.75)";
      hud.innerHTML =
        `<span style="width:8px;height:8px;border-radius:50%;background:#FBBF24;display:inline-block;"></span>` +
        `<span style="color:#FBBF24">Paused</span>` +
        switchHtml;
    } else if (controlling) {
      hud.style.opacity = "0.96";
      hud.style.borderColor = "rgba(16, 185, 129, 0.85)";
      hud.innerHTML =
        `<span style="width:8px;height:8px;border-radius:50%;background:#10B981;box-shadow:0 0 8px #10B981;display:inline-block;"></span>` +
        `<span><strong style="color:#34D399">${pct}%</strong></span>` +
        switchHtml;
    } else {
      hud.style.opacity = "0.80";
      hud.style.borderColor = "rgba(56, 189, 248, 0.45)";
      hud.innerHTML =
        `<span style="width:7px;height:7px;border-radius:50%;background:#38BDF8;display:inline-block;"></span>` +
        `<span style="color:#CBD5E1">Traductor</span>` +
        switchHtml;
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

  function sendSync(eventName, urgent, genderSwitch) {
    if (inFlight && !urgent) {
      return;
    }
    const path = location.pathname || "";
    const isVideoRoute = path.startsWith("/watch") || path.startsWith("/shorts");
    const video = findMainVideo();
    if (!isVideoRoute || !video) {
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, false, "Male", "");
      return;
    }

    const isVisible = document.visibilityState === "visible";
    // Dormant hidden paused background tabs must NEVER spam /sync or interfere with the active tab!
    if (!isVisible && video.paused && !urgent) {
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, true, "Male", "");
      return;
    }

    bindVideoEvents(video);
    const currentUrl = location.href;
    const urlChanged = Boolean(lastSeenUrl && currentUrl !== lastSeenUrl);
    lastSeenUrl = currentUrl;
    const effectiveEvent = genderSwitch
      ? "gender_switch"
      : urlChanged
      ? "video_changed"
      : eventName || "tick";

    if (!urgent && !urlChanged) {
      inFlight = true;
    }
    const payload = {
      event: effectiveEvent,
      gender_switch: genderSwitch || "",
      visible: isVisible,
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
          renderHud(false, false, 1.0, false, "Male", "");
          return;
        }

        const data = resp.data;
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
          renderHud(
            true,
            true,
            video.playbackRate,
            Boolean(video.paused),
            data.voice_gender,
            data.busy_message || ""
          );
        } else {
          restoreNormalSpeed(video);
          renderHud(
            true,
            false,
            video.playbackRate,
            Boolean(video.paused),
            data.voice_gender,
            data.busy_message || ""
          );
        }
      });
    } catch (_err) {
      if (!urgent && !urlChanged) {
        inFlight = false;
      }
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, false, "Male", "");
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      sendSync("tick", true);
    }
  });
  setInterval(() => sendSync("tick", false), 180);
  sendSync("tick", true);
})();
