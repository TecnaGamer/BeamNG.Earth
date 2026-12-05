// node mod/tests/test_airconsent.mjs  (airConsentView.js: the live air traffic switch's consent step and "Starting..." note)
// The switch asks first only for a consent-row turned on without the current consent version; "Starting..." shows from
// the turn-on until the status leaves "Waiting for data", or 10 s.
import assert from "node:assert/strict"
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

console.log("test_airconsent: ok")
