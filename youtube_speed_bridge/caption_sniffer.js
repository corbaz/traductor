// Runs in YouTube's MAIN world at document_start.
// Read-only observer of YouTube's own /api/timedtext responses: the app dubs from the captions in
// the language the video is spoken in. It never touches the player or its subtitles.
// The viewer reads YouTube's translation of those captions, so the answer observed is often a
// translation: that one is never passed off as the source. The source is the same request
// without its translation, and is fetched only when the app asks for it.

(() => {
  if (window.__traductorCaptionSnifferV4) {
    return;
  }
  window.__traductorCaptionSnifferV4 = true;

  const captionCache = new Map();
  // Where the captions of a video and language come from, as YouTube itself asked for them.
  const sourceUrls = new Map();
  const fetching = new Set();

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
      const lang = normLang(u.searchParams.get("lang") || "en");
      const translated = Boolean(u.searchParams.get("tlang"));
      u.searchParams.delete("tlang");
      sourceUrls.set(`${videoId}:${lang}`, u.href);
      if (translated) {
        return; // a translation of the captions, not the captions
      }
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
    } catch (_e) {}
  }

  // 1. Passive window.fetch observer (never alters or consumes YouTube's response!)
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

  // 2. Passive XMLHttpRequest observer supporting text, json, and arraybuffer safely!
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
            if (this.status < 200 || this.status >= 300) return;
            let bodyText = "";
            if (!this.responseType || this.responseType === "text") {
              bodyText = this.responseText || "";
            } else if (this.responseType === "json" && this.response) {
              bodyText = JSON.stringify(this.response);
            } else if (this.responseType === "arraybuffer" && this.response) {
              bodyText = new TextDecoder("utf-8").decode(new Uint8Array(this.response));
            }
            if (bodyText) {
              handleCapturedTimedText(this.__traductorUrl, bodyText);
            }
          } catch (_e) {}
        },
        { once: true }
      );
    }
    return origSend.apply(this, args);
  };

  // The captions the app asks for, when YouTube only ever fetched their translation.
  function fetchSource(key) {
    const url = sourceUrls.get(key);
    if (!url || fetching.has(key) || typeof origFetch !== "function") {
      return;
    }
    fetching.add(key);
    origFetch
      .call(window, url, { credentials: "include" })
      .then((resp) => (resp && resp.ok ? resp.text() : ""))
      .then((txt) => {
        if (txt) {
          handleCapturedTimedText(url, txt);
        }
      })
      .catch(() => {})
      .then(() => fetching.delete(key));
  }

  // 3. Replay cached captions on demand without EVER mutating movie_player CC settings!
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.type !== "TRADUCTOR_TRIGGER_CAPTIONS") {
      return;
    }
    const targetVid = String(event.data.videoId || currentPageVideoId());
    const targetLang = normLang(event.data.lang || "en");
    if (!targetVid) {
      return;
    }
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
    fetchSource(`${targetVid}:${targetLang}`);
  });
})();
