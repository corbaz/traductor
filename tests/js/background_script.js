// Behaviour harness for the extension's background script. The tab's own mute: a tab is muted
// when its pill asks, given its sound back only if this extension muted it, and never left muted
// once it leaves YouTube. And its own reload, when the app is newer than the extension.
// Prints a JSON list of checks: [{ name, ok, detail }].
"use strict";

const fs = require("fs");
const vm = require("vm");

const source = fs.readFileSync(process.argv[2], "utf-8");
const OURS = "extension-id";

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail === undefined ? "" : detail) });
}

function load(tabs, versions) {
  const built = versions || {};
  let reloads = 0;
  const listeners = { message: [], updated: [] };
  const updates = [];
  const kept = built.kept || {}; // what the browser keeps for the extension, reloaded or not
  const none = { addListener() {} };
  const chrome = {
    runtime: {
      id: OURS,
      lastError: null,
      getManifest: () => ({ version: "1.2.0", version_name: built.extension || "26.1220.1200" }),
      onInstalled: none,
      onStartup: none,
      onMessage: { addListener: (fn) => listeners.message.push(fn) },
      reload() {
        reloads += 1;
      }
    },
    storage: {
      local: {
        get: (key) => Promise.resolve(key in kept ? { [key]: kept[key] } : {}),
        set: (values) => Promise.resolve(void Object.assign(kept, values))
      }
    },
    action: { setBadgeText() {}, setBadgeBackgroundColor() {} },
    scripting: { executeScript: () => Promise.resolve() },
    tabs: {
      onActivated: none,
      onUpdated: { addListener: (fn) => listeners.updated.push(fn) },
      query: () => Promise.resolve([]),
      sendMessage() {},
      get(id, cb) {
        const tab = tabs[id];
        if (typeof cb === "function") return cb(tab);
        return tab ? Promise.resolve(tab) : Promise.reject(new Error("No tab with id"));
      },
      update(id, props) {
        updates.push({ id, muted: props.muted });
        if (tabs[id]) {
          tabs[id].mutedInfo = props.muted ? { muted: true, reason: "extension", extensionId: OURS } : { muted: false };
        }
        return Promise.resolve(tabs[id]);
      }
    }
  };
  const fetch = () =>
    built.app
      ? Promise.resolve({ ok: true, json: () => Promise.resolve({ app_version: built.app, controlling: false }) })
      : Promise.reject(new Error("offline"));
  const sandbox = { chrome, fetch, setTimeout, clearTimeout, AbortController, console };
  vm.runInNewContext(source, sandbox, { filename: "background.js" });
  return {
    updates,
    // One tick of a pill, answered by the app; resolves with how many times the extension reloaded itself.
    tick() {
      return new Promise((resolve) => {
        for (const fn of listeners.message) {
          fn({ type: "traductor_yt_sync", payload: { visible: true } }, { tab: { id: 1, active: true } }, () => {});
        }
        setTimeout(() => resolve(reloads), 500);
      });
    },
    // The pill of tab `id` asks for its tab to be muted or not.
    ask(id, muted) {
      return new Promise((resolve) => {
        const kept = listeners.message.map((fn) => fn({ type: "traductor_tab_mute", muted }, { tab: tabs[id] }, resolve));
        if (!kept.some(Boolean)) resolve(undefined);
      });
    },
    navigated(id, url) {
      tabs[id].url = url;
      for (const fn of listeners.updated) fn(id, { url }, tabs[id]);
      return new Promise((resolve) => setTimeout(resolve, 20));
    }
  };
}

const youtube = (id, mutedInfo) => ({ id, url: "https://www.youtube.com/watch?v=abc123", mutedInfo: mutedInfo || { muted: false } });

(async () => {
  let tabs = { 5: youtube(5) };
  let bg = load(tabs);
  let reply = await bg.ask(5, true);
  check("a_tab_is_muted_when_its_pill_asks", reply && reply.ok && tabs[5].mutedInfo.muted === true && bg.updates.length === 1,
    JSON.stringify({ reply, updates: bg.updates }));
  await bg.ask(5, true);
  check("a_tab_already_muted_is_not_muted_again", bg.updates.length === 1, bg.updates.length);
  reply = await bg.ask(5, false);
  check("a_tab_this_extension_muted_gets_its_sound_back", reply && reply.ok && tabs[5].mutedInfo.muted === false,
    JSON.stringify(tabs[5].mutedInfo));

  tabs = { 6: youtube(6, { muted: true, reason: "user" }) };
  bg = load(tabs);
  await bg.ask(6, true);
  await bg.ask(6, false);
  check("a_tab_the_viewer_muted_stays_muted", tabs[6].mutedInfo.muted === true && bg.updates.length === 0,
    JSON.stringify({ info: tabs[6].mutedInfo, updates: bg.updates }));

  tabs = { 7: youtube(7, { muted: true, reason: "extension", extensionId: "someone-else" }) };
  bg = load(tabs);
  await bg.ask(7, false);
  check("a_tab_another_extension_muted_stays_muted", tabs[7].mutedInfo.muted === true, JSON.stringify(tabs[7].mutedInfo));

  tabs = { 8: youtube(8) };
  bg = load(tabs);
  await bg.ask(8, true);
  await bg.navigated(8, "https://example.com/");
  check("a_tab_that_leaves_youtube_is_not_left_muted", tabs[8].mutedInfo.muted === false, JSON.stringify(tabs[8].mutedInfo));

  tabs = { 9: youtube(9) };
  bg = load(tabs);
  await bg.ask(9, true);
  await bg.navigated(9, "https://www.youtube.com/watch?v=other");
  check("a_tab_that_goes_to_another_video_keeps_what_its_pill_asked", tabs[9].mutedInfo.muted === true,
    JSON.stringify(tabs[9].mutedInfo));

  const reloadsFor = (extension, app) => load({}, { extension, app }).tick();
  const [newer, newWay, same, older] = await Promise.all([
    reloadsFor("26.1220.1200", "26.1220.1345"),
    reloadsFor("2026.1220.1230", "26.1220.1345"),
    reloadsFor("26.1220.1345", "26.1220.1345"),
    reloadsFor("26.1220.1345", "2026.1220.1230")
  ]);
  check("the_extension_reloads_itself_for_a_newer_app", newer === 1, newer);
  check("the_extension_reloads_itself_for_an_app_stamped_the_new_way", newWay === 1, newWay);
  check("the_extension_stays_for_an_app_of_its_own_version", same === 0, same);
  check("the_extension_stays_for_an_older_app", older === 0, older);

  // Added to the browser from another folder than the app's: reloaded, it is still the earlier one.
  const kept = {};
  const elsewhere = { extension: "26.1220.1200", app: "26.1220.1345", kept };
  const first = await load({}, elsewhere).tick();
  const again = await load({}, elsewhere).tick();
  const later = await load({}, { ...elsewhere, app: "26.1221.0900" }).tick();
  check("an_extension_that_reloading_does_not_update_is_not_reloaded_without_end", first === 1 && again === 0,
    JSON.stringify({ first, again }));
  check("it_is_tried_again_for_the_next_version", later === 1, later);
  const awake = { extension: "26.1220.1200", app: "26.1220.1345", kept: { reloadedFor: "26.1220.1345" } };
  const same_worker = load({}, awake);
  await same_worker.tick();
  awake.app = "26.1221.0900"; // the app was updated while the extension's script stayed awake
  const next = await same_worker.tick();
  check("so_it_is_when_the_script_has_not_ended_in_between", next === 1, next);

  process.stdout.write(JSON.stringify(checks));
})();
