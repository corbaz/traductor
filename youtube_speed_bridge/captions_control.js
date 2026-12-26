// Runs in YouTube's MAIN world. Shows YouTube's own subtitles in a language (its own track in
// that language, or its automatic translation into it) and turns them off, only when the content
// script asks. The subtitles are always YouTube's: nothing is drawn from here.
//
// The calls are the ones community projects use on the same player (code-charity/youtube,
// zpix1/yt-anti-translate, YouTube-Enhancer/extension) and were checked on the real player:
//   getOption("captions", "tracklist", { includeAsr: true })   the tracks, automatic ones included
//   setOption("captions", "track", track)                      shows that track (and turns subtitles on)
//   setOption("captions", "track", { ...track, translationLanguage: { languageCode, languageName } })
//                                                              shows its automatic translation
//   isSubtitlesOn() / toggleSubtitles()                        the state of the CC button, and pressing it

(() => {
  if (window.__traductorCaptionsControlV2) {
    return;
  }
  window.__traductorCaptionsControlV2 = true;

  function pageVideoId() {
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

  function baseLang(code) {
    return String(code || "").split("-")[0].toLowerCase();
  }

  function getPlayer() {
    const player = document.getElementById("movie_player");
    return player && typeof player.getOption === "function" && typeof player.setOption === "function"
      ? player
      : null;
  }

  function renderer(player) {
    try {
      const response = (typeof player.getPlayerResponse === "function" && player.getPlayerResponse()) || {};
      return (response.captions && response.captions.playerCaptionsTracklistRenderer) || {};
    } catch (_e) {
      return {};
    }
  }

  // One shape for a track, whether it comes from the captions module or from the player response.
  function normalize(raw) {
    const mark = String(raw.vss_id || raw.vssId || "");
    return {
      lang: baseLang(raw.languageCode),
      automatic: raw.kind === "asr" || mark.startsWith("a."),
      translatable: Boolean(raw.is_translateable === undefined ? raw.isTranslatable : raw.is_translateable),
      raw
    };
  }

  // The video's tracks. The captions module lists them once it is loaded; until then (and when a
  // new video has not replaced the previous one's list yet) the player response is the source.
  function listTracks(player, load) {
    let listed = [];
    try {
      listed = player.getOption("captions", "tracklist", { includeAsr: true }) || [];
    } catch (_e) {
      listed = [];
    }
    if (!listed.length && load && typeof player.loadModule === "function") {
      try {
        player.loadModule("captions");
        listed = player.getOption("captions", "tracklist", { includeAsr: true }) || [];
      } catch (_e) {
        listed = [];
      }
    }
    if (!listed.length) {
      const fromResponse = renderer(player).captionTracks;
      listed = Array.isArray(fromResponse) ? fromResponse : [];
    }
    return listed.filter((t) => t && t.languageCode).map(normalize);
  }

  function translationTargets(player) {
    let listed = [];
    try {
      listed = player.getOption("captions", "translationLanguages") || [];
    } catch (_e) {
      listed = [];
    }
    if (!listed.length) {
      const fromResponse = renderer(player).translationLanguages;
      listed = (Array.isArray(fromResponse) ? fromResponse : []).map((t) => ({
        languageCode: t.languageCode,
        languageName:
          (t.languageName && (t.languageName.simpleText || t.languageName)) || String(t.languageCode || "")
      }));
    }
    return listed.filter((t) => t && t.languageCode);
  }

  function isOn(player) {
    try {
      return typeof player.isSubtitlesOn === "function" ? Boolean(player.isSubtitlesOn()) : false;
    } catch (_e) {
      return false;
    }
  }

  function adShowing(player) {
    return /(^|\s)ad-showing(\s|$)/.test(String(player.className || ""));
  }

  function report() {
    const player = getPlayer();
    const videoId = pageVideoId();
    const message = {
      type: "TRADUCTOR_CAPTIONS_STATE",
      videoId,
      api: Boolean(player),
      ready: false,
      on: false,
      shownLang: "",
      tracks: []
    };
    if (player) {
      let loadedVideoId = "";
      try {
        const data = typeof player.getVideoData === "function" ? player.getVideoData() : null;
        loadedVideoId = String((data && data.video_id) || "");
      } catch (_e) {}
      message.ready = Boolean(videoId) && loadedVideoId === videoId && !adShowing(player);
      if (message.ready) {
        message.tracks = listTracks(player, false).map((t) => ({
          lang: t.lang,
          automatic: t.automatic,
          translatable: t.translatable
        }));
        message.on = isOn(player);
        if (message.on) {
          try {
            const shown = player.getOption("captions", "track") || {};
            const translated = shown.translationLanguage && shown.translationLanguage.languageCode;
            message.shownLang = baseLang(translated || shown.languageCode);
          } catch (_e) {}
        }
      }
    }
    window.postMessage(message, "*");
  }

  // Shows the subtitles in `lang`: the video's own track in that language (one written by a
  // person before an automatic one), or the automatic translation of the track of the language
  // the video is spoken in.
  function show(lang, videoLang) {
    const player = getPlayer();
    if (!player || adShowing(player)) {
      return;
    }
    const tracks = listTracks(player, true);
    const own = tracks.filter((t) => t.lang === lang);
    const pick = own.find((t) => !t.automatic) || own[0];
    try {
      if (pick) {
        player.setOption("captions", "track", pick.raw);
        return;
      }
      const target = translationTargets(player).find((t) => baseLang(t.languageCode) === lang);
      const sources = tracks.filter((t) => t.translatable);
      const source =
        sources.find((t) => t.lang === videoLang && !t.automatic) ||
        sources.find((t) => t.lang === videoLang) ||
        sources.find((t) => !t.automatic) ||
        sources[0];
      if (!target || !source) {
        return;
      }
      player.setOption(
        "captions",
        "track",
        Object.assign({}, source.raw, {
          translationLanguage: { languageCode: target.languageCode, languageName: target.languageName }
        })
      );
    } catch (_e) {}
  }

  function hide() {
    const player = getPlayer();
    if (!player || !isOn(player)) {
      return;
    }
    try {
      if (typeof player.toggleSubtitles === "function") {
        player.toggleSubtitles();
      } else {
        player.setOption("captions", "track", {});
      }
    } catch (_e) {}
  }

  // Loads the subtitles that are on once more. Chosen again from none, the player asks for them
  // anew; told only to reload, it repeats the request that was answered with nothing.
  function reload() {
    const player = getPlayer();
    if (!player || adShowing(player) || !isOn(player)) {
      return;
    }
    try {
      const track = player.getOption("captions", "track");
      if (track && track.languageCode) {
        player.setOption("captions", "track", {});
        player.setOption("captions", "track", track);
      }
    } catch (_e) {}
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_CAPTIONS_QUERY") {
      report();
    } else if (event.data.type === "TRADUCTOR_CAPTIONS_SHOW") {
      show(baseLang(event.data.lang || "es"), baseLang(event.data.videoLang || ""));
      report();
    } else if (event.data.type === "TRADUCTOR_CAPTIONS_RELOAD") {
      reload();
    } else if (event.data.type === "TRADUCTOR_CAPTIONS_HIDE") {
      hide();
      report();
    }
  });
})();
