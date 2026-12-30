import { READABLE, BLANK } from "./i18nReadable.js"
const owns = (object, key) => Object.prototype.hasOwnProperty.call(object, key)
const placeholder = /\{([a-zA-Z][a-zA-Z0-9_]*)\}/g
const categories = ["zero", "one", "two", "few", "many", "other"]
// The catalogs' key form (tools/check_locales.py KEY): "area.name", dotted, ASCII
const messageKey = /^[a-z][a-zA-Z0-9]*(?:\.[a-zA-Z0-9]+)+$/

// (trimmed of ASCII spaces only, as Lua's normalize() with %s: trim() would also drop NBSP and U+3000)
const asciiSpaces = /^[ \t\n\v\f\r]+|[ \t\n\v\f\r]+$/g
export function normalizeLocale(tag) {
  if (typeof tag !== "string") return ""
  const trimmed = tag.replace(asciiSpaces, "")
  if (!/^[a-z]{2,3}(?:[-_][a-z0-9]{2,8})*$/i.test(trimmed)) return ""
  return trimmed.replace(/_/g, "-").toLowerCase()
}

// The locale list as Lua's registry() accepts it (i18n.lua): an object with English in it whose every entry has a
// well-formed, lower-case-unique tag and a visible name. Anything else is no list at all (read again),
// not a partial one, so both runtimes offer the same languages.
export function validLocaleList(input) {
  if (!input || typeof input !== "object" || Array.isArray(input) || !owns(input, "en")) return false
  const seen = new Set()
  for (const [tag, meta] of Object.entries(input)) {
    const normalized = normalizeLocale(tag)
    if (!normalized || normalized !== tag.toLowerCase() || seen.has(normalized)) return false
    if (!meta || typeof meta !== "object" || Array.isArray(meta) || !visible(meta.name)) return false
    seen.add(normalized)
  }
  return true
}

export function localeRegistry(input) {
  const manifest = { en: { name: "English", direction: "ltr" } }
  const seen = new Set()
  for (const [tag, meta] of Object.entries(input ?? {})) {
    const normalized = normalizeLocale(tag)
    if (!normalized || normalized !== tag.toLowerCase() || seen.has(normalized)
      || (normalized === "en" && tag !== "en")
      || !visible(meta?.name)) continue
    seen.add(normalized)
    manifest[tag] = {
      name: meta.name,
      direction: meta.direction === "rtl" ? "rtl" : "ltr",
      aliases: Array.isArray(meta.aliases) ? meta.aliases.filter(normalizeLocale) : [],
      gameLocales: Array.isArray(meta.gameLocales) ? meta.gameLocales.filter(g => typeof g === "string" && g.trim()) : [],
    }
  }
  return manifest
}

// The catalog for the game's own language id, matched exactly (case aside) against each catalog's gameLocales: the
// game's folder names under /locales/translations/, which need not be language tags (the community translation mod's
// "ru_community", "ruru_com", "pl_com"). "" when none claims it (then localeChain matches the tag itself).
export function gameCatalog(tag, manifest) {
  if (typeof tag !== "string" || !tag.trim()) return ""
  const wanted = tag.trim().toLowerCase()
  for (const [locale, meta] of Object.entries(manifest ?? {})) {
    if ((meta?.gameLocales ?? []).some(g => g.toLowerCase() === wanted)) return locale
  }
  return ""
}

export function localeChain(tag, manifest) {
  const index = new Map()
  for (const [locale, meta] of Object.entries(manifest)) index.set(normalizeLocale(locale), locale)
  for (const [locale, meta] of Object.entries(manifest)) {
    for (const alias of meta.aliases ?? []) {
      const normalized = normalizeLocale(alias)
      if (normalized && !index.has(normalized)) index.set(normalized, locale)
    }
  }

  const chain = new Set()
  const parts = normalizeLocale(tag).split("-")
  while (parts.length) {
    const part = parts.join("-")
    const locale = index.get(part)
    // A default alias can select a language, but cannot supply another
    // region's missing text. Only a registered parent can do that.
    if (locale && (!chain.size || normalizeLocale(locale) === part)) chain.add(locale)
    parts.pop()
  }
  chain.add("en")
  return [...chain]
}

