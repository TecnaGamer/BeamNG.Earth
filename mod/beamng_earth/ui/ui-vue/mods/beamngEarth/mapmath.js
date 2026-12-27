// Web Mercator math for the world map (EarthMap.vue). Pure functions, tested by
// server/tests/test_mapmath.mjs (node). World pixels: 256 * 2^z across, x east, y south.

export const TILE = 256
export const MIN_Z = 2
export const MAX_Z = 18          // server/maptiles.py MAX_Z
export const MAX_LAT = 85.05112878

export function clampLat(lat) { return Math.max(-MAX_LAT, Math.min(MAX_LAT, lat)) }

// longitude into -180..180
export function wrapLon(lon) {
  const w = ((lon + 180) % 360 + 360) % 360 - 180
  return w === -180 && lon > 0 ? 180 : w
}

// lat/lon -> world pixels at zoom z (fractional z allowed)
export function project(lat, lon, z) {
  const s = TILE * Math.pow(2, z)
  const phi = clampLat(lat) * Math.PI / 180
  return {
    x: (lon + 180) / 360 * s,
    y: (1 - Math.log(Math.tan(phi) + 1 / Math.cos(phi)) / Math.PI) / 2 * s,
  }
}

// world pixels at zoom z -> lat/lon
export function unproject(x, y, z) {
  const s = TILE * Math.pow(2, z)
  const n = Math.PI - 2 * Math.PI * y / s
  return { lat: 180 / Math.PI * Math.atan(Math.sinh(n)), lon: wrapLon(x / s * 360 - 180) }
}

// The tiles covering a w x h view centred on (lat, lon) at fractional zoom z: the integer tile zoom
// tz = floor(z) and each tile's screen rect (scaled by 2^(z - tz)). x wraps around the world; rows
// outside it are left out.
export function visibleTiles(lat, lon, z, w, h) {
  const tz = Math.max(0, Math.floor(z))
  const scale = Math.pow(2, z - tz)
  const c = project(lat, lon, tz)
  const size = TILE * scale
  const left = c.x - w / 2 / scale
  const top = c.y - h / 2 / scale
  const n = 1 << tz
  const x0 = Math.floor(left / TILE), x1 = Math.floor((left + w / scale) / TILE)
  const y0 = Math.max(0, Math.floor(top / TILE)), y1 = Math.min(n - 1, Math.floor((top + h / scale) / TILE))
  const out = []
  for (let ty = y0; ty <= y1; ty++) {
    for (let tx = x0; tx <= x1; tx++) {
      out.push({
        z: tz, x: ((tx % n) + n) % n, y: ty, ux: tx,
        left: (tx * TILE - left) * scale, top: (ty * TILE - top) * scale, size,
        key: `${tz}/${tx}/${ty}`,
      })
    }
  }
  return out
}

// Screen position (px from the view's top left) of a lat/lon in a w x h view centred on (clat, clon).
// Longitudes take the shortest way round, so a marker near the antimeridian is drawn next to the centre.
export function toScreen(lat, lon, clat, clon, z, w, h) {
  const s = TILE * Math.pow(2, z)
  const p = project(lat, lon, z), c = project(clat, clon, z)
  let dx = p.x - c.x
  if (dx > s / 2) dx -= s
  if (dx < -s / 2) dx += s
  return { x: w / 2 + dx, y: h / 2 + (p.y - c.y) }
}

// lat/lon under a screen position in the same view
export function fromScreen(sx, sy, clat, clon, z, w, h) {
  const c = project(clat, clon, z)
  const r = unproject(c.x + sx - w / 2, c.y + sy - h / 2, z)
  return { lat: clampLat(r.lat), lon: r.lon }
}

// The view after panning by (dx, dy) screen px (drag right: the map moves right, the centre west)
export function pan(clat, clon, z, dx, dy) {
  const c = project(clat, clon, z)
  const r = unproject(c.x - dx, c.y - dy, z)
  return { lat: clampLat(r.lat), lon: r.lon }
}

