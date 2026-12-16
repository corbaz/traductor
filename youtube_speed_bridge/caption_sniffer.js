// Runs in YouTube's MAIN world at document_start.
// Passively captures YouTube's OWN pot-signed /api/timedtext responses (zero extra requests,
// immune to HTTP 429 / IpBlocked) and can gently ask movie_player to load captions if CC is off.

(() => {
  if (window.__traductorCaptionSnifferV1) {
    return;
  }
  window.__traductorCaptionSnifferV1 = true;

  const captionCache = new Map();
  let restoreHiddenCcTimer = null;
  let temporarilyEnabledCc = false;

  function normLang(raw) {
    const s = String(raw || "").toLowerCase();
    if (s.startsWith("es")) return "es";
    if (s.startsWith("en")) return "en";
    return s.split("-")[0] || "en";
  }

  function currentPageVideoId() {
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

  function decodeEntities(text) {
    return String(text || "")
      .replace(/&amp;/g, "&")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&#(\d+);/g, (_m, n) => String.fromCharCode(Number(n)))
      .replace(/<[^>]+>/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function parseTimedTextBody(bodyText) {
    if (!bodyText || typeof bodyText !== "string") {
      return [];
    }
    const trimmed = bodyText.trim();
    if (!trimmed) {
      return [];
    }

    // Format 1: YouTube json3
    if (trimmed.startsWith("{")) {
      try {
        const data = JSON.parse(trimmed);
        const events = Array.isArray(data && data.events) ? data.events : [];
        const cues = [];
        for (const ev of events) {
          if (!ev || !Array.isArray(ev.segs) || typeof ev.tStartMs !== "number") {
            continue;
          }
          const text = decodeEntities(
            ev.segs.map((s) => (s && typeof s.utf8 === "string" ? s.utf8 : "")).join("")
          );
          if (!text) continue;
          const startSec = Math.max(0, ev.tStartMs / 1000.0);
          const durMs = typeof ev.dDurationMs === "number" && ev.dDurationMs > 0 ? ev.dDurationMs : 2000;
          cues.push({
            start_sec: startSec,
            end_sec: startSec + Math.max(0.25, durMs / 1000.0),
            text
          });
        }
        return cues;
      } catch (_e) {
        return [];
      }
    }

    // Format 2: YouTube XML (srv1 / srv3)
    if (trimmed.startsWith("<")) {
      try {
        const doc = new DOMParser().parseFromString(trimmed, "text/xml");
        const cues = [];
        const pNodes = doc.querySelectorAll("p[t]");
        if (pNodes.length > 0) {
          for (const node of pNodes) {
            const text = decodeEntities(node.textContent || "");
            if (!text) continue;
            const startMs = Number(node.getAttribute("t") || 0);
            const durMs = Number(node.getAttribute("d") || 2000);
            const startSec = Math.max(0, startMs / 1000.0);
            cues.push({
              start_sec: startSec,
              end_sec: startSec + Math.max(0.25, (durMs > 0 ? durMs : 2000) / 1000.0),
              text
            });
          }
          return cues;
        }
        const textNodes = doc.querySelectorAll("text[start]");
        for (const node of textNodes) {
          const text = decodeEntities(node.textContent || "");
          if (!text) continue;
          const startSec = Math.max(0, Number(node.getAttribute("start") || 0));
          const durSec = Number(node.getAttribute("dur") || 2.0);
          cues.push({
            start_sec: startSec,
            end_sec: startSec + Math.max(0.25, durSec > 0 ? durSec : 2.0),
            text
          });
        }
        return cues;
      } catch (_e) {
        return [];
      }
    }
    return [];
  }

  function handleCapturedTimedText(urlStr, bodyText) {
    try {
      const cues = parseTimedTextBody(bodyText);
      if (!cues.length) {
        return;
      }
      const u = new URL(urlStr, location.origin);
      const videoId = u.searchParams.get("v") || currentPageVideoId();
      if (!videoId) {
        return;
      }
      const lang = normLang(u.searchParams.get("tlang") || u.searchParams.get("lang") || "en");
      captionCache.set(`${videoId}:${lang}`, cues);
      window.postMessage(
        {
          type: "TRADUCTOR_CAPTIONS_CAPTURED",
          videoId,
          lang,
          cues
        },
        "*"
      );

      // If we silently toggled CC on just to trigger YouTube's pot-signed caption load, turn CC back off
      if (temporarilyEnabledCc) {
        temporarilyEnabledCc = false;
        if (restoreHiddenCcTimer) {
          clearTimeout(restoreHiddenCcTimer);
          restoreHiddenCcTimer = null;
        }
        try {
          const player = document.getElementById("movie_player");
          if (player && typeof player.setOption === "function") {
            player.setOption("captions", "track", {});
          }
        } catch (_e) {}
      }
    } catch (_e) {}
  }

  // 1. Passive window.fetch interceptor (zero extra HTTP calls!)
  const origFetch = window.fetch;
  if (typeof origFetch === "function") {
    window.fetch = function (...args) {
      const req = args[0];
      const urlStr = typeof req === "string" ? req : req && req.url ? req.url : "";
      const promise = origFetch.apply(this, args);
      if (urlStr && urlStr.includes("/api/timedtext")) {
        promise
          .then((resp) => {
            if (resp && resp.ok) {
              return resp.clone().text().then((txt) => handleCapturedTimedText(urlStr, txt));
            }
          })
          .catch(() => {});
      }
      return promise;
    };
  }

  // 2. Passive XMLHttpRequest interceptor (zero extra HTTP calls!)
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.__traductorUrl = typeof url === "string" ? url : String(url || "");
    return origOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function (...args) {
    if (this.__traductorUrl && this.__traductorUrl.includes("/api/timedtext")) {
      this.addEventListener(
        "load",
        () => {
          try {
            if (this.status >= 200 && this.status < 300 && typeof this.responseText === "string") {
              handleCapturedTimedText(this.__traductorUrl, this.responseText);
            }
          } catch (_e) {}
        },
        { once: true }
      );
    }
    return origSend.apply(this, args);
  };

  // 3. Respond to on-demand caption triggers from content.js using YouTube's OWN player
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.type !== "TRADUCTOR_TRIGGER_CAPTIONS") {
      return;
    }
    const targetVid = String(event.data.videoId || currentPageVideoId());
    const targetLang = normLang(event.data.lang || "en");
    if (!targetVid) {
      return;
    }

    // Already captured passively? Replay instantaneously with zero network traffic!
    const cached = captionCache.get(`${targetVid}:${targetLang}`);
    if (cached && cached.length > 0) {
      window.postMessage(
        {
          type: "TRADUCTOR_CAPTIONS_CAPTURED",
          videoId: targetVid,
          lang: targetLang,
          cues: cached
        },
        "*"
      );
      return;
    }

    // Otherwise ask YouTube's native player to load the track (so YouTube supplies its valid pot token!)
    try {
      const player = document.getElementById("movie_player");
      if (!player) {
        return;
      }
      if (typeof player.loadModule === "function") {
        player.loadModule("captions");
      }
      const hadActiveTrack = Boolean(
        typeof player.getOption === "function" &&
          player.getOption("captions", "track") &&
          player.getOption("captions", "track").languageCode
      );
      const tracklist =
        typeof player.getOption === "function" ? player.getOption("captions", "tracklist") : null;
      if (Array.isArray(tracklist) && tracklist.length > 0 && typeof player.setOption === "function") {
        const match =
          tracklist.find((t) => normLang(t.languageCode) === targetLang && t.kind !== "asr") ||
          tracklist.find((t) => normLang(t.languageCode) === targetLang) ||
          tracklist[0];
        if (match) {
          if (!hadActiveTrack) {
            temporarilyEnabledCc = true;
            if (restoreHiddenCcTimer) clearTimeout(restoreHiddenCcTimer);
            restoreHiddenCcTimer = setTimeout(() => {
              temporarilyEnabledCc = false;
            }, 3500);
          }
          // Toggle track so YouTube player fires its native pot-signed /api/timedtext fetch
          if (hadActiveTrack) {
            player.setOption("captions", "track", {});
          }
          setTimeout(() => {
            try {
              player.setOption("captions", "track", match);
            } catch (_e) {}
          }, 40);
        }
      }
    } catch (_e) {}
  });
})();
