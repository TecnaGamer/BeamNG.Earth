<template>
  <!-- the next turn, the list of the ones after it, and the spoken directions' switch: under the maps' GPS box -->
  <div v-if="gps.guided" class="gps-guide">
    <div v-if="gps.ferry" class="guide-warn">{{ t('map.routeFerry') }}</div>
    <div class="guide-row">
      <span v-if="gps.rerouting" class="guide-warn guide-text">{{ t('navigation.rerouting') }}</span>
      <template v-else-if="ahead.length">
        <svg viewBox="0 0 24 24" class="guide-arrow"><path :d="ahead[0].arrow" /></svg>
        <span class="guide-dist">{{ fmt(ahead[0].dist) }}</span>
        <span class="guide-text" :title="line(ahead[0])">{{ line(ahead[0]) }}</span>
      </template>
      <button class="guide-btn" :class="{ on: open }" :title="t('map.directionsHelp')" @click="open = !open">{{ t('map.directions') }}</button>
      <button class="guide-btn" :class="{ on: voice }" :title="t('map.gpsVoiceHelp')" @click="toggleVoice">{{ t('map.gpsVoice') }}</button>
    </div>
    <div v-if="open" class="guide-list" @wheel.stop>
      <div v-for="s in ahead.slice(0, SHOWN)" :key="s.key" class="guide-step" @click="show(s)">
        <svg viewBox="0 0 24 24" class="guide-arrow"><path :d="s.arrow" /></svg>
        <span class="guide-text">{{ s.text }}<template v-if="s.road || s.toward"><br><span class="guide-road">{{ s.road || s.toward }}<template
          v-if="s.road && s.toward"> &#183; {{ s.toward }}</template></span></template></span>
        <span class="guide-dist">{{ fmt(s.dist) }}</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from "vue"
import { t } from "./i18n.js"
import { stepsAhead, toSteps } from "./gpsguide.js"

// gps: the GPS's state as the map polls it (settings.uiMapState); fmt: the map's own distance text
const props = defineProps({ gps: { type: Object, required: true }, fmt: { type: Function, required: true } })
const emit = defineEmits(["show"])
const SHOWN = 100              // (rows: the next ones; the list moves on with the car)
const open = ref(false)
const steps = ref([])
const asked = ref(null)        // the voice's switch as just pressed, until the next state says it
const voice = computed(() => (asked.value === null ? !!props.gps.voice : asked.value))
const ahead = computed(() => stepsAhead(steps.value, props.gps.along))
const engineLua = (cmd, cb) => { if (window.bngApi && window.bngApi.engineLua) window.bngApi.engineLua(cmd, cb) }

let wanted = 0                 // (an older route's answer that comes late is not shown for the new one)
watch(() => (props.gps.guided ? props.gps.routeVersion : 0), v => {
  const mine = ++wanted
  if (!v) { steps.value = []; return }
  engineLua("beamngEarth_settings and beamngEarth_settings.uiGpsSteps and beamngEarth_settings.uiGpsSteps() or nil", r => {
    if (mine === wanted) steps.value = toSteps(r)
  })
}, { immediate: true })
watch(() => props.gps, () => { if (asked.value === !!props.gps.voice) asked.value = null })

const line = s => [s.text, s.road || s.toward].filter(Boolean).join(" · ")
function show(s) { if (Number.isFinite(s.lat) && Number.isFinite(s.lon)) emit("show", { lat: s.lat, lon: s.lon }) }
function toggleVoice() {
  asked.value = !voice.value
  engineLua(`if beamngEarth_settings then beamngEarth_settings.uiGpsVoice(${asked.value}) end`)
}
</script>

<style scoped>
.gps-guide { display: flex; flex-direction: column; gap: 4px; border-top: 1px solid #2a3a4a; padding-top: 5px; font-size: 12px; }
.guide-row { display: flex; align-items: center; gap: 8px; }
.guide-arrow { width: 20px; height: 20px; flex: none; fill: none; stroke: currentColor; stroke-width: 2.6; stroke-linecap: round; stroke-linejoin: round; }
.guide-dist { flex: none; font-variant-numeric: tabular-nums; color: #9fd0ff; }
.guide-text { flex: 1; min-width: 0; }
.guide-row .guide-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.guide-road { opacity: .7; }
.guide-warn { color: #ffb08a; }
.guide-btn { flex: none; border: 1px solid #3a4c60; border-radius: 4px; background: #1b2733; color: #eee; padding: 2px 8px; font: inherit; cursor: pointer; }
.guide-btn:hover { background: #27384a; }
.guide-btn.on { background: #2d6cdf; border-color: #2d6cdf; }
.guide-list { max-height: 34vh; overflow-y: auto; display: flex; flex-direction: column; }
.guide-step { display: flex; align-items: center; gap: 8px; padding: 4px 2px; cursor: pointer; border-top: 1px solid rgba(255, 255, 255, .06); }
.guide-step:hover { background: rgba(255, 255, 255, .07); }
</style>
