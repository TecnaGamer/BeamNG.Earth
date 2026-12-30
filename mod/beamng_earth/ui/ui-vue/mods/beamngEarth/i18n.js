import { computed, ref, watch } from "vue"
import { useSettings } from "@/services/settings"
import { createTranslator, gameCatalog, localeChain, localeRegistry, normalizeLocale, renderCritical, readable, validLocaleList } from "./i18nCore.js"
export { readable }

// The locale list (locales/catalogs.json) is read like a catalog, through load() below, and not imported: BeamNG's
// module loader runs JSON.parse on a JSON import while it initializes dependencies, so a damaged file would stop this
// module and every page importing it. Until the list is read, English is the only language.
const MANIFEST = "catalogs"

// BeamNG can evaluate a dependency separately for its mod entry point and for a
// mounted SFC. Both need the same refs and catalogs for live language changes.
const SHARED = Symbol.for("beamngEarth.localization")
const shared = globalThis[SHARED] ||= {
  translator: createTranslator(localeRegistry({})),
  registry: ref(localeRegistry({})), catalogs: new Map(), revision: ref(0),
  gameLocale: ref(""), preference: ref("auto"),
  sequence: 0, writes: 0, savedWrite: 0, persistence: Promise.resolve(), baseReady: false, manifestReady: false, mountedBefore: false,
}
const { registry, catalogs, revision, gameLocale } = shared
export const preference = shared.preference
export const monthNames = computed(() => {
  revision.value
  const format = new Intl.DateTimeFormat(shared.translator.active(), { month: "long", timeZone: "UTC" })
  return Array.from({ length: 12 }, (_, i) => format.format(Date.UTC(2000, i, 1)))
})
export const languageOptions = computed(() => Object.entries(registry.value).map(([value, meta]) => ({ value, label: meta.name })))
export const direction = computed(() => {
  revision.value
  return registry.value[shared.translator.active()]?.direction || "ltr"
})

// The language shown now ("de-DE")
export const language = computed(() => {
  revision.value
  return shared.translator.active()
})

const ROOT = "/ui/ui-vue/mods/beamngEarth/locales/"
const LOAD_TIMEOUT_MS = 1800
const RETRY_DELAY_MS = 2500
const CATALOG_RETRIES = 2

function clearRetry() {
  clearTimeout(shared.retryTimer)
  shared.retryTimer = undefined
}

// The locale list must be one Lua accepts too (i18nCore validLocaleList); a saved choice it does not list becomes
// automatic (as in Lua).
function accept(locale, entries) {
  if (locale !== MANIFEST) return shared.translator.load(locale, entries)
  if (!validLocaleList(entries)) return false
  registry.value = localeRegistry(entries)
  shared.translator.useManifest(registry.value)
  shared.manifestReady = true
  if (preference.value !== "auto" && !Object.hasOwn(registry.value, preference.value)) preference.value = "auto"
  return true
}

function load(locale) {
  const previous = catalogs.get(locale)
  if (previous?.promise) return previous.promise
  if (previous?.loaded) return true
  if (previous && performance.now() < previous.retryAt) return false

  const controller = new AbortController()
  const entry = { controller, promise: null, loaded: false, retryAt: 0 }
  catalogs.set(locale, entry)
  const aborted = new Promise((_, reject) => {
    controller.signal.addEventListener("abort", () => reject(new Error("request timed out or was cancelled")), { once: true })
  })
  const timeout = setTimeout(() => controller.abort(), LOAD_TIMEOUT_MS)
  const read = async () => {
    const response = await fetch(ROOT + locale + ".json", { signal: controller.signal, cache: "no-store" })
    if (!response.ok) throw new Error("HTTP " + response.status)
    try { return await response.json() }
    catch { throw new Error("invalid JSON") }
  }
  entry.promise = Promise.race([aborted, read()]).then(entries => {
    if (catalogs.get(locale) !== entry) return false
    if (!accept(locale, entries)) throw new Error(locale === MANIFEST ? "invalid locale list" : "invalid catalog")
    entry.loaded = true
    return true
  }).catch(error => {
    if (catalogs.get(locale) === entry) {
      entry.retryAt = performance.now() + RETRY_DELAY_MS
      shared.translator.issue(`Could not read catalog: ${locale} (${error?.message || "request failed"})`)
    }
    return false
  }).finally(() => {
    clearTimeout(timeout)
    entry.promise = entry.controller = null
  })
  return entry.promise
}

async function applyLocale(retriesLeft = CATALOG_RETRIES) {
  clearRetry()
  const request = ++shared.sequence
  const ready = await readyLocalization()
  if (request !== shared.sequence) return
  // (after the list is read: a saved choice it lacks has just become automatic)
  // (a game language id is matched here, not when the game reports it: the locale list may not be read yet then)
  const tag = preference.value === "auto" ? gameCatalog(gameLocale.value, registry.value) || gameLocale.value
    : preference.value
  let loaded = false
  if (ready) {
    const chain = localeChain(tag, registry.value)
    const results = await Promise.all(chain.map(load))
    if (request !== shared.sequence) return
    shared.translator.select(tag)
    revision.value++
    // (the bounded retries also read a locale list that failed)
    loaded = results.every(Boolean) && shared.manifestReady
  }
  if (!loaded && retriesLeft) {
    shared.retryTimer = setTimeout(() => {
      if (request === shared.sequence) void applyLocale(retriesLeft - 1)
    }, RETRY_DELAY_MS)
  }
}

export function setGameLocale(tag) {
  if (typeof tag !== "string") return
  gameLocale.value = tag
  if (preference.value === "auto") return applyLocale()
}