// Zoom to z2 keeping the point under the screen position (sx, sy) where it is (mouse-wheel zoom).
export function zoomAt(clat, clon, z, z2, sx, sy, w, h) {
  z2 = Math.max(MIN_Z, Math.min(MAX_Z, z2))
  const p = fromScreen(sx, sy, clat, clon, z, w, h)
  const pp = project(p.lat, p.lon, z2)
  const r = unproject(pp.x - (sx - w / 2), pp.y - (sy - h / 2), z2)
  return { lat: clampLat(r.lat), lon: r.lon, z: z2 }
}

// Great-circle distance in metres (the Players list: the other players can be anywhere on Earth)
export function distanceM(lat1, lon1, lat2, lon2) {
  const r = Math.PI / 180
  const a = Math.sin((lat2 - lat1) * r / 2) ** 2 +
    Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin((lon2 - lon1) * r / 2) ** 2
  return 2 * 6371008.8 * Math.asin(Math.min(1, Math.sqrt(a)))
}

// The view showing every point of `points` ([{ lat, lon }], at least one) in a w x h view with pad px round them,
// at most maxZ (a single point: maxZ) and at least MIN_Z (the world can be taller than the view). The widest gap
// between their longitudes is the part of the world left out, so points either side of the antimeridian are shown
// side by side, not a world apart.
export function fitView(points, w, h, pad = 60, maxZ = 12) {
  const lons = points.map(p => ((p.lon % 360) + 360) % 360).sort((a, b) => a - b)
  let gap = lons[0] + 360 - lons[lons.length - 1], west = lons[0]      // (the gap across 0 / 360 first)
  for (let i = 1; i < lons.length; i++) {
    if (lons[i] - lons[i - 1] > gap) { gap = lons[i] - lons[i - 1]; west = lons[i] }
  }
  const span = 360 - gap
  const ys = points.map(p => project(p.lat, 0, 0).y)
  const y0 = Math.min(...ys), y1 = Math.max(...ys)
  // (a zero span is an infinite zoom: maxZ)
  const zx = Math.log2(Math.max(1, w - 2 * pad) / (span / 360 * TILE))
  const zy = Math.log2(Math.max(1, h - 2 * pad) / (y1 - y0))
  return { lat: unproject(0, (y0 + y1) / 2, 0).lat, lon: wrapLon(west + span / 2), z: Math.max(MIN_Z, Math.min(maxZ, zx, zy)) }
}

// Places whose name contains every word of the query (case-insensitive), best (name starts with
// the query) first; at most `limit`.
// A list the game's Lua sent: an empty Lua table arrives as {} and one indexed by number may arrive as an object of
// its values; [] for anything else. Pure.
export function luaList(v) {
  if (Array.isArray(v)) return v
  return v && typeof v === "object" ? Object.values(v) : []
}

// The saved places, then the recent ones (their text as the name), for the search box. With no saved or no recent
// places the game sends {} for that list, and spreading it threw ("not iterable"): the search box found nothing,
// not even the places of the other list. Pure.
export function searchList(places, recent) {
  return [...luaList(places), ...luaList(recent).map(r => ({ ...r, name: r.name || r.text }))]
}

export function searchPlaces(list, query, limit = 8) {
  const q = String(query || "").trim().toLowerCase()
  if (!q) return []
  const words = q.split(/\s+/)
  const hits = (list || []).filter(p => {
    const n = String(p.name || "").toLowerCase()
    return words.every(wd => n.includes(wd))
  })
  hits.sort((a, b) => {
    const sa = String(a.name).toLowerCase().startsWith(q) ? 0 : 1
    const sb = String(b.name).toLowerCase().startsWith(q) ? 0 : 1
    return sa - sb
  })
  return hits.slice(0, limit)
}

