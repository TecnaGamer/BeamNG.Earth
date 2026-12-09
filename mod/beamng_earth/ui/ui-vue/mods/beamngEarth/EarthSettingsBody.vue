<template>
  <!-- One page of BeamNG.Earth's settings (earthSettingsStore.js: the schema and the shared state): its presets and
       rows, the game's own BngRow / BngSelect / BngSwitch ... Shown in the pause menu's BeamNG.Earth tab
       (EarthSettingsPage.vue) and in the full settings page (EarthSettings.vue). -->
  <div class="earth-main">
    <BngCardHeading>{{ category.name }}</BngCardHeading>
    <div v-if="category.intro" class="earth-intro">{{ category.intro }}</div>

    <!-- Restart world server: a setting read only at the server's start differs from its start-time value, or a restart
         is under way (earthRestart.js; settings.uiRestartServer) -->
    <div v-if="restart.show" class="earth-restart" :class="'is-' + restart.level">
      <div class="earth-restart-text">
        <div>{{ restart.text }}</div>
        <div v-if="restart.note" class="earth-note">{{ restart.note }}</div>
      </div>
      <BngButton v-if="restart.button" :accent="ACCENTS.main" @click="restartServer">Restart world server</BngButton>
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
        >{{ p.name }}</BngButton>
      </div>
      <div class="earth-intro">
        {{ config.quality === "custom" ? "Custom: your own mix of the settings below." : presetLine }}
        <template v-if="detectedPick"> Recommended for this computer: {{ presetName(detectedPick) }}.</template>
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
      <template #label>{{ item.name }}<span v-if="item.type === 'hex' && hexError"> · Enter a six-digit hex color</span></template>

      <BngSelect
        v-if="item.type === 'select'"
        :value="valueOf(item)"
        :options="item.options"
        :config="optionConfig"
        @valueChanged="val => selectOption(item, val)"
      />
      <!-- a switch; with a consent text (the live air traffic) what is sent and to whom shows below the row, the switch stays (off) -->
      <div v-else-if="item.type === 'bool'" class="earth-inline">
        <BngSwitch
          :modelValue="config[item.id] === true"
          @update:modelValue="val => onSwitchChange(item, val)"
        />
        <span v-if="item.consent && airPending" class="earth-value">Starting...</span>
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
        <BngButton v-for="l in item.links" :key="l.url" :accent="ACCENTS.outlined" @click="openLink(l.url)">{{ l.label }}</BngButton>
      </div>
      <div v-else-if="item.type === 'contributors'" class="earth-people">
        <span
          v-for="c in CONTRIBUTORS"
          :key="c.login"
          class="earth-person"
          tabindex="0"
          :title="'github.com/' + c.login + (c.prs.length ? ' (' + c.prs.length + (c.prs.length === 1 ? ' pull request)' : ' pull requests)') : ' (commits merged)')"
          @click="openLink('https://github.com/' + c.login)"
          @keydown.enter="openLink('https://github.com/' + c.login)"
        >{{ c.login }}</span>
      </div>
      <BngButton v-else-if="item.type === 'feedback'" :accent="ACCENTS.outlined" @click="openFeedback(item.what)">{{ item.label }}</BngButton>

      <!-- Clear cache: asks in the row first -->
      <div v-else-if="item.type === 'action'" class="earth-inline">
        <span v-if="cacheConfirm" class="earth-value">Delete the downloaded elevation and imagery?</span>
        <span v-else-if="cacheResult" class="earth-value">{{ cacheResult }}</span>
        <BngButton v-if="cacheConfirm" :accent="ACCENTS.main" @click="confirmClearCache">Clear</BngButton>
        <BngButton v-if="cacheConfirm" :accent="ACCENTS.outlined" @click="cancelClearCache">Cancel</BngButton>
        <BngButton v-else :accent="ACCENTS.outlined" :disabled="cacheBusy" @click="askClearCache">{{ cacheBusy ? "Clearing..." : "Clear cache" }}</BngButton>
      </div>

      <!-- A path: the system's window, or typed -->
      <div v-else-if="item.type === 'path'" class="earth-path">
        <div class="earth-inline">
          <BngInput
            class="earth-path-input"
            v-model="pathText[item.what]"
            :placeholder="item.placeholder"
            @focus="typing(true)"
            @blur="typing(false)"
            @keydown.enter.stop.prevent="usePath(item)"
          />
          <BngButton :accent="ACCENTS.outlined" :disabled="!!pathBusy || !(pathText[item.what] || '').trim()" @click="usePath(item)">Use</BngButton>
          <BngButton :accent="ACCENTS.outlined" :disabled="!!pathBusy" @click="sendPath(item, true)">{{ pathBusy === item.what && pathPick ? "Window open..." : "Change..." }}</BngButton>
        </div>
        <div class="earth-note" :class="{ 'is-error': pathMsg[item.what] && !pathMsg[item.what].ok }">{{ pathNote(item) }}</div>
      </div>
    </BngRow>
    <!-- The consent box: a sibling below its row, not in the row's slot. The game's BngRow (bngRow.vue) keeps ONE
         registered control, the latest; a BngButton in its slot registers itself and takes it from the switch (a click
         on the switch then ran Cancel, and closing the box left the row with none, so the label and controller OK did
         nothing). Out here the buttons find no row and are ordinary buttons (Codex r342air). -->
    <div v-if="item.type === 'bool' && consentAsk === item.id" :ref="el => { consentBox = el }" class="earth-consent">
      <div>Turning this on sends your approximate area (a point on a grid about 17 miles / 28 km wide, never your exact position) about every 15 seconds to adsb.lol, and to airplanes.live or adsb.fi when adsb.lol is busy, only while you are in the world. These services see your internet address, as any website does. Flight routes, if you turn them on, send flight numbers to adsbdb.com. Turn it off at any time to stop.</div>
      <div class="earth-inline">
        <BngButton :accent="ACCENTS.main" @click="acceptConsent">Turn on</BngButton>
        <BngButton :accent="ACCENTS.outlined" @click="cancelConsent">Cancel</BngButton>
      </div>
    </div>
    </template>

    <!-- Developer: the overlay presets (session only) -->
    <div v-if="category.devPresets" class="earth-presets">
      <BngButton
        v-for="p in devPresets"
        :key="p.id"
        :accent="dev.lastPreset === p.id && dev.active ? ACCENTS.main : ACCENTS.outlined"
        @click="applyDevPreset(p.id)"
      >{{ p.label }}</BngButton>
    </div>
  </div>
