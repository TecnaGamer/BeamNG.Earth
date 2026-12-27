// Offline test of the maps' shared cruise control (AutodriveSpeed.vue): its handler and its texts, no Vue needed.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const folder = new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/', import.meta.url)
const read = file => readFileSync(new URL(file, folder), 'utf8')
const script = read('AutodriveSpeed.vue').split('<script setup>')[1].split('</script>')[0].replace(/^import .*$/gm, '')
const calls = [], changes = []
const props = { offset: 0, metric: false, sendLua: (command, callback) => calls.push({ command, callback }) }
const { adjust, failed, step, label } = new Function('ref', 'computed', 't', 'defineProps', 'defineEmits',
  script + '\nreturn { adjust, failed, step, label }')(
  value => ({ value }), get => ({ get value() { return get() } }), (key, values) => key + (values ? ' ' + values.offset : ''),
  () => props, () => (name, value) => changes.push({ name, value }))

adjust(1); adjust(1); adjust(-1); adjust(0)
assert.deepEqual(calls.map(c => c.command), [1, 1, -1, 0].map(dir =>
  `beamngEarth_settings and beamngEarth_settings.uiGpsSpeedOffset(${dir}) or nil`),
  'rapid clicks send steps, not values computed from a stale prop')
for (const [i, value] of [5, 10, 5, 0].entries()) calls[i].callback({ ok: true, value })
assert.deepEqual(changes, [5, 10, 5, 0].map(value => ({ name: 'change', value })))
calls[0].callback(null)
assert.equal(failed.value, true)
calls[0].callback({ ok: false, error: 'Unavailable' })
assert.equal(changes.length, 4, 'failed replies do not overwrite the displayed preference')
calls[0].callback({ ok: true, value: -5 })
assert.equal(failed.value, false)

assert.equal(label.value, 'map.cruiseLimit')
props.offset = -5
assert.equal(label.value, 'map.cruiseOffset \u22125 mph')
assert.equal(step.value, '5 mph')
props.metric = true; props.offset = 20 / 1.609344
assert.equal(label.value, 'map.cruiseOffset +20 km/h')
assert.equal(step.value, '10 km/h')

for (const file of ['EarthMap.vue', 'EarthMap3d.vue']) {
  const map = read(file)
  assert.ok(map.includes('import AutodriveSpeed from "./AutodriveSpeed.vue"'), `${file} uses the shared control`)
  assert.ok(/<AutodriveSpeed v-if="(state|ms)\.gps\.autodrive" .*:metric=.*:send-lua="engineLua"/.test(map), `${file} connects state and bridge`)
}
console.log('Autodrive cruise control: steps, units, failures and both maps passed')