// A WMO weather code (settings.uiMapState's weather.code, from weather.lua's last message) as one emoji, the
// same buckets as weather.lua's M.describe (clear / cloud / fog / rain / snow / showers / storm). night: the sun is
// down where the player is (settings.lua's weather.night): a clear sky is the moon, not the sun (GitHub #874).
export function weatherIcon(code, night = false) {
  code = Number(code)
  if (!Number.isFinite(code)) return ""
  if (code <= 1 && night) return "🌙"     // clear / mainly clear at night
  if (code === 2 && night) return "☁️"     // partly cloudy at night: no sun peeking out
  if (code === 0) return "☀️"             // clear sky
  if (code <= 2) return "🌤️"         // mainly clear / partly cloudy
  if (code === 3) return "☁️"              // overcast
  if (code === 45 || code === 48) return "🌫️"   // fog
  if (code >= 95) return "⛈️"              // thunderstorm
  if (code >= 85) return "🌨️"        // snow showers
  if (code >= 71 && code <= 77) return "❄️"           // snow
  if (code >= 80) return "🌧️"        // rain showers
  if (code >= 51 && code <= 67) return "🌧️"     // drizzle / rain
  return "☁️"
}

export function fmtLatLon(lat, lon) {
  return `${Math.abs(lat).toFixed(5)}°${lat >= 0 ? "N" : "S"}, ${Math.abs(lon).toFixed(5)}°${lon >= 0 ? "E" : "W"}`
}

// Stand-ins for tiles not loaded yet (the user, 2026-10-14: "map tiles disappear as you zoom in and out ... scale the
// resolution we already have loaded and replace it once the up to date resolution gets loaded"): for each tile of
// `tiles` (visibleTiles) not in ready (a Set of "z/x/y"), the nearest loaded ancestor up to `levels` zooms coarser,
// placed and scaled to cover it. Each ancestor once; coarsest first (drawn under the finer ones).
export function fallbackTiles(tiles, ready, levels = 6) {
  const out = new Map()
  for (const t of tiles) {
    if (ready.has(`${t.z}/${t.x}/${t.y}`)) continue
    for (let d = 1; d <= levels && t.z - d >= 0; d++) {
      const pz = t.z - d, f = 1 << d, n = 1 << pz
      const ax = Math.floor(t.ux / f), ay = Math.floor(t.y / f)
      const axw = ((ax % n) + n) % n
      if (!ready.has(`${pz}/${axw}/${ay}`)) continue
      const key = `f${pz}/${ax}/${ay}`
      if (!out.has(key)) {
        out.set(key, { z: pz, x: axw, y: ay, key, size: t.size * f,
          left: t.left - (t.ux - ax * f) * t.size, top: t.top - (t.y - ay * f) * t.size })
      }
      break
    }
  }
  return [...out.values()].sort((a, b) => a.z - b.z)
}

// ---- tile layers (server/maptiles.py LAYERS: the files the server writes) -------------------------------------
export const LAYER_EXT = { sat: "jpg", map: "jpg", labels: "png" }

// A layer's tile file under dir: dir/z/x/y.jpg for "sat" (where it always was), dir/<layer>/z/x/y.<ext> otherwise;
// "satp": a "sat" tile's stand-in (server maptiles.PROV_DIR, settings.mapTiles), dir/prov/z/x/y.jpg.
export function tilePath(dir, layer, z, x, y) {
  if (layer === "satp") return `${dir}prov/${z}/${x}/${y}.jpg`
  return layer === "sat" ? `${dir}${z}/${x}/${y}.jpg` : `${dir}${layer}/${z}/${x}/${y}.${LAYER_EXT[layer]}`
}

// visibleTiles sorted nearest the view's centre first (the order the map asks for them).
export function centreFirst(tiles, w, h) {
  const d = t => {
    const dx = t.left + t.size / 2 - w / 2, dy = t.top + t.size / 2 - h / 2
    return dx * dx + dy * dy
  }
  return tiles.map(t => [d(t), t]).sort((a, b) => a[0] - b[0]).map(a => a[1])
}

// The EOX map layers' credit (maps.eox.at asks for a link back; the data are OpenStreetMap's and others'), or "".
export const EOX_MAP_CREDIT = "EOX IT Services GmbH (maps.eox.at), data © OpenStreetMap contributors and others"
// base: "sat" / "map" ("dark" too - EarthMap.vue passes "map", its tiles with a CSS filter, nothing fetched
// separately for it). translate (i18n.js t): what the credit is for, in the player's language; the credit stays as it is.
export function layerCredits(base, labels, translate) {
  const map = `Terrain Light${labels ? " and Overlay" : ""} by ${EOX_MAP_CREDIT}`, overlay = `Overlay by ${EOX_MAP_CREDIT}`
  if (base === "map") return translate ? translate("map.credits.map", { sources: map }) : "Map: " + map
  if (labels) return translate ? translate("map.credits.labels", { sources: overlay }) : "Labels: " + overlay
  return ""
}

