// Runs in YouTube's MAIN world. Reads the player's audio tracks and what the video is (its
// language, a music video, a live stream), and selects a track, only when the content script
// asks. It never acts by itself and never touches captions or playback.
//
// How the tracks are read follows what community projects do with the same player
// (code-charity/youtube, YouTube-Enhancer/extension, zpix1/yt-anti-translate, yt-dlp) and was
// checked on the real player: `isDefault` is the track YouTube picked for this viewer, NOT the
// video's original one, so the original is told by its name, by being the only track YouTube did
// not dub, or by the player response's `defaultAudioTrackIndex`.

(() => {
  // A page that was open when the extension was updated still runs the previous version of this
  // script, which answers the same questions with less: answers are told apart by REPORT_VERSION.
  if (window.__traductorAudioTracksV3) {
    return;
  }
  window.__traductorAudioTracksV3 = true;
  const REPORT_VERSION = 3;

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

  // "es-US.10" -> "es"; "und" (undetermined) and an empty id -> ""
  function baseLang(code) {
    const lang = String(code || "").split(".")[0].split("-")[0].toLowerCase();
    return lang === "und" ? "" : lang;
  }

  function describe(track) {
    try {
      const info = (track && typeof track.getLanguageInfo === "function" && track.getLanguageInfo()) || {};
      const id = String(info.id || (track && track.id) || "");
      return {
        id,
        name: String(info.name || ""),
        lang: baseLang(id),
        original: false,
        dubbed: Boolean(info.isAutoDubbed)
      };
    } catch (_e) {
      return null;
    }
  }

  function playerResponse(player) {
    try {
      return (typeof player.getPlayerResponse === "function" && player.getPlayerResponse()) || {};
    } catch (_e) {
      return {};
    }
  }

  function captionsRenderer(response) {
    const captions = response && response.captions;
    return (captions && captions.playerCaptionsTracklistRenderer) || {};
  }

  // Marks the video's original track, when it can be told.
  function markOriginal(tracks, response) {
    if (tracks.length === 1) {
      tracks[0].original = true;
      return;
    }
    const named = tracks.filter((t) => /original/i.test(t.name));
    if (named.length === 1) {
      named[0].original = true;
      return;
    }
    const notDubbed = tracks.filter((t) => !t.dubbed);
    if (notDubbed.length === 1 && tracks.length > 1) {
      notDubbed[0].original = true;
      return;
    }
    const renderer = captionsRenderer(response);
    const listed = Array.isArray(renderer.audioTracks) ? renderer.audioTracks : [];
    const first = listed[Number(renderer.defaultAudioTrackIndex)];
    const wanted = first ? String(first.audioTrackId || "") : "";
    const byIndex = wanted ? tracks.filter((t) => t.id === wanted) : [];
    if (byIndex.length === 1) {
      byIndex[0].original = true;
    }
  }

  // The language the video is spoken in: its original audio track's; with one audio only, the
  // language of its automatic captions, or else of its default caption track (a video whose
  // captions were all written by people). YouTube's default caption track is the one in the
  // video's original language: on a video dubbed into eight languages every audio track points
  // to the English one, whatever the viewer's language. "" when it cannot be told.
  function spokenLanguage(tracks, response) {
    const original = tracks.find((t) => t.original);
    if (original && original.lang) {
      return original.lang;
    }
    if (tracks.length > 1) {
      return ""; // several audios and none known as the original: each has its own captions
    }
    const renderer = captionsRenderer(response);
    const listed = Array.isArray(renderer.captionTracks) ? renderer.captionTracks : [];
    const automatic = listed.filter((t) => t && t.kind === "asr");
    const langs = Array.from(new Set(automatic.map((t) => baseLang(t.languageCode)).filter(Boolean)));
    if (langs.length === 1) {
      return langs[0];
    }
    const audios = Array.isArray(renderer.audioTracks) ? renderer.audioTracks : [];
    const audio = audios.length === 1 ? audios[0] : null;
    if (langs.length === 0 && audio && audio.hasDefaultTrack && Number.isInteger(audio.defaultCaptionTrackIndex)) {
      const own = listed[audio.defaultCaptionTrackIndex];
      return own ? baseLang(own.languageCode) : "";
    }
    return "";
  }

  function readPlayer() {
    const player = document.getElementById("movie_player");
    const empty = {
      player: null,
      loadedVideoId: "",
      tracks: [],
      rawTracks: [],
      currentId: "",
      videoLang: "",
      music: false,
      live: false,
      ad: false
    };
    if (!player || typeof player.getAvailableAudioTracks !== "function") {
      return empty;
    }
    let loadedVideoId = "";
    let rawTracks = [];
    let currentId = "";
    let live = false;
    try {
      const data = typeof player.getVideoData === "function" ? player.getVideoData() : null;
      loadedVideoId = String((data && data.video_id) || "");
      live = Boolean(data && data.isLive);
      rawTracks = player.getAvailableAudioTracks() || [];
      const current = typeof player.getAudioTrack === "function" ? describe(player.getAudioTrack()) : null;
      currentId = current ? current.id : "";
    } catch (_e) {
      rawTracks = [];
    }
    const tracks = [];
    const kept = [];
    for (const raw of rawTracks) {
      const d = describe(raw);
      if (d && d.id) {
        tracks.push(d);
        kept.push(raw);
      }
    }
    const response = playerResponse(player);
    markOriginal(tracks, response);
    const details = response.videoDetails || {};
    const microformat = (response.microformat && response.microformat.playerMicroformatRenderer) || {};
    return {
      player,
      loadedVideoId,
      tracks,
      rawTracks: kept,
      currentId,
      videoLang: spokenLanguage(tracks, response),
      music: String(microformat.category || "") === "Music",
      live: live || details.isLive === true,
      // While an advertisement plays the player answers for the advertisement.
      ad: /(^|\s)ad-showing(\s|$)/.test(String(player.className || ""))
    };
  }

  function report() {
    const state = readPlayer();
    const videoId = pageVideoId();
    window.postMessage(
      {
        type: "TRADUCTOR_AUDIO_TRACKS",
        version: REPORT_VERSION,
        videoId,
        // False when this page's player cannot list audio tracks at all (nothing to wait for).
        api: Boolean(state.player),
        // The player answers for the video it has loaded, which lags behind the page on a new video.
        ready: Boolean(state.player) && Boolean(videoId) && state.loadedVideoId === videoId && !state.ad,
        tracks: state.tracks,
        currentId: state.currentId,
        videoLang: state.videoLang,
        music: state.music,
        live: state.live
      },
      "*"
    );
  }

  // A track asked for while the video is in the middle of a seek waits for the seek to end.
  // Probed on the real player: changing the track empties the <video>, and a seek cut short that
  // way never ends for the player (its clock stays where it was while the video plays on, and it
  // stops loading the video some twenty seconds later) or is lost altogether.
  const SEEK_WAIT_MS = 1500;
  let waitingTrackId = "";
  let waitingSince = 0;
  let waitingFromId = ""; // the track that played when the change was asked for
  let seekedHooked = null; // the <video> whose "seeked" we are waiting for

  function videoOf(player) {
    try {
      return (
        (typeof player.querySelector === "function" && player.querySelector("video")) ||
        document.querySelector("video")
      );
    } catch (_e) {
      return null;
    }
  }

  function onSeeked() {
    if (seekedHooked) {
      seekedHooked.removeEventListener("seeked", onSeeked);
      seekedHooked = null;
    }
    selectWaiting();
  }

  function selectWaiting() {
    if (!waitingTrackId) {
      return;
    }
    if (readPlayer().currentId !== waitingFromId) {
      // The viewer picked a track in YouTube's own menu meanwhile: theirs stands.
      waitingTrackId = "";
      return;
    }
    select(waitingTrackId);
    report();
  }

  function select(trackId) {
    const state = readPlayer();
    if (!state.player || state.ad || typeof state.player.setAudioTrack !== "function") {
      return;
    }
    const index = state.tracks.findIndex((t) => t.id === trackId);
    if (index < 0 || state.currentId === trackId) {
      waitingTrackId = "";
      return;
    }
    const video = videoOf(state.player);
    if (video && video.seeking) {
      const now = Date.now();
      if (waitingTrackId !== trackId) {
        waitingTrackId = trackId;
        waitingSince = now;
        waitingFromId = state.currentId;
      }
      if (now - waitingSince < SEEK_WAIT_MS) {
        if (seekedHooked !== video && typeof video.addEventListener === "function") {
          if (seekedHooked) {
            seekedHooked.removeEventListener("seeked", onSeeked);
          }
          seekedHooked = video;
          video.addEventListener("seeked", onSeeked);
        }
        return; // tried again when the seek ends, or at the pill's next question
      }
    }
    waitingTrackId = "";
    try {
      // The player wants the very object it listed, not a copy of it.
      state.player.setAudioTrack(state.rawTracks[index]);
    } catch (_e) {}
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_AUDIO_TRACKS_QUERY") {
      selectWaiting(); // a seek that never ends is not waited for ever
      report();
    } else if (event.data.type === "TRADUCTOR_AUDIO_TRACK_SELECT") {
      select(String(event.data.trackId || ""));
      report();
    }
  });
})();
