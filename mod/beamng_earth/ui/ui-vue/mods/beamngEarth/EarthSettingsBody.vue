<template>
  <!-- One page of BeamNG.Earth's settings (earthSettingsStore.js: the schema and the shared state): its presets and
       rows, the game's own BngRow / BngSelect / BngSwitch ... Shown in the pause menu's BeamNG.Earth tab
       (EarthSettingsPage.vue) and in the full settings page (EarthSettings.vue). -->
  <div class="earth-main" :dir="direction">
    <BngCardHeading>{{ pageLabel(category) }}</BngCardHeading>
    <div v-if="category.intro" class="earth-intro">{{ settingText(category.intro) }}</div>

    <!-- Restart world server: a setting read only at the server's start differs from its start-time value, or a restart
         is under way (earthRestart.js; settings.uiRestartServer) -->
    <div v-if="restart.show" class="earth-restart" :class="'is-' + restart.level">
      <div class="earth-restart-text">
        <div>{{ restart.text }}</div>
        <div v-if="restart.note" class="earth-note">{{ restart.note }}</div>
      </div>
      <BngButton v-if="restart.button" :accent="ACCENTS.main" @click="restartServer">{{ criticalText("settings.restartWorldServer", "Restart world server") }}</BngButton>
    </div>

    <!-- A change the settings file did not keep (settings.lua M.commit: a setting read at the server's start keeps its
         saved value; Codex r279-flip3 #3) -->
    <div v-if="saveError" class="earth-restart is-warn">
      <div class="earth-restart-text"><div>{{ saveError }}</div></div>
    </div>

    <!-- Quality presets: one press sets every setting below; changing one makes it Custom -->
    <template v-if="category.presets">
      <div class="earth-presets">
        <BngButton
          v-for="p in qualityPresets"
          :key="p.id"
          class="earth-preset"
          :accent="config.quality === p.id ? ACCENTS.main : ACCENTS.outlined"
          @click="setQuality(p.id)"
          @mouseenter="setHelp(p)"
          @focusin="setHelp(p)"
        >{{ t(p.name) }}</BngButton>
      </div>
      <div class="earth-intro">
        {{ config.quality === "custom" ? t('settings.customPreset') : presetLine }}
        <template v-if="detectedPick"> {{ t('settings.recommendedForThisComputer', { presetName: presetName(detectedPick) }) }}</template>
      </div>
    </template>

    <!-- Add-ons: the page is the add-ons' own view (EarthAddons.vue) -->
    <EarthAddons v-if="category.addons" />

    <template v-for="item in rows" :key="item.id">
    <BngRow
      class="earth-row"
      :vertical="item.type === 'text' || item.type === 'path' || item.type === 'contributors'"
      @mouseenter="setHelp(item)"
      @focusin="setHelp(item)"
    >
      <template #label>{{ settingText(item.name) }}<span v-if="item.type === 'hex' && hexError"> · {{ t('settings.roadColorInvalid') }}</span></template>

      <BngSelect
        v-if="item.type === 'select'"
        :value="valueOf(item)"
        :options="item.options"
        :config="optionConfig"
        @valueChanged="val => selectOption(item, val)"
      />
      <!-- the GPS voice: the system's voices for the language (gpsVoice.js); one that is gone shows as Auto, as it is used -->
      <BngSelect
        v-else-if="item.type === 'voice'"
        :value="shownVoice(item)"
        :options="voiceChoices"
        :config="languageOptionConfig"
        @valueChanged="val => chooseVoice(item, val)"
      />
      <div v-else-if="item.type === 'voicetest'" class="earth-inline">
        <span v-if="config.navVoice === 'voice' && !voices.length" class="earth-value">{{ t('settings.noVoice') }}</span>
        <BngButton :accent="ACCENTS.outlined" @click="testVoice">{{ t('settings.test') }}</BngButton>
      </div>
      <!-- a switch; with a consent text (the live air traffic) what is sent and to whom shows below the row, the switch stays (off) -->
      <div v-else-if="item.type === 'bool'" class="earth-inline">
        <BngSwitch
          :modelValue="config[item.id] === true"
          :disabled="switchLocked(item)"
          @update:modelValue="val => onSwitchChange(item, val)"
        />
        <span v-if="item.consent && airPending" class="earth-value">{{ criticalText("settings.airTraffic.starting", "Starting...") }}</span>
      </div>
      <BngSlider
        v-else-if="item.type === 'float'"
        :min="item.min"
        :max="item.max"
        :step="item.step || 0.01"
        :modelValue="config[item.id]"
        @update:modelValue="val => onSliderChange(item, val)"
        :with-input="true"
      />
      <BngInput
        v-else-if="item.type === 'hex'"
        class="earth-number-input"
        :modelValue="hexText ?? config[item.id]"
        @update:modelValue="val => { hexText = val; hexError = false }"
        @focus="typing(true)"
        @blur="typing(false); applyHex(item)"
        @keydown.enter.stop.prevent="applyHex(item)"
      />
      <div v-else-if="item.type === 'number'" class="earth-inline">
        <BngInput
          class="earth-number-input"
          :modelValue="numberText[item.id] ?? String(config[item.id] ?? '')"
          @update:modelValue="val => (numberText[item.id] = val)"
          @focus="typing(true)"
          @blur="typing(false); applyNumber(item)"
          @keydown.enter.stop.prevent="applyNumber(item)"
        />
        <span v-if="item.unit" class="earth-value">{{ item.unit }}</span>
      </div>
      <BngSwitch
        v-else-if="item.type === 'dev'"
        :modelValue="dev.on[item.id] === true"
        @update:modelValue="val => onDevChange(item, val)"
      />
      <span v-else-if="item.type === 'info'" class="earth-value">{{ infoValue(item) }}</span>
      <div v-else-if="item.type === 'text'" class="earth-text">{{ infoValue(item) }}</div>
      <div v-else-if="item.type === 'links'" class="earth-links">
        <BngButton v-for="l in item.links" :key="l.url" :accent="ACCENTS.outlined" @click="openLink(l.url)">{{ settingText(l.label) }}</BngButton>
      </div>
      <div v-else-if="item.type === 'contributors'" class="earth-people">
        <span
          v-for="c in CONTRIBUTORS"
          :key="c.login"
          class="earth-person"
          tabindex="0"
          :title="'github.com/' + c.login + ' (' + (c.prs.length ? t('settings.contributorPullRequests', { count: c.prs.length }) : t('settings.contributorCommits')) + ')' "
          @click="openLink('https://github.com/' + c.login)"
          @keydown.enter="openLink('https://github.com/' + c.login)"
        >{{ c.login }}</span>
      </div>
      <BngButton v-else-if="item.type === 'feedback'" :accent="ACCENTS.outlined" @click="openFeedback(item.what)">{{ t(item.label) }}</BngButton>

      <!-- Keep the row's single registered controller action on the opener. -->
      <div v-else-if="item.type === 'action'" class="earth-inline">
        <span v-if="cacheResult" class="earth-value">{{ cacheResult }}</span>
        <BngButton :accent="ACCENTS.outlined" :disabled="cacheBusy || cacheConfirm" @click="askClearCache">{{ cacheBusy ? criticalText("settings.cacheClearing", "Clearing...") : criticalText("settings.item.cacheClear.name", "Clear cache") }}</BngButton>
      </div>

      <!-- A path: the system's window, or typed -->
      <div v-else-if="item.type === 'path'" class="earth-path">
        <div class="earth-inline">
          <BngInput
            class="earth-path-input"
            v-model="pathText[item.what]"
            :placeholder="t(item.placeholder)"
            @focus="typing(true)"
            @blur="typing(false)"
            @keydown.enter.stop.prevent="usePath(item)"
          />
          <BngButton :accent="ACCENTS.outlined" :disabled="!!pathBusy || !(pathText[item.what] || '').trim()" @click="usePath(item)">{{ t('settings.use') }}</BngButton>
          <BngButton :accent="ACCENTS.outlined" :disabled="!!pathBusy" @click="sendPath(item, true)">{{ pathBusy === item.what && pathPick ? t('settings.pathWindowOpen') : t('settings.pathChange') }}</BngButton>
        </div>
        <div class="earth-note" :class="{ 'is-error': pathMsg[item.what] && !pathMsg[item.what].ok }">{{ pathNote(item) }}</div>
      </div>
    </BngRow>
    <div v-if="item.id === 'cacheClear' && cacheConfirm" ref="cacheDialog" class="earth-consent" tabindex="-1"
         @keydown.esc.stop.prevent="cancelClearCache">
      <span class="earth-value" data-confirmation="warning">{{ cacheCopy.warning }}</span>
      <div class="earth-inline">
        <BngButton :accent="ACCENTS.main" @click="confirmClearCache()"><span data-confirmation="accept">{{ cacheCopy.accept }}</span></BngButton>
        <BngButton :accent="ACCENTS.outlined" @click="cancelClearCache"><span data-confirmation="cancel">{{ cacheCopy.cancel }}</span></BngButton>
      </div>
    </div>
    <!-- The consent box: a sibling below its row, not in the row's slot. The game's BngRow (bngRow.vue) keeps ONE
         registered control, the latest; a BngButton in its slot registers itself and takes it from the switch (a click
         on the switch then ran Cancel, and closing the box left the row with none, so the label and controller OK did
         nothing). Out here the buttons find no row and are ordinary buttons (Codex r342air). -->
    <div v-if="item.type === 'bool' && consentAsk === item.id" :ref="el => { consentBox = el }" class="earth-consent" @keydown.esc.stop.prevent="cancelConsent">
      <div data-confirmation="warning">{{ airConsentCopy.warning }}</div>
      <div class="earth-inline">
        <BngButton :accent="ACCENTS.main" @click="acceptConsent"><span data-confirmation="accept">{{ airConsentCopy.accept }}</span></BngButton>
        <BngButton :accent="ACCENTS.outlined" @click="cancelConsent"><span data-confirmation="cancel">{{ airConsentCopy.cancel }}</span></BngButton>
      </div>
    </div>
    </template>

    <BngRow v-if="category.name === 'Interface'" class="earth-row">
      <template #label>{{ t('settings.language.label') }}</template>
      <BngSelect
        :value="preference"
        :options="localeChoices"
        :config="languageOptionConfig"
        @valueChanged="chooseLanguage"
      />
    </BngRow>

    <!-- Developer: the overlay presets (session only) -->
    <div v-if="category.devPresets" class="earth-presets">
      <BngButton
        v-for="p in devPresets"
        :key="p.id"
        :accent="dev.lastPreset === p.id && dev.active ? ACCENTS.main : ACCENTS.outlined"
        @click="applyDevPreset(p.id)"
      >{{ t(p.label) }}</BngButton>
    </div>
  </div>
</template>

<script setup>
import { t, criticalText, confirmationShown, direction, language, preference, languageOptions, chooseLanguage } from "./i18n.js"
import { computed, reactive, ref, watch, nextTick, onMounted, onUnmounted } from "vue"
import { BngButton, BngSwitch, BngSlider, BngInput, BngSelect, BngRow, BngCardHeading, ACCENTS } from "@/common/components/base"
import {
  config, dev, help, restart, restartServer, saveError, qualityPresets, devPresets, presetLine, detectedPick, optionConfig, categoryNamed, visibleItems,
  pageLabel, settingText,
  cacheCopy, cacheConfirm, cacheBusy, cacheResult, pathText, pathBusy, pathPick, pathMsg,
  setQuality, presetName, valueOf, onHexEnter, selectOption, onSwitchChange, switchLocked, onSliderChange, onNumberEnter, onDevChange, infoValue,
  openFeedback, openLink, testVoice,
  confirmClearCache as clearCacheWithNotice, cancelClearCache, askClearCache, usePath, sendPath, pathNote, typing, applyDevPreset,
  consentAsk, acceptConsent as acceptAirTraffic, cancelConsent, airPending,
} from "./earthSettingsStore.js"
import { voiceNames, onVoices } from "./gpsVoice.js"
import { CONTRIBUTORS } from "./contributors.js"
import EarthAddons from "./EarthAddons.vue"

const props = defineProps({
  page: { type: String, default: "Graphics" },     // the page's name (settingsSchema's)
})

const category = computed(() => categoryNamed(props.page))
const rows = computed(() => visibleItems(category.value))
const localeChoices = computed(() => [{ value: "auto", label: t("settings.language.automatic") }, ...languageOptions.value])
const languageOptionConfig = { value: option => option.value, label: option => option.label }

// the GPS voice's list: read again when the browser has more voices, or the language changed
const voices = ref([])
const voiceChoices = computed(() => [{ value: "", label: t("settings.option.auto") }, ...voices.value.map(name => ({ value: name, label: name }))])
const shownVoice = item => voices.value.includes(config.value[item.id]) ? config.value[item.id] : ""
// (only a choice of the player's: a list that arrives late, or another language's, must not write over the saved voice)
function chooseVoice(item, val) { if (val !== shownVoice(item)) selectOption(item, val) }
const readVoices = () => { voices.value = voiceNames(language.value) }
watch(language, readVoices, { immediate: true })
let voicesOff = null
onMounted(() => { voicesOff = onVoices(readVoices); readVoices() })
onUnmounted(() => voicesOff?.())

function setHelp(item) { help.value = item }
const cacheDialog = ref([])
function confirmClearCache() { clearCacheWithNotice(cacheDialog.value?.[0]) }
watch(cacheConfirm, opened => {
  if (opened) nextTick(() => cacheDialog.value?.[0]?.focus())
})
watch(() => category.value?.name, cancelClearCache)
onUnmounted(cancelClearCache)
// typed numbers (type "number"): the text being typed per setting, until Enter or leaving the box applies it
const hexText = ref(null)
const hexError = ref(false)
function applyHex(item) {
  if (hexText.value === null) return
  hexError.value = !onHexEnter(item, hexText.value)
  if (!hexError.value) hexText.value = null
}
const numberText = reactive({})
// the consent box below the air traffic row: scrolled into view when it opens (null again once it closes)
let consentBox = null
const airConsentCopy = computed(() => ({
  warning: criticalText("settings.airTraffic.disclosure", "Turning this on sends your approximate area (a point on a grid about 17 miles / 28 km wide, never your exact position) about every 15 seconds to adsb.lol, and to airplanes.live or adsb.fi when adsb.lol is busy, only while you are in the world. These services see your internet address, as any website does. Flight routes, if you turn them on, send flight numbers to adsbdb.com. Turn it off at any time to stop."),
  accept: criticalText("addons.turnOn", "Turn on"),
  cancel: criticalText("settings.cancel", "Cancel"),
}))
function acceptConsent() {
  if (confirmationShown(consentBox, airConsentCopy.value)) acceptAirTraffic()
}
watch(consentAsk, id => {
  if (!id) return
  nextTick(() => { if (consentBox && consentBox.scrollIntoView) consentBox.scrollIntoView({ block: "nearest", behavior: "smooth" }) })
})
function applyNumber(item) {
  const t = numberText[item.id]
  if (t === undefined) return
  onNumberEnter(item, t)
  delete numberText[item.id]          // (shows the value in use again: the clamped one, or the old one after a bad entry)
}
</script>

<style scoped lang="scss">
/* Only spacing: the cards, rows and controls are the game's own */
.earth-number-input { width: 7em; }
.earth-main {
  display: flex;
  flex-direction: column;
  gap: 0.25em;
  max-height: 80vh;
  overflow-y: auto;
  padding: 0.5em 0.75em 1em;
}

.earth-intro,
.earth-note {
  font-size: 0.9em;
  color: var(--bng-cool-gray-300, #bbb);
  padding: 0.2em 0.25em 0.5em;
}

.earth-note.is-error { color: var(--bng-add-red-400, #f88); }

.earth-consent {
  display: flex;
  flex-direction: column;
  gap: 0.5em;
  padding: 0.5em 0.75em;
  border-left: 0.25em solid var(--bng-orange-500, #f60);
  background: rgba(255, 102, 0, 0.12);
}

.earth-restart {
  display: flex;
  align-items: center;
  gap: 0.75em;
  margin: 0.25em 0 0.5em;
  padding: 0.5em 0.75em;
  border-radius: 0.3em;
  border-left: 0.25em solid var(--bng-orange-500, #f60);
  background: rgba(255, 102, 0, 0.12);
  .earth-restart-text { flex: 1 1 auto; min-width: 0; }
  .earth-note { padding: 0.2em 0 0; }
  &.is-warn { border-left-color: var(--bng-add-red-400, #f88); background: rgba(255, 80, 80, 0.12); }
  &.is-ok { border-left-color: var(--bng-add-green-400, #6c6); background: rgba(80, 200, 80, 0.12); }
}

.earth-presets {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(5.5em, 1fr));     /* (5 in a row on the full page, fewer in the pause menu's card) */
  gap: 0.5em;
  padding: 0.25em 0 0.5em;
}

.earth-value { color: var(--bng-cool-gray-200, #ccc); text-align: right; }

.earth-people {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35em 0.5em;
}
.earth-person {
  padding: 0.15em 0.55em;
  border-radius: 0.3em;
  font-size: 0.9em;
  background: rgba(255, 255, 255, 0.08);
  color: var(--bng-cool-gray-100, #e6e6e6);
  cursor: pointer;
}
.earth-person:hover, .earth-person:focus { background: rgba(255, 102, 0, 0.35); outline: none; }

.earth-text {
  white-space: pre-wrap;
  font-size: 0.9em;
  line-height: 1.35;
  color: var(--bng-cool-gray-200, #ccc);
}

/* the pause menu's card is the game's (layoutMenu.vue: clamp(21em, 25vw, 28em)): ours wider, so the rows' values and
   the About page's buttons fit beside their labels (the user, 2026-11-05: "Buttons overlap with text") */
:global(.menu-content-card-1:has(.earth-main)) {
  width: clamp(28em, 40vw, 42em) !important;   /* (the game's rule is more specific: its scoped layout selectors) */
}

.earth-links {
  /* the game's buttons are 6em wide at least, with a margin: three of them took 320 px of the label's 313 (Ko-fi went
     to a second line, 2026-11-05); 4.5em and no margin fit all three in one line */
  --bng-button-min-width: 4.5em;
  --bng-button-custom-margin: 0;
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 0.5em;
  flex: 1 1 auto;
  min-width: 0;
}

.earth-inline {
  display: flex;
  align-items: center;
  gap: 0.5em;
}

.earth-path {
  display: flex;
  flex-direction: column;
  width: 100%;

  .earth-path-input { flex: 1 1 auto; min-width: 0; }
}
</style>
