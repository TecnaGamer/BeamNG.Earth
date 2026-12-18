<template>
  <div>
    <div><a href="https://www.mapillary.com/" @click.prevent="openLink('https://www.mapillary.com/')">{{
      criticalText("settings.item.mapillaryAccess.credit", "Data from Mapillary")
    }}</a></div>
    <div class="controls">
      <input v-model="entry" type="password" :aria-label="t('settings.item.mapillaryAccess.name')" maxlength="4096"
        autocomplete="off" spellcheck="false" :placeholder="t('settings.item.mapillaryAccess.prompt')"
        @focus="typing(true)" @blur="typing(false)" @keydown.enter.stop.prevent="entry.trim() && save(entry)" />
      <BngButton :accent="ACCENTS.main" :disabled="busy || !entry.trim()" @click="save(entry)">{{ criticalText("settings.item.mapillaryAccess.save", "Save token") }}</BngButton>
      <BngButton v-if="mode === 'saved'" :accent="ACCENTS.main" :disabled="busy || !!entry.trim()"
        @click="apply('uiMapillaryEnable()', 'enabled')">{{ criticalText("settings.item.mapillaryAccess.enable", "Enable downloads") }}</BngButton>
      <BngButton :accent="ACCENTS.outlined" :disabled="busy || mode === 'rules' || mode === 'default'" @click="save('')">{{ criticalText("settings.item.mapillaryAccess.disable", "Disable Mapillary") }}</BngButton>
    </div>
    <div role="status">
      {{ error ? t(error) : t(hints[mode]) }}
      <span v-if="changed">{{ t("settings.item.mapillaryAccess.restart") }}</span>
    </div>
    <BngButton v-if="changed && status.restart?.restartable && !status.restart.busy" :accent="ACCENTS.outlined"
      @click="restartServer">{{ criticalText("settings.restartWorldServer", "Restart world server") }}</BngButton>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from "vue"
import { BngButton, ACCENTS } from "@/common/components/base"
import { t, criticalText } from "./i18n.js"
import { engineLua, openLink, restartServer, status, typing } from "./earthSettingsStore.js"

const entry = ref("")
const mode = ref("default")
const busy = ref(false)
const changed = ref(false)
const error = ref("")
const hints = {
  default: "settings.item.mapillaryAccess.off",
  saved: "settings.item.mapillaryAccess.saved",
  enabled: "settings.item.mapillaryAccess.enabled",
  rules: "settings.item.mapillaryAccess.off",
}
onMounted(() => engineLua("beamngEarth_settings and beamngEarth_settings.uiMapillaryStatus()", value => {
  if (!changed.value && Object.hasOwn(hints, value)) mode.value = value
}))
onBeforeUnmount(() => { entry.value = ""; typing(false) })
function save(raw) {
  const token = raw.trim()
  if (busy.value || (raw && !token)) return
  if (token && !/^[!-~]{1,4096}$/.test(token)) {
    error.value = "settings.item.mapillaryAccess.invalid"
    return
  }
  apply(`uiMapillarySet(${JSON.stringify(token)})`, token ? "saved" : "rules")
}
function apply(command, next) {
  if (busy.value) return
  busy.value = true
  engineLua(`beamngEarth_settings and beamngEarth_settings.${command}`, result => {
    busy.value = false
    if (!result?.ok) {
      error.value = "settings.item.mapillaryAccess.failed"
      return
    }
    entry.value = ""
    mode.value = next
    changed.value = true
    error.value = ""
  })
}
</script>

<style scoped>
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5em; }
input { flex: 1 1 14em; min-width: 8em; padding: 0.45em; font: inherit; }
</style>
