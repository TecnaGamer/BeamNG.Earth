// node mod/tests/test_mapmath.mjs  (mapmath.js: the world map's stand-in tiles while zooming)
import * as mm from "../beamng_earth/ui/ui-vue/mods/beamngEarth/mapmath.js"
import assert from "node:assert"
import { readFileSync } from "node:fs"
const tiles = mm.visibleTiles(39.28, -76.59, 10.5, 1280, 720)
const z = tiles[0].z
// nothing ready: no stand-ins
assert.deepEqual(mm.fallbackTiles(tiles, new Set()), [])
// every parent at z-1 ready: each missing tile covered by its parent, scaled 2x, placed over it
const ready = new Set(tiles.map(t => `${z - 1}/${Math.floor(t.x / 2)}/${Math.floor(t.y / 2)}`))
const fb = mm.fallbackTiles(tiles, ready)
assert.ok(fb.length > 0 && fb.every(f => f.z === z - 1 && Math.abs(f.size - tiles[0].size * 2) < 1e-9))
for (const t of tiles) {
  const p = fb.find(f => f.x === Math.floor(t.x / 2) && f.y === Math.floor(t.y / 2))
  assert.ok(p && p.left <= t.left + 1e-6 && p.top <= t.top + 1e-6 && p.left + p.size >= t.left + t.size - 1e-6, "covers it")
}
// a tile that is ready itself needs no stand-in
const one = new Set([...ready, `${z}/${tiles[0].x}/${tiles[0].y}`])
assert.ok(mm.fallbackTiles([tiles[0]], one).length === 0)
console.log("mapmath fallback ok:", fb.length, "stand-ins for", tiles.length, "tiles")

// overlay layers
{
  const lines = [[-10, 50, 10, 50], [100, 10, 110, 12]]
  const boxes = mm.lineBoxes(lines)
  assert.deepStrictEqual(boxes[0], [-10, 50, 10, 50])
  const vis = mm.visibleLines(lines, boxes, 50, 0, 5, 800, 600)
  assert.strictEqual(vis.length, 1, "only the line in view")
  assert.ok(/^[-\d.]+,[-\d.]+ [-\d.]+,[-\d.]+$/.test(vis[0]))
  const pts = [["Big", 0, 50, 2], ["Small", 0.4, 50, 9], ["Near", 0.02, 50.0, 2]]
  const lab = mm.visibleLabels(pts, 50, 0, 5, 800, 600)
  assert.deepStrictEqual(lab.map(l => l.name), ["Big"], "small ones wait for their zoom, overlapping ones are left out")
  assert.deepStrictEqual(mm.visibleLabels(pts, 50, 0, 10, 800, 600).map(l => l.name), ["Big", "Small"])
  assert.strictEqual(mm.visibleLabels(pts, 50, 0, 5, 800, 600, { maxZoom: 4 }).length, 0)
  const vb = mm.viewBox(0, 179.9, 6, 800, 600)
  assert.ok(vb[0] > vb[2], "a view over the antimeridian")
  // zoomed far out (the world 512 px wide in a 2000 px view): a line across the copies' seam (180 deg from the view's
  // centre) stays in one piece (no stroke across the map, the user 2026-11-08) and is drawn in every copy on screen
  const seam = [[25, 22, 40, 22]]
  const far = mm.visibleLines(seam, mm.lineBoxes(seam), 30, -148, 1, 2000, 1000)
  assert.ok(far.length >= 3, "the line in each copy of the world on screen: " + far.length)
  for (const f of far) {
    const xs = f.split(" ").map(q => Number(q.split(",")[0]))
    assert.ok(Math.abs(xs[1] - xs[0]) < 40, "a 15 degree line stays ~21 px long, not a stroke across the map: " + f)
  }
  console.log("mapmath layers ok")
}

// the map's credits by area
{
  const imagery = [["Swiss", 5.9, 45.8, 10.5, 47.8], ["Maryland", -79.5, 37.9, -75.0, 39.7], ["EOX"]]
  const paris = mm.viewBox(48.85, 2.35, 10, 800, 600, 0)
  assert.strictEqual(mm.creditsFor(imagery, "Elevation: X", paris), "Map imagery: EOX; Elevation: X")
  const bern = mm.viewBox(46.95, 7.45, 10, 800, 600, 0)
  assert.strictEqual(mm.creditsFor(imagery, "", bern), "Map imagery: Swiss; EOX")
  console.log("mapmath credits ok")
}

// the search box's places (GitHub #601: no saved places): an empty Lua list arrives as {}, and spreading it threw
{
  assert.deepEqual(mm.luaList({}), [])
  assert.deepEqual(mm.luaList(null), [])
  assert.deepEqual(mm.luaList({ 1: { name: "a" } }), [{ name: "a" }])
  assert.deepEqual(mm.searchList({}, {}), [])
  const got = mm.searchList({}, [{ text: "Fells Point", lat: 39.28, lon: -76.59 }])
  assert.equal(got.length, 1)
  assert.equal(got[0].name, "Fells Point")
  assert.deepEqual(mm.searchPlaces(got, "fells").map(p => p.name), ["Fells Point"])
  assert.deepEqual(mm.searchList([{ name: "Home" }], {}).map(p => p.name), ["Home"])
  console.log("mapmath search list ok")
}


