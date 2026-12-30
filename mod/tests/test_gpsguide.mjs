// The GPS's directions on the maps (gpsguide.js, GpsGuide.vue) and its voice (gpsVoice.js).
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const assets = new URL('../beamng_earth/ui/ui-vue/mods/beamngEarth/', import.meta.url)
const { toSteps, stepsAhead } = await import(new URL('gpsguide.js', assets))
const source = readFileSync(new URL('gpsVoice.js', assets), 'utf8').replace(/^import .*$/m, '').replaceAll('export function', 'function')
const voiceModule = window => new Function('window', 'useBridge', 'console', source + '\nreturn { pickVoice, voiceNames, onVoices, say, startVoice, stopVoice }')(
  window, () => { throw new Error('no bridge here') }, { warn() {} })

test('the steps ahead of the car, with their distances', () => {
  // (a Lua array can come as an object keyed "1", "2", ...)
  const steps = toSteps({ version: 3, steps: { 1: { at: 100, text: 'Turn left' }, 2: { at: 900, text: 'Turn right' }, 3: { text: 'no place' }, 4: null } })
  assert.deepEqual(steps.map(s => s.at), [100, 900])
  assert.deepEqual(stepsAhead(steps, 40).map(s => s.dist), [60, 860])
  assert.deepEqual(stepsAhead(steps, 103).map(s => s.dist), [0, 797], 'on the corner: still the turn')
  assert.deepEqual(stepsAhead(steps, 110).map(s => s.text), ['Turn right'])
  assert.equal(stepsAhead(steps, undefined).length, 2, 'the car\'s place not known yet: all')
  assert.deepEqual(toSteps(null), [])
})

test('a voice of the language, else the chime', () => {
  const voices = [{ lang: 'en-GB' }, { lang: 'en-US' }, { lang: 'de_DE' }, { lang: 'zh-CN' }, { lang: 'zh-TW' }, { lang: 'es-ES' }, { lang: 'es-MX' }]
  const spoken = [], lua = []
  const synth = { list: voices, getVoices() { return this.list }, cancel() { spoken.push('cancel') }, speak(u) { spoken.push(u) } }
  const window = { speechSynthesis: synth, SpeechSynthesisUtterance: function (text) { this.text = text }, bngApi: { engineLua: c => lua.push(c) } }
  const v = voiceModule(window)
  const pick = l => v.pickVoice(voices, l)?.lang
  assert.deepEqual(['en', 'de-DE', 'zh-Hans', 'zh-Hant', 'es-419', 'es-ES', 'pl-PL'].map(pick), ['en-US', 'de_DE', 'zh-CN', 'zh-TW', 'es-MX', 'es-ES', undefined])
  assert.equal(v.say({ text: 'Rechts abbiegen', language: 'de-DE' }), true)
  assert.equal(spoken[0], 'cancel', 'the sentence before is cut off')
  assert.equal(spoken[1].text, 'Rechts abbiegen')
  assert.equal(spoken[1].voice, voices[2])
  assert.equal(lua.length, 0)
  assert.equal(v.say({ text: 'Skręć w lewo', language: 'pl-PL' }), false, 'no Polish voice: no English one reading Polish')
  assert.match(lua[0], /_navhud\.chime\(\)/)
  assert.equal(v.say({ text: '' }), false)
  assert.equal(lua.length, 1, 'nothing to say: no chime')
  delete window.speechSynthesis
  assert.equal(v.say({ text: 'Turn left', language: 'en' }), false)
  assert.equal(lua.length, 2, 'a browser without speech: the chime')
})

