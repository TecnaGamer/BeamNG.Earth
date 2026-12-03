// node --test mod/tests/test_mapstops.mjs — the map's GPS stops (mapstops.js): the list, the setRoute call, the legs.
import assert from 'node:assert/strict'
import * as st from '../beamng_earth/ui/ui-vue/mods/beamngEarth/mapstops.js'

const dest = { lat: 40, lon: -75, name: 'Home' }
const a = { lat: 40.1, lon: -75, name: 'Charger' }
const b = { lat: 40.2, lon: -75.1, name: '' }

// the waypoints as uiMapState hands them over (a Lua array may come as an object keyed "1", "2", ...)
assert.deepEqual(st.toStops({ 1: { lat: 1, lon: 2, name: 'A' }, 2: { lat: 3, lon: 4 } }),
  [{ lat: 1, lon: 2, name: 'A' }, { lat: 3, lon: 4, name: '' }])
assert.deepEqual(st.toStops([{ lat: 'x', lon: 2 }, { lat: 1, lon: 2 }]), [{ lat: 1, lon: 2, name: '' }])
assert.deepEqual(st.toStops(null), [])

// add: appended before the destination; at most MAX_STOPS; not a duplicate of a stop or the destination
assert.equal(st.MAX_STOPS, 10)
let r = st.addStop([], a, dest)
assert.deepEqual(r.stops, [a])
r = st.addStop([a], b, dest)
assert.deepEqual(r.stops, [a, b])
assert.ok(st.addStop([a], { lat: 40.1001, lon: -75 }, dest).error, 'within 30 m of a stop: refused')
assert.ok(st.addStop([], { lat: 40.0001, lon: -75 }, dest).error, 'within 30 m of the destination: refused')
assert.ok(!st.addStop([], { lat: 40.001, lon: -75 }, dest).error, '110 m away: a stop')
const ten = Array.from({ length: 10 }, (_, k) => ({ lat: 41 + k, lon: 0, name: '' }))
assert.match(st.addStop(ten, a, dest).error, /10 stops/)
assert.ok(st.addStop([], { lat: NaN, lon: 0 }, dest).error, 'bad coordinates: refused')
assert.ok(st.addStop([], { lat: 91, lon: 0 }, dest).error, 'out of range: refused')
assert.ok(st.addStop([], a, null).error, 'no destination: refused')
const before = [a]
st.addStop(before, b, dest)
assert.deepEqual(before, [a], 'the list given is not changed')

// remove and move: new lists, out-of-range indexes leave it as it was
assert.deepEqual(st.removeStop([a, b], 0), [b])
assert.deepEqual(st.removeStop([a, b], 5), [a, b])
assert.deepEqual(st.moveStop([a, b], 1, -1), [b, a])
assert.deepEqual(st.moveStop([a, b], 0, 1), [b, a])
assert.deepEqual(st.moveStop([a, b], 0, -1), [a, b])
assert.deepEqual(st.moveStop([a, b], 1, 1), [a, b])

// the setRoute call: the stops in order, then the destination, as a Lua table literal
assert.deepEqual(st.routePoints([a, b], dest), [a, b, dest])
assert.equal(st.luaPoints([a, dest]), '{{40.1,-75,"Charger"},{40,-75,"Home"}}')
assert.equal(st.luaPoints([{ lat: 1, lon: 2, name: 'a"b\\c\nd' }]), '{{1,2,"a\\"b\\\\c d"}}')
assert.equal(st.luaPoints([{ lat: 1, lon: 2 }]), '{{1,2,""}}')
assert.equal(st.luaPoints([{ lat: Infinity, lon: 2 }]), null, 'a non-number refuses the call')
assert.equal(st.luaPoints([]), null)
assert.equal(st.luaPoints(Array.from({ length: 12 }, () => a)), null, 'more than 11 points: refused')

// per-leg rows: legs are the plan's [dist m, dur s] from its start through each stop; stops passed since are left
// out; the current leg is what remains less the later legs (never below 0)
const legs = [[1000, 60], [2000, 120], [3000, 180]]
assert.deepEqual(st.legRows(legs, 2, 5500, 330), [{ dist: 500, dur: 30 }, { dist: 2000, dur: 120 }, { dist: 3000, dur: 180 }])
assert.deepEqual(st.legRows(legs, 1, 4000, 250), [{ dist: 1000, dur: 70 }, { dist: 3000, dur: 180 }],
  'the first stop passed: its leg left out')
assert.deepEqual(st.legRows(legs, 2, 4000, 200)[0], { dist: 0, dur: 0 }, 'clamped')
assert.deepEqual(st.legRows(legs, 2, null, null)[0], { dist: null, dur: null }, 'no position yet')
assert.equal(st.legRows(null, 2, 1, 1), null, 'no legs (still planning)')
assert.equal(st.legRows(legs, 3, 1, 1), null, 'more stops than the plan has (a new list, not planned yet)')
// tq266: the maps' queue: the plan goes to the next stop only, its row known, the rest empty, one per stop + destination
assert.deepEqual(st.legRows([[1000, 60]], 2, 800, 50, true),
  [{ dist: 800, dur: 50 }, { dist: null, dur: null }, { dist: null, dur: null }], 'a queue: the next stop only')
assert.deepEqual(st.legRows(null, 1, null, null, true)[0], { dist: null, dur: null }, 'a queue, still planning')
assert.deepEqual(st.legRows({ 1: { 1: 1000, 2: 60 }, 2: { 1: 2000, 2: 120 } }, 1, 2500, 150),
  [{ dist: 500, dur: 30 }, { dist: 2000, dur: 120 }], 'Lua tables keyed "1", "2"')

