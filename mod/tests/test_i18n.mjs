import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { createTranslator, localeChain } from "../beamng_earth/ui/ui-vue/mods/beamngEarth/i18nCore.js"

import { restartView } from "../beamng_earth/ui/ui-vue/mods/beamngEarth/earthRestart.js"
import { title as plantTitle } from "../beamng_earth/ui/ui-vue/mods/beamngEarth/mapplants.js"
import { title as aircraftTitle } from "../beamng_earth/ui/ui-vue/mods/beamngEarth/mapaircraft.js"

const catalogs = new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/locales/", import.meta.url)
const read = name => JSON.parse(readFileSync(new URL(name + ".json", catalogs), "utf-8"))
const manifest = read("catalogs")
const en = read("en")
const pl = read("pl-PL")

test("bundled Polish, aliases, Unicode, switching and regional formatting", () => {
  const ui = createTranslator(manifest, en)
  ui.load("pl-PL", pl)
  ui.select("PL_pl")
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  assert.equal(ui.number(1.5, 1), "1,5")
  assert.match(ui.date("2026-11-19"), /19.*lis.*2026/)
  ui.select("sv-SE")
  assert.equal(ui.t("settings.language.label"), "Interface language")
  assert.equal(ui.number(1.5, 1), "1.5")
  ui.select("pl")
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
})

test("regional fallback, invalid patterns, invalid catalogs and deduplicated diagnostics", () => {
  const locales = { en: {}, pl: {}, "pl-PL": {} }
  const source = { "test.greeting": "Hello {name}", "test.help": "Help", "test.close": "Close" }
  const ui = createTranslator(locales, source)
  ui.load("pl", { "test.greeting": "Witaj {name}", "test.help": "Pomoc" })
  ui.load("pl-PL", { "test.help": "Pomoc techniczna", "test.greeting": "Witaj {user}", "test.close": [1] })
  ui.select("pl-PL")
  assert.deepEqual(localeChain("pl_PL", locales), ["pl-PL", "pl", "en"])
  assert.deepEqual(localeChain("en-US", locales), ["en"])
  assert.equal(ui.t("test.help"), "Pomoc techniczna")
  assert.equal(ui.t("test.greeting", { name: "<b>{later}</b>" }), "Witaj <b>{later}</b>")
  assert.equal(ui.t("test.close"), "Close")
  for (let repeat = 0; repeat < 4; ++repeat) assert.equal(ui.t("test.greeting", { name: {} }), "Witaj —")
  assert.equal(ui.t("test.missing"), "—")
  assert.equal(ui.report().issues.filter(issue => issue.includes("invalid parameter")).length, 1)
  assert.equal(ui.report().missing.length, 2)
  ui.load("pl-PL", null)
  assert.equal(ui.t("test.help"), "Pomoc")
})

test("Polish CLDR rules and the language of the fallback message", () => {
  const ui = createTranslator(manifest, en)
  ui.load("pl-PL", pl)
  ui.select("pl-PL")
  for (const [count, wording] of [[1, "1 plik"], [2, "2 pliki"], [5, "5 plików"], [12, "12 plików"],
    [21, "21 plików"], [22, "22 pliki"], [1.5, "1,5 pliku"]]) {
    assert.equal(ui.t("hud.loading.files", { count }), "pobieranie: " + wording)
  }
  ui.load("pl-PL", {})
  assert.equal(ui.t("hud.loading.files", { count: 1 }), "downloading 1 file")
  assert.equal(ui.t("hud.loading.files", { count: 22 }), "downloading 22 files")
})

test("all bundled Polish messages load without fallback", () => {
  const ui = createTranslator(manifest, en)
  ui.load("pl-PL", pl)
  ui.select("pl")
  assert.deepEqual(ui.report().issues, [])
  assert.deepEqual(ui.report().missing, [])
  assert.equal(ui.report().coverage, 1)
})

const gameLocales = {
  en: "en-US", "de-DE": "de_DE", "es-ES": "es_ES", "es-419": "es_419",
  "fr-FR": "fr_FR", "ja-JP": "ja_JP", "ko-KR": "ko_KR", "pl-PL": "pl_PL",
  "pt-BR": "pt_BR", "pt-PT": "pt_PT", "ru-RU": "ru_RU",
  "zh-Hans": "zh_Hans", "zh-Hant": "zh_Hant",
}

