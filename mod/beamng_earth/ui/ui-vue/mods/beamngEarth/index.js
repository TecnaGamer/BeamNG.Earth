import { lua } from "@/bridge"

// BeamNG.Earth: a tab of its own in the Pause Menu (the user, 2026-10-28: "its own tab in the pause menu like where
// BeamMP puts it ... and have each page listed in the menu on the side"): ui_pause_actions.registerModTab, then one
// side button per settings page (EarthSettingsPage.vue with that page; EarthSettingsSide.vue as the tab's second card).
// The same pages as a full page of their own (EarthSettings.vue, a route: the main menu). Lua side:
// lua/ge/extensions/beamngEarth/settings.lua.
//
// The world map (EarthMap.vue): a full-screen route of its own ("beamngEarthMap", opened by the
// map key (M, the pause menu Map, or a bound key) through beamngEarth_settings.toggleMap). No pause-menu button of its own
// (the user, 2026-10-16: "move the map out of the mods tab"; the stock Map entry opens it). The route follows ui/ui-vue/mods/README.md "Standalone routes"; any failure
// there is logged and leaves the settings tab alone.
const TAB_ID = "beamngEarth"
const MOD_ROOT = "/ui/ui-vue/mods/beamngEarth"
const MAP_SOURCE = "beamngEarth.routes"
// The mod loader may overlap async load/unload calls, including calls from different evaluated copies. Finish each
// operation before starting the next, and let only the latest loaded copy unregister our shared UI sources.
const LIFECYCLE = Symbol.for("beamngEarth.uiLifecycle")
const LIFECYCLE_TIMEOUT_MS = 30_000
// A load can be slow without being stuck (a Steam Deck that loads the level at the same time: 35-42 s). The game's loader
// awaits onLoad, so after LIFECYCLE_TIMEOUT_MS onLoad returns, with a warning that names the step it waits for, and the
// same load goes on (the map key keeps waiting for it). Only after this long has it failed.
const LOAD_LIMIT_MS = 120_000
const owner = {}
let serversTab = null
let pasteSupport = null
let menuTile = null
let gpsVoice = null
let stopLocalization = null
let stopLocaleLabels = null
// A newer request makes the running operation's wait pointless (#1302): the game's UI mod loader runs again on every
// UiModsChanged (BeamMP mounting/unmounting mods during a join) and awaits each mod's onUnload/onLoad in turn, so a load
// stuck on a Lua reply or import that never comes held the next unload/load, and the whole UI, until the timeout.
// A load no longer wanted (unloaded, or replaced by another load) and a running unload (its removals are already sent)
// give way at once and end quietly; the newer request redoes what is needed.
function supersede(lifecycle) {
  const running = lifecycle.running
  if (running && (running.label === "unload" || lifecycle.desired !== running.request)) {
    running.stop(new Error(`BeamNG.Earth: UI ${running.label} superseded`), true)
  }
}
// Our files gone (BeamMP unmounted this copy while the loader still lists it): a module request answered 404
function missingFile(e) {
  return /\b404\b/.test(String(e?.message ?? e))
}
// A problem in a load: an error while the loader waits for onLoad. Once nobody waits any more (run.alone) a warning: the
// game's UI is starting meanwhile, and its boot.js takes a console.error for a failed start.
function complain(run, ...what) {
  if (run.alone) console.warn(...what)
  else console.error(...what)
}
const seconds = ms => `${(ms / 1000).toFixed(1)} s`
function slowLoad(run) {
  const now = performance.now()
  const { waiting, longest } = run
  return `BeamNG.Earth: the UI load is slow and goes on by itself: waiting for ${waiting.name} (${seconds(now - waiting.at)} so far)`
    + (longest ? `, longest step before it: ${longest.name} (${seconds(longest.ms)})` : "")
    + `; onLoad started ${seconds(now - run.started)} ago, ${seconds(run.started)} after the UI page opened`
}
// alone: nobody awaits the result (the retry)
function enqueue(label, operation, alone = false) {
  const lifecycle = window[LIFECYCLE] ||= { queue: Promise.resolve(), owner: null }
  const request = { owner }
  if (label === "load") lifecycle.desired = request
  else if (lifecycle.desired?.owner === owner) lifecycle.desired = null
  supersede(lifecycle)
  // A copy that owns nothing has nothing to remove, and only a later load of its own could change that (one still queued is
  // no longer wanted, above): answered now, not behind another copy's load, which may take LOAD_LIMIT_MS. While we are
  // still the owner the unload is queued: the next copy takes over only when its load starts, and it may never start.
  if (label === "unload" && lifecycle.owner !== owner) return Promise.resolve()
  const limit = label === "load" ? LOAD_LIMIT_MS : LIFECYCLE_TIMEOUT_MS
  const started = performance.now()
  let expire
  const expired = new Promise((_, reject) => { expire = reject })
  const run = { active: true, expired, timedOut: false, retried: false, quiet: false, error: null, alone, started,
    waiting: { name: "the UI load or unload before it", at: started }, longest: null }
  const result = lifecycle.queue.then(async () => {
    // superseded while queued: nothing to load
    if (label === "load" && lifecycle.desired !== request) return
    run.stop = (error, quiet) => {
      if (!run.active) return
      run.active = false
      run.error = error
      run.quiet = quiet
      expire(error)
    }
    const entry = { label, request, stop: run.stop }
    lifecycle.running = entry
    run.onReply = () => {
      // A backgrounded game can deliver a valid callback after the deadline. Retry the still-desired load
      // from the beginning; never resume the expired continuation or revive an unloaded/replaced owner.
      if (!run.timedOut || run.retried || lifecycle.desired !== request) return
      run.retried = true
      enqueue(label, operation, true).catch(e => console.warn("BeamNG.Earth: UI recovery failed", e))
    }
    const timer = setTimeout(() => {
      if (!run.active) return
      run.timedOut = true
      if (label === "load") sayMapReady(!!lifecycle.mapThere)   // (an earlier load's screens may still be there)
      run.stop(new Error(`BeamNG.Earth: UI ${label} timed out after ${limit} ms (waiting for ${run.waiting.name})`), false)
    }, limit)
    try {
      return await Promise.race([operation(lifecycle, run), expired])
    } catch (e) {
      if (run.quiet) {
        if (run.gone) {
          console.warn(`BeamNG.Earth: UI ${label} ended: ${run.gone}`)
          // what this load registered before the missing file is rolled back now (its pages cannot open), on a
          // context of its own (this run is over); the removals are sent at once, their replies are not awaited.
          // Nobody waits for it (onLoad may have returned before a removal is refused): its problems are warnings
          if (label === "load" && lifecycle.owner === owner) {
            lifecycle.owner = null
            // (stop: step() calls it for a refusal that reads like a missing file; there is nothing left to stop)
            const cleanup = { active: true, expired: new Promise(() => {}), stop() {}, onReply() {}, error: null, alone: true }
            unloadUi(cleanup).catch(err => complain(cleanup, "BeamNG.Earth: UI rollback failed", err))
          }
        }
        return
      }
      throw e
    } finally {
      run.active = false
      clearTimeout(timer)
      if (lifecycle.running === entry) lifecycle.running = null
    }
  })
  lifecycle.queue = result.catch(() => {}) // rejected or missing replies must not block later loads/cleanup
  if (label !== "load") return result
  // What the loader awaits: the load, or its first LIFECYCLE_TIMEOUT_MS. Returning early touches nothing of the load
  // itself: it stays lifecycle.running and lifecycle.queue, so a newer request still stops it at once.
  return new Promise((resolve, reject) => {
    let returned = false
    const timer = setTimeout(() => {
      returned = run.alone = true
      console.warn(slowLoad(run))
      resolve()
    }, LIFECYCLE_TIMEOUT_MS)
    result.then(resolve, e => {
      if (returned) console.warn("BeamNG.Earth: UI load failed after onLoad had returned:", e)
      else reject(e)
    }).finally(() => clearTimeout(timer))
  })
}
function check(run) {
  if (!run.active) throw run.error
}
// name: what the load waits for meanwhile (slowLoad, the timeout's error)
async function step(run, name, action) {
  check(run)
  const at = performance.now()
  run.waiting = { name, at }
  const pending = Promise.resolve(action())
  pending.then(run.onReply, e => {
    // a file of ours is gone: the rest would fail the same way (or register pages that cannot open); end quietly
    if (missingFile(e) && run.active) {
      run.gone = String(e?.message ?? e)
      run.stop(new Error(`BeamNG.Earth: UI files not mounted (${run.gone})`), true)
    }
    run.onReply()
  })
  const done = () => {
    const ms = performance.now() - at
    if (!run.longest || ms > run.longest.ms) run.longest = { name, ms }
  }
  pending.then(done, done)
  const result = await Promise.race([pending, run.expired])
  // Timing out does not cancel a Lua command or import. Its late result must not resume stale UI work.
  check(run)
  return result
}
function mapRoutes(EarthMap, EarthWelcome, EarthSettings, EarthMap3d, translate) {
  return [
  {
    // the full settings page (the user, 2026-10-28: "a whole separate page like how BeamMP's settings page is"):
    // the main menu's way in (beamngEarth_settings.openSettings); in a level the pause menu's tab has the same pages
    path: "/beamng-earth-settings",
    name: "beamngEarthSettings",
    component: EarthSettings,
    meta: {
      luaRoute: {
        title: translate("menu.settingsRoute", "BeamNG.Earth settings"),
        backTarget: "menu",
      },
    },
  },
  {
    // the one-time welcome (settings.lua shows it once per WELCOME_VERSION in our level)
    path: "/beamng-earth-welcome",
    name: "beamngEarthWelcome",
    component: EarthWelcome,
    meta: {
      luaRoute: {
        title: translate("welcome.welcomeToBeamNGEarth", "Welcome to BeamNG.Earth"),
        backTarget: "play",
      },
    },
  },
  {
    path: "/beamng-earth-map",
    name: "beamngEarthMap",
    component: EarthMap,
    meta: {
      luaRoute: {
        title: translate("map.beamNGEarthMap", "BeamNG.Earth map"),
        backTarget: "play",
      },
    },
  },
  {
    // the 3D map screen (map3d.lua: transparent over the game, the orbit camera behind it)
    path: "/beamng-earth-map3d",
    name: "beamngEarthMap3d",
    component: EarthMap3d,
    meta: {
      luaRoute: {
        title: translate("menu.map3dRoute", "BeamNG.Earth 3D map"),
        backTarget: "play",
      },
    },
  },
  ]
}

