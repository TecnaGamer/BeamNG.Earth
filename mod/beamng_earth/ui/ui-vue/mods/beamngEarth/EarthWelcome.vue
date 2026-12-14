<template>
  <!-- A one-time welcome (the user, 2026-10-15: "add a 1 time popup with info about this project"): what it is,
       the companion server, the keys, credits. Shown once per WELCOME_VERSION by settings.lua; again from the
       settings page's "Show welcome". -->
  <div class="earth-welcome" :dir="direction" @keydown.esc.stop.prevent="dismiss" tabindex="-1" ref="rootEl">
    <div class="card">
      <div class="head">
        <svg class="globe" viewBox="0 0 48 48" aria-hidden="true">
          <circle cx="24" cy="24" r="21" fill="#2a6fb0" stroke="#9fd3ff" stroke-width="2"/>
          <ellipse cx="24" cy="24" rx="9" ry="21" fill="none" stroke="#9fd3ff" stroke-width="1.6"/>
          <path d="M3 24h42M7 13h34M7 35h34" stroke="#9fd3ff" stroke-width="1.6" fill="none"/>
          <path d="M14 15c4 1 6 4 5 8s-5 4-6 9M30 12c-2 4 1 7 5 8s5 6 3 10" stroke="#7fd08a" stroke-width="3" fill="none"
                stroke-linecap="round"/>
        </svg>
        <div>
          <div class="title">{{ welcomeTitle || "Welcome to BeamNG.Earth" }}</div>
          <div v-if="welcomeTitle" class="sub">{{ t('welcome.driveAnywhereOnTheReal') }}</div>
        </div>
      </div>

      <div v-if="welcomeTitle" class="server" :class="{ ok: connected, bad: connected === false }">
        <span class="dot"></span>
        <span v-if="connected">{{ t('welcome.worldServerConnectedTheWorld') }}</span>
        <span v-else-if="connected === false">{{ t('welcome.worldServerNotRunningStart') }} <b>{{ t('welcome.runServer') }}</b> {{ t('welcome.windowsOr') }} <b>{{ t('welcome.runServerSh') }}</b> {{ t('welcome.linuxFromTheBeamNGEarth') }}</span>
        <span v-else>{{ t('welcome.checkingTheWorldServer') }}</span>
      </div>

      <div v-if="welcomeTitle" class="cols">
        <div class="col">
          <div class="h">{{ t('welcome.howItWorks') }}</div>
          <p>{{ t('welcome.aSmallCompanionProgramOn') }}</p>
          <p>{{ t('welcome.aPlaceYouVisitFor') }}</p>
          <div class="h">{{ t('welcome.gettingAround') }}</div>
          <ul>
            <li><b>M</b>{{ t('welcome.theWorldMapSearchAn') }}</li>
            <li><b>{{ t('welcome.autodrive') }}</b> {{ t('welcome.onTheGPSBarThe') }}</li>
            <li><b>{{ t('welcome.places') }}</b> {{ t('welcome.onTheMapSaveSpots') }}</li>
          </ul>
        </div>
        <div class="col">
          <div class="h">{{ t('welcome.helpMakeItBetter') }}</div>
          <ul>
            <li><b>{{ t('welcome.ctrlShiftE') }}</b>{{ t('welcome.reportAProblemHereA') }}</li>
            <li><b>{{ t('welcome.ctrlShiftY') }}</b>{{ t('welcome.recordA30SecondPerformance') }}</li>
          </ul>
          <div class="h">{{ t('welcome.settings') }}</div>
          <p>{{ t('welcome.pauseMenuMods') }} <b>BeamNG.Earth</b>{{ t('welcome.viewDistanceWeatherAndSky') }}</p>
          <div class="h">{{ t('welcome.data') }}</div>
          <p class="small">{{ t('welcome.imageryElevationAndMapData') }}</p>
          <p class="small preview">{{ t('welcome.aBetaExpectSomeRough') }}</p>
        </div>
      </div>

      <!-- The telemetry choice (the user, 2026-11-08: "give all players a popup and let them choose before playing";
           TELEMETRY.md): a button saves the displayed choice. The boxes start as this computer's region says
           (settings.uiPrivacy: nothing ticked in the EU / EEA and a few other places, performance unticked in some). -->
      <div class="privacy" :class="{ ask: privacy.needed }">
        <div class="h"><span data-consent-text="heading">{{ consentCopy.heading }}</span><span v-if="privacy.needed" class="badge">{{ translated('welcome.yourChoice') || "your choice" }}</span></div>
        <p class="small"><span data-consent-text="summary">{{ consentCopy.summary }}</span>
          <a href="#" @click.prevent="openLink(DOC_URL)" data-consent-text="policy">{{ consentCopy.policy }}</a></p>
        <label class="tick"><input type="checkbox" @change="touch" v-model="privacy.telemetry" :disabled="!disclosureReady"/>
          <span><b data-consent-text="usage">{{ consentCopy.usage }}</b><span data-consent-text="usageDetails">{{ consentCopy.usageDetails }}</span></span></label>
        <label class="tick sub" :class="{ off: !privacy.telemetry }">
          <input type="checkbox" @change="touch" v-model="privacy.perf" :disabled="!disclosureReady || !privacy.telemetry"/>
          <span><b data-consent-text="performance">{{ consentCopy.performance }}</b><span data-consent-text="performanceDetails">{{ consentCopy.performanceDetails }}</span></span></label>
        <label class="tick sub" :class="{ off: !privacy.telemetry }">
          <input type="checkbox" @change="touch" v-model="privacy.net" :disabled="!disclosureReady || !privacy.telemetry"/>
          <span><b data-consent-text="network">{{ consentCopy.network }}</b><span data-consent-text="networkDetails">{{ consentCopy.networkDetails }}</span></span></label>
      </div>

      <div class="btns">
        <button class="btn" @click="openMap" :disabled="!disclosureReady" data-consent-text="map">{{ consentCopy.map }}</button>
        <button class="btn primary" @click="done" :disabled="!disclosureReady" data-consent-text="drive">{{ consentCopy.drive }}</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { t, direction, confirmationShown, readable } from "./i18n.js"