test("all bundled game IDs resolve to their catalogs and have matching native metadata", () => {
  assert.deepEqual(Object.keys(manifest).sort(), Object.keys(gameLocales).sort())
  const native = folder => JSON.parse(readFileSync(
    new URL("../beamng_earth/locales/translations/" + folder + "/beamngEarth.translations.json", import.meta.url), "utf8"))
  const nativeKeys = Object.keys(native("en-US")).sort()
  const ui = createTranslator(manifest, en)
  for (const [tag, game] of Object.entries(gameLocales)) {
    assert.equal(manifest[tag].gameLocale, game)
    for (const variant of [game, game.toLowerCase().replaceAll("_", "-")]) {
      assert.deepEqual(localeChain(variant, manifest), tag === "en" ? ["en"] : [tag, "en"], variant)
    }
    assert.deepEqual(Object.keys(native(game)).sort(), nativeKeys)
    const catalog = read(tag)
    assert.ok(ui.load(tag, catalog))
    ui.select(game)
    assert.equal(ui.t("settings.language.label"), catalog["settings.language.label"])
  }
  for (const [tag, expected] of Object.entries({
    "es-MX": "es-419", es: "es-ES", pt: "pt-BR",
    "zh-CN": "zh-Hans", "zh_HK": "zh-Hant", "zh_TW": "zh-Hant", zh: "zh-Hans", "fr_CA": "fr-FR",
  })) assert.deepEqual(localeChain(tag, manifest), [expected, "en"])
  assert.deepEqual(ui.report().issues, [])
})

test("regional defaults never fill missing messages from a sibling catalog", () => {
  const ui = createTranslator(manifest, { "test.key": "English" })
  for (const [sibling, selection] of [
    ["es-ES", "es_MX"], ["pt-BR", "pt_PT"], ["zh-Hans", "zh_Hant"], ["zh-Hans", "zh-HK"],
  ]) {
    ui.load(sibling, { "test.key": "Sibling" })
    ui.select(selection)
    assert.equal(ui.t("test.key"), "English", selection)
  }
})

let runtimeId = 0

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

function runtime(t, { fetchCatalog, bridge, catalogsManifest = manifest } = {}) {
  const descriptor = new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/i18n.js", import.meta.url)
  const vue = "data:text/javascript,export const ref=x=>({value:x});export const computed=f=>({get value(){return f()}});export const watch=()=>()=>{}"
  const raw = readFileSync(descriptor, "utf-8")
  const source = raw.replace('from "vue"', 'from "' + vue + '"')
    .replace(/import \{ useSettings \}[^\n]+/, 'const useSettings = () => ({values:{}})')
    .replace('"./i18nCore.js"', JSON.stringify(new URL("./i18nCore.js", descriptor).href))
    .replace(/import catalogManifest[^\n]+/, 'const catalogManifest = ' + JSON.stringify(catalogsManifest))
    .replace('fetch(ROOT', 'globalThis.__earthFetch(ROOT')
    .replaceAll("performance.now()", "globalThis.__earthNow()")
    .replaceAll("setTimeout(", "globalThis.__earthSetTimeout(")
    .replaceAll("clearTimeout(", "globalThis.__earthClearTimeout(")
    .replace("LOAD_TIMEOUT_MS = 1800", "LOAD_TIMEOUT_MS = 40")
  const symbol = Symbol.for("beamngEarth.localization")
  const originalWindow = globalThis.window
  const requested = []
  const writes = []
  const retries = new Map()
  const stops = []
  let now = 0
  globalThis.__earthNow = () => now
  globalThis.__earthSetTimeout = (callback, delay) => {
    if (delay < 2500) return setTimeout(callback, delay)
    const timer = Symbol()
    retries.set(timer, { at: now + delay, callback })
    return timer
  }
  globalThis.__earthClearTimeout = timer => {
    if (typeof timer === "symbol") retries.delete(timer)
    else clearTimeout(timer)
  }
  globalThis.__earthFetch = (url, options) => {
    const locale = url.split("/").at(-1).slice(0, -5)
    requested.push(locale)
    return fetchCatalog ? fetchCatalog(locale, options) : response(locale === "en" ? en : pl)
  }
  globalThis.window = { bngApi: { engineLua(command, callback) {
    writes.push(command)
    if (bridge) bridge(command, callback)
    else callback(true)
  } } }
  t.after(() => {
    for (const stop of stops) stop()
    delete globalThis[symbol]
    delete globalThis.__earthFetch
    delete globalThis.__earthNow
    delete globalThis.__earthSetTimeout
    delete globalThis.__earthClearTimeout
    globalThis.window = originalWindow
  })
  return {
    copy: () => import("data:text/javascript," + encodeURIComponent(source + "\n// runtime " + ++runtimeId)),
    start(ui) { stops.push(ui.startLocalization()) },
    advance: () => {
      now += 2501
      for (const [timer, task] of [...retries]) {
        if (task.at > now) continue
        retries.delete(timer)
        task.callback()
      }
    },
    requested, writes,
  }
}