function parameters(text) {
  return [...new Set(Array.from(text.matchAll(placeholder), match => match[1]))].sort().join(",")
}

function validText(text) {
  return visible(text) && !/[{}]/.test(text.replace(placeholder, ""))
}

export function validMessage(value, source = value) {
  if (typeof source === "string") return validText(source) && validText(value) && parameters(value) === parameters(source)
  if (!value || typeof value !== "object" || Array.isArray(value) || !validText(value.other) || !validText(source?.other)) return false
  const expected = parameters(source.other)
  return expected.split(",").includes("count") && Object.entries(value).every(([form, text]) =>
    categories.includes(form) && validText(text) && parameters(text) === expected)
}

// The catalog text rules, shared with Lua (i18n.lua visible / untranslated / readable): both read the tables
// tools/gen_i18n_readable.mjs generates from Unicode data, and server/tests/test_i18n_readable.py checks they agree on every
// code point. Two separate questions:
// - visible: something shows (blank = spaces incl. NBSP and U+3000, controls, invisible code points, the Hangul fillers,
//   U+2800). Every message and language name needs it; an ordinary message may be only symbols ("%", "°", "→").
// - untranslated: the text's letters, digits and dots are the key's. A whitelist: nothing else (an invisible or symbol
//   code point) can disguise the key.
// readable = a letter or digit that shows and not the untranslated key: what a critical text (a disclosure, consent copy,
// a Send button) needs.
const ranges = pairs => {
  const out = []
  for (let i = 0; i < pairs.length; i += 2) out.push(`\\u{${pairs[i].toString(16)}}-\\u{${pairs[i + 1].toString(16)}}`)
  return out.join("")
}
const letter = new RegExp(`[${ranges(READABLE)}]`, "u")
const shows = new RegExp(`[^${ranges(BLANK)}]`, "u")
const notKeyPart = new RegExp(`[^${ranges(READABLE)}.]`, "gu")
export function visible(text) {
  return typeof text === "string" && shows.test(text)
}
export function untranslated(text, key) {
  return typeof text === "string" && typeof key === "string" && text.replace(notKeyPart, "") === key.replace(notKeyPart, "")
}
export function readable(text, key) {
  return typeof text === "string" && letter.test(text) && !untranslated(text, key)
}

export function renderCritical(template, params) {
  if (!validText(template) || !readable(template)) return ""
  let complete = true
  const text = template.replace(placeholder, (_, name) => {
    const value = params && owns(params, name) ? params[name] : undefined
    if (readable(value, name) || Number.isFinite(value)) return String(value)
    complete = false
    return ""
  })
  return complete ? text : ""
}

