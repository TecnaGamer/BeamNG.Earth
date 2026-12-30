import { useBridge } from "@/bridge"

// The GPS's spoken directions (navhud.lua sends each sentence with its language): said by the browser's own voices
// (window.speechSynthesis: the system's). Where there is none for the language, the game's chime instead.
const HOOK = "BeamNGEarthSay"
const ACTIVE = Symbol.for("beamngEarth.gpsVoice")      // the running copy's stop function (index.js: a replaced copy)
const CHIME = "if beamngEarth_core and beamngEarth_core._navhud then beamngEarth_core._navhud.chime() end"

const tag = v => String(v.lang || "").replace("_", "-").toLowerCase()

// The names of the voices that speak a language, for the settings page's list.
export function voiceNames(language, synth = window.speechSynthesis) {
  const base = String(language || "en").toLowerCase().split("-")[0]
  const same = [...(synth?.getVoices?.() || [])].filter(v => v.name && tag(v).split("-")[0] === base)
  return [...new Set(same.map(v => v.name))].sort((a, b) => a.localeCompare(b))
}

// Tells when the list of voices changed (the browser fills it a moment after it is first asked for). Returns the stop.
export function onVoices(callback, synth = window.speechSynthesis) {
  synth?.addEventListener?.("voiceschanged", callback)
  return () => synth?.removeEventListener?.("voiceschanged", callback)
}

// The voice for a language tag: the one chosen by name if it speaks the language, else the exact one, else the same
// language's (its default first); null without one.
export function pickVoice(voices, language, name) {
  const want = String(language || "en").toLowerCase()
  const base = want.split("-")[0]
  // (Chinese: the script is not in the voices' tags: Taiwan's and Hong Kong's read the traditional one)
  const region = { "zh-hans": "zh-cn", "zh-hant": "zh-tw", "es-419": "es-mx", en: "en-us" }[want] || want
  const same = [...(voices || [])].filter(v => tag(v).split("-")[0] === base)
  return (name && same.find(v => v.name === name)) || same.find(v => tag(v) === region) || same.find(v => v.default) || same[0] || null
}

// A setting in percent as the browser's factor, within lo and hi; 1 when it is not there.
const factor = (percent, lo, hi) => Number.isFinite(percent) ? Math.min(hi, Math.max(lo, percent / 100)) : 1

const chime = () => window.bngApi?.engineLua?.(CHIME)

let events = null

export function say(message, synth = window.speechSynthesis, Utterance = window.SpeechSynthesisUtterance) {
  const text = message && message.text
  if (!text) return false
  try {
    const voice = synth && Utterance ? pickVoice(synth.getVoices(), message.language, message.voice) : null
    if (voice) {
      const u = new Utterance(text)
      u.voice = voice
      u.lang = voice.lang
      u.rate = factor(message.speed, 0.5, 2)
      u.volume = factor(message.volume, 0, 1)
      // (a voice that fails says so later, without throwing: no speech engine, a page nobody clicked on yet)
      u.onerror = e => { if (!["canceled", "interrupted"].includes(e?.error)) chime() }
      synth.cancel()            // (a turn that comes up during the last sentence is the one to hear)
      synth.speak(u)
      return true
    }
  } catch (e) { console.warn("BeamNG.Earth: speech failed", e) }
  chime()
  return false
}
const onSay = message => say(message)

export function startVoice(bus = useBridge().events) {
  if (typeof window[ACTIVE] === "function") window[ACTIVE]()
  window[ACTIVE] = stopVoice
  window.speechSynthesis?.getVoices?.()      // (the first call only starts loading them)
  events = bus
  events.on(HOOK, onSay)
}

export function stopVoice() {
  events?.off?.(HOOK, onSay)
  events = null
  if (window[ACTIVE] === stopVoice) window[ACTIVE] = null
  else return            // (another copy speaks now)
  try { window.speechSynthesis?.cancel?.() } catch (e) { /* no speech here */ }
}