const response = entries => ({ ok: true, json: async () => entries })

test("the in-game selector lists all 13 catalogs and can override automatic language detection", async t => {
  const host = runtime(t, { fetchCatalog: locale => response(read(locale)) })
  const ui = await host.copy()
  assert.deepEqual(ui.languageOptions.value.map(option => option.value).sort(), Object.keys(gameLocales).sort())
  for (const [tag, game] of Object.entries(gameLocales)) {
    await ui.setGameLocale(game)
    assert.equal(ui.localizationReport().active, tag, game)
    assert.equal(ui.t("settings.language.label"), read(tag)["settings.language.label"])
  }
  await ui.chooseLanguage("pt-PT")
  await ui.setGameLocale("es_419")
  assert.equal(ui.localizationReport().active, "pt-PT")
  await ui.chooseLanguage("auto")
  assert.equal(ui.localizationReport().active, "es-419")
})

test("settings use current localized names in save and restart notices", () => {
  const ui = createTranslator(manifest, en)
  ui.load("pl-PL", pl)
  ui.select("pl-PL")
  const descriptor = new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/earthSettingsStore.js", import.meta.url)
  const source = readFileSync(descriptor, "utf8")
    .replace(/^import .*$/gm, "")
    .replace(/^export \{.*$/gm, "")
    .replace(/^export /gm, "")
  const window = { bngApi: { engineLua: (_script, cb) => cb({ error: "Write failed" }) } }
  const store = new Function("ref", "computed", "t", "restartView", "window",
    source + "\nreturn { config, status, restart, saveError, updateSetting, defaultSettings, categoryNamed, visibleItems }")
    (value => ({ value }), get => ({ get value() { return get() } }), ui.t, restartView, window)
  const experimental = store.categoryNamed("Experimental")
  for (const id of ["roadSigns", "expDropRails", "expCliffWalls"]) {
    assert.equal(store.defaultSettings[id], true, id)
  }
  store.config.value.roadSigns = false
  assert.ok(!store.visibleItems(experimental).some(item => item.id === "expNlRoadSigns"))
  store.status.value.restart = { fixedParents: { roadSigns: true }, pending: ["roadSigns", "serverCoreClass", "serverBorrowCores"], restartable: false }
  assert.ok(store.visibleItems(experimental).some(item => item.id === "expNlRoadSigns"))
  assert.ok(store.restart.value.text.includes(pl["settings.item.roadSigns.name"]))
  assert.ok(store.restart.value.text.includes(pl["settings.item.serverCoreClass.name"]))
  assert.equal(store.defaultSettings.serverBorrowCores, true)
  assert.ok(store.restart.value.text.includes(pl["settings.item.serverBorrowCores.name"]))
  store.updateSetting("roadSigns")
  assert.equal(store.saveError.value, pl["settings.item.roadSigns.name"] + ": Write failed.")
  store.config.value.serverCoreClass = "performance"
  store.updateSetting("serverCoreClass")
  assert.equal(store.saveError.value, pl["settings.item.serverCoreClass.name"] + ": Write failed.")
})

test("new catalog labels follow language switches and detailed help falls back", () => {
  const ui = createTranslator(manifest, en)
  const german = read("de-DE")
  const partialGerman = { ...german }
  delete partialGerman["settings.item.serverCoreClass.desc"]
  ui.load("de-DE", partialGerman)
  ui.load("pl-PL", pl)
  ui.select("de-DE")
  assert.equal(ui.t("settings.airTraffic.starting"), "Wird gestartet…")
  assert.equal(ui.t("settings.item.serverBorrowCores.desc"), german["settings.item.serverBorrowCores.desc"])
  assert.equal(ui.t("settings.item.airTrafficRoutes.desc"), german["settings.item.airTrafficRoutes.desc"])
  assert.equal(ui.t("map.stops.added", { stop: 3 }), "Stopp 3 hinzugefügt")
  assert.equal(ui.t("settings.item.serverCoreClass.desc"), en["settings.item.serverCoreClass.desc"])
  ui.select("pl-PL")
  assert.equal(ui.t("settings.airTraffic.starting"), "Uruchamianie…")
  assert.equal(ui.t("map.stops.added", { stop: 3 }), "Dodano przystanek 3")
  assert.notEqual(ui.t("settings.item.serverCoreClass.desc"), en["settings.item.serverCoreClass.desc"])
  assert.equal(ui.t("settings.item.serverBorrowCores.desc"), pl["settings.item.serverBorrowCores.desc"])
  const plant = { name: "Test Station", fuel: "N", mw: 1200, closed: true, closedYear: 2040 }
  assert.match(plantTitle(plant, ui.t, ui.number), /Test Station.*jądrowa.*MW.*2040/)
  const plane = { f: "BNG123", t: "B738", g: true }
  assert.match(aircraftTitle(plane, ui.t), /BNG123.*B738.*na ziemi.*GPS/)
  ui.select("de-DE")
  assert.match(plantTitle(plant, ui.t, ui.number), /Test Station.*Kernenergie.*MW.*2040/)
  assert.match(aircraftTitle(plane, ui.t), /BNG123.*B738.*am Boden.*GPS/)
})

test("separately evaluated UI modules share the preference and one request per catalog", async t => {
  const host = runtime(t)
  const first = await host.copy()
  const second = await host.copy()
  assert.equal(first.preference, second.preference)
  await Promise.all([first.readyLocalization(), second.readyLocalization()])
  assert.equal(second.t("settings.language.label"), "Interface language")
  await Promise.all([first.setGameLocale("pl_PL"), second.setGameLocale("pl_PL")])
  assert.equal(second.t("settings.language.label"), "Język interfejsu")
  await second.chooseLanguage("en")
  assert.equal(first.preference.value, "en")
  assert.equal(first.t("settings.language.label"), "Interface language")
  await Promise.all([first.chooseLanguage("pl-PL"), second.chooseLanguage("auto")])
  assert.match(host.writes[0], /"en"/)
  assert.match(host.writes[1], /"pl-PL"/)
  assert.match(host.writes[2], /"auto"/)
  assert.deepEqual(host.requested, ["en", "pl-PL"])
  assert.equal(second.preference.value, "auto")
  assert.equal(first.t("settings.language.label"), "Język interfejsu")
})

for (const [label, failure, diagnostic] of [
  ["HTTP error", () => ({ ok: false, status: 503 }), /HTTP 503/],
  ["malformed JSON", () => ({ ok: true, json: async () => { throw new SyntaxError("invalid JSON") } }), /invalid JSON/],
  ["invalid root", () => response([]), /invalid catalog/],
]) {
  test(`${label} falls back, deduplicates retries and recovers`, async t => {
    let recover = false
    const host = runtime(t, { fetchCatalog: locale => locale === "en" ? response(en) : recover ? response(pl) : failure() })
    const ui = await host.copy()
    await Promise.all([ui.setGameLocale("pl_PL"), ui.setGameLocale("pl_PL")])
    assert.equal(ui.t("settings.language.label"), "Interface language")
    assert.match(ui.localizationReport().issues.join("\n"), diagnostic)
    recover = true
    await ui.setGameLocale("pl_PL")
    assert.deepEqual(host.requested, ["en", "pl-PL"])
    host.advance()
    await Promise.all([ui.setGameLocale("pl_PL"), ui.setGameLocale("pl_PL")])
    assert.deepEqual(host.requested, ["en", "pl-PL", "pl-PL"])
    assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  })
}

test("a hung request aborts at the deadline and a late body cannot replace a healthy retry", async t => {
  const body = deferred()
  let signal
  let recover = false
  const host = runtime(t, { fetchCatalog: (locale, options) => {
    if (locale === "en") return response(en)
    if (recover) return response(pl)
    signal = options.signal
    return { ok: true, json: () => body.promise }
  } })
  const ui = await host.copy()
  await ui.setGameLocale("pl_PL")
  assert.equal(signal.aborted, true)
  assert.equal(ui.t("settings.language.label"), "Interface language")
  assert.match(ui.localizationReport().issues.join("\n"), /timed out/)
  recover = true
  host.advance()
  await ui.setGameLocale("pl_PL")
  body.resolve({ "settings.language.label": "Stara etykieta" })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
})

test("English failure leaves a safe placeholder and recovers both English and the requested language", async t => {
  let recover = false
  const host = runtime(t, { fetchCatalog: locale => locale === "en" ? response(recover ? en : {}) : response(pl) })
  const ui = await host.copy()
  await ui.setGameLocale("pl_PL")
  assert.equal(ui.t("settings.language.label"), "—")
  assert.deepEqual(host.requested, ["en"])
  assert.match(ui.localizationReport().issues.join("\n"), /invalid catalog/)
  recover = true
  await ui.setGameLocale("pl_PL")
  assert.deepEqual(host.requested, ["en"])
  host.advance()
  await ui.setGameLocale("pl_PL")
  assert.deepEqual(host.requested, ["en", "en", "pl-PL"])
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  await ui.chooseLanguage("en")
  assert.equal(ui.t("settings.language.label"), "Interface language")
})

const settle = () => new Promise(resolve => setImmediate(resolve))

for (const [label, failure] of [
  ["404", () => ({ ok: false, status: 404 })],
  ["503", () => ({ ok: false, status: 503 })],
  ["invalid JSON", () => ({ ok: true, json: async () => { throw new SyntaxError("invalid JSON") } })],
  ["timeout", () => new Promise(() => {})],
]) {
  test(`the mounted UI retries a failed English catalog (${label}) without language input`, async t => {
    let recover = false
    const host = runtime(t, { fetchCatalog: locale => locale === "en" ? (recover ? response(en) : failure()) : response(pl) })
    const ui = await host.copy()
    host.start(ui)
    await ui.setGameLocale("pl_PL")
    await settle()
    assert.deepEqual(host.requested, ["en"])
    assert.equal(ui.t("settings.language.label"), "—")
    recover = true
    host.advance()
    await settle()
    assert.deepEqual(host.requested, ["en", "en", "pl-PL"])
    assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  })
}

const uiSource = filename => readFileSync(new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/" + filename, import.meta.url), "utf8")
const ref = value => ({ value })
const computed = getter => ({ get value() { return getter() } })
const withoutImports = filename => uiSource(filename).replace(/^import .*$/gm, "").replace(/^export \{.*$/gm, "").replace(/^export /gm, "")

function dialog(copy, visible = true) {
  return {
    isConnected: true,
    getClientRects: () => visible ? [{}] : [],
    querySelector(selector) {
      const field = /data-confirmation="(\w+)"/.exec(selector)?.[1]
      return copy[field] == null ? null : { textContent: copy[field], getClientRects: () => [{}] }
    },
  }
}

function confirmationStores(ui, engineLua) {
  const values = ["ref", "computed", "t", "criticalText", "confirmationShown"]
  const runtime = [ref, computed, ui.t, ui.criticalText, ui.confirmationShown]
  const addons = new Function(...values, "engineLua", "setTimeout", withoutImports("earthAddonsStore.js") +
    "\nreturn { cards, detail, connected, open, poll, install, confirmInstall, cancelConsent, installCopy, confirmRemove, removeCopy }")
    (...runtime, engineLua, () => {})
  const cache = new Function(...values, "window", withoutImports("earthSettingsStore.js") +
    "\nreturn { cacheCopy, cacheConfirm, askClearCache, confirmClearCache, cancelClearCache }")
    (...runtime, { bngApi: { engineLua } })
  return { addons, cache }
}

for (const [label, failure] of [
  ["404", () => ({ ok: false, status: 404 })],
  ["503", () => ({ ok: false, status: 503 })],
  ["invalid JSON", () => ({ ok: true, json: async () => { throw new SyntaxError("invalid JSON") } })],
  ["empty", () => response({})],
  ["timeout", () => new Promise(() => {})],
  ["missing keys", () => response({ "common.cancel": "Cancel" })],
  ["wrong placeholder", () => response({ "addons.install": "Install {unknown}?", "addons.iAgreeInstall": "—" })],
]) {
  test("install and cache confirmation require rendered copy when English returns " + label, async t => {
    let recover = false
    const host = runtime(t, { fetchCatalog: locale => locale === "en" ? (recover ? response(en) : failure()) : response(pl) })
    const ui = await host.copy()
    await ui.setGameLocale("pl-PL")
    const calls = []
    const { addons, cache } = confirmationStores(ui, (script, cb) => {
      calls.push(script)
      if (script.includes("uiAddonPrepareInstall")) cb({ ok: true, ticket: 3 })
      if (script.includes("uiCacheClear")) cb({ ok: true })
    })
    const card = { id: "car", name: "Car", author: "Someone", repo: "someone/car", canInstall: true,
      added: true, kind: "companion", noticeKey: "car-notice", offer: "a".repeat(32), latest: "v2", assetName: "tool.py" }
    addons.cards.value = [card]
    addons.connected.value = true
    addons.open(card.id)
    addons.install(card)
    addons.install(card)
    addons.confirmInstall(card, dialog({ warning: "—", accept: "—", cancel: "—" }))
    addons.confirmInstall(card, dialog(addons.installCopy(card), false))
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    cache.askClearCache()
    cache.confirmClearCache(dialog({ warning: "—", accept: "Clear", cancel: "Cancel" }))
    cache.confirmClearCache(dialog(cache.cacheCopy.value, false))
    assert.ok(!calls.some(script => /uiAddon(?:Install|PrepareInstall)|uiCacheClear/.test(script)))
    const copy = addons.installCopy(card)
    assert.equal(copy.title, "Install Car?")
    assert.match(copy.warning, /Someone.*has not reviewed.*program.*someone\/car.*you trust its author/i)
    assert.equal(copy.accept, label === "wrong placeholder" ? pl["addons.iAgreeInstall"] : "I agree, install")
    assert.equal(addons.installCopy({ ...card, repo: undefined }).warning, "")
    addons.cancelConsent()
    cache.cancelClearCache()
    addons.confirmInstall(card, dialog(copy))
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    assert.ok(!calls.some(script => /uiAddon(?:Install|PrepareInstall)|uiCacheClear/.test(script)))
    addons.install(card)
    addons.confirmInstall(card, dialog(copy))
    addons.confirmInstall(card, dialog(copy))
    cache.askClearCache()
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    assert.equal(calls.filter(script => script.includes('uiAddonInstall("car", 3)')).length, 1)
    assert.equal(calls.filter(script => script.includes("uiCacheClear")).length, 1)
    if (!["missing keys", "wrong placeholder"].includes(label)) {
      recover = true
      host.advance()
      await settle()
      assert.equal(cache.cacheCopy.value.accept, pl["settings.clear"])
    }
  })
}

test("a stale add-on ticket or an unreadable removal cannot call the operation", async t => {
  const host = runtime(t)
  const ui = await host.copy()
  const calls = []
  let callback
  const { addons } = confirmationStores(ui, (script, cb) => {
    calls.push(script)
    if (script.includes("uiAddonPrepareInstall")) callback = cb
  })
  const card = { id: "a", name: "A", author: "Author", local: true, kind: "beamng-mod",
    canInstall: true, noticeKey: "v1", installed: true, offer: "a".repeat(32), latest: "v1", assetName: "a.zip" }
  const other = { ...card, id: "b", removalTarget: "installed-b" }
  addons.cards.value = [card, other]
  addons.connected.value = true
  addons.open(card.id)
  addons.install(card)
  addons.confirmInstall(card, dialog(addons.installCopy(card)))
  addons.open(other.id)
  callback({ ok: true, ticket: 1 })
  assert.ok(!calls.some(script => script.includes("uiAddonInstall")))
  addons.confirmRemove(other, dialog({ warning: "—", accept: "Remove", cancel: "Cancel" }))
  assert.ok(!calls.some(script => script.includes("uiAddonManage")))
  addons.confirmRemove(other, dialog(addons.removeCopy(other)), "old-install")
  assert.ok(!calls.some(script => script.includes("uiAddonManage")))
  addons.confirmRemove(other, dialog(addons.removeCopy(other)), other.removalTarget)
  assert.ok(calls.some(script => script.includes('uiAddonManage("b", "uninstall", "installed-b")')))
})

test("add-on callbacks preserve the current list and selected detail", async t => {
  const ui = await runtime(t).copy()
  const pending = [], details = [], commands = []
  const { addons } = confirmationStores(ui, (script, cb) => {
    commands.push(script)
    if (script.includes("uiAddons()")) pending.push(cb)
    if (script.includes("uiAddonDetail(")) details.push(cb)
  })
  const a = { id: "a", detailSerial: 1, offer: "1".repeat(32), canInstall: true, consented: true }
  const b = { id: "b", detailSerial: 2 }
  const list = cards => ({ addons: cards, loaded: true, connected: true })
  addons.poll()
  addons.poll()
  pending[1](list([a, b]))
  pending[0](list([]))
  assert.equal(addons.cards.value.length, 2, "an older poll cannot overwrite the current list")
  addons.open("a")
  addons.poll()
  pending[2](list([a, b]))
  addons.open("b")
  addons.poll()
  pending[3](list([a, b]))
  details[1]({ id: "b", serial: 2 })
  details[0]({ id: "a", serial: 1 })
  assert.equal(addons.detail.value.id, "b", "the previous add-on cannot replace the current detail")
  addons.open("a")
  addons.install(a)
  assert.ok(commands.some(script => script.includes('uiAddonInstall("a", false, "' + a.offer + '")')))
})

test("a temporarily unavailable selected language recovers without changing the preference again", async t => {
  let recover = false
  const host = runtime(t, { fetchCatalog: locale => locale === "en" ? response(en) :
    (recover ? response(pl) : { ok: false, status: 503 }) })
  const ui = await host.copy()
  await ui.chooseLanguage("pl-PL")
  assert.equal(ui.t("settings.language.label"), "Interface language")
  recover = true
  host.advance()
  await settle()
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  assert.equal(host.writes.filter(command => command.includes("uiSetLanguage")).length, 1)
})

test("English startup retries are bounded and unmount cancels the next retry", async t => {
  const host = runtime(t, { fetchCatalog: () => ({ ok: false, status: 503 }) })
  const ui = await host.copy()
  const stop = ui.startLocalization()
  await settle()
  for (let i = 0; i < 4; i++) {
    host.advance()
    await settle()
  }
  assert.deepEqual(host.requested, ["en", "en", "en"])
  stop()
  const stopAgain = ui.startLocalization()
  await settle()
  stopAgain()
  host.advance()
  await settle()
  assert.deepEqual(host.requested, ["en", "en", "en", "en"])
})

test("welcome Escape closes without consent before or after a privacy reply and during catalog recovery", async t => {
  let recover = false
  let now = 0
  const replies = []
  const host = runtime(t, {
    fetchCatalog: locale => locale === "en" && !recover ? { ok: false, status: 503 } : response(locale === "en" ? en : pl),
    bridge(command, callback) {
      if (command.includes("uiPrivacy")) replies.push(callback)
      else if (command.includes("uiSetLanguage")) callback?.(true)
      else callback?.(null)
    },
  })
  const ui = await host.copy()
  host.start(ui)
  await ui.setGameLocale("pl_PL")
  await settle()

  const raw = readFileSync(new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthWelcome.vue", import.meta.url), "utf-8")
  const script = raw.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, "")
  const template = raw.slice(0, raw.indexOf("<script setup>"))
  const escape = template.match(/@keydown\.esc(?:\.\w+)*="(\w+)"/)[1]
  const drive = template.match(/<button[^>]*@click="(done)"/)[1]
  const map = template.match(/<button[^>]*@click="(openMap)"/)[1]
  const slots = [...template.matchAll(/data-consent-text="(\w+)"[^>]*>\s*\{\{ consentCopy\.(\w+) \}\}/g)]
  const run = new Function("t", "ref", "reactive", "computed", "onMounted", "onUnmounted", "nextTick",
                           "watchPostEffect", "setInterval", "clearInterval", "confirmationShown", "window", "Date",
                           `${script}
return { rootEl, privacy, escape: ${escape}, drive: ${drive}, map: ${map},
    get copy() { return consentCopy.value }, get ready() { return disclosureReady.value } }`)
  function mountWelcome() {
    let mount, unmount, postRender, tick, keydown
    const win = { bngApi: window.bngApi, addEventListener: (_, fn) => { keydown = fn },
      removeEventListener: () => { keydown = null } }
    const view = run(ui.t, ref, value => value, computed, fn => { mount = fn }, fn => { unmount = fn },
                     fn => fn(), fn => { postRender = fn; return () => { postRender = null } },
                     fn => { tick = fn; return 1 }, () => { tick = null }, ui.confirmationShown, win, { now: () => now })
    const nodes = new Map()
    view.rootEl.value = { isConnected: true, focus() {}, getClientRects: () => [{}],
      querySelector: selector => nodes.get(selector.match(/="([^"]+)"/)[1]) }
    mount()
    return { view, nodes, unmount, tick: () => tick?.(), active: () => Boolean(tick || keydown || postRender),
      globalEscape: () => keydown?.({ key: "Escape", preventDefault() {}, stopPropagation() {} }),
      render() {
        for (const [, marker, field] of slots) nodes.set(marker, { textContent: view.copy[field], getClientRects: () => [{}] })
        postRender?.()
      } }
  }
  const disclosed = { known: true, needed: true, telemetry: true, perf: true, net: true }
  const choices = () => host.writes.filter(command => command.includes("uiWelcomeDone({"))
  const navigations = () => host.writes.filter(command => command.includes("navigate("))

  const first = mountWelcome()
  first.view.drive()
  first.view.map()
  first.globalEscape()
  first.view.escape()
  replies[0](disclosed)
  assert.equal(choices().length, 0)
  assert.equal(navigations().length, 1)
  assert.match(navigations()[0], /uiWelcomeDone\(\).*navigate\('play'\)/)
  assert.equal(first.view.privacy.telemetry, false, "late privacy reply cannot mutate a closed instance")
  assert.equal(first.active(), false, "Escape stops polling, keyboard handling and the disclosure watcher")
  first.unmount()

  const timed = mountWelcome()
  now = 1000
  timed.tick()
  assert.equal(replies.length, 2, "only one privacy request while waiting")
  now = 4000
  timed.tick()
  assert.equal(replies.length, 3, "a timed-out reply permits a new request")
  replies[1](disclosed)
  assert.equal(timed.view.privacy.telemetry, false)
  timed.view.escape()
  replies[2](disclosed)
  assert.equal(navigations().length, 2)
  assert.equal(choices().length, 0)
  assert.equal(timed.active(), false)
  timed.unmount()

  const englishFallback = mountWelcome()
  replies[3](disclosed)
  englishFallback.view.drive()
  assert.equal(choices().length, 0, "preselected values cannot be saved before rendering")
  englishFallback.render()
  assert.equal(englishFallback.view.ready, true)
  assert.equal(slots.length, Object.keys(englishFallback.view.copy).length)
  assert.equal(englishFallback.nodes.get("heading").textContent, en["welcome.anonymousStatistics"])
  for (const label of template.matchAll(/<label class="tick[^"]*"[^>]*>([\s\S]*?)<\/label>/g)) {
    const fields = [...label[1].matchAll(/data-consent-text="(\w+)"/g)]
      .map(match => englishFallback.nodes.get(match[1])?.textContent)
    assert.equal(fields.length, 2)
    assert.ok(fields.every(text => text?.trim() && text !== "—"))
  }
  assert.match(englishFallback.nodes.get("summary").textContent, /Choose whether and what to send/)
  englishFallback.nodes.get("heading").checkVisibility = () => false
  englishFallback.view.map()
  assert.equal(choices().length, 0, "hidden disclosure is not sufficient")
  englishFallback.render()
  englishFallback.view.privacy.perf = false
  englishFallback.view.map()
  assert.equal(choices().length, 1)
  assert.match(choices()[0], /telemetry = true, perf = false, net = true/)
  assert.match(choices()[0], /navigate\('beamngEarthMap'\)/)
  englishFallback.unmount()

  const reloading = mountWelcome()
  recover = true
  host.advance()
  reloading.view.escape()
  await settle()
  replies[4](disclosed)
  assert.deepEqual(host.requested, ["en", "en", "pl-PL"])
  assert.equal(reloading.view.privacy.telemetry, false)
  assert.equal(choices().length, 1)
  reloading.unmount()

  const localized = mountWelcome()
  replies[5](disclosed)
  localized.render()
  assert.equal(localized.nodes.get("heading").textContent, pl["welcome.anonymousStatistics"])
  await ui.chooseLanguage("en")
  assert.equal(localized.view.copy.heading, en["welcome.anonymousStatistics"])
  localized.view.drive()
  assert.equal(choices().length, 1, "stale DOM cannot count as a newly rendered disclosure")
  localized.view.escape()
  assert.equal(choices().length, 1)
  assert.equal(navigations().length, 5)
  localized.unmount()
})

test("an English selection overtakes a pending Polish fetch without reordering persistence", async t => {
  const polishRequested = deferred()
  const polishResponse = deferred()
  const host = runtime(t, { fetchCatalog: locale => {
    if (locale === "en") return response(en)
    polishRequested.resolve()
    return polishResponse.promise
  } })
  const ui = await host.copy()
  const polish = ui.chooseLanguage("pl-PL")
  await polishRequested.promise
  await ui.chooseLanguage("en")
  assert.equal(host.writes.length, 2)
  assert.equal(ui.preference.value, "en")
  polishResponse.resolve(response(pl))
  await polish
  assert.equal(ui.t("settings.language.label"), "Interface language")
  assert.equal(ui.localizationReport().active, "en")
})

test("remount refreshes catalog contents shared by existing components and ignores a stale preference reply", async t => {
  const replies = []
  let current = en
  const host = runtime(t, {
    fetchCatalog: locale => response(locale === "en" ? current : pl),
    bridge: (command, callback) => command.includes("uiLanguagePreference") ? replies.push(callback) : callback(true),
  })
  const first = await host.copy()
  const second = await host.copy()
  const stop = first.startLocalization()
  await first.chooseLanguage("pl-PL")
  replies[0]("en")
  assert.equal(first.preference.value, "pl-PL")
  stop()
  current = { ...en, "settings.language.label": "Updated catalog" }
  const stopAgain = second.startLocalization()
  await second.chooseLanguage("en")
  assert.equal(first.t("settings.language.label"), "Updated catalog")
  assert.equal(host.requested.filter(locale => locale === "en").length, 2)
  stopAgain()
})
