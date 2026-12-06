// The world map's power plant layer (devo343's Earth Power Plants built in, 2026-11-27): the thermal plants of the
// bundled index (server powerplants.py map_items through settings.uiPlants), an icon by fuel, faded when closed; the
// biggest first when zoomed out (the server sends the largest MAX), names from LABEL_Z (mapstations.labels).
import { TILE } from "./mapmath.js"

export const ICON = { N: "☢", C: "\u{1F3ED}", G: "\u{1F525}", O: "\u{1F6E2}", B: "\u{1F33F}", T: "♨" }
export const FUEL = { N: "nuclear", C: "coal", G: "gas", O: "oil", B: "biomass", T: "geothermal" }
export const ICON_Z = 5             // icons from this zoom (the largest plants of a continent)
export const LABEL_Z = 10
export const R_KM_MAX = 2500        // the server's farthest (powerplants.MAP_R_KM_MAX)

// km from the view's centre to its corner, at most R_KM_MAX.
export function radiusKm(view, w, h) {
  const mPerPx = (40075016.686 * Math.cos((view.lat * Math.PI) / 180)) / (TILE * Math.pow(2, view.z))
  return Math.min(R_KM_MAX, (Math.hypot(w, h) / 2) * mPerPx / 1000)
}

// The plants to draw at zoom z (none below ICON_Z).
export function visible(items, z) {
  if (z < ICON_Z) return []
  return (items || []).filter(i => typeof i.lat === "number" && typeof i.lon === "number" && ICON[i.fuel])
}

// A plant's hover text: "Name: nuclear, 2,200 MW (closed in 2019)".
const fuelKeys = { N: "map.powerPlants.fuel.nuclear", C: "map.powerPlants.fuel.coal",
  G: "map.powerPlants.fuel.gas", O: "map.powerPlants.fuel.oil", B: "map.powerPlants.fuel.biomass",
  T: "map.powerPlants.fuel.geothermal" }

export function title(p, translate, formatNumber = value => value.toLocaleString("en-US")) {
  if (translate) {
    const name = p.name || translate("map.powerPlants.name")
    const fuel = fuelKeys[p.fuel] ? translate(fuelKeys[p.fuel]) : translate("map.powerPlants.name")
    const power = typeof p.mw === "number" && p.mw > 0
      ? ", " + translate("map.powerPlants.capacity", { capacity: formatNumber(Math.round(p.mw)) }) : ""
    const state = p.closed ? " (" + (p.closedYear > 0
      ? translate("map.powerPlants.closedYear", { year: String(p.closedYear) })
      : translate("map.powerPlants.closed")) + ")" : ""
    return translate("map.powerPlants.tooltip", { name, fuel }) + power + state
  }
  const size = typeof p.mw === "number" && p.mw > 0 ? ", " + Math.round(p.mw).toLocaleString("en-US") + " MW" : ""
  const closed = p.closed ? (p.closedYear > 0 ? " (closed in " + p.closedYear + ")" : " (closed)") : ""
  return (p.name || "Power plant") + ": " + (FUEL[p.fuel] || "power plant") + size + closed
}
