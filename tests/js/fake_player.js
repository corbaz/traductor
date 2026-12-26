// A stand-in for YouTube's player element, with the audio-track and captions calls the extension's
// page-world scripts use. Shapes follow what the real player returned when it was probed
// (reference video piFzI2TU0eI): audio tracks answer getLanguageInfo() with { id, name, isDefault,
// isAutoDubbed }, where isDefault is the track YouTube picked for the viewer, not the original.
"use strict";

const ENGLISH = "en-US.4";
const SPANISH = "es-US.10";
const FRENCH = "fr-FR.3";

function audioTrack(id, name, dubbed, pickedForViewer) {
  return { getLanguageInfo: () => ({ id, name, isDefault: Boolean(pickedForViewer), isAutoDubbed: Boolean(dubbed) }) };
}

const AUDIO = {
  // An English video YouTube dubbed into Spanish and French; Spanish is the one YouTube prefers
  // for a Spanish-speaking viewer.
  englishWithSpanish: () => [
    audioTrack(FRENCH, "Francés (FR)", true, false),
    audioTrack(SPANISH, "Español (US)", true, true),
    audioTrack(ENGLISH, "Inglés (US) original", false, false)
  ],
  englishWithFrench: () => [
    audioTrack(FRENCH, "Francés (FR)", true, false),
    audioTrack(ENGLISH, "Inglés (US) original", false, true)
  ],
  spanishWithEnglish: () => [
    audioTrack("es-419.2", "Español (Latinoamérica) original", false, true),
    audioTrack("en-US.7", "Inglés (US)", true, false)
  ],
  // A video with one audio only answers with one nameless track.
  single: () => [audioTrack("und", "Default", false, true)]
};

function caption(languageCode, automatic, translatable) {
  return {
    languageCode,
    kind: automatic ? "asr" : undefined,
    vss_id: `${automatic ? "a." : "."}${languageCode}`,
    is_translateable: translatable !== false
  };
}