// ---- overlay layers (maplayers.js: Natural Earth borders and names) -------------------------------------------
// lines: flat [lon, lat, lon, lat, ...] arrays. Their lat/lon boxes [w, s, e, n], once.
export function lineBoxes(lines) {
  return lines.map(l => {
    let w = 180, s = 90, e = -180, n = -90
    for (let i = 0; i < l.length; i += 2) {
      if (l[i] < w) w = l[i]
      if (l[i] > e) e = l[i]
      if (l[i + 1] < s) s = l[i + 1]
      if (l[i + 1] > n) n = l[i + 1]
    }
    return [w, s, e, n]
  })
}

// The view's lat/lon box [w, s, e, n] (w > e when it spans the antimeridian), with a margin of px.
export function viewBox(clat, clon, z, w, h, margin = 20) {
  const tl = fromScreen(-margin, -margin, clat, clon, z, w, h)
  const br = fromScreen(w + margin, h + margin, clat, clon, z, w, h)
  const span = (w + 2 * margin) / (TILE * Math.pow(2, z)) * 360
  if (span >= 360) return [-180, br.lat, 180, tl.lat]
  return [tl.lon, br.lat, br.lon, tl.lat]
}

function boxMeets(b, v) {
  if (b[3] < v[1] || b[1] > v[3]) return false
  if (v[0] <= v[2]) return b[2] >= v[0] && b[0] <= v[2]
  return b[2] >= v[0] || b[0] <= v[2]                     // the view spans the antimeridian
}

// Normalised Web Mercator y (0 north edge .. 1 south edge) of a latitude: project(lat, 0, z).y / (TILE * 2^z),
// in the same operations, so mercY(lat) * s is bit for bit project's y.
export function mercY(lat) {
  const phi = clampLat(lat) * Math.PI / 180
  return (1 - Math.log(Math.tan(phi) + 1 / Math.cos(phi)) / Math.PI) / 2
}

// Lines [lon, lat, ...] as normalised Mercator [x, y, ...] (Float64Array each), once: drawing them is then a
// multiply-add per vertex instead of a log and a tan (visibleLines(..., norm)).
export function normLines(lines) {
  return lines.map(l => {
    const a = new Float64Array(l.length)
    for (let j = 0; j < l.length; j += 2) {
      a[j] = (l[j] + 180) / 360
      a[j + 1] = mercY(l[j + 1])
    }
    return a
  })
}

// Points [name, lon, lat, ...] as normalised Mercator, [x0, y0, x1, y1, ...] (visibleLabels opts.norm).
export function normPoints(points) {
  const a = new Float64Array(points.length * 2)
  points.forEach((p, i) => { a[2 * i] = (p[1] + 180) / 360; a[2 * i + 1] = mercY(p[2]) })
  return a
}

