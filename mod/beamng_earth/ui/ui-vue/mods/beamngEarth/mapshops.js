// The 2D world map's shops and places, and the border of the city at the view's middle (GitHub #2236: "the map
// currently feels very empty when exploring cities"): the 3D map's own places and icons (map3dLabels.js; server
// mapextras.py through settings.uiMapExtras), a bounded number on the screen, the more notable first.
import { visibleLines, lineBoxes, normLines } from "./mapmath.js"
import { radiusKm as stationRadiusKm } from "./mapstations.js"

export const ICON_Z = 15            // places from this zoom (the server's: maplabels.POI_MIN_Z)
export const R_KM_MAX = 1.8         // the server's farthest (maplabels.POI_RADIUS_M)
export const MAX = 60               // icons on the screen at most ...
export const GAP_PX = 34            // ... this far apart
export const BORDER_MIN_Z = 9       // the border from this zoom (a city is a few pixels farther out) ...
export const BORDER_MAX_Z = 15      // ... to this one (a county's outline is only good to ~200 m)

export const radiusKm = (view, w, h) => Math.min(R_KM_MAX, stationRadiusKm(view, w, h))

// The server's rows [name, lat, lon, min zoom, rank, group] as items.
export const items = rows => (Array.isArray(rows) ? rows : [])
  .filter(r => Array.isArray(r) && typeof r[0] === "string" && r[0] && typeof r[1] === "number" && typeof r[2] === "number")
  .map(r => ({ name: r[0], lat: r[1], lon: r[2], minZ: Number(r[3]) || 0, rank: Number(r[4]) || 0, group: String(r[5] || "") }))

// Is the view v still about the one asked for (a {lat, lon, z, r: km}; w x h px)? Then its answer does: the map follows the
// car, its view moves every second. part: how far it may have moved, of the smaller side.
export const MOVE_VIEW = 0.15       // the places: asked for a little past the view
export const MOVE_POINT = 0.01      // the border: of the very middle
export function sameView(a, v, w, h, part = MOVE_VIEW) {
  if (!a || Math.abs(a.z - v.z) >= 0.5 || radiusKm(v, w, h) > a.r * 1.1) return false
  const px = 256 * 2 ** v.z / 360
  return Math.hypot((v.lon - a.lon) * px, (v.lat - a.lat) * px / Math.max(0.05, Math.cos(v.lat * Math.PI / 180))) < Math.min(w, h) * part
}

// The places to draw: those the zoom allows and that are on the screen, the lowest rank first, none within GAP_PX of one
// already there, at most MAX.
export function markers(list, z, screen, onScreen) {
  if (z < ICON_Z) return []
  const out = []
  for (const i of [...list].sort((a, b) => a.rank - b.rank || (a.name < b.name ? -1 : 1))) {
    if (i.minZ > z) continue
    const s = screen(i.lat, i.lon)
    if (!onScreen(s) || out.some(o => Math.abs(o.sx - s.x) < GAP_PX && Math.abs(o.sy - s.y) < GAP_PX)) continue
    out.push({ ...i, sx: s.x, sy: s.y })
    if (out.length >= MAX) break
  }
  return out
}

// An answer's border { name, rings: [[lon, lat, ...], ...] } ready to draw, or null (no town there).
export function border(res) {
  const rings = (res && Array.isArray(res.rings) ? res.rings : []).filter(r => Array.isArray(r) && r.length >= 8)
  return res && res.name && rings.length ? { name: res.name, kind: String(res.kind || ""), rings, boxes: lineBoxes(rings), norm: normLines(rings) } : null
}
export const borderShown = z => z >= BORDER_MIN_Z && z <= BORDER_MAX_Z
export const borderLines = (b, a) => b && a && borderShown(a.z)
  ? visibleLines(b.rings, b.boxes, a.lat, a.lon, a.z, a.w + 2 * a.pad, a.h + 2 * a.pad, 200, b.norm) : []

// Is (lat, lon) inside the border (even-odd over all its rings: a hole is outside)? Then a view moved there needs no new
// question, unless it is a county named like its city: other towns lie in one.
export const covers = (b, lat, lon) => !!b && b.kind === "locality" && inside(b, lat, lon)
export function inside(b, lat, lon) {
  let hit = false
  for (const r of b ? b.rings : []) {
    for (let i = 0, j = r.length - 2; i < r.length; j = i, i += 2) {
      if ((r[i + 1] > lat) !== (r[j + 1] > lat) &&
          lon < ((r[j] - r[i]) * (lat - r[i + 1])) / (r[j + 1] - r[i + 1]) + r[i]) hit = !hit
    }
  }
  return hit
}
