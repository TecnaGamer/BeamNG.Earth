// node --test mod/tests/test_map3d_screen.mjs — the 3D map's screen (EarthMap3d.vue): its bottom boxes in columns, the
// view's height in the game's length unit.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import * as labels from '../beamng_earth/ui/ui-vue/mods/beamngEarth/map3dLabels.js'
import { createTranslator } from '../beamng_earth/ui/ui-vue/mods/beamngEarth/i18nCore.js'

const source = readFileSync(new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthMap3d.vue', import.meta.url), 'utf8')
const template = source.slice(0, source.indexOf('<script setup>'))
const script = source.split('<script setup>')[1].split('</script>')[0].replaceAll('\r\n', '\n')
new Function(script.replace(/^import .*$/gm, ''))     // (the whole script's syntax, without a Vue install)
const css = source.slice(source.indexOf('<style scoped>')).replace(/\/\*[\s\S]*?\*\//g, '')

// The place box, the boxes in the middle, the help and the compass share one grid: each was put at its own spot on the
// screen, and at 1280 x 720 the place box lay over the help and (German) over the "Teleport here?" box.
const start = template.indexOf('<div class="m3-bottom">')
assert.ok(start > 0, 'one container for the bottom row')
let depth = 0, end = start
for (const m of template.slice(start).matchAll(/<div\b|<\/div>/g)) {
  depth += m[0] === '</div>' ? -1 : 1
  if (depth === 0) { end = start + m.index; break }
}
const bottom = template.slice(start, end)
for (const c of ['class="m3-place"', 'class="map-toast"', 'class="confirm"', 'class="m3-msg"', 'class="m3-help"', 'class="m3-compass"']) {
  assert.ok(bottom.includes(c), `${c} in the bottom row`)
  assert.equal(template.split(c).length, 2, `${c} once`)
}
assert.match(css, /\.m3-bottom \{[^}]*display: grid;[^}]*minmax\(0, 1fr\) auto minmax\(0, 1fr\)/)
// (nothing in it placed on its own again)
for (const c of ['m3-place', 'm3-msg', 'm3-help', 'm3-compass']) {
  const rules = [...css.matchAll(new RegExp(`\\.${c} \\{([^}]*)\\}`, 'g'))].map(r => r[1]).join(' ')
  assert.ok(rules && !/position: *absolute/.test(rules), `.${c} is placed by the row`)
}
assert.match(css, /\.m3-mid \.confirm, \.m3-mid \.map-toast \{ position: static;/)

// ---- the page's own code, run with stubs: the pieces between two of its lines
const assets = new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/locales/', import.meta.url)
const catalog = name => JSON.parse(readFileSync(new URL(name, assets), 'utf8'))
const piece = (from, to) => {
  const i = script.indexOf(from), j = script.indexOf(to, i)
  assert.ok(i >= 0 && j > i, `the page has "${from}"`)
  return script.slice(i, j)
}
const language = locale => {
  const tr = createTranslator(catalog('catalogs.json'), catalog('en.json'))
  if (locale !== 'en') { tr.load(locale, catalog(locale + '.json')); tr.select(locale) }
  return tr
}

// The view's height follows the game's length unit, with a GPS route and without one (it was always miles / feet)
function height(ms, up, locale = 'en') {
  const tr = language(locale)
  const units = script.includes('const metric = ') ? piece('const metric = ', 'function fmtMiles') : ''
  const run = new Function('ms', 'st', 'computed', 't', 'number', 'heightText',
    units + piece('const height = ', 'function poll()') + '\nreturn height.value')
  return run({ value: ms }, { value: { dist: up / Math.sin(1), pitch: 1 } }, fn => ({ get value() { return fn() } }),
    tr.t, tr.number, labels.heightText)
}
assert.equal(height({ metric: true }, 7050), '7.1 km up', 'metric, no GPS route')
assert.equal(height({ gps: { metric: true } }, 640), '640 m up')
assert.equal(height({ metric: true, gps: { metric: true } }, 12), '12 m up', 'to the metre close to the ground')
assert.equal(height({ metric: true }, 25400), '25 km up')
assert.equal(height({ metric: true }, 7050, 'de-DE'), '7,1 km darüber')
assert.equal(height({ metric: false }, 7050), '4.4 mi up')
assert.equal(height({ metric: false, gps: { metric: false } }, 300), '984 ft up')
assert.equal(height({}, 7050), '4.4 mi up', 'before the first answer: as the GPS distances')

// ---- everything the screen says is in the player's language
// Saving the view: the default name and the answer were English
function saveView(locale, st, place = '', res = { ok: true }) {
  const tr = language(locale), sent = [], placesMsg = { value: '' }
  const run = new Function('st', 'saveName', 'place', 't', 'notice', 'engineLua', 'luaStr', 'loadPlaces', 'placesMsg',
    piece('function saveView()', '// the screen\'s GPS buttons') + '\nsaveView()')
  run({ value: st }, { value: '' }, { value: place }, tr.t, (key, params) => () => tr.t(key, params),
    (lua, cb) => { sent.push(lua); cb(res) }, JSON.stringify, () => {}, placesMsg)
  return { lua: sent[0], said: typeof placesMsg.value === 'function' ? placesMsg.value() : placesMsg.value }
}
let saved = saveView('en', { lat: 1, lon: 2 })
assert.ok(saved.lua.includes('uiPlaceAdd("Saved view", "1.000000, 2.000000")'), saved.lua)
assert.equal(saved.said, 'Saved "Saved view"')
saved = saveView('de-DE', { lat: 1, lon: 2 })
assert.ok(saved.lua.includes('uiPlaceAdd("Gespeicherte Ansicht", '), saved.lua)
assert.equal(saveView('de-DE', { lat: 1, lon: 2 }, 'Fells Point, Maryland').said, '„Fells Point“ gespeichert')
assert.equal(saveView('de-DE', { lat: 1, lon: 2 }, 'X', { ok: false, error: 'no' }).said, '', 'not saved: not said so')

// Lua's own answers go through mapMessage (they are English)
for (const m of template.matchAll(/\{\{ *(placesMsg|ms\.cannotGo|msg|toast|searchMsg) *\}\}/g)) assert.fail(`${m[0]} shown as it came`)
const sendGps = piece('function sendGps(', 'function sendRoute(')
assert.match(sendGps, /r\.stale \? notice\('map3d\.gpsChanged'\)/)
const mapMessages = readFileSync(new URL('../mapMessages.js', assets), 'utf8')
const lua = readFileSync(new URL('../beamng_earth/lua/ge/extensions/beamngEarth/map3d.lua', import.meta.url), 'utf8')
for (const m of lua.matchAll(/error = '([^']*)'/g)) assert.ok(mapMessages.includes(`["${m[1]}", `), `"${m[1]}" has a translation`)
for (const key of ['map3d.gpsChanged', 'map3d.savedName', 'map3d.savedView']) {
  // (a partial catalog's missing texts show in English, on purpose)
  for (const [locale, meta] of Object.entries(catalog('catalogs.json'))) if (!meta.partial) assert.ok(catalog(locale + '.json')[key], `${key} in ${locale}`)
}
