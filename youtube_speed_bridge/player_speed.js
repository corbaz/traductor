// Runs in YouTube's MAIN world. Sets the player's own speed when the pill's arrows are clicked, so
// the player's menu and the pill's speed are one and the same. It never acts by itself.

(() => {
  if (window.__traductorPlayerSpeedV1) {
    return;
  }
  window.__traductorPlayerSpeedV1 = true;

  const SLOWEST = 0.25;
  const FASTEST = 2;

  function setSpeed(speed) {
    if (typeof speed !== "number" || !Number.isFinite(speed)) {
      return;
    }
    const player = document.getElementById("movie_player");
    if (!player || typeof player.setPlaybackRate !== "function") {
      return;
    }
    try {
      player.setPlaybackRate(Math.min(FASTEST, Math.max(SLOWEST, speed)));
    } catch (_e) {}
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) {
      return;
    }
    if (event.data.type === "TRADUCTOR_SPEED_SET") {
      setSpeed(event.data.speed);
    }
  });
})();
