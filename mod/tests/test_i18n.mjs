import assert from "node:assert/strict"
import { readFileSync, readdirSync } from "node:fs"
import test from "node:test"
import { createTranslator, gameCatalog, localeChain } from "../beamng_earth/ui/ui-vue/mods/beamngEarth/i18nCore.js"
import * as i18nCore from "../beamng_earth/ui/ui-vue/mods/beamngEarth/i18nCore.js"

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

test("a regional catalog with no usable message is a failed load (English, read again later)", () => {
  // (Codex r1 P2-9 on #1484) i18n.js marks a catalog loaded, and never fetches it again, only when load() is true
  const locales = { en: {}, "pl-PL": {} }
  const source = { "test.greeting": "Hello {name}", "test.help": "Help" }
  const ui = createTranslator(locales, source)
  ui.select("pl-PL")
  assert.equal(ui.load("pl-PL", {}), false)
  assert.equal(ui.load("pl-PL", { "test.greeting": "Witaj {user}", "test.help": [1], "test.unknown": "x" }), false)
  assert.equal(ui.t("test.greeting", { name: "Ola" }), "Hello Ola")
  assert.equal(ui.load("pl-PL", { "test.greeting": "Witaj {name}", "test.help": [1] }), true)
  assert.equal(ui.t("test.greeting", { name: "Ola" }), "Witaj Ola")
})

test("an English catalog needs a usable entry of its own: a key of the catalogs' form with a valid message", () => {
  // (Codex r1 finding 4 on #1484 slice a) {error: "temporary"} from a failing host is no English catalog
  const ui = createTranslator({ en: {} })
  assert.equal(ui.load("en", { error: "temporary" }), false)
  assert.equal(ui.load("en", { "Error message": "temporary", "test.": "x", "Test.help": "Help" }), false)
  assert.equal(ui.t("error"), "—")
  assert.equal(ui.load("en", { error: "temporary", "test.help": "Help" }), true)
  assert.equal(ui.t("test.help"), "Help")
  assert.equal(ui.t("error"), "—")
})

test("one readability rule: a letter or digit that is not a filler or an invisible character", () => {
  // (Codex r1 P2-2/P2-3 on #1484 slice a) U+3164 (Hangul Filler) is a letter to \p{L} but shows nothing; disclosures
  // and the welcome copy use this rule, the Lua side has the same one (i18n.readable)
  const { readable } = i18nCore
  assert.equal(typeof readable, "function", "i18nCore exports readable")
  for (const text of ["Hello", "Łódź", "日本語", "Привет", "مرحبا", "2", " a "]) assert.equal(readable(text), true, text)
  for (const text of ["", "   ", "—", "…", " ... !!! ", "\u200b", "\u3164", "\u115f\u1160", "\uffa0", "\u00ad", "\ufeff",
    "\u2800", "\u{1F642}", "\u3164\u200b \u00ad", undefined, null, 3]) {
    assert.equal(readable(text), false, JSON.stringify(text))
  }
  assert.equal(readable("settings.x", "settings.x"), false, "the key itself is not a translation")
  // (Codex r2 finding 1: Japanese punctuation and a lone combining mark show no wording either; Lua agrees on every code
  // point, server/tests/test_i18n_readable.py)
  for (const text of ["・・・", "\u3099", "\u00b7", "\u2e3a", "\uff5e"]) assert.equal(readable(text), false, text)
  // (Codex r2 finding 2: the untranslated key with an invisible or blank prefix or suffix is still the key)
  for (const text of ["welcome.x\u200b", "\ufeffwelcome.x", "welcome.x\u3000", " welcome.x\u00ad "]) {
    assert.equal(readable(text, "welcome.x"), false, JSON.stringify(text))
  }
  assert.equal(readable("welcome.x", "other.key"), true)
  const ui = createTranslator({ en: {}, "pl-PL": {} }, { "test.privacy": "Kept 90 days" })
  // (Codex r3: a filler alone shows nothing, so it is no message at all; the critical text stays English)
  assert.equal(ui.load("pl-PL", { "test.privacy": "\u3164" }), false)
  ui.select("pl-PL")
  assert.equal(ui.critical("test.privacy", "Kept 90 days"), "Kept 90 days")
  for (const text of ["・・・", "test.privacy\u200b"]) {
    ui.load("pl-PL", { "test.privacy": text })
    assert.equal(ui.critical("test.privacy", "Kept 90 days"), "Kept 90 days", JSON.stringify(text))
  }
  ui.load("pl-PL", { "test.privacy": "Przechowywane 90 dni" })
  assert.equal(ui.critical("test.privacy", "Kept 90 days"), "Przechowywane 90 dni")
})

