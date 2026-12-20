// Runs in YouTube's MAIN world. Sets the player's own volume when the pill's volume bar is moved,
// so the player's bar and the pill's are one and the same volume. It never acts by itself.

(() => {
  if (window.__traductorPlayerVolumeV1) {
    return;
  }
  window.__traductorPlayerVolumeV1 = true;

  function setVolume(percent) {
    if (typeof percent !== "number" || !Number.isFinite(percent)) {
      return;
    }
    const player = document.getElementById("movie_player");
    if (!player || typeof player.setVolume !== "function") {
      return;
    }
    const volume = Math.min(100, Math.max(0, Math.round(percent)));
    try {
      // A muted player keeps its volume and plays none of it: asking for some gives the sound back.
      if (
        volume > 0 &&
        typeof player.isMuted === "function" &&
        player.isMuted() &&
        typeof player.unMute === "function"
      ) {
        player.unMute();
      }
      player.setVolume(volume);
    } catch (_e) {}
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_VOLUME_SET") {
      setVolume(event.data.volume);
    }
  });
})();
