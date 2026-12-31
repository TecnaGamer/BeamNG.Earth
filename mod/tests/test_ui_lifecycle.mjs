// node mod/tests/test_ui_lifecycle.mjs: the UI entry point's load/unload (ui-vue/mods/beamngEarth/index.js) when its
// files go away or a Lua reply never comes (#1302). The game's UI mod loader (ui-vue/src/services/uiMods/manager.js)
// awaits each mod's onUnload/onLoad, one mod after another, and runs again on every UiModsChanged (BeamMP mounting and
// unmounting mods during a join): a load stuck behind a missing reply held the next unload/load, and with them the whole
// UI, until the 30 s lifecycle timeout. A superseded operation now gives way at once, a missing file ends the load, and
// unloading imports nothing (its modules may be unmounted). A load that is only slow (a Steam Deck) hands onLoad back to
// the loader after 30 s and goes on by itself; it has failed after 120 s (scenarios 5 and 7-14).
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"

const SRC = process.env.UI_INDEX_JS   // (another version of index.js to check, e.g. a release's)
  || fileURLToPath(new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/index.js", import.meta.url))
const only = process.env.ONLY ? new Set(process.env.ONLY.split(",").map(Number)) : null
const run = n => !only || only.has(n)
const TIMEOUT_MS = 1500        // (the lifecycle timeout, shortened from 30 s for the test)
const LOAD_LIMIT_MS = 3000     // (a load's own limit, shortened from 120 s)
const SLOW_MS = TIMEOUT_MS * 1.3   // a slow load that succeeds
const QUICK_MS = 300           // "at once": well under the timeout

// The entry point with its imports routed to the test: "@/bridge" -> a stub `lua`, import("./x") -> H.imp("./x")
const source = readFileSync(SRC, "utf8")
  .replace(/^import \{ lua \} from "@\/bridge"$/m, "const { lua } = globalThis.__H")
  .replace(/LIFECYCLE_TIMEOUT_MS = 30_000/, `LIFECYCLE_TIMEOUT_MS = ${TIMEOUT_MS}`)
  .replace(/LOAD_LIMIT_MS = 120_000/, `LOAD_LIMIT_MS = ${LOAD_LIMIT_MS}`)
  .replace(/\bimport\(/g, "globalThis.__H.imp(")
assert.ok(source.includes("globalThis.__H.imp(") && source.includes(`= ${TIMEOUT_MS}`), "index.js rewritten for the test")
let copies = 0
async function evaluatedCopy() {      // a fresh evaluation, as the game's loader does on each reload
  copies += 1
  return import("data:text/javascript," + encodeURIComponent(source + `\n// copy ${copies}`))
}

// Everything logged as a warning or an error, and every rejection nobody handles (the game's boot.js takes both of the
// latter for a failed boot while it loads its Angular part)
const logged = { warn: [], error: [] }
for (const level of ["warn", "error"]) console[level] = (...a) => logged[level].push(a.map(x => String(x?.message ?? x)).join(" "))
const unhandled = []
process.on("unhandledRejection", e => unhandled.push(e))
const sleep = ms => new Promise(r => setTimeout(r, ms))
const count = (w, call) => w.calls.filter(c => c === call).length
function freshLog() { logged.warn.length = logged.error.length = unhandled.length = 0 }
function nothingFatal(what) {
  assert.deepEqual(logged.error, [], `${what}: no console.error`)
  assert.deepEqual(unhandled, [], `${what}: no unhandled rejection`)
}

const never = () => new Promise(() => {})
const ok = v => Promise.resolve(v)
const missing = path => Promise.reject(new Error(`404 /ui/ui-vue/mods/beamngEarth/${path.slice(2)}`))

// One scenario's world: window, the Lua bridge (each call recorded; replies chosen per function), the module files
function world({ replies = {}, files = {} } = {}) {
  const calls = []
  const imports = []
  const servers = { started: 0, stopped: 0 }
  const paste = { installed: 0, removed: 0 }
  const localization = { started: 0, stopped: 0, watched: 0, unwatched: 0 }
  const modules = {
    "./earthSettingsStore.js": () => ok({ settingsSchema: [{ name: "General" }], pageId: (n, i) => `beamngEarth-${i}`,
                                          PAGE_ICONS: {}, pageLabel: page => page.name,
                                          startLocalization() { localization.started++; return () => localization.stopped++ },
                                          readyLocalization: () => ok(),
                                          watchLocale() { localization.watched++; return () => localization.unwatched++ } }),
    "./paste.js": () => ok({ installPaste() { paste.installed += 1 }, removePaste() { paste.removed += 1 } }),
    "./EarthMap.vue": () => ok({ default: {} }),
    "./EarthWelcome.vue": () => ok({ default: {} }),
    "./EarthSettings.vue": () => ok({ default: {} }),
    "./EarthMap3d.vue": () => ok({ default: {} }),
    "./earthServers.js": () => ok({ start() { servers.started += 1 }, stop() { servers.stopped += 1 } }),
    "./mainMenuTile.js": () => ok({ startTile() {}, stopTile() {} }),
    "./gpsVoice.js": () => ok({ startVoice() {}, stopVoice() {} }),
    ...files,
  }
  const ext = name => new Proxy({}, { get: (_, fn) => (...args) => {
    calls.push(`${name}.${String(fn)}`)
    const r = replies[`${name}.${String(fn)}`]
    return r ? r(...args) : ok({ success: true })
  } })
  globalThis.window = {
    bngRoutes: { added: 0, removed: 0, add() { this.added += 1 }, remove() { this.removed += 1 } },
    bngApi: { engineLua(cmd) { calls.push(`engineLua ${cmd}`) } },
  }
  globalThis.__H = {
    lua: { extensions: new Proxy({}, { get: (_, name) => ext(String(name)) }) },
    imp: path => { imports.push(path); return (modules[path] || (() => missing(path)))() },
  }
  return { calls, imports, servers, paste, localization }
}

// what the map key was told, in order
const mapSaid = w => w.calls.filter(c => c.includes("setMapReady")).map(c => c.match(/setMapReady\((.*?)\) end/)[1])

async function timed(promise) {
  const t0 = Date.now()
  let error = null
  try { await promise } catch (e) { error = e }
  return { ms: Date.now() - t0, error }
}

// 1. normal load and unload: everything registered, then removed; unloading imports nothing
if (run(1)) {
  const w = world()
  const ui = await evaluatedCopy()
  const load = await timed(ui.onLoad())
  assert.equal(load.error, null)
  assert.ok(w.calls.includes("ui_pause_actions.registerModTab"), "pause tab registered")
  assert.ok(w.calls.includes("ui_router_routeManager.registerModRoutes"), "map routes registered")
  assert.deepEqual(mapSaid(w), ["'pending'", "true"], "the map key told to wait, then that the map is there")
  assert.ok(w.calls.findIndex(c => c.includes("setMapReady(true)")) > w.calls.indexOf("ui_router_routeManager.registerModRoutes"))
  assert.equal(w.servers.started, 1)
  assert.equal(w.paste.installed, 1)
  const before = w.imports.length
  const unload = await timed(ui.onUnload())
  assert.equal(unload.error, null)
  assert.equal(mapSaid(w).at(-1), "'pending'", "unloaded: the map key waits again")
  assert.ok(w.calls.includes("ui_pause_actions.unregisterModTab"), "pause tab removed")
  assert.ok(w.calls.includes("ui_router_routeManager.unregisterModRoutes"), "map routes removed")
  assert.equal(w.servers.stopped, 1, "servers tab stopped")
  assert.equal(w.paste.removed, 1, "paste removed")
  assert.deepEqual(w.localization, { started: 1, stopped: 1, watched: 1, unwatched: 1 })
  assert.equal(w.imports.length, before, "unloading imports nothing (its files may be unmounted)")
}

// A newly evaluated copy can load before the game calls the previous copy's onUnload.
if (run(12)) {
  const w = world()
  const a = await evaluatedCopy()
  const b = await evaluatedCopy()
  await a.onLoad()
  await b.onLoad()
  await a.onUnload()
  assert.deepEqual(w.localization, { started: 2, stopped: 1, watched: 2, unwatched: 1 })
  await b.onUnload()
  assert.deepEqual(w.localization, { started: 2, stopped: 2, watched: 2, unwatched: 2 })
}

// 2. the loader's reload (UiModsChanged) while our load waits on a Lua reply that never comes: the unload of the same
// copy gives way at once instead of after the timeout, and the load ends without an error for the loader to log
if (run(2)) {
  const w = world({ replies: { "ui_pause_actions.registerModTab": never } })
  const ui = await evaluatedCopy()
  const loading = timed(ui.onLoad())
  await new Promise(r => setTimeout(r, 20))
  const unload = await timed(ui.onUnload())
  assert.ok(unload.ms < QUICK_MS, `unload behind a stuck load: ${unload.ms} ms (timeout ${TIMEOUT_MS} ms)`)
  assert.equal(unload.error, null)
  assert.ok(w.calls.includes("ui_pause_actions.unregisterModTab"), "the stuck load's registrations cleaned up")
  const load = await loading
  assert.ok(load.ms < QUICK_MS + 50, `the superseded load ended: ${load.ms} ms`)
  assert.equal(load.error, null, "a superseded load is not an error")
}

// 3. a stuck load of one evaluated copy and the next copy's load (the server's copy replacing the player's): the new
// load starts at once and finishes
if (run(3)) {
  const stuck = { "ui_pause_actions.registerModTab": never }
  const w = world({ replies: stuck })
  const a = await evaluatedCopy()
  const loadingA = timed(a.onLoad())
  await new Promise(r => setTimeout(r, 20))
  delete stuck["ui_pause_actions.registerModTab"]
  const b = await evaluatedCopy()
  const loadB = await timed(b.onLoad())
  assert.ok(loadB.ms < QUICK_MS, `the next copy's load behind a stuck one: ${loadB.ms} ms`)
  assert.equal(loadB.error, null)
  assert.ok(w.calls.filter(c => c === "ui_router_routeManager.registerModRoutes").length === 1,
    "only the new copy registered its routes")
  const loadA = await loadingA
  assert.equal(loadA.error, null)
  // the old copy's unload afterwards (the loader drops it): leaves the new copy's registrations alone
  const n = w.calls.length
  await a.onUnload()
  assert.equal(w.calls.length, n, "the replaced copy's unload removes nothing of the new copy's")
}

// 4. our files unmounted (BeamMP switched our copy off, the loader still lists it): the load ends at the first missing
// file, quickly and quietly, without registering pages whose files are gone; unloading needs no file
if (run(4)) {
  const w = world({ files: { "./earthSettingsStore.js": () => missing("./earthSettingsStore.js") } })
  const ui = await evaluatedCopy()
  const load = await timed(ui.onLoad())
  assert.ok(load.ms < QUICK_MS, `load with the files gone: ${load.ms} ms`)
  assert.equal(load.error, null, "files gone: no error for the loader to log")
  assert.ok(!w.calls.includes("ui_pause_actions.registerModTab"), "no pause tab whose pages are gone")
  assert.ok(!w.calls.includes("ui_router_routeManager.registerModRoutes"), "no routes whose pages are gone")
  assert.equal(w.servers.started, 0, "no servers tab")
  const before = w.imports.length
  const unload = await timed(ui.onUnload())
  assert.ok(unload.ms < QUICK_MS && unload.error === null, `unload: ${unload.ms} ms`)
  assert.equal(w.imports.length, before, "unloading imports nothing")
}

// 5. a Lua reply that never comes with nothing else queued: the loader gets onLoad back at the first limit, and the load's
// own limit still ends it (the backstop)
if (run(5)) {
  freshLog()
  const w = world({ replies: { "ui_pause_actions.registerModTab": never } })
  const ui = await evaluatedCopy()
  const t0 = Date.now()
  const load = await timed(ui.onLoad())
  assert.ok(load.ms >= TIMEOUT_MS - 50 && load.ms < TIMEOUT_MS + 500, `onLoad handed back: ${load.ms} ms`)
  assert.equal(load.error, null, "a slow load is not an error for the loader")
  assert.deepEqual(mapSaid(w), ["'pending'"], "the map key still waits")
  while (mapSaid(w).length < 2 && Date.now() - t0 < LOAD_LIMIT_MS + 1000) await sleep(10)
  const ms = Date.now() - t0
  assert.deepEqual(mapSaid(w), ["'pending'", "false"], "the map key says that it failed, not that it is still loading")
  assert.ok(ms >= LOAD_LIMIT_MS - 50 && ms < LOAD_LIMIT_MS + 500, `timeout backstop: ${ms} ms`)
  await sleep(20)
  assert.equal(logged.warn.length, 2, `the slow load and its failure: ${logged.warn}`)
  assert.match(logged.warn[1], /timed out.*registerModTab/, "the timeout is reported, with the step")
  nothingFatal("timeout after onLoad returned")
  assert.equal(globalThis.window[Symbol.for("beamngEarth.uiLifecycle")].running, null, "nothing runs any more")
}

// 5b. the map's screens are there and the next copy's load runs out of time: they still are, and the map key opens them
if (run(5)) {
  const stuck = {}
  const w = world({ replies: stuck })
  const a = await evaluatedCopy()
  await a.onLoad()
  stuck["ui_pause_actions.registerModTab"] = never
  const b = await evaluatedCopy()
  await timed(b.onLoad())
  assert.equal(mapSaid(w).at(-1), "'pending'", "a slow load has not failed")
  await sleep(LOAD_LIMIT_MS - TIMEOUT_MS + 100)
  assert.equal(mapSaid(w).at(-1), "true", "screens an earlier load registered are not said to have failed")
}

// 6. our files unmounted part way through the load (Codex review): what the load had registered so far (pause tab and
// buttons, paste listeners, routes, the page-exists flag) is rolled back before onLoad resolves
const rolledBack = (w, what) => {
  assert.ok(w.calls.includes("ui_pause_actions.unregisterModTab"), `${what}: pause tab removed`)
  assert.ok(w.calls.includes("ui_router_routeManager.unregisterModRoutes"), `${what}: routes removed`)
  assert.ok(w.calls.some(c => c.includes("setPageExists(false)")), `${what}: page-exists flag cleared`)
  assert.equal(mapSaid(w).at(-1), "'pending'", `${what}: the map key waits`)
  assert.ok(globalThis.window.bngRoutes.removed >= 1, `${what}: UI routes removed`)
}
if (run(6)) {
  // after the pause tab: paste.js gone
  let w = world({ files: { "./paste.js": () => missing("./paste.js") } })
  let ui = await evaluatedCopy()
  let load = await timed(ui.onLoad())
  assert.ok(load.ms < QUICK_MS && load.error === null, `paste.js gone: ${load.ms} ms, ${load.error}`)
  assert.ok(w.calls.includes("ui_pause_actions.registerModButton"), "(the tab and buttons were registered first)")
  rolledBack(w, "paste.js gone")
  // after the routes: earthServers.js gone
  w = world({ files: { "./earthServers.js": () => missing("./earthServers.js") } })
  ui = await evaluatedCopy()
  load = await timed(ui.onLoad())
  assert.ok(load.ms < QUICK_MS && load.error === null, `earthServers.js gone: ${load.ms} ms, ${load.error}`)
  assert.ok(w.calls.includes("ui_router_routeManager.registerModRoutes"), "(the routes were registered first)")
  rolledBack(w, "earthServers.js gone")
  assert.equal(w.paste.removed, 1, "paste listeners removed")
  // the loader's unload afterwards: nothing left to remove, nothing imported
  const n = w.calls.length, before = w.imports.length
  const unload = await timed(ui.onUnload())
  assert.ok(unload.error === null && w.calls.length === n && w.imports.length === before, "unload afterwards: nothing more")
  // a rollback whose Lua replies never come still ends (no 30 s wait)
  w = world({ files: { "./earthServers.js": () => missing("./earthServers.js") },
              replies: { "ui_pause_actions.unregisterModTab": never } })
  ui = await evaluatedCopy()
  load = await timed(ui.onLoad())
  assert.ok(load.error === null && load.ms < TIMEOUT_MS, `rollback with a missing reply: ${load.ms} ms`)
}

// 7. a load that takes 1.3 times the limit and then succeeds, slow in one of our pages or in a Lua reply: onLoad returns
// without an error, one warning names the step, and the same load finishes: everything is registered once
const slowly = v => () => sleep(SLOW_MS).then(() => v)
if (run(7)) {
  await sleep(Math.max(0, 1000 - performance.now()))   // (the page open for a while: a lost start time then shows)
  for (const [what, step, opts] of [
    ["EarthMap.vue slow", "EarthMap.vue", { files: { "./EarthMap.vue": slowly({ default: {} }) } }],
    ["registerModRoutes slow", "registerModRoutes", { replies: { "ui_router_routeManager.registerModRoutes": slowly({ success: true }) } }],
  ]) {
    freshLog()
    // one earlier step takes longer than the others: the longest before the one the warning waits for
    const earlier = { "ui_pause_actions.registerModTab": () => sleep(300).then(() => ({ success: true })) }
    const w = world({ ...opts, replies: { ...earlier, ...opts.replies } })
    const ui = await evaluatedCopy()
    const opened = performance.now() / 1000      // (seconds since the page opened, as onLoad is called)
    const load = await timed(ui.onLoad())
    assert.equal(load.error, null, `${what}: no error for the loader`)
    assert.ok(load.ms >= TIMEOUT_MS - 50 && load.ms < SLOW_MS - 50, `${what}: onLoad returned after ${load.ms} ms`)
    assert.deepEqual(mapSaid(w), ["'pending'"], `${what}: the map key still waits`)
    const entry = globalThis.window[Symbol.for("beamngEarth.uiLifecycle")].running
    assert.deepEqual(Object.keys(entry || {}).sort(), ["label", "request", "stop"], `${what}: the load still runs, and its entry keeps its shape`)
    assert.equal(entry.label, "load")
    assert.equal(logged.warn.length, 1, `${what}: one warning: ${logged.warn}`)
    assert.ok(logged.warn[0].includes(step), `${what}: the warning names the step: ${logged.warn[0]}`)
    assert.match(logged.warn[0], /\([12]\.\d s so far\).*onLoad started [12]\.\d s ago/, `${what}: seconds: ${logged.warn[0]}`)
    const longest = logged.warn[0].match(/, longest step before it: registerModTab \((\d+\.\d) s\);/)
    assert.ok(longest && longest[1] >= 0.3 && longest[1] <= 0.7, `${what}: the longest step and its time: ${logged.warn[0]}`)
    const after = logged.warn[0].match(/ (\d+\.\d) s after the UI page opened$/)
    assert.ok(after && Math.abs(after[1] - opened) < 0.2, `${what}: started ${opened.toFixed(1)} s in: ${logged.warn[0]}`)
    await sleep(LOAD_LIMIT_MS - TIMEOUT_MS + 200)
    assert.deepEqual(mapSaid(w), ["'pending'", "true"], `${what}: the map is there, and never failed`)
    assert.equal(count(w, "ui_pause_actions.registerModTab"), 1, `${what}: one pause tab`)
    assert.equal(count(w, "ui_router_routeManager.registerModRoutes"), 1, `${what}: routes registered once`)
    assert.equal(w.servers.started, 1, `${what}: the rest of the load ran`)
    assert.equal(logged.warn.length, 1, `${what}: nothing more is logged: ${logged.warn}`)
    nothingFatal(what)
    await ui.onUnload()
  }
}

// 8. UiModsChanged after onLoad was handed back: the load that still runs stops at once, for the unload of the same copy
// and for a new copy's load, and it registers nothing afterwards, not even when what it waited for arrives. Another
// copy's unload in between stops nothing, so that the loading copy's own unload still finds the load (when it is answered: 14)
if (run(8)) {
  for (const how of ["unload", "next copy", "unload, next copy", "an older version's copy",
                     "another copy's unload, then unload"]) {
    freshLog()
    let arrive
    const files = { "./EarthMap.vue": () => new Promise(r => { arrive = () => r({ default: {} }) }) }
    const w = world({ files })
    const a = await evaluatedCopy()
    assert.equal((await timed(a.onLoad())).error, null, how)
    const late = arrive
    globalThis.__H.imp = (imp => path => path === "./EarthMap.vue" ? ok({ default: {} }) : imp(path))(globalThis.__H.imp)
    let other
    if (how.startsWith("another copy")) {
      const earlier = await evaluatedCopy()
      other = timed(earlier.onUnload())
      await sleep(20)
    }
    if (how.includes("unload")) {
      const unload = await timed(a.onUnload())
      assert.ok(unload.error === null && unload.ms < QUICK_MS, `${how}: unload took ${unload.ms} ms, ${unload.error}`)
      assert.equal(count(w, "ui_pause_actions.unregisterModTab"), 1, `${how}: the pause tab is removed`)
    }
    if (other) {
      const { ms, error } = await other
      assert.ok(error === null && ms < QUICK_MS, `${how}: the other copy's unload took ${ms} ms, ${error}`)
    }
    if (how.includes("older")) {      // (what index.js of 1.11.6 does with the shared entry)
      const lifecycle = globalThis.window[Symbol.for("beamngEarth.uiLifecycle")]
      lifecycle.desired = { owner: {} }
      const { running } = lifecycle
      assert.ok(running.label === "load" && lifecycle.desired !== running.request)
      running.stop(new Error("BeamNG.Earth: UI load superseded"), true)
      assert.ok((await timed(lifecycle.queue)).ms < QUICK_MS, `${how}: the queue is free at once`)
      assert.equal(lifecycle.running, null, how)
    }
    if (how.includes("next copy")) {
      const b = await evaluatedCopy()
      const load = await timed(b.onLoad())
      assert.ok(load.error === null && load.ms < QUICK_MS, `${how}: the new load took ${load.ms} ms, ${load.error}`)
      assert.equal(mapSaid(w).at(-1), "true", how)
    }
    const n = w.calls.length, imports = w.imports.length, started = w.servers.started
    late()
    await sleep(LOAD_LIMIT_MS - TIMEOUT_MS + 200)       // (past the old load's own limit too)
    assert.equal(w.calls.length, n, `${how}: the old load calls nothing afterwards: ${w.calls.slice(n)}`)
    assert.equal(w.imports.length, imports, `${how}: and imports nothing`)
    assert.equal(w.servers.started, started, `${how}: and starts nothing`)
    assert.equal(count(w, "ui_router_routeManager.registerModRoutes"), how.includes("next copy") ? 1 : 0, how)
    assert.equal(logged.warn.length, 1, `${how}: only the slow load was logged: ${logged.warn}`)
    nothingFatal(how)
  }
}

// 9. an unload without a reply still ends at the first limit, as an error for the loader
if (run(9)) {
  const w = world({ replies: { "ui_pause_actions.unregisterModTab": never } })
  const ui = await evaluatedCopy()
  await ui.onLoad()
  const unload = await timed(ui.onUnload())
  assert.ok(unload.ms >= TIMEOUT_MS - 50 && unload.ms < TIMEOUT_MS + 500, `unload without a reply: ${unload.ms} ms`)
  assert.ok(unload.error && /unload timed out/.test(unload.error.message), "the unload's timeout is reported")
  assert.ok(w.calls.includes("ui_router_routeManager.unregisterModRoutes"))
}

// 10. our files go away after onLoad was handed back, or before: what the load had registered is still rolled back, also
// when a removal is refused after onLoad has returned, and nothing of it is an error
if (run(10)) {
  // ("404" in a refusal: not a missing file of the load, which is over)
  for (const [late, refusal] of [[true, "refused"], [false, "refused"], [false, "404 refused"]]) {
    const what = `file gone ${late ? "after" : "before"} onLoad returned, removal ${refusal}`
    freshLog()
    let refuse
    const w = world({ files: { "./earthServers.js": () => sleep(late ? SLOW_MS : 0).then(() => missing("./earthServers.js")) },
                      replies: { "ui_pause_actions.unregisterModTab": () => new Promise((_, reject) => { refuse = reject }) } })
    const ui = await evaluatedCopy()
    const load = await timed(ui.onLoad())
    assert.ok(load.error === null && load.ms < (late ? SLOW_MS - 50 : QUICK_MS), `${what}: onLoad: ${load.ms} ms, ${load.error}`)
    if (late) {
      assert.equal(count(w, "ui_pause_actions.unregisterModTab"), 0, "(nothing rolled back yet)")
      await sleep(SLOW_MS - TIMEOUT_MS + 200)
    }
    rolledBack(w, what)
    assert.equal(w.paste.removed, 1, `${what}: paste listeners removed`)
    refuse(new Error(refusal))       // (nobody waits for the clean-up)
    await sleep(20)
    nothingFatal(what)
    assert.ok(logged.warn.some(m => m.includes("pause menu unload failed") && m.endsWith(` ${refusal}`)),
      `${what}: the refusal is a warning: ${logged.warn}`)
  }
}

// 11. a part of the load that fails after onLoad was handed back costs nothing else and is a warning (it is an error, as
// before, while the loader still waits)
if (run(11)) {
  for (const late of [true, false]) {
    freshLog()
    const w = world({ files: { "./EarthMap.vue": () => sleep(late ? SLOW_MS : 0).then(() => { throw new Error("does not compile") }) } })
    const ui = await evaluatedCopy()
    await ui.onLoad()
    if (late) await sleep(SLOW_MS - TIMEOUT_MS + 200)
    assert.deepEqual(mapSaid(w), ["'pending'", "false"], "a map that does not compile has failed")
    assert.equal(w.servers.started, 1, "the rest of the load ran")
    assert.ok(logged[late ? "warn" : "error"].some(m => /map route failed.*does not compile/.test(m)), `late ${late}: logged`)
    if (late) nothingFatal("late failure of the map")
  }
}

// 13. the retry after a real timeout: a reply after the load's own limit starts the load again, once, and nobody but the
// log hears of it; not when the loader has unloaded us before that reply
if (run(13)) {
  for (const unloaded of [false, true]) {
    freshLog()
    let reply
    const replies = { "ui_pause_actions.registerModTab": () => new Promise(r => { reply = r }) }
    const w = world({ replies })
    const ui = await evaluatedCopy()
    assert.equal((await timed(ui.onLoad())).error, null)
    await sleep(LOAD_LIMIT_MS - TIMEOUT_MS + 100)
    assert.equal(mapSaid(w).at(-1), "false")
    assert.equal(count(w, "ui_pause_actions.registerModTab"), 1, "no retry before the reply")
    delete replies["ui_pause_actions.registerModTab"]
    if (unloaded) {
      assert.equal((await timed(ui.onUnload())).error, null)
      const n = w.calls.length, imports = w.imports.length
      reply({ success: true })
      await sleep(QUICK_MS)
      assert.equal(w.calls.length, n, `unloaded before the late reply: no retry: ${w.calls.slice(n)}`)
      assert.equal(w.imports.length, imports, "unloaded before the late reply: nothing imported")
      nothingFatal("late reply after an unload")
      continue
    }
    globalThis.__H.imp = (imp => path => path === "./gpsVoice.js" ? Promise.reject(new Error("no voice")) : imp(path))(globalThis.__H.imp)
    reply({ success: true })
    await sleep(QUICK_MS)
    assert.equal(count(w, "ui_pause_actions.registerModTab"), 2, "loaded again, once")
    assert.equal(mapSaid(w).at(-1), "true", "the map is there after the retry")
    assert.match(logged.warn.at(-1), /GPS voice failed.*no voice/, "a part that fails in the retry is a warning")
    nothingFatal("retry")
  }
}

// 14. a replaced copy's unload while the copy that replaced it still loads, after onLoad was handed back: there is nothing
// of it left to remove, so it is answered at once, not when that load ends. The load goes on untouched: it fails at its own
// limit, its late file starts it again, and its own unload removes everything
if (run(14)) {
  freshLog()
  const files = {}
  const w = world()
  const a = await evaluatedCopy()
  await a.onLoad()
  let arrive
  files["./EarthMap.vue"] = () => new Promise(r => { arrive = () => r({ default: {} }) })
  globalThis.__H.imp = (imp => path => files[path] ? files[path]() : imp(path))(globalThis.__H.imp)
  const b = await evaluatedCopy()
  assert.equal((await timed(b.onLoad())).error, null)
  const lifecycle = globalThis.window[Symbol.for("beamngEarth.uiLifecycle")]
  const { running, owner } = lifecycle, n = w.calls.length
  const unload = await timed(a.onUnload())
  assert.ok(unload.error === null && unload.ms < QUICK_MS, `the replaced copy's unload: ${unload.ms} ms, ${unload.error}`)
  assert.equal(w.calls.length, n, `it removes nothing: ${w.calls.slice(n)}`)
  assert.ok(running?.label === "load" && lifecycle.running === running && lifecycle.owner === owner, "the load still runs")
  await sleep(LOAD_LIMIT_MS - TIMEOUT_MS + 100)
  assert.equal(lifecycle.running, null, "the load has failed at its own limit")
  assert.match(logged.warn.at(-1), /timed out.*EarthMap\.vue/)
  assert.equal(count(w, "ui_pause_actions.unregisterModTab"), 0, "nothing was removed")
  delete files["./EarthMap.vue"]
  arrive()
  await sleep(QUICK_MS)
  assert.equal(count(w, "ui_router_routeManager.registerModRoutes"), 2, "the late file starts the load again")
  assert.equal(mapSaid(w).at(-1), "true")
  assert.equal((await timed(b.onUnload())).error, null)
  assert.equal(count(w, "ui_pause_actions.unregisterModTab"), 1, "the loading copy's own unload removes the tab")
  assert.equal(count(w, "ui_router_routeManager.unregisterModRoutes"), 1, "and the routes")
  nothingFatal("a replaced copy's unload")
}

// 14b. the unload comes before the next copy's load has started: the old copy still owns what it registered. If that load
// never starts, the unload removes it; if it does, the waiting unload does not hide the load from its own unload
if (run(14)) {
  for (const starts of [false, true]) {
    freshLog()
    const w = world()
    const a = await evaluatedCopy()
    await a.onLoad()
    globalThis.__H.imp = (imp => path => path === "./EarthMap.vue" ? never() : imp(path))(globalThis.__H.imp)
    const b = await evaluatedCopy()
    const others = [timed(b.onLoad()), timed(a.onUnload())]
    if (starts) await sleep(20)
    others.push(timed(b.onUnload()))
    for (const { ms, error } of await Promise.all(others)) {
      assert.ok(error === null && ms < QUICK_MS, `the next load starts: ${starts}: ${ms} ms, ${error}`)
    }
    assert.equal(count(w, "ui_pause_actions.registerModTab"), starts ? 2 : 1)
    assert.equal(count(w, "ui_pause_actions.unregisterModTab"), 1, `the next load starts: ${starts}: the tab is removed once`)
    assert.equal(count(w, "ui_router_routeManager.unregisterModRoutes"), 1, `the next load starts: ${starts}: the routes too`)
    nothingFatal("an unload before the next load has started")
  }
}

console.log("test_ui_lifecycle: ok")