// The lines meeting the view, as SVG polyline point strings in screen px (at most max of them). norm: the lines
// from normLines (the same strings, faster).
export function visibleLines(lines, boxes, clat, clon, z, w, h, max = 3000, norm = null) {
  const v = viewBox(clat, clon, z, w, h)
  const out = []
  const s = TILE * Math.pow(2, z), c = project(clat, clon, z)
  for (let i = 0; i < lines.length && out.length < max; i++) {
    if (!boxMeets(boxes[i], v)) continue
    // a line's first point in the world copy nearest the view's centre, every next one beside the one before (each
    // point wrapped on its own put a line crossing the copies' seam half in one copy, half in the next: a stroke across
    // the whole map when zoomed far out, the user 2026-11-08), and the line again in every other copy on screen
    const xs = [], ys = []
    let prev = null
    if (norm) {
      const n = norm[i]
      for (let j = 0; j < n.length; j += 2) {
        let dx = n[j] * s - c.x                 // = toScreen's, operation for operation
        if (dx > s / 2) dx -= s
        if (dx < -s / 2) dx += s
        if (prev !== null) dx += Math.round((prev - dx) / s) * s
        prev = dx
        xs.push(w / 2 + dx); ys.push(h / 2 + (n[j + 1] * s - c.y))
      }
    } else {
      const l = lines[i]
      for (let j = 0; j < l.length; j += 2) {
        const p = toScreen(l[j + 1], l[j], clat, clon, z, w, h)
        let x = p.x
        if (prev !== null) x += Math.round((prev - x) / s) * s
        prev = x
        xs.push(x); ys.push(p.y)
      }
    }
    if (!xs.length) continue
    let x0 = Infinity, x1 = -Infinity
    for (const x of xs) { if (x < x0) x0 = x; if (x > x1) x1 = x }
    for (let k = Math.ceil(-x1 / s); k * s + x0 <= w && out.length < max; k++) {   // each copy meeting [0, w]
      const off = k * s
      const pts = []
      for (let j = 0; j < xs.length; j++) pts.push((xs[j] + off).toFixed(1) + "," + ys[j].toFixed(1))
      out.push(pts.join(" "))
    }
  }
  return out
}

// Labels for the view: points [name, lon, lat, minZoom] in priority order, shown from their minZoom (and below
// maxZoom), none overlapping another (a box of ~charW px per letter, lineH px high), at most max.
// opts.norm: the points from normPoints (the same labels, faster). opts.pad: px of clear space kept round each label
// (the Highways layer's shields: one every so far along a road, not a row of them).
export function visibleLabels(points, clat, clon, z, w, h, opts = {}) {
  const { maxZoom = 99, max = 120, charW = 7, lineH = 16, norm = null, pad = 0 } = opts
  const out = []
  if (z >= maxZoom) return out
  const v = viewBox(clat, clon, z, w, h, 0)
  const taken = []
  const ws = TILE * Math.pow(2, z), c = project(clat, clon, z)
  for (let i = 0; i < points.length; i++) {
    const p = points[i]
    if (out.length >= max) break
    if (z < p[3]) continue
    if (!boxMeets([p[1], p[2], p[1], p[2]], v)) continue
    let s
    if (norm) {
      let dx = norm[2 * i] * ws - c.x
      if (dx > ws / 2) dx -= ws
      if (dx < -ws / 2) dx += ws
      s = { x: w / 2 + dx, y: h / 2 + (norm[2 * i + 1] * ws - c.y) }
    } else {
      s = toScreen(p[2], p[1], clat, clon, z, w, h)
    }
    const bw = p[0].length * charW + 8
    const box = [s.x - bw / 2 - pad, s.y - lineH - pad, s.x + bw / 2 + pad, s.y + 4 + pad]
    if (taken.some(t => box[0] < t[2] && box[2] > t[0] && box[1] < t[3] && box[3] > t[1])) continue
    taken.push(box)
    out.push({ name: p[0], x: s.x, y: s.y, rank: p[4] })
  }
  return out
}

// The Highways layer's route shields (maphighways.js), as SVG paths round (0, 0), about 22 px high and wider for
// more digits: kind "I" the Interstate shield (`body` blue, `top` the red band over it), "US" the white US route
// shield (`top` empty). { body, top, w }.
export function shieldPath(kind, digits) {
  const W = digits >= 3 ? 28 : 22, h = W / 2
  const f = n => n.toFixed(1)
  if (kind === "I") {
    const crown = `M${f(-h)},-8 Q${f(-h / 2)},-12 0,-9.5 Q${f(h / 2)},-12 ${f(h)},-8`
    return { w: W, body: `${crown} Q${f(h + 1)},4 0,11 Q${f(-h - 1)},4 ${f(-h)},-8 Z`,
             top: `${crown} L${f(h + 0.3)},-3.5 L${f(-h - 0.3)},-3.5 Z` }
  }
  return { w: W, top: "",
           body: `M${f(-h)},-10 L${f(h)},-10 Q${f(h + 1)},-1 ${f(h - 3)},4 Q${f(h / 2)},9 0,11 ` +
                 `Q${f(-h / 2)},9 ${f(-h + 3)},4 Q${f(-h - 1)},-1 ${f(-h)},-10 Z` }
}

