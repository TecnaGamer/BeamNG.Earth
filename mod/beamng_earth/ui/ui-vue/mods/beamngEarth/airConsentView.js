// The live air traffic switch: when it asks for consent first, and how long "Starting..." shows after it turns on.
// Pure (no Vue), so mod/tests/test_airconsent.mjs can run it under node. Used by earthSettingsStore.js.

export const PENDING_MS = 10000

// A consent row (item.consent) turned on without the current consent version asks first.
export function consentNeeded(item, val, config, status) {
  return !!(item && item.consent && val === true && ((config && config.airTrafficConsent) || 0) < ((status && status.airTrafficConsent) || 1))
}

// "Starting..." while the aircraft are asked for: from the turn-on until the Now line shows data, or PENDING_MS.
// Lua's line (settings.lua): "Off", "Waiting for data" or "Waiting for data: <error>" (a failed reply, retried),
// else '%d aircraft (%s)' (0 included), which ends it.
export function pendingActive(pending, sentAt, now, statusNow) {
  if (!pending) return false
  if (now - sentAt > PENDING_MS) return false
  return statusNow === undefined || statusNow === "Off" || (typeof statusNow === "string" && statusNow.startsWith("Waiting for data"))
}