test('the voice, speed and volume of the settings', () => {
  const voices = [{ name: 'David', lang: 'en-US' }, { name: 'Zira', lang: 'en-US' }, { name: 'Hazel', lang: 'en-GB' }, { name: 'Hedda', lang: 'de-DE' }, { name: 'David', lang: 'en-US' }]
  const spoken = [], heard = new Set()
  const window = { speechSynthesis: { getVoices: () => voices, cancel() {}, speak: u => spoken.push(u),
    addEventListener: (n, f) => heard.add(n + f), removeEventListener: (n, f) => heard.delete(n + f) },
    SpeechSynthesisUtterance: function (text) { this.text = text } }
  const v = voiceModule(window)
  assert.deepEqual(v.voiceNames('en'), ['David', 'Hazel', 'Zira'], 'the language\'s voices, each once')
  assert.deepEqual(v.voiceNames('pl-PL'), [])
  const said = m => { v.say({ text: 'x', ...m }); const u = spoken.at(-1); return [u.voice.name, u.lang, u.rate, u.volume] }
  assert.deepEqual(said({ language: 'en', voice: 'Hazel', speed: 150, volume: 40 }), ['Hazel', 'en-GB', 1.5, 0.4])
  assert.deepEqual(said({ language: 'en', voice: '', speed: 100, volume: 100 }), ['David', 'en-US', 1, 1])
  assert.deepEqual(said({ language: 'en', voice: 'gone', volume: 0 }), ['David', 'en-US', 1, 0], 'a voice that is gone; silent')
  assert.deepEqual(said({ language: 'de-DE', voice: 'Hazel', speed: 900 }), ['Hedda', 'de-DE', 2, 1], 'an English voice does not read German')
  const stop = v.onVoices(() => {})
  assert.equal(heard.size, 1)
  stop()
  assert.equal(heard.size, 0)
  const none = voiceModule({})
  assert.deepEqual(none.voiceNames('en'), [], 'a browser without speech')
  none.onVoices(() => {})()
})

test('a voice that fails later chimes; a sentence cut off by the next one does not', () => {
  const lua = []
  let u
  const window = { speechSynthesis: { getVoices: () => [{ lang: 'en-US' }], cancel() {}, speak(x) { u = x } },
    SpeechSynthesisUtterance: function (text) { this.text = text }, bngApi: { engineLua: c => lua.push(c) } }
  assert.equal(voiceModule(window).say({ text: 'Turn left', language: 'en' }), true)
  u.onerror({ error: 'interrupted' }); u.onerror({ error: 'canceled' })
  assert.equal(lua.length, 0)
  u.onerror({ error: 'not-allowed' })
  assert.equal(lua.length, 1)
})

test('a replaced copy of the page stops listening, and cannot stop the new one', () => {
  const on = new Set()
  const bus = { on: (n, f) => on.add(f), off: (n, f) => on.delete(f) }
  const window = {}
  const a = voiceModule(window), b = voiceModule(window)
  a.startVoice(bus); b.startVoice(bus)
  assert.equal(on.size, 1)
  a.stopVoice()
  assert.equal(on.size, 1, 'the new copy still listens')
  b.stopVoice()
  assert.equal(on.size, 0)
})

test('it listens once, and stops', () => {
  const on = []
  const bus = { on: (n, f) => on.push([n, f]), off: (n, f) => { const i = on.findIndex(e => e[0] === n && e[1] === f); if (i >= 0) on.splice(i, 1) } }
  const v = voiceModule({})
  v.startVoice(bus); v.startVoice(bus)
  assert.equal(on.length, 1)
  v.stopVoice(); v.stopVoice()
  assert.equal(on.length, 0)
  const lua = readFileSync(new URL('../beamng_earth/lua/ge/extensions/beamngEarth/navhud.lua', import.meta.url), 'utf8')
  assert.equal(lua.match(/M\.HOOK = '(\w+)'/)[1], source.match(/const HOOK = "(\w+)"/)[1], 'Lua sends the event the page listens to')
})

test('both maps show the guide with the state they poll', () => {
  for (const [file, state] of [['EarthMap.vue', 'state.gps'], ['EarthMap3d.vue', 'ms.gps']]) {
    assert.ok(readFileSync(new URL(file, assets), 'utf8').includes(`<GpsGuide :gps="${state}" :fmt="fmtMiles"`), file)
  }
})