function toLuaRoutes(records) {
  return records.map(record => ({ name: record.name, path: record.path, meta: record.meta }))
}

// The pause menu's BeamNG.Earth tab: the tab first (its buttons need it), then a side button per settings page
async function registerPauseTab(run) {
  try {
    const store = await step(run, "earthSettingsStore.js", () => import("./earthSettingsStore.js"))
    stopLocalization?.()
    stopLocalization = store.startLocalization()
    await step(run, "readyLocalization", store.readyLocalization)
    await step(run, "registerModTab", () => lua.extensions.ui_pause_actions.registerModTab({
      id: TAB_ID,
      label: "BeamNG.Earth",
      icon: "globe",
      card2ComponentName: `${MOD_ROOT}/EarthSettingsSide.vue`,
    }))
    function pageButton(page, i) {
      return {
        id: store.pageId(page.name, i),
        tabId: TAB_ID,
        label: store.pageLabel(page),
        icon: store.PAGE_ICONS[page.name] || "cogOutline",
        componentName: `${MOD_ROOT}/EarthSettingsPage.vue`,
        props: { page: page.name },
      }
    }
    const labels = new Map()
    for (const [i, page] of store.settingsSchema.entries()) {
      const button = pageButton(page, i)
      labels.set(button.id, button.label)
      await step(run, `registerModButton (${page.name})`, () => lua.extensions.ui_pause_actions.registerModButton(button))
    }
    function refreshLabels() {
      for (const [i, page] of store.settingsSchema.entries()) {
        const button = pageButton(page, i)
        if (labels.get(button.id) === button.label) continue
        labels.set(button.id, button.label)
        lua.extensions.ui_pause_actions.registerModButton(button).catch(error =>
          console.warn("BeamNG.Earth: could not update pause button label", error))
      }
      menuTile?.refreshTileLanguage?.()
      serversTab?.refreshLanguage?.()
    }
    // A catalog can load while the native buttons are being registered.
    refreshLabels()
    stopLocaleLabels?.()
    stopLocaleLabels = store.watchLocale(refreshLabels)
    return store.translateUI
  } catch (e) {
    if (!run.active) throw e
    complain(run, "BeamNG.Earth: pause menu tab failed", e)
  }
}

