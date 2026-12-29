<!-- Autodrive's cruise speed against each road's speed limit, beside the Autodrive button on both maps (PR #1453). -->
<template>
  <div class="auto-speed" role="group" :aria-label="label">
    <span aria-live="polite">{{ label }}</span>
    <button type="button" :title="t('map.cruiseSlower', { step })" @click="adjust(-1)">&minus;{{ step }}</button>
    <button type="button" :title="t('map.cruiseFaster', { step })" @click="adjust(1)">+{{ step }}</button>
    <button v-if="shown" type="button" :title="t('map.cruiseReset')" @click="adjust(0)">&#8634;</button>
    <span v-if="failed" role="alert">{{ t('map.cruiseFailed') }}</span>
  </div>
</template>

<script setup>
import { computed, ref } from "vue"
import { t } from "./i18n.js"

// offset: the saved offset in mph; metric: the game's own unit (gps.lua's metric)
const props = defineProps({ offset: { type: Number, default: 0 }, metric: Boolean, sendLua: { type: Function, required: true } })
const emit = defineEmits(["change"])
const failed = ref(false)
const unit = computed(() => props.metric ? "km/h" : "mph")
const step = computed(() => `${props.metric ? 10 : 5} ${unit.value}`)
const shown = computed(() => Math.round(props.offset * (props.metric ? 1.609344 : 1)))
const label = computed(() => shown.value
  ? t("map.cruiseOffset", { offset: `${shown.value < 0 ? "\u2212" : "+"}${Math.abs(shown.value)} ${unit.value}` })
  : t("map.cruiseLimit"))
function adjust(dir) {
  props.sendLua(`beamngEarth_settings and beamngEarth_settings.uiGpsSpeedOffset(${dir}) or nil`, r => {
    failed.value = !(r && r.ok)
    if (!failed.value) emit("change", r.value)
  })
}
</script>

<style scoped>
.auto-speed { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 8px; font-size: 12px; }
.auto-speed button { color: inherit; background: #ffffff12; border: 1px solid #ffffff40; border-radius: 4px; padding: 4px 8px; font: inherit; cursor: pointer; }
.auto-speed button:hover { background: #ffffff28; }
</style>
