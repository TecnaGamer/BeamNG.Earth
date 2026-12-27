// node --test mod/tests/test_map3d_screen.mjs — the 3D map's screen (EarthMap3d.vue): its bottom boxes in columns.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const source = readFileSync(new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthMap3d.vue', import.meta.url), 'utf8')
const template = source.slice(0, source.indexOf('<script setup>'))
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