export function createTranslator(manifest, english) {
  const messages = new Map()
  let base = {}
  const issues = new Set()
  const fallbackKeys = new Set()
  const numbers = new Map()
  const plurals = new Map()
  const dates = new Map()
  let chain = ["en"]
  let debug = false

  function issue(message) {
    if (issues.has(message)) return
    issues.add(message)
    if (debug) console.warn("BeamNG.Earth i18n", message)
  }

  function load(locale, entries) {
    const valid = Object.create(null)
    if (!entries || typeof entries !== "object" || Array.isArray(entries)) {
      issue("Invalid catalog: " + locale)
    } else {
      for (const [key, message] of Object.entries(entries)) {
        // (English has no catalog to be checked against: its keys must have the catalogs' form, so a host's
        // {error: "temporary"} is no English catalog and is read again)
        if (!messageKey.test(key)) {
          issue("Invalid message key: " + locale + "/" + key)
        } else if (locale !== "en" && (!owns(base, key) || !validMessage(message, base[key]))) {
          issue("Invalid or unknown message: " + locale + "/" + key)
        } else if (validMessage(message)) {
          valid[key] = message
        } else {
          issue("Invalid message: " + locale + "/" + key)
        }
      }
    }
    if (locale === "en") base = valid
    messages.set(locale, valid)
    // (a catalog with no usable message is a failed load, so i18n.js reads it again after its cooldown)
    return entries !== null && typeof entries === "object" && !Array.isArray(entries)
      && Object.keys(valid).length > 0
  }

  function select(tag) {
    const next = localeChain(tag, manifest)
    if (next.join() !== chain.join()) fallbackKeys.clear()
    chain = next
  }

  function number(value, digits, locale = chain[0]) {
    if (typeof value !== "number" || !Number.isFinite(value)) return ""
    const precision = Number.isInteger(digits) && digits >= 0 && digits <= 20 ? digits : undefined
    const key = locale + "/" + (precision ?? "")
    if (!numbers.has(key)) {
      const options = precision !== undefined
        ? { minimumFractionDigits: precision, maximumFractionDigits: precision }
        : undefined
      try { numbers.set(key, new Intl.NumberFormat(locale, options)) }
      catch { numbers.set(key, null) }
    }
    return numbers.get(key)?.format(value) ?? String(value)
  }

  function date(value) {
    if ((typeof value !== "string" && typeof value !== "number" && !(value instanceof Date)) || value === "") return ""
    const timestamp = new Date(value)
    if (!Number.isFinite(timestamp.getTime())) return ""
    const locale = chain[0]
    if (!dates.has(locale)) {
      try { dates.set(locale, new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" })) }
      catch { dates.set(locale, null) }
    }
    return dates.get(locale)?.format(timestamp) ?? timestamp.toISOString().slice(0, 10)
  }

  function plural(locale, count) {
    if (!plurals.has(locale)) {
      try { plurals.set(locale, new Intl.PluralRules(locale)) }
      catch { plurals.set(locale, null) }
    }
    return plurals.get(locale)?.select(count) ?? (count === 1 ? "one" : "other")
  }

  function t(key, params) {
    if (typeof key !== "string") {
      issue("Invalid translation key")
      return "—"
    }
    for (const locale of chain) {
      const message = messages.get(locale)?.[key]
      if (message === undefined) continue
      if (locale !== chain[0] && debug) fallbackKeys.add(key)
      let template = message
      if (typeof message !== "string") {
        const count = params?.count
        if (typeof count !== "number" || !Number.isFinite(count)) issue("Invalid count: " + key)
        const form = typeof count === "number" && Number.isFinite(count) ? plural(locale, count) : "other"
        template = owns(message, form) ? message[form] : message.other
      }
      if (!template.includes("{")) return template
      return template.replace(placeholder, (_, name) => {
        const value = params && owns(params, name) ? params[name] : undefined
        if (typeof value === "string") return value
        if (typeof value === "number" && Number.isFinite(value)) return number(value, undefined, locale)
        issue("Missing or invalid parameter: " + key + "/" + name)
        return "—"
      })
    }
    issue("Missing English message: " + key)
    return "—"
  }

  // A critical message is checked against the built-in template, even if the
  // English catalog is itself incomplete or declares the wrong placeholders.
  function critical(key, fallback, params) {
    for (const tag of chain) {
      const template = messages.get(tag)?.[key]
      if (typeof template !== "string" || !validMessage(template, fallback) || !readable(template.replace(placeholder, ""), key)) continue
      return renderCritical(template, params)
    }
    return renderCritical(fallback, params)
  }

  function report() {
    const keys = Object.keys(messages.get("en") || {})
    const active = messages.get(chain[0]) || {}
    const missing = keys.filter(key => !owns(active, key))
    return { active: chain[0], coverage: keys.length ? (keys.length - missing.length) / keys.length : 0,
      missing, fallbacks: [...fallbackKeys].sort(), issues: [...issues].sort() }
  }

  if (english !== undefined) load("en", english)
  // (i18n.js reads the locale list after the translator exists; the next select() uses it)
  function useManifest(next) { manifest = next }

  return { t, critical, load, select, useManifest, number, date, report, issue, active: () => chain[0],
    enableDiagnostics() { debug = true } }
}