test("blank text and the untranslated key are two separate rules; symbol-only text is a translation, not a disclosure", () => {
  // (Codex r3 findings 2 and 3 on #1484 slice a) a list of blanks missed U+2800 (braille blank) after the key, and NBSP
  // passed Lua's %S and Vue's manifest check but not Vue's trim(). Now: blank = nothing that shows (spaces, controls,
  // invisible code points, fillers, U+2800); the untranslated key = the text's letters, digits and dots ARE the key's;
  // a critical text needs a letter or digit, an ordinary one only something visible ("%", "°", "→" are translations).
  const { visible, untranslated, readable, validLocaleList, localeRegistry, normalizeLocale } = i18nCore
  assert.equal(typeof visible, "function", "i18nCore exports visible")
  assert.equal(typeof untranslated, "function", "i18nCore exports untranslated")
  for (const text of ["", " ", "\u00a0", "\u2800", "\u3000", "\u200b\ufeff", "\u3164", "\t\n", "\u0001", "\u00a0\u2800 ",
    undefined, null, 3]) {
    assert.equal(visible(text), false, JSON.stringify(text))
  }
  for (const text of ["%", "°", "→", "—", "km/h", "a", " · "]) assert.equal(visible(text), true, text)
  for (const disguise of ["\u2800", "\u200b", "\u00a0", " ", "\u3000", "!", "\u0301", "\u2800\u2800"]) {
    for (const text of ["welcome.x" + disguise, disguise + "welcome.x"]) {
      assert.equal(untranslated(text, "welcome.x"), true, JSON.stringify(text))
      assert.equal(readable(text, "welcome.x"), false, JSON.stringify(text))
    }
  }
  for (const text of ["welcome.y", "Witaj", "welcomex", "welcome.x.y", ""]) {
    assert.equal(untranslated(text, "welcome.x"), false, text)
  }
  // an ordinary key accepts a symbol-only translation; a critical text (disclosure, consent, Send) does not
  const ui = createTranslator({ en: {}, "pl-PL": {} }, { "test.unit": "percent", "test.privacy": "Kept 90 days" })
  assert.equal(ui.load("pl-PL", { "test.unit": "%", "test.privacy": "%" }), true)
  ui.select("pl-PL")
  assert.equal(ui.t("test.unit"), "%", "a symbol-only translation is a translation")
  assert.equal(ui.critical("test.privacy", "Kept 90 days"), "Kept 90 days", "but not a disclosure")
  // a blank value is no message at all (English then), the key with a disguise is no disclosure
  ui.load("pl-PL", { "test.unit": "\u00a0", "test.privacy": "test.privacy\u2800" })
  assert.equal(ui.t("test.unit"), "percent")
  assert.equal(ui.critical("test.privacy", "Kept 90 days"), "Kept 90 days")
  for (const value of ["\u00a0", "\u2800", " \u3000"]) {
    assert.equal(createTranslator({ en: {} }).load("en", { "settings.language.label": value }), false,
      "a blank-only English catalog is no catalog: " + JSON.stringify(value))
  }
  // a locale list with a blank name is no list (Lua's registry() rejects it the same way)
  const english = { name: "English" }
  for (const name of [" ", "\u00a0", "\u2800", "\u3000", "\u200b"]) {
    assert.equal(validLocaleList({ en: english, "pl-PL": { name } }), false, JSON.stringify(name))
    assert.equal(Object.hasOwn(localeRegistry({ en: english, "pl-PL": { name } }), "pl-PL"), false, JSON.stringify(name))
  }
  assert.equal(validLocaleList({ en: english, "pl-PL": { name: "Polski" } }), true)
  // a language tag is trimmed of ASCII spaces only, as Lua's %s does
  assert.equal(normalizeLocale(" pl_PL\t"), "pl-pl")
  for (const tag of ["\u00a0pl-PL", "pl-PL\u3000", "\ufeffpl"]) assert.equal(normalizeLocale(tag), "", JSON.stringify(tag))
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

test("the quality gate requires every registered locale and runs the validator's and the readability tests", () => {
  // (Codex r1 P3 on #1484: the gate required only pl-PL; r2 P3: the validator's mutation tests were spawned from here
  // through "python3" and passed silently without it, so the gate runs them itself with its own Python, as it runs the
  // Lua/Vue readability agreement test, Codex r2 finding 1)
  const gate = readFileSync(new URL("../../tools/quality_gate.py", import.meta.url), "utf-8")
  assert.match(gate, /"tools\/check_locales\.py", "--require-all"/)
  const modules = /MODULES = \(([\s\S]*?)\n\)/.exec(gate)?.[1] ?? ""
  for (const name of ["test_check_locales_tool", "test_i18n_readable"]) assert.match(modules, new RegExp(`"${name}"`), name)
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
// Languages the game offers only through the community translations mod. No game-owned catalog of ours: a folder under
// /locales/translations/ is a language in the game's own list, for players without that mod too.
const communityLocales = { "uk-UA": "uk", "cs-CZ": "cs" }

test("all bundled game IDs resolve to their catalogs and have matching native metadata", () => {
  assert.deepEqual(Object.keys(manifest).sort(), Object.keys({ ...gameLocales, ...communityLocales }).sort())
  for (const tag of Object.keys(communityLocales)) assert.equal(manifest[tag].gameLocale, undefined, tag)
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

test("the community translation mod's game ids pick our catalogs exactly", async t => {
  for (const [game, tag] of Object.entries({
    uk: "uk-UA", cs: "cs-CZ", pl_com: "pl-PL", pl_PL: "pl-PL", ru_community: "ru-RU", ruru_com: "ru-RU", RU_RU: "ru-RU",
  })) assert.equal(gameCatalog(game, manifest), tag, game)
  assert.equal(gameCatalog("de_DE", manifest), "")
  assert.equal(gameCatalog("", manifest), "")
  const host = runtime(t, { fetchCatalog: locale => response(read(locale)) })
  const ui = await host.copy()
  for (const [game, tag] of [["ru_community", "ru-RU"], ["ruru_com", "ru-RU"], ["pl_com", "pl-PL"], ["uk", "uk-UA"], ["cs", "cs-CZ"]]) {
    await ui.setGameLocale(game)
    assert.equal(ui.localizationReport().active, tag, game)
  }
  await ui.setGameLocale("sv")
  assert.equal(ui.localizationReport().active, "en")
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

// The locale list (catalogs.json) is served here, not through fetchCatalog, and is not in `requested`.
// manifestFetch replaces its response.
function runtime(t, { fetchCatalog, bridge, manifestFetch } = {}) {
  const descriptor = new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/i18n.js", import.meta.url)
  const vue = "data:text/javascript,export const ref=x=>({value:x});export const computed=f=>({get value(){return f()}});export const watch=()=>()=>{}"
  const raw = readFileSync(descriptor, "utf-8")
  const serveManifest = manifestFetch ?? (() => response(manifest))
  const source = raw.replace('from "vue"', 'from "' + vue + '"')
    .replace(/import \{ useSettings \}[^\n]+/, 'const useSettings = () => ({values:{}})')
    .replace('"./i18nCore.js"', JSON.stringify(new URL("./i18nCore.js", descriptor).href))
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
    if (locale === "catalogs") return serveManifest(options)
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

test("the 2D map shows no English of its own: texts, tooltips, messages and credits come from the catalogs", async () => {
  const folder = new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/", import.meta.url)
  const vue = readFileSync(new URL("EarthMap.vue", folder), "utf8").replaceAll("\r\n", "\n")
  const script = vue.split("<script setup>")[1].split("</script>")[0]
  // (the cliff debug overlay, a developer's, stays in English)
  const template = vue.slice(0, vue.indexOf("<script setup>")).replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<template v-if="debugAvail">[\s\S]*?<\/template>/, "")
    .replace(/<div v-if="debugOn" class="debug-legend"[\s\S]*?\n    <\/div>/, "")
  assert.doesNotMatch(template, /Debug/)
  const tag = /<\/?[a-zA-Z](?:"[^"]*"|[^">])*>/g
  const found = []
  for (const text of template.split(tag)) {
    const plain = text.replace(/\{\{[\s\S]*?\}\}/g, "").replace(/&#?\w+;/g, "").trim()
    if (/\p{L}/u.test(plain)) found.push(plain)
  }
  const expressions = [...template.matchAll(/\{\{([\s\S]*?)\}\}/g)].map(m => m[1])
  for (const [element] of template.matchAll(tag)) {
    for (const [, bound, value] of element.matchAll(/\s(:?)(?:title|placeholder|aria-label)="([^"]*)"/g)) {
      if (bound) expressions.push(value)
      else if (/\p{L}/u.test(value)) found.push(value)
    }
    for (const [, value] of element.matchAll(/="(setGps\([^"]*)"/g)) expressions.push(value)      // (a destination's name)
  }
  for (const expression of expressions) {
    const rest = expression.replace(/\b(?:criticalText|areaButton)\(\s*(["'])[^"']*\1,\s*(["'])[^"']*\2/g, "(")
      .replace(/\bt\(\s*(["'])[a-zA-Z0-9.]+\1/g, "(").replace(/[!=]==\s*(["'])[^"']*\1/g, "")
    for (const [literal, , text] of rest.matchAll(/(["'`])([^"'`]*)\1/g)) {
      if (/\p{L}{2}/u.test(text) && text !== " km") found.push(literal)      // (one letter: a pad's button)
    }
  }
  assert.deepEqual(found, [], "English written into the template")
  assert.doesNotMatch(script, /`zoom \$|"Map "|`\((?:over|under) |"Not (?:possible|saved)"/, "English written into the script")

  const de = createTranslator(manifest, en)
  de.load("de-DE", read("de-DE"))
  de.select("de-DE")
  const mm = await import(new URL("mapmath.js", folder))
  assert.equal(mm.creditsFor([["EOX"]], "Elevation: X", [0, 0, 1, 1], de.t), "Kartenbilder: EOX; Elevation: X")
  assert.match(mm.layerCredits("map", true, de.t), /^Karte: Terrain Light and Overlay by EOX/)
  assert.match(mm.layerCredits("sat", true, de.t), /^Beschriftungen: Overlay by EOX/)
  assert.equal(mm.fmtRes(1.6, true, de.number), "1,6 m")
  // each error of mapstops.js has its translation (mapMessage)
  const st = await import(new URL("mapstops.js", folder))
  const mapMessage = new Function("t", "messageText", readFileSync(new URL("mapMessages.js", folder), "utf8")
    .replace(/^import .*$/gm, "").replace("export function", "function") + "\nreturn mapMessage")(de.t, value => value)
  const a = { lat: 40, lon: -75 }, b = { lat: 41, lon: -75 }
  const full = Array.from({ length: st.MAX_STOPS }, (_, i) => ({ lat: 10 + i, lon: 10 }))
  assert.deepEqual([st.addStop([], a, null), st.addStop([], {}, a), st.addStop(full, a, b), st.addStop([], a, a),
    st.checkDest([], {}), st.checkDest([a], a)].map(r => mapMessage(r.error)),
  [de.t("map.stops.setDestination"), de.t("map.stops.invalidPlace"), de.t("map.stops.maximum", { limit: st.MAX_STOPS }),
    de.t("map.stops.duplicate"), de.t("map.stops.invalidPlace"), de.t("map.stops.destinationOnStop", { stop: 1 })])
})

test("the in-game selector lists all 15 catalogs and can override automatic language detection", async t => {
  const host = runtime(t, { fetchCatalog: locale => response(read(locale)) })
  const ui = await host.copy()
  // (the locale list is read, not imported: Codex r2 finding 8 on #1484 slice a)
  await ui.readyLocalization()
  const offered = { ...gameLocales, ...communityLocales }
  assert.deepEqual(ui.languageOptions.value.map(option => option.value).sort(), Object.keys(offered).sort())
  for (const [tag, game] of Object.entries(offered)) {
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

test("an English catalog with no usable entry is read again, then the requested language against it", async t => {
  // (Codex r1 finding 4 on #1484 slice a) the reads were [en, pl-PL, pl-PL] with the label still "—"
  let recover = false
  const host = runtime(t, { fetchCatalog: locale => locale === "en" ? response(recover ? en : { error: "temporary" }) : response(pl) })
  const ui = await host.copy()
  await ui.setGameLocale("pl_PL")
  assert.equal(ui.t("settings.language.label"), "—")
  assert.deepEqual(host.requested, ["en"])
  recover = true
  host.advance()
  await ui.setGameLocale("pl_PL")
  assert.deepEqual(host.requested, ["en", "en", "pl-PL"])
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
})

test("a damaged locale list keeps the interface loading in English, then recovers the language", async t => {
  // (Codex r1 finding 5 on #1484 slice a) a catalogs.json truncated to "{" stopped i18n.js, the settings store and
  // every route page importing it before any fallback ran
  let recover = false
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    manifestFetch: () => recover ? response(manifest)
      : { ok: true, json: async () => { throw new SyntaxError("Expected property name or '}' in JSON") } },
  })
  const ui = await host.copy()
  await ui.setGameLocale("pl_PL")
  assert.deepEqual(ui.languageOptions.value.map(option => option.value), ["en"])
  assert.equal(ui.localizationReport().active, "en")
  assert.equal(ui.t("settings.language.label"), "Interface language")
  assert.match(ui.localizationReport().issues.join("\n"), /catalogs/)
  recover = true
  host.advance()
  await settle()
  await ui.setGameLocale("pl_PL")
  assert.deepEqual(ui.languageOptions.value.map(option => option.value).sort(), Object.keys(manifest).sort())
  assert.equal(ui.localizationReport().active, "pl-PL")
  assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  assert.deepEqual(host.requested, ["en", "pl-PL"])
})

test("no UI module imports a JSON file (BeamNG's loader parses it before any fallback can run)", () => {
  const folder = new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/", import.meta.url)
  for (const name of readdirSync(folder).filter(name => /\.(js|vue)$/.test(name))) {
    assert.doesNotMatch(readFileSync(new URL(name, folder), "utf8"), /^\s*import\b[^\n]*\.json["']/m, name)
  }
})

function settle() { return new Promise(resolve => setImmediate(resolve)) }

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

test("World saves a complete season date, with localized months and only valid days", async t => {
  const host = runtime(t)
  const ui = await host.copy()
  await ui.setGameLocale("pl_PL")
  const store = new Function("ref", "computed", "t", "monthNames", "window", withoutImports("earthSettingsStore.js") +
    "\nreturn { config, defaultSettings, categoryNamed, visibleItems, selectOption, valueOf }")
    (ref, computed, ui.t, ui.monthNames, window)
  store.config.value = { ...store.defaultSettings }
  const world = store.categoryNamed("World")
  const row = id => store.visibleItems(world).find(item => item.id === id)
  assert.equal(store.valueOf(row("seasonDate")), "real")
  assert.equal(row("seasonMonth"), undefined)
  assert.equal(row("seasonDay"), undefined)
  store.selectOption(row("seasonDate"), "manual")
  assert.match(store.config.value.seasonDate, /^\d\d-\d\d$/)
  assert.equal(store.valueOf(row("seasonDate")), "manual")
  assert.equal(row("seasonMonth").options[0].label, "styczeń")
  await ui.setGameLocale("en-US")
  assert.equal(row("seasonMonth").options[0].label, "January")
  store.selectOption(row("seasonMonth"), "01")
  store.selectOption(row("seasonDay"), "31")
  assert.equal(store.config.value.seasonDate, "01-31")
  store.selectOption(row("seasonMonth"), "02")
  assert.equal(row("seasonDay").options.length, 29)
  assert.equal(store.valueOf(row("seasonDay")), "29")
  assert.match(host.writes.at(-1), /uiSet\("seasonDate", "02-29"\)/)
  store.selectOption(row("seasonDate"), "real")
  assert.equal(row("seasonMonth"), undefined)
  assert.match(host.writes.at(-1), /uiSet\("seasonDate", "real"\)/)
  assert.equal(store.config.value.skyMode, "real")
})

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
  // (the add-on install / removal confirmations return with the add-on offer slice, PR #1484 slice b)
  const cache = new Function(...values, "window", withoutImports("earthSettingsStore.js") +
    "\nreturn { cacheCopy, cacheConfirm, askClearCache, confirmClearCache, cancelClearCache }")
    (...runtime, { bngApi: { engineLua } })
  return { cache }
}

for (const [label, failure] of [
  ["404", () => ({ ok: false, status: 404 })],
  ["503", () => ({ ok: false, status: 503 })],
  ["invalid JSON", () => ({ ok: true, json: async () => { throw new SyntaxError("invalid JSON") } })],
  ["empty", () => response({})],
  ["timeout", () => new Promise(() => {})],
  ["missing keys", () => response({ "common.cancel": "Cancel" })],
  ["wrong placeholder", () => response({ "settings.clear": "Clear {unknown}" })],
]) {
  test("cache confirmation requires rendered copy when English returns " + label, async t => {
    let recover = false
    const host = runtime(t, { fetchCatalog: locale => locale === "en" ? (recover ? response(en) : failure()) : response(pl) })
    const ui = await host.copy()
    await ui.setGameLocale("pl-PL")
    const calls = []
    const { cache } = confirmationStores(ui, (script, cb) => {
      calls.push(script)
      if (script.includes("uiCacheClear")) cb({ ok: true })
    })
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    cache.askClearCache()
    cache.confirmClearCache(dialog({ warning: "—", accept: "Clear", cancel: "Cancel" }))
    cache.confirmClearCache(dialog(cache.cacheCopy.value, false))
    assert.ok(!calls.some(script => /uiCacheClear/.test(script)))
    cache.cancelClearCache()
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    assert.ok(!calls.some(script => /uiCacheClear/.test(script)))
    cache.askClearCache()
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    cache.confirmClearCache(dialog(cache.cacheCopy.value))
    assert.equal(calls.filter(script => script.includes("uiCacheClear")).length, 1)
    if (!["missing keys", "wrong placeholder"].includes(label)) {
      recover = true
      host.advance()
      await settle()
      assert.equal(cache.cacheCopy.value.accept, pl["settings.clear"])
    }
  })
}

test("statistics switches keep an English name and disclosure, and cannot turn on without readable ones", () => {
  // (Codex r1 P2-1 on #1484 slice a) an incomplete English catalog showed "—" for both and the switch still sent
  // uiSet("telemetry", true)
  const ids = ["telemetry", "telemetryPerf", "telemetryNet"]
  const incomplete = { ...en }
  for (const id of ids) {
    delete incomplete[`settings.item.${id}.name`]
    delete incomplete[`settings.item.${id}.desc`]
  }
  const ui = createTranslator(manifest, incomplete)
  ui.load("pl-PL", pl)
  ui.select("pl-PL")
  const calls = []
  const build = criticalText => new Function("ref", "computed", "t", "criticalText", "confirmationShown", "consentNeeded",
    "readable", "window", withoutImports("earthSettingsStore.js") +
    "\nreturn { config, settingText, onSwitchChange, switchLocked, categoryNamed }")
    (ref, computed, ui.t, criticalText, () => false, () => false, i18nCore.readable,
     { bngApi: { engineLua: script => calls.push(script) } })
  const sets = value => calls.filter(script => script.includes(`uiSet("telemetry", ${value})`)).length
  const store = build(ui.critical)
  const items = store.categoryNamed("Interface").items
  const telemetry = items.find(item => item.id === "telemetry")
  for (const id of ids) {
    const item = items.find(entry => entry.id === id)
    assert.equal(store.settingText(item.name), en[item.name], item.name)
    assert.equal(store.settingText(item.desc), en[item.desc], item.desc)
  }
  store.config.value.telemetry = false
  assert.equal(store.switchLocked(telemetry), false)
  store.onSwitchChange(telemetry, true)
  assert.equal(sets(true), 1, "with the English disclosure shown the switch works")

  const blank = build(() => "")
  blank.config.value.telemetry = false
  assert.equal(blank.switchLocked(telemetry), true)
  blank.onSwitchChange(telemetry, true)
  assert.equal(blank.config.value.telemetry, false)
  assert.equal(sets(true), 1, "no readable name or disclosure: the switch stays off")
  blank.config.value.telemetry = true
  assert.equal(blank.switchLocked(telemetry), false, "a switch that is on can always be turned off")
  blank.onSwitchChange(telemetry, false)
  assert.equal(sets(false), 1)

  const full = createTranslator(manifest, en)
  full.load("pl-PL", pl)
  full.select("pl-PL")
  assert.equal(build(full.critical).settingText("settings.item.telemetry.desc"), pl["settings.item.telemetry.desc"],
    "a readable translation is kept")
})

test("add-ons: the notice names the file and the approved offer goes with the install (PR #1484)", () => {
  const page = uiSource("EarthAddons.vue"), keys = Object.keys(en).filter(key => key.startsWith("addons."))
  assert.ok(keys.every(key => (page + uiSource("earthAddonsStore.js")).includes(key)), "no unused text")
  const ui = createTranslator(manifest, en)
  ui.load("pl-PL", pl)
  ui.select("pl-PL")
  const build = critical => {
    const calls = []
    const store = new Function("ref", "computed", "t", "criticalText", "confirmationShown", "date", "notice", "number",
      "engineLua", "openLink", "setTimeout", withoutImports("earthAddonsStore.js") +
      "\nreturn { consentFor, install, confirmInstall, cancelConsent, installCopy, actionText, stateLine }")
      (ref, computed, ui.t, critical, (root, copy) => root === "shown" && Object.values(copy).every(text => text.trim()),
       ui.date, ui.t, ui.number, script => calls.push(script), () => {}, () => {})
    return { store, installs: () => calls.filter(script => script.includes("uiAddonInstall")) }
  }
  const card = { id: "truck", name: "Truck", author: "Merick", repo: "m/truck", kind: "beamng-mod", latest: "build-2",
    assetName: "truck.zip", offer: "aa11", oldFiles: {}, reviewed: false, consented: false }

  let { store, installs } = build(ui.critical)
  const copy = store.installCopy(card)
  for (const part of ["build-2", "truck.zip", "Merick", "github.com/m/truck"]) assert.ok(copy.warning.includes(part), part)
  assert.equal(copy.accept, pl["addons.iAgreeInstall"])
  store.install(card)
  assert.equal(store.consentFor.value, "truck")
  store.confirmInstall(card, "hidden")
  assert.equal(installs().length, 0, "nothing is agreed to before the notice is on the screen")
  store.confirmInstall({ ...card, offer: "cc33" }, "shown")
  assert.match(installs()[0], /uiAddonInstall\("truck", true, "aa11"\)/, "the offer the notice was opened with")
  store.install({ ...card, consented: true, offer: "cc33" })
  assert.match(installs()[1], /uiAddonInstall\("truck", false, "cc33"\)/, "agreed before: the offer on show")

  ;({ store, installs } = build((key, fallback) => key === "addons.beamNGEarthHasNotReviewed" ? "" : fallback))
  store.install(card)
  assert.equal(store.installCopy(card).warning, "", "a part of the notice is missing: no notice")
  store.confirmInstall(card, "shown")
  assert.equal(installs().length, 0)

  const lua = readFileSync(new URL("../beamng_earth/lua/ge/extensions/beamngEarth/addons.lua", import.meta.url), "utf8")
  const server = readFileSync(new URL("../../server/addons.py", import.meta.url), "utf8")
  const changed = en["addons.offerChanged"]
  assert.ok(lua.includes(changed) && server.includes(changed), "one text in the server, Lua and the page")
  assert.equal(store.actionText(changed), changed)
  assert.equal(build(ui.critical).store.actionText(changed), pl["addons.offerChanged"])

  const runner = readFileSync(new URL("../../server/addonrun.py", import.meta.url), "utf8")
  for (const [key, source] of [["addons.removalChanged", server], ["addons.notRemoved", runner]]) {
    assert.ok(lua.includes(en[key]) && source.includes(en[key]), key)
    assert.equal(build(ui.critical).store.actionText(en[key]), pl[key])
  }
})

test("add-ons: Remove names the install on show when it was pressed (PR #1484)", () => {
  const calls = []
  const store = new Function("ref", "computed", "t", "criticalText", "confirmationShown", "date", "notice", "number",
    "engineLua", "openLink", "setTimeout", withoutImports("earthAddonsStore.js") +
    "\nreturn { removeFor, askRemove, confirmRemove, cancelRemove }")
    (ref, computed, x => x, x => x, () => true, x => x, x => x, x => x, script => calls.push(script), () => {}, () => {})
  const card = { id: "truck", removal: "aa11" }
  store.confirmRemove(card)
  store.askRemove(card)
  store.cancelRemove()
  store.confirmRemove(card)
  store.askRemove(card)
  store.confirmRemove({ id: "other", removal: "aa11" })
  assert.equal(calls.length, 0, "nothing without its question")
  store.askRemove(card)
  store.confirmRemove({ ...card, removal: "bb22" })
  assert.match(calls[0], /uiAddonManage\("truck", "uninstall", "aa11"\)/)
  store.askRemove({ id: "truck" })
  store.confirmRemove({ id: "truck" })
  assert.match(calls[1], /uiAddonManage\("truck", "uninstall"\)/, "an older server's card names none")
  assert.equal(store.removeFor.value, "")
})

test("a temporarily unavailable selected language recovers without changing the preference again", async t => {
  let recover = false
  const host = runtime(t, { fetchCatalog: locale => locale === "en" ? response(en) :
    (recover ? response(pl) : { ok: false, status: 503 }) })
  const ui = await host.copy()
  await ui.readyLocalization()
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

test("welcome: a catalog consent text with no letter or digit is replaced by the built-in English one", () => {
  // (Codex r1 P2-2 on #1484) a punctuation-only telemetry summary must not pass as the disclosure the player agrees to;
  // (Codex r1 P2-3 on slice a) nor an invisible one: U+3164 (Hangul Filler) is a \p{L} letter that shows nothing
  // (Codex r2 finding 2) nor the untranslated key with a zero-width space after it
  const raw = readFileSync(new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthWelcome.vue", import.meta.url), "utf-8")
  const script = raw.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, "")
  const run = new Function("t", "ref", "reactive", "computed", "onMounted", "onUnmounted", "nextTick",
                           "watchPostEffect", "setInterval", "clearInterval", "confirmationShown", "window", "Date",
                           "readable", `${script}\nreturn { get copy() { return consentCopy.value } }`)
  // (Codex r3 finding 2) nor the key with U+2800 (braille blank) after it
  const garbage = { "welcome.beamNGEarthCanSendSmall": "welcome.beamNGEarthCanSendSmall\u2800", "welcome.anonymousStatistics": "—?—",
    "welcome.everythingWeCollectAndWhy": " ... !!! ", "welcome.performanceData": "\u200b\u3164\u00ad",
    "welcome.usageStatistics": "Statystyki 2" }
  const view = run(key => garbage[key] ?? "—", value => ({ value }), value => value,
                   fn => ({ get value() { return fn() } }), () => {}, () => {}, fn => fn(), () => () => {},
                   () => 1, () => {}, () => false, {}, { now: () => 0 }, i18nCore.readable)
  assert.match(view.copy.summary, /Choose whether and what to send/)
  assert.equal(view.copy.heading, "Anonymous statistics")
  assert.equal(view.copy.policy, "Everything we collect and why")
  assert.equal(view.copy.performance, "Performance data")
  assert.equal(view.copy.usage, "Statystyki 2", "a readable translation is kept")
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
                           "readable", `${script}
return { rootEl, privacy, escape: ${escape}, drive: ${drive}, map: ${map},
    get copy() { return consentCopy.value }, get ready() { return disclosureReady.value } }`)
  function mountWelcome() {
    let mount, unmount, postRender, tick, keydown
    const win = { bngApi: window.bngApi, addEventListener: (_, fn) => { keydown = fn },
      removeEventListener: () => { keydown = null } }
    const view = run(ui.t, ref, value => value, computed, fn => { mount = fn }, fn => { unmount = fn },
                     fn => fn(), fn => { postRender = fn; return () => { postRender = null } },
                     fn => { tick = fn; return 1 }, () => { tick = null }, ui.confirmationShown, win, { now: () => now },
                     ui.readable)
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
  await ui.readyLocalization()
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
  await first.readyLocalization()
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

test("a preference Lua saves after the 3 s deadline is applied, unless a newer choice replaced it", async t => {
  // (Codex r1 finding 6 on #1484 slice a) a backgrounded game delivered the reply late: Lua had pl-PL, Vue kept en
  const saves = []
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    bridge: (command, callback) => { if (command.includes("uiSetLanguage")) saves.push(callback) },
  })
  const ui = await host.copy()
  await ui.setGameLocale("en_US")
  const choice = ui.chooseLanguage("pl-PL")
  await settle()
  host.advance()
  host.advance()
  await choice
  assert.equal(ui.preference.value, "auto")
  assert.equal(ui.localizationReport().active, "en")
  saves[0](true)
  await settle()
  await settle()
  assert.equal(ui.preference.value, "pl-PL")
  assert.equal(ui.localizationReport().active, "pl-PL")
  // a late reply for a choice the player has since replaced changes nothing
  const superseded = ui.chooseLanguage("de-DE")
  await settle()
  host.advance()
  host.advance()
  await superseded
  const newer = ui.chooseLanguage("en")
  await settle()
  saves[2](true)
  await newer
  saves[1](true)
  await settle()
  await settle()
  assert.equal(ui.preference.value, "en")
  assert.equal(ui.localizationReport().active, "en")
  assert.equal(saves.length, 3)
})

test("a locale list Lua would reject is no list: English only, the saved choice kept, read again", async t => {
  // (Codex r2 finding 4 on #1484 slice a) Vue checked only that "en" was there: {en: false, "pl-PL": {...}} listed
  // Polish, dropped the saved German choice and was never read again; Lua's registry() rejects the whole list
  const { validLocaleList } = i18nCore
  assert.equal(typeof validLocaleList, "function", "i18nCore exports validLocaleList")
  assert.equal(validLocaleList(manifest), true)
  const english = { name: "English" }
  for (const bad of [null, [], "x", {}, { en: false }, { en: english, "pl-PL": null }, { en: english, "pl-PL": ["x"] },
    { en: english, "pl-PL": { name: " \t" } }, { en: english, "pl-PL": { name: 3 } }, { en: english, "../x": english },
    { en: english, "pl-PL": english, "PL-pl": english }, { en: english, pl_PL: english }, { en: { name: "" } }]) {
    assert.equal(validLocaleList(bad), false, JSON.stringify(bad))
  }
  let recover = false
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    manifestFetch: () => response(recover ? manifest : { en: false, "pl-PL": { name: "Polish" } }),
    bridge: (command, callback) => callback(command.includes("uiLanguagePreference") ? "de-DE" : true),
  })
  const ui = await host.copy()
  host.start(ui)
  await settle()
  await settle()
  assert.deepEqual(ui.languageOptions.value.map(option => option.value), ["en"])
  assert.equal(ui.preference.value, "de-DE")
  assert.equal(ui.localizationReport().active, "en")
  assert.match(ui.localizationReport().issues.join("\n"), /invalid locale list/)
  recover = true
  host.advance()
  await settle()
  await settle()
  await settle()
  assert.equal(ui.preference.value, "de-DE")
  assert.equal(ui.localizationReport().active, "de-DE")
})

test("a saved choice the recovered locale list lacks becomes automatic and follows the game's language", async t => {
  // (Codex r2 finding 5 on #1484 slice a) applyLocale took "it-IT" before the list was read; the list then made the
  // choice automatic, but the selection still used "it-IT" (English) and stopped retrying. Lua selects Polish.
  // (no setGameLocale after the recovery: it would apply again and hide the stale tag)
  let recover = false
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    manifestFetch: () => recover ? response(manifest)
      : { ok: true, json: async () => { throw new SyntaxError("Unexpected end of JSON input") } },
    bridge: (command, callback) => callback(command.includes("uiLanguagePreference") ? "it-IT" : true),
  })
  const ui = await host.copy()
  host.start(ui)
  await settle()
  await ui.setGameLocale("pl_PL")
  await settle()
  assert.equal(ui.preference.value, "it-IT")
  assert.equal(ui.localizationReport().active, "en")
  recover = true
  host.advance()
  await settle()
  await settle()
  await settle()
  assert.equal(ui.preference.value, "auto")
  assert.equal(ui.localizationReport().active, "pl-PL")
})

test("a failed newer save does not hide an earlier save Lua confirms late: Vue follows Lua's last saved choice", async t => {
  // (Codex r2 finding 6 on #1484 slice a) Polish saved but confirmed after the deadline, then German failed: the late
  // Polish success was dropped because a newer write had started, and Vue stayed English while Lua had Polish
  const saves = []
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    bridge: (command, callback) => { if (command.includes("uiSetLanguage")) saves.push(callback) },
  })
  const ui = await host.copy()
  await ui.setGameLocale("en_US")
  const polish = ui.chooseLanguage("pl-PL")
  await settle()
  host.advance()
  host.advance()
  await polish
  const german = ui.chooseLanguage("de-DE")
  await settle()
  saves[1](false)
  await german
  assert.equal(ui.localizationReport().active, "en")
  saves[0](true)
  await settle()
  await settle()
  assert.equal(ui.preference.value, "pl-PL")
  assert.equal(ui.localizationReport().active, "pl-PL")
})

test("after a failed or timed-out save Vue asks Lua for its saved choice; only the latest answer counts", async t => {
  // (Codex r2 finding 6 on #1484 slice a) the Polish confirmation never arrives, German fails: Lua's own answer to
  // uiLanguagePreference() is what it saved. An answer asked before a newer choice changes nothing.
  const saves = []
  const asked = []
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    bridge: (command, callback) => {
      if (command.includes("uiSetLanguage")) saves.push(callback)
      else if (command.includes("uiLanguagePreference")) asked.push(callback)
    },
  })
  const ui = await host.copy()
  await ui.setGameLocale("en_US")
  const polish = ui.chooseLanguage("pl-PL")
  await settle()
  host.advance()
  host.advance()
  await polish
  assert.equal(asked.length, 1, "a timed-out save asks Lua")
  const german = ui.chooseLanguage("de-DE")
  await settle()
  saves[1](false)
  await german
  assert.equal(asked.length, 2, "a failed save asks Lua")
  asked[0]("en")
  await settle()
  assert.equal(ui.preference.value, "auto", "an answer asked before the newer choice is stale")
  asked[1]("pl-PL")
  await settle()
  await settle()
  assert.equal(ui.preference.value, "pl-PL")
  assert.equal(ui.localizationReport().active, "pl-PL")
})

// (Codex r3 finding 1 on #1484 slice a) Polish and German both time out; Lua's reconcile answer for the latest write
// is authoritative and supersedes any older confirmation, whichever arrives first.
async function twoTimedOutSaves(t) {
  const saves = []
  const asked = []
  const host = runtime(t, {
    fetchCatalog: locale => response(read(locale)),
    bridge: (command, callback) => {
      if (command.includes("uiSetLanguage")) saves.push(callback)
      else if (command.includes("uiLanguagePreference")) asked.push(callback)
    },
  })
  const ui = await host.copy()
  await ui.setGameLocale("en_US")
  const polish = ui.chooseLanguage("pl-PL")
  await settle()
  host.advance()
  host.advance()
  await polish
  const german = ui.chooseLanguage("de-DE")
  await settle()
  host.advance()
  host.advance()
  await german
  assert.equal(asked.length, 2, "both timed-out saves ask Lua")
  return { ui, saves, asked }
}

test("a late older confirmation after Lua's reconcile answer for the newer write changes nothing", async t => {
  const { ui, saves, asked } = await twoTimedOutSaves(t)
  asked[1]("de-DE")
  await settle()
  await settle()
  assert.equal(ui.localizationReport().active, "de-DE")
  saves[0](true)
  await settle()
  await settle()
  assert.equal(ui.preference.value, "de-DE", "the Polish confirmation is older than Lua's answer")
  assert.equal(ui.localizationReport().active, "de-DE")
})

test("Lua's reconcile answer for the newer write applies after an older late confirmation", async t => {
  const { ui, saves, asked } = await twoTimedOutSaves(t)
  saves[0](true)
  await settle()
  await settle()
  assert.equal(ui.localizationReport().active, "pl-PL")
  asked[1]("de-DE")
  await settle()
  await settle()
  assert.equal(ui.preference.value, "de-DE", "Lua's answer for the latest write supersedes the older confirmation")
  assert.equal(ui.localizationReport().active, "de-DE")
})

test("a locale list naming a language with a blank name is read again and the saved choice is kept", async t => {
  // (Codex r3 finding 3 on #1484 slice a) {"pl-PL": {name: "\u00a0"}}: Vue's list check passed it, the registry dropped
  // Polish through trim() and the saved Polish choice became automatic for good; Lua kept Polish. Both reject the list.
  for (const name of ["\u00a0", "\u2800", " "]) await t.test(JSON.stringify(name), async t => {
    let recover = false
    const host = runtime(t, {
      fetchCatalog: locale => response(read(locale)),
      manifestFetch: () => response(recover ? manifest : { ...manifest, "pl-PL": { name } }),
      bridge: (command, callback) => callback(command.includes("uiLanguagePreference") ? "pl-PL" : true),
    })
    const ui = await host.copy()
    host.start(ui)
    await settle()
    await settle()
    assert.deepEqual(ui.languageOptions.value.map(option => option.value), ["en"], JSON.stringify(name))
    assert.equal(ui.preference.value, "pl-PL", JSON.stringify(name))
    assert.equal(ui.localizationReport().active, "en")
    recover = true
    host.advance()
    await settle()
    await settle()
    await settle()
    assert.equal(ui.preference.value, "pl-PL", JSON.stringify(name))
    assert.equal(ui.localizationReport().active, "pl-PL", JSON.stringify(name))
  })
})

test("an English catalog whose only text is blank is read again, then the requested language against it", async t => {
  // (Codex r3 finding 3 on #1484 slice a) {"settings.language.label": "\u00a0"}: Lua's %S accepted it and kept it
  for (const value of ["\u00a0", "\u2800"]) await t.test(JSON.stringify(value), async t => {
    let recover = false
    const host = runtime(t, { fetchCatalog: locale => locale === "en"
      ? response(recover ? en : { "settings.language.label": value }) : response(pl) })
    const ui = await host.copy()
    await ui.setGameLocale("pl_PL")
    assert.equal(ui.t("settings.language.label"), "—", JSON.stringify(value))
    assert.deepEqual(host.requested, ["en"])
    recover = true
    host.advance()
    await ui.setGameLocale("pl_PL")
    assert.deepEqual(host.requested, ["en", "en", "pl-PL"])
    assert.equal(ui.t("settings.language.label"), "Język interfejsu")
  })
})
