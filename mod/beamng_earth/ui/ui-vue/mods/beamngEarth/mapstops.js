// The GPS route's stops on the maps (GitHub #935 / #886: a charging stop on the way, a route with several stops).
// Pure: no timers or engine calls. The stops live in gps.lua (its waypoints still ahead, a queue: M.setQueue, driven to
// one after another, tq266); the maps send
// the whole list again on every change (settings.uiMapRoute), in the order of the list, the destination last, with
// the revision of the GPS state it was made from (routeCall); a plain destination and Clear go the same way.

export const MAX_STOPS = 10       // (gps.lua MAX_VIA, server routing.MAX_VIA)
export const DUP_M = 30           // a stop this close to another or to the destination is the same place

const toArray = v => (Array.isArray(v) ? v : v && typeof v === "object" ? Object.values(v) : [])
const valid = p => !!p && Number.isFinite(p.lat) && Number.isFinite(p.lon) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180
// a coordinate: a number, or a numeric string; null, blank and the rest NaN (Number(null) and Number("") are 0: tq255)
const coord = v => typeof v === "number" ? v : typeof v === "string" && v.trim() !== "" ? Number(v) : NaN

function metres(a, b) {
  const rad = Math.PI / 180, x = Math.sin((b.lat - a.lat) * rad / 2), y = Math.sin((b.lon - a.lon) * rad / 2)
  const h = Math.min(1, Math.max(0, x * x + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * y * y))
  return 2 * 6371008.8 * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h))
}

// gps.status().waypoints as the page gets it (a Lua array may come as an object keyed "1", "2", ...)
export function toStops(waypoints) {
  return toArray(waypoints).map(w => ({ lat: coord(w && w.lat), lon: coord(w && w.lon),
    name: w && typeof w.name === "string" ? w.name : "" })).filter(valid)
}

// { stops } with stop appended (before the destination), or { error } (no destination, bad place, full, duplicate)
export function addStop(stops, stop, dest) {
  if (!valid(dest)) return { error: "Set a destination first" }
  const s = stop && { lat: coord(stop.lat), lon: coord(stop.lon), name: typeof stop.name === "string" ? stop.name : "" }
  if (!valid(s)) return { error: "Not a place on the map" }
  if (stops.length >= MAX_STOPS) return { error: `At most ${MAX_STOPS} stops on a route` }
  if ([...stops, dest].some(p => metres(p, s) < DUP_M)) return { error: "Already on the route" }
  return { stops: [...stops, s] }
}

// {} when dest may be the destination of a route through stops (a new destination keeps them), or { error } naming
// the stop within DUP_M of it (A -> B -> A, a stop on the destination: tq255, Codex r250a) or saying it is no place
export function checkDest(stops, dest) {
  const d = dest && { lat: coord(dest.lat), lon: coord(dest.lon) }
  if (!valid(d)) return { error: "Not a place on the map" }
  const k = stops.findIndex(p => metres(p, d) < DUP_M)
  return k < 0 ? {} : { error: `Stop ${k + 1} is already there: remove it first` }
}

export function removeStop(stops, i) {
  return i >= 0 && i < stops.length ? stops.filter((_, k) => k !== i) : stops.slice()
}

// the stop at i one place earlier (dir -1) or later (dir 1)
export function moveStop(stops, i, dir) {
  const j = i + dir, out = stops.slice()
  if (i < 0 || i >= stops.length || j < 0 || j >= stops.length) return out
  out[i] = stops[j]
  out[j] = stops[i]
  return out
}

export function routePoints(stops, dest) { return [...stops, dest] }
// a place for routeCall from a click, a search result or a marker (numeric strings taken; null and blank are no place)
export function place(lat, lon, name) { return { lat: coord(lat), lon: coord(lon), name: name || "" } }

// a Lua string literal (control characters become spaces), as EarthMap.vue's luaStr
function luaStr(v) {
  return '"' + String(v).replace(/[\x00-\x1f\x7f]/g, " ").replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"'
}