import { ref, reactive, computed, onMounted, onUnmounted, nextTick, watchPostEffect } from "vue"
import { openLink } from "./earthSettingsStore.js"

const DOC_URL = "https://github.com/TecnaGamer/BeamNG.Earth/blob/main/TELEMETRY.md"
const rootEl = ref(null)
const connected = ref(null)
const privacy = reactive({ needed: false, telemetry: false, perf: false, net: false })
const privacyLoaded = ref(false)
const disclosureReady = ref(false)
const REPLY_TIMEOUT_MS = 4000
let timer = null
let closed = false

// Keep this disclosure usable even when every catalog request fails. A catalog text with no visible letter or digit
// (only punctuation, or an invisible filler such as U+3164) is not a disclosure: the built-in English one is shown
// instead (i18nCore readable, the rule the Lua side shares).
function translated(key) {
  const text = t(key)
  return readable(text, key) ? text : ""
}
const welcomeTitle = computed(() => translated("welcome.welcomeToBeamNGEarth"))
const consentCopy = computed(() => ({
  heading: translated("welcome.anonymousStatistics") || "Anonymous statistics",
  summary: translated("welcome.beamNGEarthCanSendSmall") ||
    "BeamNG.Earth can send small anonymous reports to our server every 5 minutes. " +
    "They never say who or where you are: no name, account, address, coordinates or places. " +
    "They show how many people play, keep the free map services from being overloaded, and tell us what makes the game slow or crash. " +
    "Choose whether and what to send. You can change it any time in settings.",
  policy: translated("welcome.everythingWeCollectAndWhy") || "Everything we collect and why",
  usage: translated("welcome.usageStatistics") || "Usage statistics",
  usageDetails: translated("welcome.aRandomInstallIdThe") || ": a random install id, the app version, your operating system, whether the game and BeamMP are running. Unticked: nothing at all is sent.",
  performance: translated("welcome.performanceData") || "Performance data",
  performanceDetails: translated("welcome.frameRateAndHitchesWorld") || ": frame rate and hitches, world-building speed, your CPU / GPU model and settings, the kind of area (city, rural, ...) and error codes.",
  network: translated("welcome.networkLoad") || "Network load",
  networkDetails: translated("welcome.howManyRequestsWentTo") || ": how many requests went to each map-data service.",
  map: translated("welcome.openTheMap") || "Open the map",
  drive: translated("welcome.startDriving") || "Start driving",
}))

function disclosureIsRendered() {
  return !closed && privacyLoaded.value && confirmationShown(rootEl.value, consentCopy.value, "data-consent-text")
}
const stopDisclosure = watchPostEffect(() => { disclosureReady.value = disclosureIsRendered() })

function engineLua(script, cb) {
  if (window.bngApi && window.bngApi.engineLua) window.bngApi.engineLua(script, cb)
}
// the boxes as settings.uiPrivacy says; asked again each second until the server's hello named the region, unless
// the player already clicked one
let privacyKnown = false, privacyTouched = false
let privacyRequest = 0, privacyDeadline = 0
function touch() { privacyTouched = true }
function loadPrivacy() {
  const now = Date.now()
  if (closed || privacyKnown || privacyTouched || now < privacyDeadline) return
  const request = ++privacyRequest
  privacyDeadline = now + REPLY_TIMEOUT_MS
  engineLua("beamngEarth_settings and beamngEarth_settings.uiPrivacy and beamngEarth_settings.uiPrivacy() or nil", p => {
    if (closed || request !== privacyRequest || Date.now() >= privacyDeadline) return
    privacyDeadline = 0
    if (!p || privacyKnown || privacyTouched) return
    privacyKnown = !!p.known
    privacy.needed = !!p.needed
    privacy.telemetry = p.telemetry === true
    privacy.perf = p.perf === true
    privacy.net = p.net === true
    privacyLoaded.value = true
  })
}
let mapRequest = 0, mapDeadline = 0
function poll() {
  const now = Date.now()
  if (closed || now < mapDeadline) return
  const request = ++mapRequest
  mapDeadline = now + REPLY_TIMEOUT_MS
  engineLua("beamngEarth_settings and beamngEarth_settings.uiMapState and beamngEarth_settings.uiMapState() or nil", s => {
    if (closed || request !== mapRequest || Date.now() >= mapDeadline) return
    mapDeadline = 0
    connected.value = s ? !!s.connected : false
  })
}

