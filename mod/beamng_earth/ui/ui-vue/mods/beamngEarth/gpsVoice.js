import { useBridge } from "@/bridge"

// The GPS's spoken directions (navhud.lua sends each sentence with its language): said by the browser's own voices
// (window.speechSynthesis: the system's). Where there is none for the language, the game's chime instead.
const HOOK = "BeamNGEarthSay"
const CHIME = "if beamngEarth_core and beamngEarth_core._navhud then beamngEarth_core._navhud.chime() end"

// The voice for a language tag: the exact one, else the same language's (its default first); null without one.
export function pickVoice(voices, language) {
  const tag = v => String(v.lang || "").replace("_", "-").toLowerCase()
  const want = String(language || "en").toLowerCase()
  const base = want.split("-")[0]
  // (Chinese: the script is not in the voices' tags: Taiwan's and Hong Kong's read the traditional one)
  const region = { "zh-hans": "zh-cn", "zh-hant": "zh-tw", "es-419": "es-mx", en: "en-us" }[want] || want
  const same = [...(voices || [])].filter(v => tag(v).split("-")[0] === base)
  return same.find(v => tag(v) === region) || same.find(v => v.default) || same[0] || null
}

let events = null

export function say(message, synth = window.speechSynthesis, Utterance = window.SpeechSynthesisUtterance) {
  const text = message && message.text
  if (!text) return false
  try {
    const voice = synth && Utterance ? pickVoice(synth.getVoices(), message.language) : null
    if (voice) {
      const u = new Utterance(text)
      u.voice = voice
      u.lang = voice.lang
      synth.cancel()            // (a turn that comes up during the last sentence is the one to hear)
      synth.speak(u)
      return true
    }
  } catch (e) { console.warn("BeamNG.Earth: speech failed", e) }
  window.bngApi?.engineLua?.(CHIME)
  return false
}
const onSay = message => say(message)

export function startVoice(bus = useBridge().events) {
  stopVoice()
  window.speechSynthesis?.getVoices?.()      // (the first call only starts loading them)
  events = bus
  events.on(HOOK, onSay)
}

export function stopVoice() {
  events?.off?.(HOOK, onSay)
  events = null
  try { window.speechSynthesis?.cancel?.() } catch (e) { /* no speech here */ }
}