// the weather badge's icon by night (GitHub #874): a clear sky is the moon, not the sun; rain stays rain
{
  assert.strictEqual(mm.weatherIcon(0), "☀️")
  assert.strictEqual(mm.weatherIcon(0, true), "🌙")
  assert.strictEqual(mm.weatherIcon(1, true), "🌙")
  assert.strictEqual(mm.weatherIcon(2, true), "☁️")
  assert.strictEqual(mm.weatherIcon(2, false), "🌤️")
  assert.strictEqual(mm.weatherIcon(61, true), mm.weatherIcon(61))
  console.log("mapmath night icon ok")
}

// the 2D map's boxes under its top bar: on a 1280 px wide window the bar takes two rows, and the GPS box, Places and
// the open menu lay under or over it (a fixed 56 px, each menu under its button whatever was there)
{
  assert.equal(mm.panelTop(36), 56, "one row: where they always were")
  assert.equal(mm.panelTop(20), 56)
  assert.equal(mm.panelTop(77), 97, "two rows: under the second")
  // 1920 px: the menu under its button, Places beside it
  assert.deepEqual(mm.menuPlace({ left: 1285, right: 1353 }, 247, 729, 1920), { x: 1106, overPlaces: false })
  // (a longer language: a little left of its button's edge rather than over Places)
  assert.deepEqual(mm.menuPlace({ left: 1476, right: 1554 }, 297, 895, 1920), { x: 1239, overPlaces: false })
  // 1280 px: no room beside Places
  assert.deepEqual(mm.menuPlace({ left: 1047, right: 1115 }, 247, 729, 1280), { x: 868, overPlaces: true })
  // a wider GPS box: the menu moves right to be clear of it, never off its button or the window
  assert.equal(mm.menuPlace({ left: 1007, right: 1082 }, 298, 878, 1280).x, 886)
  assert.equal(mm.menuPlace({ left: 700, right: 760 }, 250, 900, 1920).x, 730)
  assert.equal(mm.menuPlace({ left: 1200, right: 1268 }, 300, 1000, 1280).x, 970)
  assert.equal(mm.menuPlace({ left: 40, right: 110 }, 300, 0, 800).x, 8)
  // the controller's hint: under the bar, under the GPS box, or under the crosshair when that box reaches down to it
  assert.equal(mm.hintTop(0, 56, 1080), 49)
  assert.equal(mm.hintTop(92, 56, 1080), 100)
  assert.equal(mm.hintTop(311, 97, 720), 394)

  // the real layout() of EarthMap.vue on stand-in elements: 1280 px, the buttons on a second row, Layers open
  const vue = readFileSync(new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthMap.vue", import.meta.url), "utf8")
  const from = vue.indexOf("const barEl = ref("), to = vue.indexOf("let layoutObs = null")
  assert.ok(from > 0 && to > from, "EarthMap.vue places its boxes by the bar's height")
  const ref = value => ({ value })
  const make = (menu, w, h, gps) => {
    const names = { w: ref(w), h: ref(h), state: ref({ gps }), panelOpen: ref(true), layersPanel: ref(!!menu), playersPanel: ref(false) }
    const api = new Function("mm", "ref", "computed", ...Object.keys(names), vue.slice(from, to)
      + "\nreturn { barEl, buttonsEl, gpsEl, placesBtnEl, panelTop, barWrapped, menuRight, menuOverPlaces, menuOverButton, placesShown, hintTop, showPlaces, layout }")(
      mm, ref, get => ({ get value() { return get() } }), ...Object.values(names))
    return { ...api, ...names }
  }
  const menu = { offsetWidth: 247, parentElement: { offsetLeft: 1035, offsetWidth: 68 } }
  const m = make(menu, 1280, 720, { lat: 1, lon: 2 })
  m.barEl.value = { offsetHeight: 77, offsetLeft: 12, querySelector: () => (m.layersPanel.value || m.playersPanel.value ? menu : null) }
  m.buttonsEl.value = { offsetTop: 44 }
  m.gpsEl.value = { offsetLeft: 10, offsetWidth: 719, offsetHeight: 129 }
  m.placesBtnEl.value = { offsetWidth: 76 }
  m.layout()
  assert.equal(m.panelTop.value, 97)
  assert.equal(m.barWrapped.value, true)
  assert.equal(m.hintTop.value, 234)
  assert.equal(m.placesShown.value, false, "Places makes room while the menu over it is open")
  assert.equal(m.menuOverButton.value, false)
  assert.equal(m.panelOpen.value, true, "and stays the player's choice")
  m.showPlaces()                         // the Places button: the list back, the menu closed
  m.layout()
  assert.equal(m.layersPanel.value, false)
  assert.equal(m.placesShown.value, true)
  assert.equal(vue.match(/panelOpen\.value = true/g).length, 1, "Places is opened by showPlaces() only (else it can stay hidden under a menu)")
  assert.doesNotMatch(vue.slice(vue.indexOf("<style")), /top: (56|60|100)px|100% - 56px/, "no box at a fixed height under the bar")
  // the distance driven: the weather badge's look (it was pale blue on a see-through box, unreadable on a photo)
  assert.match(vue, /<div v-if="state\.roadsDriven && [^\n]*class="weather-badge"/)
  console.log("mapmath bar layout ok")
}
