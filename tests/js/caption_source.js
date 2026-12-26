// Behaviour harness for caption_sniffer.js: the app needs the video's captions in the language
// it is spoken in, while the viewer reads YouTube's translation of them. A translated answer is
// never passed off as the source, and the source is fetched when the app asks for it.
// Prints a JSON list of checks: [{ name, ok, detail }].
"use strict";

const fs = require("fs");
const vm = require("vm");

const source = fs.readFileSync(process.argv[2], "utf-8");
const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail === undefined ? "" : detail) });
}

const BODIES = {
  en: JSON.stringify({ events: [{ tStartMs: 0, dDurationMs: 2000, segs: [{ utf8: "Hello there" }] }] }),
  es: JSON.stringify({ events: [{ tStartMs: 0, dDurationMs: 2000, segs: [{ utf8: "Hola" }] }] })
};

function makePage(loadedBefore) {
  const messageListeners = [];
  const posted = [];
  const fetched = [];
  const page = { answerNothing: false };
  const win = {
    addEventListener(evt, fn) {
      if (evt === "message") messageListeners.push(fn);
    },
    postMessage(data) {
      posted.push(data);
      for (const fn of [...messageListeners]) fn({ source: win, data });
    },
    // YouTube's own fetch: answers with the track asked for, translated when `tlang` says so.
    fetch(url) {
      fetched.push(String(url));
      const u = new URL(String(url), "https://www.youtube.com");
      const body = page.answerNothing ? "" : BODIES[u.searchParams.get("tlang") || u.searchParams.get("lang")] || "";
      const found = Boolean(body) || page.answerNothing;
      const response = { ok: found, status: found ? 200 : 404, text: () => Promise.resolve(body) };
      response.clone = () => response;
      return Promise.resolve(response);
    }
  };
  win.window = win;
  function XMLHttpRequest() {}
  XMLHttpRequest.prototype.open = function () {};
  XMLHttpRequest.prototype.send = function () {};
  const sandbox = {
    window: win,
    XMLHttpRequest,
    location: { href: "https://www.youtube.com/watch?v=abc12345678", origin: "https://www.youtube.com" },
    URL,
    performance: { getEntriesByType: () => (loadedBefore || []).map((name) => ({ name })) },
    DOMParser: function () {},
    TextDecoder,
    console
  };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "caption_sniffer.js" });
  const captured = () => posted.filter((m) => m.type === "TRADUCTOR_CAPTIONS_CAPTURED");
  return Object.assign(page, { win, posted, fetched, captured });
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const TIMEDTEXT = "https://www.youtube.com/api/timedtext?v=abc12345678&kind=asr&fmt=json3";

