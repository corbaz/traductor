// Content script on youtube.com:
// - Renders a sleek, subtle glassmorphic on-video control pill (Play/Pause, Restart 0:00,
//   EN<->ES switch, Male/Female toggle, filtered Voice dropdown menu, and loading spinner).
// - Enforces hold_paused_at=0.0 while preparing so video never leaks unmuted original audio.
// - Auto-pauses the tab you leave on visibilitychange and hands off cleanly when playing another tab.

(() => {
  if (window.__traductorSpeedBridgeV2) {
    return;
  }
  window.__traductorSpeedBridgeV2 = true;

  const HUD_ID = "traductor-yt-speed-hud";
  const MENU_ID = "traductor-yt-voice-menu";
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
  let voiceMenuOpen = false;
  let latestState = {
    direction: "en_to_es",
    voice_id: "es_ES-davefx-medium",
    voice_name: "David",
    voice_gender: "Male",
    voices: []
  };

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
    const existing = document.getElementById(STYLE_ID);
    if (existing) {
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
        opacity: 0.78;
        transition: opacity 0.18s ease, border-color 0.2s ease, background-color 0.2s ease;
      }
      #${HUD_ID}:hover, #${HUD_ID}.menu-open, #${HUD_ID}.busy {
        opacity: 0.98 !important;
        background-color: rgba(15, 23, 42, 0.92) !important;
      }
      #${HUD_ID} .tr-sep {
        width: 1px;
        height: 14px;
        background: rgba(148, 163, 184, 0.28);
        display: inline-block;
        flex-shrink: 0;
      }
      #${HUD_ID} .tr-icon-btn {
        border: 1px solid transparent;
        background: rgba(30, 41, 59, 0.55);
        color: #E2E8F0;
        border-radius: 999px;
        width: 24px;
        height: 22px;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 11px;
        cursor: pointer;
        padding: 0;
        transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
      }
      #${HUD_ID} .tr-icon-btn:hover {
        background: rgba(51, 65, 85, 0.95);
        border-color: rgba(148, 163, 184, 0.4);
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-chip {
        border: 1px solid rgba(148, 163, 184, 0.28);
        background: rgba(30, 41, 59, 0.72);
        color: #CBD5E1;
        border-radius: 999px;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 700;
        cursor: pointer;
        line-height: 1.45;
        letter-spacing: 0.01em;
        transition: all 0.14s ease;
      }
      #${HUD_ID} .tr-chip:hover {
        background: rgba(51, 65, 85, 0.98);
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-chip.active {
        background: rgba(16, 185, 129, 0.92);
        border-color: #34D399;
        color: #052E16;
      }
      #${HUD_ID} .tr-seg {
        display: inline-flex;
        align-items: center;
        background: rgba(15, 23, 42, 0.75);
        border: 1px solid rgba(148, 163, 184, 0.25);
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
        transition: all 0.14s ease;
      }
      #${HUD_ID} .tr-seg-btn:hover {
        color: #FFFFFF;
      }
      #${HUD_ID} .tr-seg-btn.active {
        background: #10B981;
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
      #${MENU_ID} {
        position: absolute;
        top: 44px;
        right: 14px;
        z-index: 75;
        min-width: 168px;
        background: rgba(15, 23, 42, 0.96);
        border: 1px solid rgba(52, 211, 153, 0.45);
        border-radius: 10px;
        padding: 5px;
        display: none;
        flex-direction: column;
        gap: 3px;
        box-shadow: 0 10px 26px rgba(0, 0, 0, 0.6);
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
        background: rgba(51, 65, 85, 0.85);
        color: #FFFFFF;
      }
      #${MENU_ID} .tr-menu-item.selected {
        background: rgba(16, 185, 129, 0.18);
        color: #34D399;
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

  function closeVoiceMenu() {
    voiceMenuOpen = false;
    const menu = document.getElementById(MENU_ID);
    if (menu) {
      menu.style.display = "none";
    }
    const hud = document.getElementById(HUD_ID);
    if (hud) {
      hud.classList.remove("menu-open");
    }
  }

  function renderVoiceDropdown() {
    const player =
      document.querySelector("#movie_player") ||
      document.querySelector(".html5-video-player");
    if (!player) {
      return;
    }
    let menu = document.getElementById(MENU_ID);
    if (!menu) {
      menu = document.createElement("div");
      menu.id = MENU_ID;
      for (const evt of ["click", "mousedown", "mouseup", "dblclick"]) {
        menu.addEventListener(evt, (e) => e.stopPropagation());
      }
      menu.addEventListener("click", (e) => {
        const item = e.target && e.target.closest ? e.target.closest("[data-voice-id]") : null;
        if (!item) return;
        const vid = item.getAttribute("data-voice-id");
        const vname = item.getAttribute("data-voice-name") || "voice";
        closeVoiceMenu();
        if (vid) {
          optimisticBusyText = `Switching to ${vname}...`;
          optimisticBusyUntil = Date.now() + 3500;
          lastHudSignature = "";
          sendSync("voice_select", true, { voice_select: vid });
        }
      });
      player.appendChild(menu);
    } else if (menu.parentElement !== player) {
      player.appendChild(menu);
    }

    const gender = latestState.voice_gender === "Female" ? "Female" : "Male";
    const langTag = latestState.direction === "es_to_en" ? "English" : "Spanish";
    const allVoices = Array.isArray(latestState.voices) ? latestState.voices : [];
    const filtered = allVoices.filter((v) => v && v.gender === gender);
    const list = filtered.length ? filtered : allVoices;

    let html = `<div class="tr-menu-hdr">${langTag} • ${gender} voices</div>`;
    for (const v of list) {
      const isSel = v.id === latestState.voice_id;
      const cls = isSel ? "tr-menu-item selected" : "tr-menu-item";
      const safeName = String(v.name || v.id).replace(/[<>&"]/g, "");
      const safeId = String(v.id || "").replace(/[<>&"]/g, "");
      html += `<button type="button" class="${cls}" data-voice-id="${safeId}" data-voice-name="${safeName}"><span>${safeName}</span><span>${isSel ? "✓" : ""}</span></button>`;
    }
    menu.innerHTML = html;
    menu.style.display = "flex";
    const hud = document.getElementById(HUD_ID);
    if (hud) {
      hud.classList.add("menu-open");
    }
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
        top: "12px",
        right: "14px",
        zIndex: "70",
        display: "none",
        alignItems: "center",
        gap: "5px",
        padding: "4px 9px",
        borderRadius: "999px",
        backgroundColor: "rgba(15, 23, 42, 0.78)",
        border: "1px solid rgba(52, 211, 153, 0.45)",
        color: "#F8FAFC",
        fontFamily: "'Segoe UI', Roboto, Arial, sans-serif",
        fontSize: "11.5px",
        fontWeight: "600",
        pointerEvents: "auto",
        userSelect: "none",
        boxShadow: "0 4px 16px rgba(0, 0, 0, 0.45)",
        backdropFilter: "blur(8px)"
      });
      for (const evt of ["click", "mousedown", "mouseup", "dblclick"]) {
        hud.addEventListener(evt, (e) => e.stopPropagation());
      }
      hud.addEventListener("click", (e) => {
        const target = e.target && e.target.closest ? e.target.closest("[data-action]") : null;
        if (!target) {
          return;
        }
        const action = target.getAttribute("data-action");
        const video = findMainVideo();

        if (action === "toggle_play") {
          closeVoiceMenu();
          if (video) {
            if (video.paused) {
              video.play().catch(() => {});
              sendSync("play", true);
            } else {
              video.pause();
              sendSync("pause", true);
            }
          }
          return;
        }
        if (action === "restart") {
          closeVoiceMenu();
          optimisticBusyText = "Restarting from 0:00...";
          optimisticBusyUntil = Date.now() + 3000;
          lastHudSignature = "";
          if (video) {
            video.currentTime = 0;
          }
          sendSync("restart_video", true);
          return;
        }
        if (action === "toggle_dir") {
          closeVoiceMenu();
          const nextDir = latestState.direction === "es_to_en" ? "en_to_es" : "es_to_en";
          optimisticBusyText = nextDir === "es_to_en" ? "Switching to ES → EN..." : "Switching to EN → ES...";
          optimisticBusyUntil = Date.now() + 4500;
          lastHudSignature = "";
          sendSync("direction_switch", true, { direction_switch: nextDir });
          return;
        }
        if (action === "gender") {
          closeVoiceMenu();
          const chosen = target.getAttribute("data-gender");
          if (chosen === "Male" || chosen === "Female") {
            optimisticBusyText = chosen === "Female" ? "Switching to Female..." : "Switching to Male...";
            optimisticBusyUntil = Date.now() + 3500;
            lastHudSignature = "";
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
      });
      player.appendChild(hud);
      document.addEventListener("click", () => {
        if (voiceMenuOpen) {
          closeVoiceMenu();
        }
      });
    } else if (hud.parentElement !== player) {
      player.appendChild(hud);
    }
    return hud;
  }

  function renderHud(visible, controlling, rate, paused, busyMessage) {
    const hud = ensureHudElement();
    if (!hud) {
      return;
    }
    if (!visible) {
      closeVoiceMenu();
      hud.style.display = "none";
      lastHudSignature = "hidden";
      return;
    }
    const activeBusy =
      busyMessage || (Date.now() < optimisticBusyUntil ? optimisticBusyText : "");
    const pct = Math.round((rate || 1.0) * 100);
    const gender = latestState.voice_gender === "Female" ? "Female" : "Male";
    const dirLabel = latestState.direction === "es_to_en" ? "ES→EN" : "EN→ES";
    const voiceShort = String(latestState.voice_name || "Voice").replace(/[<>&"]/g, "");
    const sig = `${controlling}|${pct}|${paused}|${gender}|${dirLabel}|${voiceShort}|${activeBusy}`;
    if (sig === lastHudSignature) {
      return;
    }
    lastHudSignature = sig;
    hud.style.display = "inline-flex";

    if (activeBusy) {
      closeVoiceMenu();
      hud.classList.add("busy");
      hud.style.borderColor = "rgba(251, 191, 36, 0.85)";
      hud.innerHTML =
        `<span class="tr-spinner"></span>` +
        `<span style="color:#FDE68A">${activeBusy}</span>`;
      return;
    }
    hud.classList.remove("busy");

    const playSymbol = paused ? "&#9654;" : "&#10074;&#10074;";
    const playTitle = paused ? "Play" : "Pause";
    const maleCls = gender === "Male" ? "tr-seg-btn active" : "tr-seg-btn";
    const femCls = gender === "Female" ? "tr-seg-btn active" : "tr-seg-btn";

    let statusHtml = "";
    if (controlling && paused) {
      hud.style.borderColor = "rgba(251, 191, 36, 0.65)";
      statusHtml = `<span style="width:7px;height:7px;border-radius:50%;background:#FBBF24;display:inline-block;"></span>`;
    } else if (controlling) {
      hud.style.borderColor = "rgba(16, 185, 129, 0.72)";
      statusHtml =
        `<span style="width:7px;height:7px;border-radius:50%;background:#10B981;box-shadow:0 0 7px #10B981;display:inline-block;"></span>` +
        `<span style="color:#34D399;font-size:11px;font-weight:700;">${pct}%</span>`;
    } else {
      hud.style.borderColor = "rgba(56, 189, 248, 0.45)";
      statusHtml = `<span style="width:7px;height:7px;border-radius:50%;background:#38BDF8;display:inline-block;"></span>`;
    }

    hud.innerHTML =
      statusHtml +
      `<button type="button" class="tr-icon-btn" data-action="toggle_play" title="${playTitle}">${playSymbol}</button>` +
      `<button type="button" class="tr-icon-btn" data-action="restart" title="Restart from 0:00">&#8635;</button>` +
      `<span class="tr-sep"></span>` +
      `<button type="button" class="tr-chip" data-action="toggle_dir" title="Switch translation language">${dirLabel}</button>` +
      `<span class="tr-seg">` +
      `<button type="button" class="${maleCls}" data-action="gender" data-gender="Male" title="Male voice">&#9794;</button>` +
      `<button type="button" class="${femCls}" data-action="gender" data-gender="Female" title="Female voice">&#9792;</button>` +
      `</span>` +
      `<button type="button" class="tr-chip" data-action="toggle_voices" title="Select voice">${voiceShort} &#9662;</button>`;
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

  function sendSync(eventName, urgent, extraFields) {
    if (inFlight && !urgent) {
      return;
    }
    const path = location.pathname || "";
    const isVideoRoute = path.startsWith("/watch") || path.startsWith("/shorts");
    const video = findMainVideo();
    if (!isVideoRoute || !video) {
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, false, "");
      return;
    }

    const isVisible = document.visibilityState === "visible";
    if (!isVisible && video.paused && !urgent) {
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, true, "");
      return;
    }

    bindVideoEvents(video);
    const currentUrl = location.href;
    const urlChanged = Boolean(lastSeenUrl && currentUrl !== lastSeenUrl);
    lastSeenUrl = currentUrl;
    const extra = extraFields || {};
    const effectiveEvent = extra.gender_switch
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
    }
    const payload = Object.assign(
      {
        event: effectiveEvent,
        gender_switch: "",
        direction_switch: "",
        voice_select: "",
        visible: isVisible,
        url: currentUrl,
        title: document.title || "",
        currentTime: Number.isFinite(video.currentTime) ? video.currentTime : 0,
        duration: Number.isFinite(video.duration) ? video.duration : 0,
        paused: Boolean(video.paused),
        playbackRate: Number.isFinite(video.playbackRate) ? video.playbackRate : 1.0
      },
      extra
    );

    try {
      chrome.runtime.sendMessage({ type: "traductor_yt_sync", payload }, (resp) => {
        if (!urgent && !urlChanged) {
          inFlight = false;
        }
        if (chrome.runtime.lastError || !resp || !resp.ok || !resp.data) {
          restoreNormalSpeed(video);
          renderHud(false, false, 1.0, false, "");
          return;
        }

        const data = resp.data;
        latestState = {
          direction: data.direction === "es_to_en" ? "es_to_en" : "en_to_es",
          voice_id: String(data.voice_id || latestState.voice_id),
          voice_name: String(data.voice_name || latestState.voice_name),
          voice_gender: data.voice_gender === "Female" ? "Female" : "Male",
          voices: Array.isArray(data.voices) ? data.voices : latestState.voices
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

        // Strict hold_paused_at enforcement during PREPARING / switching so video never advances unmuted!
        if (typeof data.hold_paused_at === "number" && Number.isFinite(data.hold_paused_at)) {
          const holdSec = Math.max(0, data.hold_paused_at);
          if (!video.paused) {
            video.pause();
          }
          if (Math.abs(video.currentTime - holdSec) > 0.25) {
            video.currentTime = holdSec;
          }
        } else {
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

        if (data.controlling) {
          const target = Math.max(0.85, Math.min(1.0, Number(data.target_rate || 1.0)));
          wasControlledByTraductor = true;
          if (Math.abs(video.playbackRate - target) > 0.005) {
            video.playbackRate = target;
          }
          renderHud(true, true, video.playbackRate, Boolean(video.paused), data.busy_message || "");
        } else {
          restoreNormalSpeed(video);
          renderHud(true, false, video.playbackRate, Boolean(video.paused), data.busy_message || "");
        }
      });
    } catch (_err) {
      if (!urgent && !urlChanged) {
        inFlight = false;
      }
      restoreNormalSpeed(video);
      renderHud(false, false, 1.0, false, "");
    }
  }

  // Auto-pause the video in the tab you leave, and claim control cleanly when switching to a tab!
  document.addEventListener("visibilitychange", () => {
    const video = findMainVideo();
    if (document.visibilityState === "hidden") {
      closeVoiceMenu();
      if (wasControlledByTraductor && video && !video.paused) {
        video.pause();
        sendSync("pause", true);
      }
    } else if (document.visibilityState === "visible") {
      sendSync("tick", true);
    }
  });

  setInterval(() => sendSync("tick", false), 180);
  sendSync("tick", true);
})();