// The map key waits for the map's screens (settings.lua setMapReady): "'pending'" while they are being registered, then
// true, or false when that failed (GitHub #377: the key hid the HUD and showed nothing)
function sayMapReady(value) {
  window.bngApi?.engineLua?.(`if beamngEarth_settings and beamngEarth_settings.setMapReady then beamngEarth_settings.setMapReady(${value}) end`)
}

async function registerMapRoute(run, translate = (_key, fallback) => fallback) {
  try {
    check(run)
    if (!window.bngRoutes || !lua.extensions.ui_router_routeManager) { sayMapReady(false); return }
    // imported here, not at the top: a map that fails to compile must not cost the settings button
    const routes = mapRoutes((await step(run, "EarthMap.vue", () => import("./EarthMap.vue"))).default,
                             (await step(run, "EarthWelcome.vue", () => import("./EarthWelcome.vue"))).default,
                             (await step(run, "EarthSettings.vue", () => import("./EarthSettings.vue"))).default,
                             (await step(run, "EarthMap3d.vue", () => import("./EarthMap3d.vue"))).default, translate)
    window.bngRoutes.add([{ path: MAP_SOURCE, routes }])
    const result = await step(run, "registerModRoutes", () => lua.extensions.ui_router_routeManager.registerModRoutes(MAP_SOURCE, toLuaRoutes(routes)))
    if (!result?.success) {
      window.bngRoutes.remove([MAP_SOURCE])
      window[LIFECYCLE].mapThere = false
      complain(run, "BeamNG.Earth: map route not registered", result?.errors)
      sayMapReady(false)
    } else {
      sayMapReady(true)
      window[LIFECYCLE].mapThere = true
    }
  } catch (e) {
    if (!run.active) throw e
    complain(run, "BeamNG.Earth: map route failed", e)
    sayMapReady(false)
  }
}

