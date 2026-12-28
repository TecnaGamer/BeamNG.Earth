// The planned route's directions on the maps (GpsGuide.vue; settings.uiGpsSteps, navhud.lua). Pure.

const toArray = v => (Array.isArray(v) ? v : v && typeof v === "object" ? Object.values(v) : [])
export const PASSED_M = 5        // (guidance.lua's: a turn this far behind the car is done)

// Lua's list { version, steps } as the page keeps it: the steps with a place on the route
export function toSteps(reply) {
  return toArray(reply && reply.steps).filter(s => s && Number.isFinite(s.at) && s.text).map((s, key) => ({ ...s, key }))
}

// The steps still ahead of the car (along: m from the route's start; not known yet: all), each with its distance
export function stepsAhead(steps, along) {
  const at = Number.isFinite(along) ? along : 0
  return steps.filter(s => s.at >= at - PASSED_M).map(s => ({ ...s, dist: Math.max(0, s.at - at) }))
}
