// node --test mod/tests/test_mapstops.mjs — the map's GPS stops (mapstops.js): the list, the setRoute call, the legs.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import * as st from '../beamng_earth/ui/ui-vue/mods/beamngEarth/mapstops.js'
import * as mm from '../beamng_earth/ui/ui-vue/mods/beamngEarth/mapmath.js'
import { createTranslator } from '../beamng_earth/ui/ui-vue/mods/beamngEarth/i18nCore.js'

const assets = new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/locales/', import.meta.url)
const catalog = filename => JSON.parse(readFileSync(new URL(filename, assets), 'utf8'))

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

// tq266 (Codex v266f P2): the Pre-cache confirmation's answers (the add, its result polls) come for the dialog of their
// areaSeq only: after Cancel (still enabled while busy) or a newer estimate, a late answer neither reopens the old
// dialog nor replaces the newer estimate. The real EarthMap.vue saved-areas handlers, run with stubs.
{
  const source = readFileSync(new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthMap.vue', import.meta.url), 'utf8')
  const script = source.split('<script setup>')[1].split('</script>')[0]
  const from = script.indexOf('// ---- saved areas '), to = script.indexOf('const metricUnits')
  assert.ok(from > 0 && to > from, 'the saved-areas section found')
  const section = script.slice(from, to)
  const harness = ({ readable = true } = {}) => {
    let timerId = 0
    const timers = new Map(), calls = []
    const ref = value => ({ value })
    const panelOpen = ref(false), state = ref({ gps: { name: 'Home' } })
    const translator = createTranslator(catalog('catalogs.json'), catalog('en.json'))
    translator.load('pl-PL', catalog('pl-PL.json'))
    translator.select('pl-PL')
    const translatedNotice = (key, params) => () => translator.t(key, params)
    const factory = new Function('ref', 'computed', 'watch', 'onUnmounted', 'setTimeout', 'clearTimeout', 'setInterval',
      'clearInterval', 'engineLua', 'padMode', 'playersPanel', 'closePlayers', 'followingPlayer', 'follow', 'localXY',
      'view', 'mm', 'w', 'h', 'screen', 'panelOpen', 'showPlaces', 'cacheOn', 'toArray', 'stored', 'store', 'state', 'luaStr', 't', 'translatedNotice', 'criticalText', 'fmtArea', 'fmtBytes', 'fmtEta',
      section + '\nreturn { askArea, askRoute, confirmArea, cancelSelect, areaAsk, areaMsg, areaDialog, areaEstimate }')
    const api = factory(ref, fn => ({ get value() { return fn() } }), () => {}, () => {},
      (fn, delay) => { timers.set(++timerId, { fn, delay }); return timerId }, id => timers.delete(id), () => 0, () => {},
      (script, cb) => calls.push({ script, cb }), ref(false), ref(false), () => {}, () => false, ref(false),
      () => ({ x: 0, y: 0 }), ref({ lat: 40, lon: -75, z: 10 }), mm, ref(800), ref(600),
      (lat, lon) => ({ x: lon * 1000, y: -lat * 1000 }), panelOpen, () => { panelOpen.value = true }, ref(false), x => Array.isArray(x) ? x : [],
      (k, d) => d, () => {}, state, JSON.stringify,
      translator.t, translatedNotice, translator.critical,
      () => '1 km²', () => '2 MB', () => readable ? '5 min' : '—')
    api.areaDialog.value = { isConnected: true, querySelector: () => ({ textContent: api.areaEstimate.value, getClientRects: () => [{}] }) }
    const call = re => { const c = calls.filter(c => re.test(c.script)).pop(); assert.ok(c, `a call ${re}`); return c }
    const run = delay => { const j = [...timers].find(([, t]) => t.delay === delay); assert.ok(j, `timer ${delay}`); timers.delete(j[0]); j[1].fn() }
    const box = { s: 40, w: -75.1, n: 40.1, e: -75 }
    // an estimate answered: the box's (askArea) or the route's (askRoute), its plan ok
    const estimate = route => {
      if (route) api.askRoute(805); else api.askArea(box)
      call(route ? /uiRoutePlan\(/ : /uiAreaPlan\(/).cb({ id: 1, gpsRev: 4 })
      run(100)
      call(/uiAreaPlanResult\(/).cb({ ok: true, routeVer: 7 })
      assert.ok(api.areaAsk.value.plan.ok)
    }
    return { ...api, calls, timers, call, run, estimate, panelOpen, box }
  }
  for (const route of [false, true]) {
    const add = route ? /uiRouteAdd\(/ : /uiAreaAdd\(/
    // the add's answer after Cancel: an error, a stale leg, an id: the dialog stays closed, nothing polled
    for (const reply of [{ error: 'Offline' }, null, { stale: true }, { id: 9 }]) {
      const h = harness()
      h.estimate(route); h.confirmArea(); assert.ok(h.areaAsk.value.busy)
      h.cancelSelect()
      const n = h.calls.length
      h.call(add).cb(reply)
      assert.equal(h.areaAsk.value, null, `the add's late answer (${JSON.stringify(reply)}) after Cancel: no dialog`)
      assert.equal(h.calls.length, n, 'no estimate asked again')
      assert.ok(![...h.timers.values()].some(t => t.delay === 100), 'no result poll started')
    }
    // the result poll after Cancel: the timer, and each answer (none yet, stale, an error, saved)
    for (const res of [null, { ok: false, stale: true }, { ok: false, error: 'Full' }, { ok: true }]) {
      const h = harness()
      h.estimate(route); h.confirmArea(); h.call(add).cb({ id: 9 }); h.run(100)
      const poll = h.call(/uiAreaResult\(/)
      h.cancelSelect()
      poll.cb(res)
      assert.equal(h.areaAsk.value, null, `the result's late answer (${JSON.stringify(res)}) after Cancel: no dialog`)
      assert.equal(h.panelOpen.value, false, 'the panel not opened by an old confirmation')
      assert.equal(h.areaMsg.value, '', 'no message from an old confirmation')
      assert.ok(![...h.timers.values()].some(t => t.delay === 150), 'no poll again')
    }
    {
      const h = harness()
      h.estimate(route); h.confirmArea(); h.call(add).cb({ id: 9 })
      h.cancelSelect()
      const n = h.calls.length
      h.run(100)
      assert.equal(h.calls.length, n, 'the poll timer after Cancel asks nothing')
    }
    // a newer estimate opened while the confirmation was pending: the old answers leave it alone
    for (const [where, reply] of [['add', { error: 'Offline' }], ['add', { stale: true }], ['result', { ok: false, error: 'Full' }],
      ['result', { ok: false, stale: true }], ['result', { ok: true }], ['result', null]]) {
      const h = harness()
      h.estimate(route); h.confirmArea()
      let pending = h.call(add)
      if (where === 'result') { pending.cb({ id: 9 }); h.run(100); pending = h.call(/uiAreaResult\(/) }
      h.estimate(!route)                                  // the other kind, so a stale retry would show
      const newer = h.areaAsk.value, n = h.calls.length
      pending.cb(reply)
      assert.equal(h.areaAsk.value, newer, `${where} ${JSON.stringify(reply)}: the newer estimate kept`)
      assert.equal(h.calls.length, n, 'no old estimate asked again')
      assert.equal(h.panelOpen.value, false)
    }
  }
  {
    const h = harness({ readable: false })
    h.estimate(true)
    h.confirmArea()
    assert.ok(!h.calls.some(c => /uiRouteAdd\(/.test(c.script)), 'an unreadable estimate cannot start a download')
    const visible = harness()
    visible.estimate(true)
    visible.areaDialog.value = null
    visible.confirmArea()
    assert.ok(!visible.calls.some(c => /uiRouteAdd\(/.test(c.script)), 'a hidden confirmation cannot start a download')
  }
  // the normal answers still work: an error shown, a stale leg estimated again, a save closes the dialog
  for (const route of [false, true]) {
    const add = route ? /uiRouteAdd\(/ : /uiAreaAdd\(/
    {
      const h = harness()
      h.estimate(route); h.confirmArea()
      if (route) assert.match(h.call(add).script, /, 7, 4\)/, 'route confirmation sends both revisions')
      h.call(add).cb(null)
      assert.equal(h.areaAsk.value.error(), 'BeamNG.Earth nie został wczytany')
      assert.equal(h.areaAsk.value.busy, false)
    }
    {
      const h = harness()
      h.estimate(route); h.confirmArea(); h.call(add).cb({ error: 'Offline' })
      assert.equal(h.areaAsk.value.error, 'Offline'); assert.equal(h.areaAsk.value.busy, false)
    }
    {
      const h = harness()
      h.estimate(route); h.confirmArea(); h.call(add).cb({ id: 9 }); h.run(100)
      h.call(/uiAreaResult\(/).cb(null); h.run(150)
      h.call(/uiAreaResult\(/).cb({ ok: false, error: 'Full' })
      assert.equal(h.areaAsk.value.error, 'Full', 'a result error shown after a retry')
    }
    {
      const h = harness()
      h.estimate(route); h.confirmArea(); h.call(add).cb({ id: 9 }); h.run(100)
      h.call(/uiAreaResult\(/).cb({ ok: true })
      assert.equal(h.areaAsk.value, null, 'saved: the dialog closed')
      assert.equal(h.panelOpen.value, true)
      assert.equal(h.areaMsg.value, route ? 'Pobieranie danych wzdłuż trasy w tle' : 'Pobieranie obszaru w tle')
    }
    if (route) {
      const h = harness()
      h.estimate(true); h.confirmArea()
      const n = h.calls.length
      h.call(add).cb({ stale: true })
      assert.equal(h.calls.length, n + 1); assert.match(h.calls[n].script, /uiRoutePlan\(805/, 'stale: estimated again')
      const h2 = harness()
      h2.estimate(true); h2.confirmArea(); h2.call(add).cb({ id: 9 }); h2.run(100)
      const m = h2.calls.length
      h2.call(/uiAreaResult\(/).cb({ ok: false, stale: true })
      assert.match(h2.calls[m].script, /uiRoutePlan\(805/, 'a stale result: estimated again')
    }
  }
}
console.log('test_mapstops ok')