async function loadUi(run) {
  sayMapReady("'pending'")
  // the old shared-Mods-tab button, if this UI session still has one (before the tab: its id is the first page's)
  try { await step(run, "unregisterModButton (settings)", () => lua.extensions.ui_pause_actions.unregisterModButton("beamngEarth-settings")) }
  catch (e) { if (!run.active) throw e /* otherwise no legacy button */ }
  const translate = await registerPauseTab(run)
  check(run)
  // Ctrl+V in the mod's text boxes, through the engine's clipboard (paste.js: the game's browser has none of its own)
  try {
    const paste = await step(run, "paste.js", () => import("./paste.js"))
    paste.installPaste()
    pasteSupport = paste           // (removed through this at unload: no import then, our files may be gone)
  } catch (e) { if (!run.active) throw e; complain(run, "BeamNG.Earth: paste support failed", e) }
  // tell the mod the page exists: its imgui window becomes a compact HUD (settings.lua)
  if (window.bngApi && window.bngApi.engineLua) {
    window.bngApi.engineLua("if beamngEarth_settings then beamngEarth_settings.setPageExists(true) end")
  }
  // an older version's map button, if this UI session still has one
  try { await step(run, "unregisterModButton (map)", () => lua.extensions.ui_pause_actions.unregisterModButton("beamngEarth-map")) }
  catch (e) { if (!run.active) throw e /* otherwise no legacy button */ }
  await registerMapRoute(run, translate)
  // the BeamNG.Earth servers tab in BeamMP's server browser (earthServers.js); its failure costs nothing else
  try {
    serversTab = await step(run, "earthServers.js", () => import("./earthServers.js"))
    serversTab.start()
  } catch (e) {
    if (!run.active) throw e
    complain(run, "BeamNG.Earth: servers tab failed", e)
  }
  // BeamNG.Earth's tile in Quick-Start's place on the main menu (mainMenuTile.js); its failure costs nothing else
  try {
    menuTile = await step(run, "mainMenuTile.js", () => import("./mainMenuTile.js"))
    menuTile.startTile(undefined, translate)
  } catch (e) {
    if (!run.active) throw e
    complain(run, "BeamNG.Earth: main menu tile failed", e)
  }
  // the GPS's spoken directions (gpsVoice.js); its failure costs nothing else
  try {
    gpsVoice = await step(run, "gpsVoice.js", () => import("./gpsVoice.js"))
    gpsVoice.startVoice()
  } catch (e) {
    if (!run.active) throw e
    complain(run, "BeamNG.Earth: GPS voice failed", e)
  }
}

