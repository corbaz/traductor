// Runs in YouTube's MAIN world. Reads the player's audio tracks and selects one, only when the
// content script asks. It never acts by itself and never touches captions or playback.

(() => {
  if (window.__traductorAudioTracksV1) {
    return;
  }
  window.__traductorAudioTracksV1 = true;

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

  function describe(track) {
    try {
      const info = (track && typeof track.getLanguageInfo === "function" && track.getLanguageInfo()) || {};
      const id = String(info.id || (track && track.id) || "");
      return {
        id,
        name: String(info.name || ""),
        // "es-US.10" -> "es"
        lang: id.split(".")[0].split("-")[0].toLowerCase(),
        original: Boolean(info.isDefault),
        dubbed: Boolean(info.isAutoDubbed)
      };
    } catch (_e) {
      return null;
    }
  }

  function readPlayer() {
    const player = document.getElementById("movie_player");
    if (!player || typeof player.getAvailableAudioTracks !== "function") {
      return { player: null, loadedVideoId: "", tracks: [], rawTracks: [], currentId: "" };
    }
    let loadedVideoId = "";
    let rawTracks = [];
    let currentId = "";
    try {
      const data = typeof player.getVideoData === "function" ? player.getVideoData() : null;
      loadedVideoId = String((data && data.video_id) || "");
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
    return { player, loadedVideoId, tracks, rawTracks: kept, currentId };
  }

  function report() {
    const state = readPlayer();
    const videoId = pageVideoId();
    window.postMessage(
      {
        type: "TRADUCTOR_AUDIO_TRACKS",
        videoId,
        // False when this page's player cannot list audio tracks at all (nothing to wait for).
        api: Boolean(state.player),
        // The player answers for the video it has loaded, which lags behind the page on a new video.
        ready: Boolean(state.player) && Boolean(videoId) && state.loadedVideoId === videoId,
        tracks: state.tracks,
        currentId: state.currentId
      },
      "*"
    );
  }

  function select(trackId) {
    const state = readPlayer();
    if (!state.player || typeof state.player.setAudioTrack !== "function") {
      return;
    }
    const index = state.tracks.findIndex((t) => t.id === trackId);
    if (index < 0 || state.currentId === trackId) {
      return;
    }
    try {
      state.player.setAudioTrack(state.rawTracks[index]);
    } catch (_e) {}
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_AUDIO_TRACKS_QUERY") {
      report();
    } else if (event.data.type === "TRADUCTOR_AUDIO_TRACK_SELECT") {
      select(String(event.data.trackId || ""));
      report();
    }
  });
})();
