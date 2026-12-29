// node --test mod/tests/test_mapshops.mjs  (the 2D map's shops and places, and the border of the city at its middle)
import test from "node:test"
import assert from "node:assert/strict"
import * as mh from "../beamng_earth/ui/ui-vue/mods/beamngEarth/mapshops.js"

const all = () => true
const flat = (lat, lon) => ({ x: lon * 1000, y: -lat * 1000 })
const square = (lon, lat, d) => [lon - d, lat - d, lon + d, lat - d, lon + d, lat + d, lon - d, lat + d, lon - d, lat - d]

test("rows become items, broken ones are left out", () => {
  assert.deepEqual(mh.items([["Cafe", 48.1, 11.5, 15.2, 72, "food"], ["", 1, 2], ["x", null, 2], 5]),
    [{ name: "Cafe", lat: 48.1, lon: 11.5, minZ: 15.2, rank: 72, group: "food" }])
  assert.deepEqual(mh.items({}), [])
})

test("the more notable first, by zoom, on the screen, apart from each other, a bounded number", () => {
  const list = mh.items([["B", 0, 0, 15, 73, "shop"], ["A", 0, 0.01, 15, 70, "transit"], ["Far", 0, 0.2, 15, 74, "food"],
    ["Later", 0, 0.4, 16.5, 70, "food"]])
  assert.deepEqual(mh.markers(list, 15, flat, all).map(m => m.name), ["A", "Far"])      // (B lies on A)
  assert.deepEqual(mh.markers(list, 17, flat, all).map(m => m.name), ["A", "Later", "Far"])
  assert.deepEqual(mh.markers(list, 14, flat, all), [])
  assert.deepEqual(mh.markers(list, 17, flat, p => p.x < 100).map(m => m.name), ["A"])
  const many = mh.items(Array.from({ length: 300 }, (_, i) => ["p" + i, 0, i, 15, 70, "food"]))
  assert.equal(mh.markers(many, 15, flat, all).length, mh.MAX)
})

test("a view that moves on a little needs no new question", () => {
  const a = { lat: 48.1, lon: 11.5, z: 16, r: mh.radiusKm({ lat: 48.1, lon: 11.5, z: 16 }, 1280, 720) }
  assert.ok(mh.sameView(a, { ...a, lat: 48.1002 }, 1280, 720))
  assert.ok(!mh.sameView(a, { ...a, lat: 48.105 }, 1280, 720))
  assert.ok(!mh.sameView(a, { ...a, z: 17 }, 1280, 720))
  assert.ok(!mh.sameView(null, a, 1280, 720))
  assert.ok(!mh.sameView(a, { ...a, z: 15.5 }, 1280, 720), "a wheel notch out: more to show")
  assert.ok(!mh.sameView(a, a, 1920, 1080), "a larger map too")
  // the border is of the middle: 100 px at zoom 12 can be the next town
  const c = { ...a, z: 12, r: mh.radiusKm({ ...a, z: 12 }, 1280, 720) }, next = { ...c, lon: c.lon + 100 * 360 / (256 * 2 ** 12) }
  assert.ok(mh.sameView(c, next, 1280, 720) && !mh.sameView(c, next, 1280, 720, mh.MOVE_POINT))
  assert.ok(mh.sameView(c, { ...c, lon: c.lon + 0.0002 }, 1280, 720, mh.MOVE_POINT))
})

test("a border is drawn between its zooms, and a hole is outside", () => {
  const b = mh.border({ name: "Ort", rings: [square(11.5, 48.1, 0.1), square(11.5, 48.1, 0.02), [1, 2]] })
  assert.equal(b.rings.length, 2)
  assert.equal(mh.border({ name: "", rings: [] }), null)
  assert.equal(mh.border(null), null)
  const at = z => mh.borderLines(b, { lat: 48.1, lon: 11.5, z, w: 1280, h: 720, pad: 640 })
  assert.equal(at(12).length, 2)
  assert.equal(at(8).length, 0)
  assert.equal(at(16).length, 0)
  assert.equal(mh.borderLines(null, { z: 12 }).length, 0)
  assert.ok(!mh.covers(b, 48.15, 11.5) && mh.covers({ ...b, kind: "locality" }, 48.15, 11.5) && !mh.covers(null, 1, 1))
  assert.ok(mh.inside(b, 48.15, 11.5))
  assert.ok(!mh.inside(b, 48.1, 11.5) && !mh.inside(b, 49, 11.5) && !mh.inside(null, 48.1, 11.5))
})