// spec: { videoId, audio, currentAudio, captions, translations, category, live, subsOn, shown,
//         deafToAudio (ignores setAudioTrack), deafToCaptions (ignores setOption),
//         deafToSpeed (ignores setPlaybackRate), ad,
//         ownCaption (index of the caption track YouTube holds as the audio's own) }
function givePlayer(env, spec) {
  const state = {
    videoId: spec.videoId || "abc123",
    tracks: spec.audio || AUDIO.single(),
    captions: spec.captions || [],
    translations:
      spec.translations ||
      [
        { languageCode: "en", languageName: "Inglés" },
        { languageCode: "es", languageName: "Español" }
      ],
    category: spec.category || "Education",
    live: Boolean(spec.live),
    ownCaption: spec.ownCaption,
    selected: [], // audio tracks asked for, in order
    shownCalls: [], // captions tracks asked for, in order
    toggles: 0,
    reloads: 0, // times the track on was let go, to be chosen again
    subsOn: Boolean(spec.subsOn),
    shown: spec.shown || null,
    deafToAudio: Boolean(spec.deafToAudio),
    deafToCaptions: Boolean(spec.deafToCaptions),
    moduleLoaded: spec.moduleLoaded !== false,
    volume: spec.volume === undefined ? 100 : spec.volume, // the player's own, 0 to 100
    muted: Boolean(spec.muted),
    volumeCalls: [], // volumes asked for, in order
    speedCalls: [], // speeds asked for, in order
    deafToSpeed: Boolean(spec.deafToSpeed)
  };
  const idOf = (t) => t.getLanguageInfo().id;
  // Without a say, the track playing is the one YouTube picks for the viewer.
  state.current =
    state.tracks.find((t) => idOf(t) === spec.currentAudio) ||
    state.tracks.find((t) => t.getLanguageInfo().isDefault) ||
    state.tracks[0];
  state.currentId = () => idOf(state.current);
  state.choose = (id) => {
    state.current = state.tracks.find((t) => idOf(t) === id) || state.current;
  };
  if (spec.ad) env.player.className = "html5-video-player ad-showing";
  state.setAd = (on) => {
    env.player.className = on ? "html5-video-player ad-showing" : "html5-video-player";
  };

  Object.assign(env.player, {
    getVideoData: () => ({ video_id: state.videoId, isLive: state.live }),
    getAvailableAudioTracks: () => state.tracks,
    getAudioTrack: () => state.current,
    setAudioTrack(track) {
      state.selected.push(idOf(track));
      if (!state.deafToAudio) state.current = track;
      return true;
    },
    setVolume(percent) {
      state.volumeCalls.push(percent);
      state.volume = percent;
    },
    getVolume: () => state.volume,
    setPlaybackRate(speed) {
      state.speedCalls.push(speed);
      if (!state.deafToSpeed) state.playAt(speed);
    },
    isMuted: () => state.muted,
    unMute() {
      state.muted = false;
    },
    getPlayerResponse: () => ({
      videoDetails: { isLive: state.live || undefined, isLiveContent: state.live },
      microformat: { playerMicroformatRenderer: { category: state.category } },
      captions: state.captions.length
        ? {
            playerCaptionsTracklistRenderer: {
              captionTracks: state.captions.map((c) => ({
                languageCode: c.languageCode,
                kind: c.kind,
                vssId: c.vss_id,
                isTranslatable: c.is_translateable
              })),
              translationLanguages: state.translations.map((t) => ({
                languageCode: t.languageCode,
                languageName: { simpleText: t.languageName }
              })),
              // As the real player answers for a video with one audio (probed on jNQXAC9IVRw).
              audioTracks: [
                {
                  captionTrackIndices: state.captions.map((_c, i) => i),
                  defaultCaptionTrackIndex: state.ownCaption,
                  hasDefaultTrack: Number.isInteger(state.ownCaption)
                }
              ],
              defaultAudioTrackIndex: 0
            }
          }
        : undefined
    }),
    getOption(moduleName, name) {
      if (moduleName !== "captions") return undefined;
      if (name === "tracklist") return state.moduleLoaded ? state.captions : [];
      if (name === "translationLanguages") return state.moduleLoaded ? state.translations : [];
      if (name === "track") return state.subsOn && state.shown ? state.shown : {};
      return undefined;
    },
    setOption(moduleName, name, value) {
      if (moduleName !== "captions" || name !== "track") return;
      if (state.subsOn && !(value && value.languageCode)) state.reloads += 1;
      state.shownCalls.push(value);
      if (state.deafToCaptions) return;
      if (value && value.languageCode) {
        state.shown = value;
        state.subsOn = true;
      } else {
        state.shown = null;
        state.subsOn = false;
      }
    },
    loadModule(moduleName) {
      if (moduleName === "captions") state.moduleLoaded = true;
    },
    isSubtitlesOn: () => state.subsOn,
    toggleSubtitles() {
      state.toggles += 1;
      state.subsOn = !state.subsOn;
      if (state.subsOn && !state.shown) state.shown = state.captions[0] || null;
    }
  });
  // The video takes a speed, from whoever asks for it, and says so.
  state.playAt = (speed) => {
    env.video.playbackRate = speed;
    for (const fn of [...(env.video._listeners.ratechange || [])]) fn({ type: "ratechange", target: env.video });
  };
  // What the viewer does with YouTube's own controls.
  state.viewerTurnsSubtitles = (on) => {
    state.subsOn = on;
    if (on && !state.shown) state.shown = state.captions[0] || null;
  };
  state.viewerPicksSubtitles = (languageCode) => {
    state.shown = state.captions.find((c) => c.languageCode === languageCode) || state.shown;
    state.subsOn = true;
  };
  state.shownLang = () => {
    if (!state.subsOn || !state.shown) return "";
    const to = state.shown.translationLanguage;
    return String((to && to.languageCode) || state.shown.languageCode || "");
  };
  return state;
}

module.exports = { ENGLISH, SPANISH, FRENCH, AUDIO, caption, givePlayer };