function stopWaiting() {
  if (timer !== null) clearInterval(timer)
  timer = null
  window.removeEventListener?.("keydown", onKeyDown, true)
  stopDisclosure?.()
}

function close(state, choice = "") {
  if (closed) return
  closed = true
  stopWaiting()
  engineLua(`if beamngEarth_settings and beamngEarth_settings.uiWelcomeDone then beamngEarth_settings.uiWelcomeDone(${choice}) end; ` +
            `if beamngEarth_settings and beamngEarth_settings.navigate then beamngEarth_settings.navigate('${state}') ` +
            `else guihooks.trigger('ChangeState', {state = '${state}'}) end`)
}
// Only the buttons record consent, and only while the current disclosure is visible.
function confirm(state) {
  if (!disclosureReady.value || !disclosureIsRendered()) return
  const enabled = privacy.telemetry === true
  close(state, `{telemetry = ${enabled}, perf = ${enabled && privacy.perf === true}, net = ${enabled && privacy.net === true}}`)
}
function dismiss() { close("play") }
function done() { confirm("play") }
function openMap() { confirm("beamngEarthMap") }

function onKeyDown(event) {
  if (event.key !== "Escape" || closed) return
  event.preventDefault()
  event.stopPropagation()
  dismiss()
}

onMounted(() => {
  window.addEventListener?.("keydown", onKeyDown, true)
  poll()
  loadPrivacy()
  timer = setInterval(() => { poll(); loadPrivacy() }, 1000)
  nextTick(() => { if (!closed) rootEl.value?.focus() })
})
onUnmounted(() => { closed = true; stopWaiting() })
</script>

<style scoped>
.earth-welcome {
  position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
  background: rgba(8, 10, 14, 0.62); outline: none; font-family: inherit; color: #e8edf2;
}
.card {
  width: min(980px, 92vw); max-height: 88vh; overflow-y: auto; padding: 26px 30px 22px;
  background: rgba(18, 22, 28, 0.96); border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 10px;
  box-shadow: 0 18px 60px rgba(0, 0, 0, 0.55);
}
.head { display: flex; gap: 16px; align-items: center; margin-bottom: 16px; }
.globe { width: 48px; height: 48px; flex: none; }
.title { font-size: 28px; font-weight: 700; letter-spacing: 0.01em; }
.sub { font-size: 15px; color: #9fb0c0; margin-top: 2px; }
.server {
  display: flex; gap: 10px; align-items: center; padding: 9px 12px; margin-bottom: 18px; font-size: 14px;
  border-radius: 6px; background: rgba(255, 255, 255, 0.05);
}
.server .dot { width: 10px; height: 10px; border-radius: 50%; background: #8a949e; flex: none; }
.server.ok .dot { background: #4cc46a; }
.server.bad { background: rgba(224, 118, 28, 0.14); }
.server.bad .dot { background: #e0761c; }
.cols { display: flex; gap: 28px; }
.col { flex: 1; min-width: 0; }
.h { margin: 14px 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; color: #9fb0c0; }
.h:first-child { margin-top: 0; }
p { margin: 0 0 8px; font-size: 14px; line-height: 1.45; }
ul { margin: 0 0 8px; padding-left: 18px; font-size: 14px; line-height: 1.45; }
li { margin-bottom: 4px; }
.small { font-size: 12px; color: #aab6c2; }
.preview { color: #ffc28a; }
.privacy { margin-top: 16px; padding: 12px 14px 8px; border-radius: 6px; background: rgba(255, 255, 255, 0.04); }
.privacy.ask { border: 1px solid rgba(224, 118, 28, 0.55); }
.privacy .h { margin-top: 0; }
.privacy a { color: #9fd3ff; }
.badge { margin-left: 8px; padding: 1px 6px; border-radius: 3px; background: #e0761c; color: #fff; font-size: 10px; }
.tick { display: flex; gap: 9px; align-items: flex-start; margin: 0 0 7px; font-size: 13px; line-height: 1.4;
  cursor: pointer; }
.tick input { margin-top: 3px; flex: none; }
.tick.sub { margin-left: 24px; }
.tick.off { opacity: 0.45; }
.btns { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }
.btn {
  padding: 9px 18px; font-size: 14px; color: #fff; background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.22); border-radius: 5px; cursor: pointer;
}
.btn:hover { background: rgba(255, 255, 255, 0.16); }
.btn.primary { background: #e0761c; border-color: #e0761c; }
.btn.primary:hover { background: #f08a32; }
@media (max-width: 760px) { .cols { flex-direction: column; gap: 4px; } }
</style>
