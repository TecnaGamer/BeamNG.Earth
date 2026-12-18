// node mod/tests/test_airconsent.mjs  (airConsentView.js: the live air traffic switch's consent step and "Starting..." note)
// The switch asks first only for a consent-row turned on without the current consent version; "Starting..." shows from
// the turn-on until the status leaves "Waiting for data", or 10 s.
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { consentNeeded, pendingActive, PENDING_MS } from "../beamng_earth/ui/ui-vue/mods/beamngEarth/airConsentView.js"

const item = { id: "airTraffic", consent: true }
const plain = { id: "expRoadRevamp" }

assert.equal(consentNeeded(item, true, {}, { airTrafficConsent: 1 }), true, "never consented: ask")
assert.equal(consentNeeded(item, true, { airTrafficConsent: 0 }, { airTrafficConsent: 1 }), true, "old consent: ask")
assert.equal(consentNeeded(item, true, { airTrafficConsent: 1 }, { airTrafficConsent: 1 }), false, "consented: no ask")
assert.equal(consentNeeded(item, true, {}, {}), true, "no status yet: version 1 is current")
assert.equal(consentNeeded(item, false, {}, { airTrafficConsent: 1 }), false, "turning off: no ask")
assert.equal(consentNeeded(plain, true, {}, { airTrafficConsent: 1 }), false, "a row without consent: no ask")
assert.equal(consentNeeded(item, true, { airTrafficConsent: 2 }, { airTrafficConsent: 1 }), false, "newer than needed: no ask")

assert.equal(pendingActive(false, 0, 1, "Waiting for data"), false, "not pending")
assert.equal(pendingActive(true, 1000, 2000, "Waiting for data"), true, "waiting for data: pending")
assert.equal(pendingActive(true, 1000, 2000, undefined), true, "no status yet: pending")
assert.equal(pendingActive(true, 1000, 2000, "Off"), true, "still off (Lua not yet on): pending")
assert.equal(pendingActive(true, 1000, 2000, "12 aircraft from adsb.lol"), false, "data: done")
assert.equal(pendingActive(true, 1000, 1000 + PENDING_MS + 1, "Waiting for data"), false, "10 s: gives up")
assert.equal(PENDING_MS, 10000)
// a failed reply (settings.lua: "Waiting for data: <error>") is retried: still pending (Codex r342air P2)
assert.equal(pendingActive(true, 1000, 2000, "Waiting for data: HTTP 429"), true, "waiting with an error: pending")
assert.equal(pendingActive(true, 1000, 2000, "Waiting for data: timeout"), true, "waiting with a timeout: pending")
// a reply is '%d aircraft (%s)', 0 included: done
assert.equal(pendingActive(true, 1000, 2000, "0 aircraft (adsb.lol)"), false, "0 aircraft: done")
assert.equal(pendingActive(true, 1000, 2000, "7 aircraft (airplanes.live)"), false, "aircraft: done")
assert.equal(pendingActive(true, 1000, 1000 + PENDING_MS + 1, "Off"), false, "Off past 10 s: gives up")
assert.equal(pendingActive(true, 1000, 1000 + PENDING_MS + 1, undefined), false, "no status past 10 s: gives up")
assert.equal(pendingActive(true, 1000, 1000 + PENDING_MS + 1, "Waiting for data: HTTP 429"), false, "error past 10 s: gives up")

// The consent box and the game's BngRow (ui-vue/src/common/components/base/bngRow.vue: one registered control per row,
// the latest wins, unregister clears it). The box's BngButtons must not sit in the row's slot, or they take the
// registration from the switch (a second click on the switch then runs Cancel; closing the box leaves the row with no
// control, so the label and controller OK stop toggling it). Codex r342air P2. Template structure only: read the .vue.
const vue = readFileSync(new URL("../beamng_earth/ui/ui-vue/mods/beamngEarth/EarthSettingsBody.vue", import.meta.url), "utf8")
const settingsLoop = vue.indexOf('<template v-for="item in rows"')
const languageRow = vue.indexOf('<BngRow v-if="category.name === \'Interface\'"')
const rowStart = vue.indexOf("<BngRow", settingsLoop)
const rowEnd = vue.indexOf("</BngRow>", rowStart)
assert.ok(settingsLoop > 0 && rowStart > settingsLoop && rowEnd > rowStart && languageRow > rowEnd,
  "the settings loop precedes the separate language row")
assert.equal(vue.indexOf("<BngRow", rowStart + 1), languageRow, "one registered BngRow per settings item")
const rowBody = vue.slice(rowStart, rowEnd)
assert.ok(!rowBody.includes("earth-consent"), "the consent box is not inside the BngRow")
assert.ok(!rowBody.includes("acceptConsent") && !rowBody.includes("cancelConsent"), "Turn on / Cancel are not inside the BngRow")
const boolAt = rowBody.indexOf("item.type === 'bool'")
const boolBranch = rowBody.slice(boolAt, rowBody.indexOf("v-else-if", boolAt + 1))
assert.equal(boolBranch.split("<BngSwitch").length - 1, 1, "the bool branch has its one switch")
assert.ok(!boolBranch.includes("<BngButton"), "the bool branch registers nothing but the switch")
const cacheBox = vue.indexOf("item.id === 'cacheClear' && cacheConfirm", rowEnd)
assert.ok(cacheBox > rowEnd && cacheBox < languageRow, "cache confirmation buttons are outside the registered row")
const boxAt = vue.indexOf('class="earth-consent"', vue.indexOf('consentAsk === item.id', rowEnd))
assert.ok(boxAt > rowEnd, "the consent box renders after the row (a sibling below it)")
const boxTag = vue.slice(vue.lastIndexOf("<div", boxAt), boxAt)
assert.ok(boxTag.includes("consentAsk === item.id"), "the box shows for the asking row only")
assert.ok(!/if \(el\)/.test(boxTag), "the box's ref clears when it closes (no detached element kept)")
assert.ok(vue.includes('confirmationShown(consentBox, airConsentCopy.value)'), "the consent button checks the rendered copy")
assert.ok(vue.includes('criticalText("settings.airTraffic.starting"'), "the startup label uses the current locale")
assert.ok(vue.includes("Turning this on sends your approximate area (a point on a grid about 17 miles / 28 km wide, never your exact position) about every 15 seconds to adsb.lol, and to airplanes.live or adsb.fi when adsb.lol is busy, only while you are in the world. These services see your internet address, as any website does. Flight routes, if you turn them on, send flight numbers to adsbdb.com. Turn it off at any time to stop."), "consent text unchanged")

console.log("test_airconsent: ok")