// points as the Lua table settings.uiMapRoute takes ({{lat, lon, "name"}, ...}), or null when one is not a place or
// there are none or too many
export function luaPoints(points) {
  if (!points.length || points.length > MAX_STOPS + 1 || !points.every(valid)) return null
  return "{" + points.map(p => `{${String(p.lat)},${String(p.lon)},${luaStr(p.name || "")}}`).join(",") + "}"
}

// The Lua call that sends points (the stops, the destination last) to the GPS, the ONE call every map write goes
// through (tq257): set the destination (one point), the stops, or Clear (no points). rev: the GPS state's revision the
// edit was made from (currentRev); a write made from a state the GPS changed since (a stop passed, arrived, another
// edit taken first, a reload) is refused there, never written over it. null when the points are not places or the
// revision is not known (no write without one).
export function routeCall(points, rev) {
  if (!Number.isInteger(rev)) return null
  const pts = points.length ? luaPoints(points) : "{}"
  if (!pts) return null
  return `beamngEarth_settings and beamngEarth_settings.uiMapRoute and beamngEarth_settings.uiMapRoute(${pts}, ${rev}) or nil`
}

// The GPS state's revision as the last poll (settings.uiMapState: gpsRev, also with no destination) or the last
// write's answer left it, or null.
export function currentRev(state) {
  const g = state && state.gps
  if (g && Number.isInteger(g.stopsRev)) return g.stopsRev
  return state && Number.isInteger(state.gpsRev) ? state.gpsRev : null
}

// A poll's answer (next) for the page's state (prev). writesAtIssue, writes: the page's count of GPS writes sent when
// the poll went out and now. A poll sent before a write describes the GPS before it (the bridge answers in order): its
// GPS part is dropped for the page's own (the write's answer adopted the new revision); the rest is taken.
export function adoptPoll(next, prev, writesAtIssue, writes) {
  if (!next || writesAtIssue === writes) return next
  return { ...next, gps: prev ? prev.gps : null, gpsRev: prev ? prev.gpsRev : null }
}

// The rows of the stops' list: { dist m, dur s } to each stop still ahead, then to the destination. legs: the planned
// route's [[dist, dur]...] from where it was planned through each stop (gps.status().legs); the stops passed since
// are its first legs; the current leg is what remains less the later legs (at least 0). null when the legs do not
// fit the stops (still planning a new list). queue (gps.status().queue, the maps' stops): the plan goes to the next stop
// only, so only its row is known (remaining, eta), the others empty.
export function legRows(legs, stopsLeft, remaining, eta, queue) {
  if (queue) {
    return [{ dist: remaining == null ? null : remaining, dur: eta == null ? null : eta },
      ...Array.from({ length: Math.max(0, stopsLeft) }, () => ({ dist: null, dur: null }))]
  }
  const all = toArray(legs).map(g => { const a = toArray(g); return [Number(a[0]) || 0, Number(a[1]) || 0] })
  const passed = all.length - 1 - stopsLeft
  if (!all.length || stopsLeft < 1 || passed < 0) return null
  const ahead = all.slice(passed)
  let laterD = 0, laterT = 0
  for (let k = 1; k < ahead.length; k++) { laterD += ahead[k][0]; laterT += ahead[k][1] }
  const cur = {
    dist: remaining == null ? null : Math.max(0, remaining - laterD),
    dur: eta == null ? null : Math.max(0, eta - laterT),
  }
  return [cur, ...ahead.slice(1).map(g => ({ dist: g[0], dur: g[1] }))]
}

// where each stop is along the planned route, scaled to a profile of length total (the elevation box's)
export function stopTicks(legs, total) {
  const all = toArray(legs).map(g => Number(toArray(g)[0]) || 0)
  const sum = all.reduce((s, d) => s + d, 0)
  if (all.length < 2 || !(sum > 0) || !(total > 0)) return []
  const out = []
  let s = 0
  for (let k = 0; k < all.length - 1; k++) { s += all[k]; out.push(s / sum * total) }
  return out
}