// The zoom a populated place's name shows from (Natural Earth scalerank 0 .. 8; capitals a little earlier).
export function placeMinZoom(scalerank, capital) {
  return 2.5 + scalerank * 0.9 - (capital ? 1 : 0)
}

// The map's credit line for a view box [w, s, e, n] (viewBox): the imagery sources whose area meets it (entries
// [credit, w, s, e, n]) or that cover everywhere ([credit]), then the other credits. translate as in layerCredits.
export function creditsFor(imagery, other, box, translate) {
  const used = []
  for (const c of imagery || []) {
    const name = c[0]
    if (!name || used.includes(name)) continue
    if (c.length >= 5 && !boxMeets([c[1], c[2], c[3], c[4]], box)) continue
    used.push(name)
  }
  const sources = used.join("; ")
  const parts = used.length ? [translate ? translate("map.credits.imagery", { sources }) : "Map imagery: " + sources] : []
  if (other) parts.push(other)
  return parts.join("; ")
}

// ---- the cache view (server covermap.py: cache_map) ----------------------------------------------------------------
export const CACHE_MIN_Z = 6, CACHE_MAX_Z = 16       // covermap.GRID_MIN_Z / GRID_MAX_Z
export const CACHE_MAX_CELLS = 16384                 // covermap.MAX_CELLS
export const CACHE_PARTIAL = 0x80                    // cachemap.rs PARTIAL: the detail covers less than half the cell
export const CACHE_MODES = ["summary", "elevation", "imagery", "mapdata", "world"]
export const CACHE_MODE_NAMES = { summary: "Summary", elevation: "Elevation", imagery: "Imagery", mapdata: "Map data",
  world: "World built" }

// the grid's zoom for a view zoom: about 8 cells a map tile
export function cacheGridZoom(z) { return Math.max(CACHE_MIN_Z, Math.min(CACHE_MAX_Z, Math.round(z) + 3)) }

// The zoom-gz cells under a w x h view (inclusive x0..x1, y0..y1), clipped to the world (no wrap: the part
// left of the antimeridian when the view crosses it) and to CACHE_MAX_CELLS round the centre.
export function cacheGridBox(clat, clon, z, w, h, gz) {
  const n = 1 << gz
  const scale = Math.pow(2, gz - z) / TILE
  const c = project(clat, clon, z)
  let x0 = Math.floor((c.x - w / 2) * scale), x1 = Math.floor((c.x + w / 2) * scale)
  let y0 = Math.floor((c.y - h / 2) * scale), y1 = Math.floor((c.y + h / 2) * scale)
  const side = Math.floor(Math.sqrt(CACHE_MAX_CELLS))
  const cx = Math.floor(c.x * scale), cy = Math.floor(c.y * scale)
  if (x1 - x0 + 1 > side) { x0 = cx - (side >> 1); x1 = x0 + side - 1 }
  if (y1 - y0 + 1 > side) { y0 = cy - (side >> 1); y1 = y0 + side - 1 }
  x0 = Math.max(0, x0); y0 = Math.max(0, y0); x1 = Math.min(n - 1, x1); y1 = Math.min(n - 1, y1)
  return { z: gz, x0, y0, x1, y1 }
}