// the stops' places on the elevation profile (its length: the whole plan's)
assert.deepEqual(st.stopTicks(legs, 12000), [2000, 6000])
assert.deepEqual(st.stopTicks([[1000, 60]], 1000), [])
assert.deepEqual(st.stopTicks(null, 1000), [])

// tq255 (Codex r250a P2 #3): the call carries the stops' revision the edit was made from (gps.status().stopsRev), so
// a list the GPS changed since (a stop passed, another edit first) is refused instead of written back; none for Clear
assert.equal(st.routeCall([a, dest], 7),
  'beamngEarth_settings and beamngEarth_settings.uiMapRoute and beamngEarth_settings.uiMapRoute({{40.1,-75,"Charger"},{40,-75,"Home"}}, 7) or nil')
// tq257 (Codex r250b P2 #5): EVERY write carries a revision (none: no call), Clear is the same call with no points
assert.equal(st.routeCall([dest], null), null, 'no revision: no write')
assert.equal(st.routeCall([dest], undefined), null, 'no revision: no write')
assert.equal(st.routeCall([dest], '1); os.exit('), null, 'a revision is an integer or nothing')
assert.equal(st.routeCall([dest], 1.5), null, 'a fraction is no revision')
assert.equal(st.routeCall([], 3), 'beamngEarth_settings and beamngEarth_settings.uiMapRoute and beamngEarth_settings.uiMapRoute({}, 3) or nil',
  'Clear: no points, with the revision')
assert.ok(st.routeCall([dest], 0).endsWith('uiMapRoute({{40,-75,"Home"}}, 0) or nil'), 'a plain destination, revision 0')
assert.equal(st.routeCall([{ lat: 1, lon: NaN }], 3), null, 'not a place: no write')
assert.deepEqual(st.place('40.5', 7, null), { lat: 40.5, lon: 7, name: '' }, 'a numeric string is a coordinate')
assert.ok(Number.isNaN(st.place(null, 1).lat) && Number.isNaN(st.place('', 1).lat), 'null or blank: no coordinate')
// the revision the page writes from: the GPS's (gps.stopsRev), else the poll's gpsRev (no destination), else none
assert.equal(st.currentRev({ gps: { stopsRev: 5 }, gpsRev: 4 }), 5)
assert.equal(st.currentRev({ gps: null, gpsRev: 4 }), 4)
assert.equal(st.currentRev({ gps: null }), null)
assert.equal(st.currentRev(null), null)
assert.equal(st.currentRev({ gpsRev: '4' }), null, 'a string is no revision')
// a poll sent before a write answers with the GPS from before it: its GPS part is dropped, the rest taken
const prev = { gps: { stopsRev: 9, name: 'new' }, gpsRev: 9, places: [1] }
const late = { gps: { stopsRev: 8, name: 'old' }, gpsRev: 8, places: [2] }
assert.deepEqual(st.adoptPoll(late, prev, 3, 4), { gps: prev.gps, gpsRev: 9, places: [2] }, 'sent before a write: GPS kept')
assert.equal(st.adoptPoll(late, prev, 4, 4), late, 'sent after the last write: taken whole')
assert.deepEqual(st.adoptPoll(late, null, 3, 4), { gps: null, gpsRev: null, places: [2] }, 'nothing before: no GPS')
assert.equal(st.adoptPoll(null, prev, 3, 4), null)
// the sequence of one page: poll A sent, write sent (from rev 8), poll A answers (old), write answers (rev 9), poll B
{
  let writes = 0, page = { gps: { stopsRev: 8 }, gpsRev: 8 }
  const a = writes
  const call = st.routeCall([dest], st.currentRev(page))
  assert.ok(call.endsWith(', 8) or nil'))
  writes++
  page = st.adoptPoll({ gps: { stopsRev: 8, name: 'before' }, gpsRev: 8 }, page, a, writes)
  assert.equal(page.gps.name, undefined, 'the old poll does not bring back the state the write replaces')
  page = { ...page, gpsRev: 9, gps: { ...dest, stopsRev: 9 } }
  const b = writes
  page = st.adoptPoll({ gps: { stopsRev: 10, name: 'passed' }, gpsRev: 10 }, page, b, writes)
  assert.equal(st.currentRev(page), 10, 'a poll after the write: taken (a stop passed since)')
}
// tq255 (Codex r250a P2 #4): null or blank coordinates are not 0
assert.deepEqual(st.toStops([{ lat: null, lon: 2 }, { lat: '', lon: 2 }, { lat: 1, lon: ' ' }, { lon: 3 }]), [])
assert.ok(st.addStop([], { lat: null, lon: null }, dest).error, 'null: not a place')
assert.ok(st.addStop([], { lat: '', lon: '' }, dest).error, 'blank: not a place')
assert.ok(st.addStop([], a, { lat: null, lon: null }).error, 'a null destination: none')
assert.equal(st.luaPoints([{ lat: null, lon: 2 }]), null)
// tq255 (Codex r250a P2 #5): a new destination keeps the stops, so the 30 m rule holds for it too, naming the stop
assert.match(st.checkDest([a, b], { lat: 40.1001, lon: -75 }).error, /Stop 1/, 'on stop 1: refused, named')
assert.match(st.checkDest([a, b], { lat: b.lat, lon: b.lon }).error, /Stop 2/, 'on the last stop: refused, named')
assert.equal(st.checkDest([a, b], { lat: 40.5, lon: -75 }).error, undefined, 'elsewhere: taken')
assert.equal(st.checkDest([], { lat: 40.1, lon: -75 }).error, undefined, 'no stops: anything')
assert.ok(st.checkDest([a], { lat: null, lon: 1 }).error, 'not a place')