function receivePreference(value) {
  // (before the locale list is read, a well-formed saved choice is kept; accept() drops it if the list lacks it)
  const listed = typeof value === "string" && (Object.hasOwn(registry.value, value)
    || (!shared.manifestReady && normalizeLocale(value) !== ""))
  preference.value = listed ? value : "auto"
  return applyLocale()
}

// Lua's saved choice is the one of its last confirmed write: a confirmation (timely or late) applies its choice unless
// a newer write was confirmed already.
function saved(write, value) {
  if (write <= shared.savedWrite) return
  shared.savedWrite = write
  return receivePreference(value)
}

// After a failed or timed-out save, Lua's own answer is what it has saved (an earlier late save may hold there). Only
// the answer to the latest write counts; Lua answers after handling that write, so its answer is authoritative as of
// it and supersedes any older write's late confirmation (in either arrival order).
function reconcile(write) {
  try {
    window.bngApi?.engineLua?.("beamngEarth_settings and beamngEarth_settings.uiLanguagePreference()", value => {
      if (typeof value === "string" && shared.writes === write) void saved(write, value)
    })
  } catch { shared.translator.issue("Could not read the language preference") }
}

export function chooseLanguage(value) {
  if (typeof value !== "string") return
  if (value !== "auto" && !Object.hasOwn(registry.value, value)) return
  // Route only registered locale identifiers to Lua and serialize successive writes.
  const write = ++shared.writes
  const save = () => new Promise(resolve => {
    const api = window.bngApi
    if (!api?.engineLua) return resolve(false)
    let late = false
    const timeout = setTimeout(() => {
      late = true
      resolve(false)
    }, 3000)
    const finish = result => {
      clearTimeout(timeout)
      // A save Lua confirms after the deadline (a backgrounded game) still holds there: shown here too, unless a
      // newer write was confirmed since.
      if (late && result === true) void saved(write, value)
      resolve(result === true)
    }
    try { api.engineLua(`beamngEarth_settings and beamngEarth_settings.uiSetLanguage("${value}")`, finish) }
    catch { finish(false) }
  })
  let applied
  shared.persistence = shared.persistence.then(save).then(ok => {
    if (ok) applied = saved(write, value)
    else {
      shared.translator.issue("Could not save the language preference")
      reconcile(write)
    }
  })
  // A slow catalog read must not block the next player's choice from reaching Lua.
  return shared.persistence.then(() => applied)
}

// True once English is loaded; the locale list is read alongside it (English alone until it is).
export async function readyLocalization() {
  if (shared.baseReady && shared.manifestReady) return true
  const translator = shared.translator
  const [base] = await Promise.all([shared.baseReady || load("en"), shared.manifestReady || load(MANIFEST)])
  if (!base || translator !== shared.translator) return false
  if (!shared.baseReady) {
    shared.baseReady = true
    revision.value++
  }
  return true
}

export function t(key, params) {
  revision.value
  return shared.baseReady ? shared.translator.t(key, params) : "—"
}

export function criticalText(key, fallback, params) {
  revision.value
  return shared.baseReady ? shared.translator.critical(key, fallback, params) : renderCritical(fallback, params)
}

// Match the current copy, including the action labels, to the rendered dialog.
export function confirmationShown(root, copy, attribute = "data-confirmation") {
  const visible = element => element?.getClientRects().length > 0 &&
    (element.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true }) ?? true)
  return root?.isConnected === true && visible(root) && copy &&
    Object.entries(copy).every(([field, text]) => {
      const shown = root.querySelector(`[${attribute}="${field}"]`)
      return text.trim() && visible(shown) && shown.textContent.trim() === text.trim()
    })
}

// Defer translation of notices kept in reactive state across a language change.
export function notice(key, params) {
  return () => t(key, params)
}

export function messageText(value) {
  return typeof value === "function" ? value() : value
}

export function number(value, digits) {
  revision.value
  return shared.translator.number(value, digits)
}

export function date(value) {
  revision.value
  return shared.translator.date(value)
}

// Opt-in in the game's CEF console. No diagnostics polling or developer UI in normal use.
export function localizationReport() {
  const i18n = shared.translator
  i18n.enableDiagnostics()
  return { preference: preference.value, detected: gameLocale.value, ...i18n.report() }
}

export function watchLocale(callback) {
  return watch(revision, callback)
}

export function startLocalization() {
  if (shared.mountedBefore) {
    // The mod on disk may now be a different release or the server's mounted copy.
    const oldCatalogs = [...catalogs.values()]
    catalogs.clear()
    for (const entry of oldCatalogs) entry.controller?.abort()
    shared.translator = createTranslator(localeRegistry({}))
    registry.value = localeRegistry({})
    shared.baseReady = shared.manifestReady = false
    shared.sequence++
    revision.value++
  }
  shared.mountedBefore = true
  let active = true
  void applyLocale()
  const settings = useSettings()
  const stopWatch = watch(() => settings.values.uiLanguage, setGameLocale, { immediate: true })
  const writesAtRequest = shared.writes
  try {
    window.bngApi?.engineLua?.("beamngEarth_settings and beamngEarth_settings.uiLanguagePreference()", saved => {
      if (active && typeof saved === "string" && shared.writes === writesAtRequest) receivePreference(saved)
    })
  } catch { shared.translator.issue("Could not read the language preference") }
  window.beamngEarthLocalization = localizationReport
  return () => {
    if (!active) return
    active = false
    clearRetry()
    shared.sequence++
    stopWatch()
    if (window.beamngEarthLocalization === localizationReport) delete window.beamngEarthLocalization
  }
}