(async () => {
  // 1. The viewer reads YouTube's Spanish translation of the English captions.
  const page = makePage();
  await page.win.fetch(`${TIMEDTEXT}&lang=en&tlang=es`);
  await settle();
  check("a_translation_is_not_passed_off_as_captions_in_that_language",
    page.captured().every((m) => m.translated === true), JSON.stringify(page.captured().map((m) => m.lang)));
  // What the viewer reads is told as such: our voice reads the same.
  const read = page.captured();
  check("the_translation_shown_is_told_as_what_is_read",
    read.length === 1 && read[0].lang === "es" && read[0].videoId === "abc12345678" && read[0].cues[0].text === "Hola",
    JSON.stringify(read));
  page.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "es", shown: true });
  await settle();
  check("what_is_read_is_told_again_when_the_app_asks",
    page.captured().length === 2 && page.captured()[1].translated === true && page.fetched.length === 1,
    `captured=${page.captured().length} fetched=${page.fetched.length}`);
  const told = page.captured().length;

  // 2. The app asks for the English captions: they are fetched, without the translation.
  const before = page.fetched.length;
  page.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "en" });
  await settle();
  const asked = page.fetched.slice(before);
  check("the_source_is_fetched_when_the_app_asks_for_it",
    asked.length === 1 && /[?&]lang=en(&|$)/.test(asked[0]) && !/tlang=/.test(asked[0]), JSON.stringify(asked));
  const got = page.captured().slice(told);
  check("the_source_reaches_the_app_in_its_own_language",
    got.length === 1 && got[0].lang === "en" && got[0].videoId === "abc12345678" && got[0].cues[0].text === "Hello there",
    JSON.stringify(got.map((m) => [m.lang, m.cues && m.cues[0] && m.cues[0].text])));

  // 3. Asked again: answered from what is already there, nothing fetched twice.
  const again = page.fetched.length;
  page.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "en" });
  await settle();
  check("the_source_is_fetched_once", page.fetched.length === again && page.captured().length === told + 2,
    `fetched=${page.fetched.length - again} captured=${page.captured().length}`);

  // 4. Captions shown untranslated are the source, as before.
  const plain = makePage();
  await plain.win.fetch(`${TIMEDTEXT}&lang=es`);
  await settle();
  check("captions_shown_untranslated_are_the_source",
    plain.captured().length === 1 && plain.captured()[0].lang === "es" && plain.captured()[0].cues[0].text === "Hola" &&
      plain.captured()[0].translated === false,
    JSON.stringify(plain.captured().map((m) => m.lang)));
  plain.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "es", shown: true });
  await settle();
  check("a_track_in_spanish_is_what_is_read_too",
    plain.captured().length === 2 && plain.captured()[1].lang === "es" && plain.fetched.length === 1,
    `captured=${plain.captured().length} fetched=${plain.fetched.length}`);

  // 5. Nothing seen for that video and language: nothing to fetch, nothing made up.
  const empty = makePage();
  empty.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "en" });
  await settle();
  check("nothing_is_fetched_for_captions_youtube_never_asked_for",
    empty.fetched.length === 0 && empty.captured().length === 0, `fetched=${empty.fetched.length}`);

  // 6. A translation of another language's track is no source for this one.
  const other = makePage();
  await other.win.fetch(`${TIMEDTEXT}&lang=es&tlang=en`);
  await settle();
  other.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "en" });
  await settle();
  check("a_translation_into_the_language_is_not_fetched_as_its_source",
    other.captured().every((m) => m.translated === true) && other.fetched.length === 1, `captured=${other.captured().length} fetched=${other.fetched.length}`);

  // 7. The extension was reloaded in a page that had loaded its subtitles before: they are
  // fetched once more, from the address YouTube itself used.
  const loaded = [
    `${TIMEDTEXT}&lang=en&tlang=fr`,
    `${TIMEDTEXT}&lang=en&tlang=es`,
    TIMEDTEXT.replace("abc12345678", "anad4567890") + "&lang=en&tlang=es"
  ];
  const reloaded = makePage(loaded);
  reloaded.win.postMessage({ type: "TRADUCTOR_TRIGGER_CAPTIONS", videoId: "abc12345678", lang: "es", shown: true });
  await settle();
  check("subtitles_loaded_before_the_extension_are_read_too",
    reloaded.fetched.length === 1 && reloaded.fetched[0] === loaded[1] && reloaded.captured().length === 1 &&
      reloaded.captured()[0].lang === "es" && reloaded.captured()[0].translated === true,
    JSON.stringify([reloaded.fetched, reloaded.captured().map((m) => m.lang)]));

  // 8. YouTube answers with nothing to a player that asks before it is ready.
  const early = makePage();
  early.answerNothing = true;
  await early.win.fetch(`${TIMEDTEXT}&lang=en&tlang=es`);
  await settle();
  const nothing = early.posted.filter((m) => m.type === "TRADUCTOR_CAPTIONS_EMPTY");
  check("an_empty_answer_is_told",
    nothing.length === 1 && nothing[0].videoId === "abc12345678" && nothing[0].lang === "es" && early.captured().length === 0,
    JSON.stringify(early.posted));

  process.stdout.write(JSON.stringify(checks));
})();