function stopLocalizationWatchers() {
  stopLocaleLabels?.()
  stopLocalization?.()
  stopLocaleLabels = stopLocalization = null
}

async function unloadUi(run) {
  check(run)
  stopLocalizationWatchers()
  try { serversTab?.stop() } catch (e) { /* never started */ }
  serversTab = null
  try { menuTile?.stopTile() } catch (e) { /* never started */ }
  menuTile = null
  try { gpsVoice?.stopVoice() } catch (e) { /* never started */ }
  gpsVoice = null
  try { pasteSupport?.removePaste() } catch (e) { /* never installed */ }
  pasteSupport = null
  // Release local state first, and send both independent Lua removals without waiting on either callback.
  // A missing pause-tab reply must not prevent route cleanup (or a later UI load).
  try {
    if (window[LIFECYCLE]) window[LIFECYCLE].mapThere = false
    if (window.bngRoutes) window.bngRoutes.remove([MAP_SOURCE])
  } catch (e) { complain(run, "BeamNG.Earth: map unload failed", e) }
  if (window.bngApi && window.bngApi.engineLua) {
    window.bngApi.engineLua("if beamngEarth_settings then beamngEarth_settings.setPageExists(false) end")
    sayMapReady("'pending'")          // (until a later load has registered it again)
  }
  const removals = [step(run, "unregisterModTab", () => lua.extensions.ui_pause_actions.unregisterModTab(TAB_ID)).catch(e => {
    if (!run.active) throw e
    complain(run, "BeamNG.Earth: pause menu unload failed", e)
  })]
  if (lua.extensions.ui_router_routeManager) {
    removals.push(step(run, "unregisterModRoutes", () => lua.extensions.ui_router_routeManager.unregisterModRoutes(MAP_SOURCE, { fallbackRoute: "play" })).catch(e => {
      if (!run.active) throw e
      complain(run, "BeamNG.Earth: map unload failed", e)
    }))
  }
  await Promise.all(removals)
}

export function onLoad() {
  return enqueue("load", async (lifecycle, run) => {
    // Retire the old browser before any awaited setup: a replacement that times out must not leave it alive.
    const previousBrowser = window[Symbol.for("beamngEarth.servers")]
    if (typeof previousBrowser === "function") previousBrowser()
    lifecycle.stopLocalizationWatchers?.()
    lifecycle.stopLocalizationWatchers = stopLocalizationWatchers
    lifecycle.owner = owner
    await loadUi(run)
  })
}

export function onUnload() {
  return enqueue("unload", async (lifecycle, run) => {
    if (lifecycle.owner !== owner) return
    lifecycle.owner = null
    lifecycle.stopLocalizationWatchers = null
    await unloadUi(run)
  })
}