</template>

<script setup>
import { computed, reactive, ref, watch, nextTick } from "vue"
import { BngButton, BngSwitch, BngSlider, BngInput, BngSelect, BngRow, BngCardHeading, ACCENTS } from "@/common/components/base"
import {
  config, dev, help, restart, restartServer, saveError, qualityPresets, devPresets, presetLine, detectedPick, optionConfig, categoryNamed, visibleItems,
  cacheConfirm, cacheBusy, cacheResult, pathText, pathBusy, pathPick, pathMsg,
  setQuality, presetName, valueOf, onHexEnter, selectOption, onSwitchChange, onSliderChange, onNumberEnter, onDevChange, infoValue,
  openFeedback, openLink,
  confirmClearCache, askClearCache, usePath, sendPath, pathNote, typing, applyDevPreset,
  consentAsk, acceptConsent, cancelConsent, airPending,
} from "./earthSettingsStore.js"
import { CONTRIBUTORS } from "./contributors.js"
import EarthAddons from "./EarthAddons.vue"

const props = defineProps({
  page: { type: String, default: "Graphics" },     // the page's name (settingsSchema's)
})

const category = computed(() => categoryNamed(props.page))
const rows = computed(() => visibleItems(category.value))

function setHelp(item) { help.value = item }
function cancelClearCache() { cacheConfirm.value = false }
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