// base64 -> bytes (the answer's cells)
export function b64Bytes(s) {
  const bin = typeof atob === "function" ? atob(s || "") : Buffer.from(s || "", "base64").toString("binary")
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

// ground metres per pixel of a zoom-z tile of `px` pixels at a latitude
export function groundRes(lat, z, px = TILE) {
  return 40075016.686 * Math.cos(clampLat(lat) * Math.PI / 180) / (px * Math.pow(2, z))
}

// The overlay's classes per mode: [{ id, name, rgb }] (the legend; cacheClass picks one per cell). Detail classes by
// ground resolution (max: metres a pixel at most), so they read the same at every latitude.
export const CACHE_CLASSES = {
  summary: [
    { id: 1, name: "Some data", rgb: [150, 160, 175] },
    { id: 2, name: "Far view", rgb: [58, 160, 255] },
    { id: 3, name: "Ready to drive", rgb: [61, 220, 132] },
  ],
  detail: [
    { id: 1, name: "Coarse", max: Infinity, rgb: [150, 160, 175] },
    { id: 2, name: "Far view", max: 20, rgb: [58, 160, 255] },
    { id: 3, name: "Near", max: 5, rgb: [255, 196, 60] },
    { id: 4, name: "Sharp", max: 1.6, rgb: [61, 220, 132] },
  ],
  mapdata: [
    { id: 1, name: "Some layers", rgb: [255, 196, 60] },
    { id: 2, name: "Every layer", rgb: [61, 220, 132] },
  ],
  // the generated world kept on disk (covermap "world": the revisit cache's places); older: built by an earlier version
  // or other settings (built again when used)
  world: [
    { id: 1, name: "Terrain and far view, older", rgb: [110, 120, 135] },
    { id: 2, name: "Terrain and far view", rgb: [58, 160, 255] },
    { id: 3, name: "Roads and buildings, older", rgb: [190, 150, 60] },
    { id: 4, name: "Roads and buildings", rgb: [61, 220, 132] },
  ],
}
export function cacheLegend(mode) { return CACHE_CLASSES[mode === "elevation" || mode === "imagery" ? "detail" : mode] || [] }

// One cell's class (an entry of cacheLegend(mode)) and whether it is partial, or null: level is the server's byte;
// lat the cell's latitude (detail modes: the zoom's ground resolution; elevation tiles are 512 px)
export function cacheClass(mode, level, lat) {
  if (!level) return null
  if (mode === "elevation" || mode === "imagery") {
    const z = level & ~CACHE_PARTIAL
    const res = groundRes(lat, z, mode === "elevation" ? 512 : TILE)
    const list = CACHE_CLASSES.detail
    let pick = list[0]
    for (const c of list) if (res <= c.max) pick = c
    return { ...pick, partial: (level & CACHE_PARTIAL) !== 0, res }
  }
  const c = cacheLegend(mode).find(e => e.id === level)
  return c ? { ...c, partial: false } : null
}

// "1.2 m" / "4 ft" (the game's unit). number(value, digits): i18n.js's, the player's language's decimal mark
export function fmtRes(m, metric, number = (value, digits) => value.toFixed(digits)) {
  const v = metric ? m : m * 3.28084
  return `${v < 10 ? number(v, 1) : number(Math.round(v), 0)} ${metric ? "m" : "ft"}`
}

// ---- the 2D map's boxes under its top bar (EarthMap.vue layout: px, from the map's top left) -------------------------
export const PANEL_TOP = 56       // the GPS box and Places under a bar of one row
export const PLACES_W = 376       // the Places panel's part of the right edge
const BAR_TOP = 12, GAP = 8       // (.map-top)

// Where the boxes under a bar of this height start: a second row of it moves them down.
export function panelTop(barHeight) {
  return Math.max(PANEL_TOP, BAR_TOP + barHeight + GAP)
}

// The left edge x of a menu `width` wide under a bar button { left, right }: its right edge under the button's, moved
// right to be clear of the GPS box, which ends at gpsRight (0: none), or left to be clear of the Places panel, while
// still under the button. overPlaces: it reaches over Places all the same.
export function menuPlace(button, width, gpsRight, w) {
  const x0 = button.right - width
  const clear = gpsRight ? gpsRight + GAP : GAP, places = w - PLACES_W - GAP
  let x = gpsRight ? Math.max(x0, Math.min(button.right - 30, clear)) : x0
  if (x + width > places && places >= button.left + 30 && places - width >= clear) x = places - width
  x = Math.max(GAP, Math.min(w - 10 - width, x))
  return { x, overPlaces: x + width > places }
}

// The controller hint's top: under the GPS box (gpsBottom, 0: none, then right under the bar), or under the crosshair in
// the map's centre when it would reach that.
export function hintTop(gpsBottom, top, h) {
  const y = gpsBottom ? gpsBottom + GAP : top - 7
  return y + 52 > h / 2 - 30 ? h / 2 + 34 : y      // (52: two lines of it; 30: the crosshair's arm)
}
