// The Add-ons page's state (EarthAddons.vue). Lua side: settings.lua's uiAddon* functions -> addons.lua; the server's
// addons.py lists the curated add-ons, sends an add-on's README and changelog as safe HTML (our own tags only, links
// as indexes into a list of https URLs) and downloads a release; addons.lua hands the file to the game's mod manager.
// The game's UI browser cannot fetch anything itself: everything comes through Lua.
import { ref, computed } from "vue"
import { t, criticalText, confirmationShown, date, notice, number } from "./i18n.js"
import { engineLua, openLink } from "./earthSettingsStore.js"

export const cards = ref([])
export const loaded = ref(false)
export const listError = ref("")
export const connected = ref(false)
export const inMp = ref(false)
export const openId = ref("")          // the add-on whose page is open ("" = the list)
export const detail = ref(null)        // its README and changelog (the server's addon_detail)
export const consentFor = ref("")      // the add-on whose notice is showing (Install pressed the first time)
export const actionMsg = ref({})       // id -> the last refusal from Lua ("needs your agreement first", ...)
export const adding = ref(null)        // Add from GitHub: { state, text, id } (addons.lua)
let detailSerial = -1
export const removeFor = ref("")       // the add-on whose "Remove?" is showing
let removeInstall                      // ... and the card's removal it is about (undefined: an older server sends none)
let consentOffer = ""                  // ... and the offer that notice is about
let timer = null
let users = 0

export const openCard = computed(() => cards.value.find(c => c.id === openId.value) || null)

function luaStr(s) { return JSON.stringify(String(s)) }

function call(script, cb) {
  // (with a callback the game evaluates an expression; without one it runs a statement, and "a and b or nil" alone is a
  // Lua syntax error: opening an add-on showed a Lua error, 2026-11-07)
  if (cb) engineLua(`beamngEarth_settings and beamngEarth_settings.${script} or nil`, cb)
  else engineLua(`if beamngEarth_settings then beamngEarth_settings.${script} end`)
}

export function poll() {
  call("uiAddons()", res => {
    if (!res || res.ok === false) {
      listError.value = (res && res.error) || notice("addons.modUnavailable")
      return
    }
    cards.value = Array.isArray(res.addons) ? res.addons : []
    loaded.value = res.loaded === true
    listError.value = res.error || ""
    connected.value = res.connected === true
    inMp.value = res.mp === true
    adding.value = res.adding || null
    const c = openCard.value
    if (c && c.detailSerial !== detailSerial) fetchDetail()
  })
}

function fetchDetail() {
  const id = openId.value
  if (!id) return
  call(`uiAddonDetail(${luaStr(id)})`, res => {
    if (res && res.id === id) {
      detail.value = res
      detailSerial = (openCard.value && openCard.value.detailSerial) || 0
    }
  })
}

export function refresh() {
  call("uiAddonsRefresh()", () => setTimeout(poll, 300))
  if (openId.value) call(`uiAddonOpen(${luaStr(openId.value)}, true)`)
}

export function open(id) {
  openId.value = id
  detail.value = null
  detailSerial = -1
  call(`uiAddonOpen(${luaStr(id)}, false)`)
}

export function back() {
  openId.value = ""
  detail.value = null
  cancelConsent()
}

// The file an Install press is about: its version and name, shown beside the button and in the notice
export function offerRelease(card) {
  return criticalText("addons.offerRelease", "Version {version} · {file}", { version: card.latest, file: card.assetName })
}

// The notice before the first install. "warning" is empty when a part of it could not be shown: then nothing can be agreed to
export function installCopy(card) {
  if (!card) return null
  const review = card.reviewed
    ? criticalText("addons.beamNGEarthHasLookedThrough", "BeamNG.Earth has looked through this version's files.")
    : criticalText("addons.beamNGEarthHasNotReviewed", "BeamNG.Earth has not reviewed this version.")
  const access = card.kind === "companion"
    ? criticalText("addons.itIsAProgramThat", "It is a program that runs on this computer beside the game (with BeamNG.Earth's own Python), with the same access as any program you run.")
    : criticalText("addons.itRunsInsideYourGame", "It runs inside your game like any other mod you install, with the same access.")
  const source = card.local
    ? criticalText("addons.itIsAFileOn", "It is a file on this computer (the local list).")
    : criticalText("addons.itIsDownloadedFromGithub", "It is downloaded from github.com/{repo}", { repo: card.repo })
  const parts = [
    offerRelease(card),
    criticalText("addons.madeByNotUs", "This add-on is made by {author}, not by BeamNG.Earth.", { author: card.author }),
  ]
  if (card.added) {
    parts.push(
      criticalText("addons.youAddedItYourselfIt", "You added it yourself: it is not on BeamNG.Earth's list and nobody has checked it."),
      criticalText("addons.installItOnlyIfYou", "Install it only if you trust its author."))
  }
  parts.push(review, access, source)
  const older = lines(card.oldFiles)
  if (older.length) {
    parts.push(criticalText("addons.olderCopiesRemoved", "The older copies {lines} in your mods folder are removed.", { lines: older.join(", ") }))
  }
  return {
    title: criticalText("addons.install", "Install {name}?", { name: card.name }),
    warning: card.author && parts.every(Boolean) ? parts.join("\n") : "",
    accept: criticalText("addons.iAgreeInstall", "I agree, install"),
    cancel: criticalText("addons.cancel", "Cancel"),
  }
}

export function removeCopy(card) {
  if (!card) return ""
  return card.kind === "companion"
    ? criticalText("addons.removeAndItsOwnData", "Remove {name} and its own data (its recorded drives) from this computer?", { name: card.name })
    : criticalText("addons.removeFromYourModsFolder", "Remove {name} from your mods folder? Its own saves stay.", { name: card.name })
}

// Remove acts on the install on show when it was pressed: one that changed while the question was open stays (addons.py)
export function askRemove(card) {
  removeFor.value = card.id
  removeInstall = card.removal
}

export function confirmRemove(card) {
  const ask = removeFor.value, removal = removeInstall
  cancelRemove()
  if (ask === card.id) manage(card, "uninstall", removal)
}

export function cancelRemove() {
  removeFor.value = ""
  removeInstall = undefined
}

// Install / Update: the first time for an add-on, its notice first (the author, not made by BeamNG.Earth). The card's
// offer (the file on show) goes with it: the server installs that file or none
export function install(card) {
  if (!card.consented) {
    consentFor.value = card.id
    consentOffer = card.offer
    return
  }
  sendInstall(card, false, card.offer)
}

// "I agree, install": only with the whole notice on the screen (root: its element), for the offer it was opened with
export function confirmInstall(card, root) {
  if (consentFor.value !== card.id || !confirmationShown(root, installCopy(card))) return
  const offer = consentOffer
  cancelConsent()
  sendInstall(card, true, offer)
}

function sendInstall(card, agreed, offer) {
  call(`uiAddonInstall(${luaStr(card.id)}, ${agreed}, ${luaStr(offer || "")})`, res => answer(card.id, res))
}

export function cancelConsent() {
  consentFor.value = ""
  consentOffer = ""
}

// Add from GitHub: the pasted repository put on the player's own list (the server reads it on GitHub)
export function addRepo(text) {
  const repo = String(text || "").trim()
  if (!repo) return
  call(`uiAddonAdd(${luaStr(repo)})`, res => {
    if (res && res.ok === false) adding.value = { state: "error", text: res.error || "Could not add it" }
    setTimeout(poll, 300)
  })
}

// Options tab: the values as a Lua table (the game's jsonDecode); the server checks each against its option
export function saveOptions(card, values) {
  const json = JSON.stringify(values || {})
  call(`uiAddonOptions(${luaStr(card.id)}, jsonDecode(${luaStr(json)}))`, res => answer(card.id, res))
}

export function forget(card) {
  call(`uiAddonForget(${luaStr(card.id)})`, res => {
    answer(card.id, res)
    back()
  })
}

export function manage(card, op, removal) {
  const about = typeof removal === "string" ? `, ${luaStr(removal)}` : ""
  call(`uiAddonManage(${luaStr(card.id)}, ${luaStr(op)}${about})`, res => answer(card.id, res))
}

function answer(id, res) {
  actionMsg.value = { ...actionMsg.value, [id]: res && res.ok === false ? (res.error || "Could not start") : "" }
  setTimeout(poll, 200)
}

// A link in the README / changelog: <a class="md-link" data-i="k"> -> links[k], opened in the browser by the server
export function onTextClick(ev, links) {
  const a = ev.target && ev.target.closest ? ev.target.closest("a.md-link") : null
  if (!a) return
  ev.preventDefault()
  const i = Number(a.getAttribute("data-i"))
  const url = Array.isArray(links) ? links[i] : null
  if (typeof url === "string") openLink(url)
}

export function openRepo(card) { if (card && card.url) openLink(card.url) }
export function openDownload(url) { openLink(url) }

// The card's state line: "Installed build-141 (update: build-142)", "Not installed", ...
export function stateLine(c) {
  if (c.kind === "companion") {
    if (!c.installed) return c.latest ? t('addons.companionLatest', { version: c.latest }) : t('addons.runsBesideGame')
    let label = t('addons.installed', { version: c.version || "" }).trim() + (c.running ? t("addons.running") : t("addons.notRunning"))
    if (c.update && c.latest) label += t('addons.availableUpdate', { version: c.latest })
    return label
  }
  if (c.kind !== "beamng-mod") return t('addons.download')
  if (!c.installed) return c.latest ? t('addons.notInstalledLatest', { version: c.latest }) : t('addons.notInstalled')
  let label = t('addons.installed', { version: c.version || "" }).trim()
  if (c.active === false) label += t("addons.inactive")
  if (c.update && c.latest) label += t('addons.availableUpdate', { version: c.latest })
  return label
}

// A list from Lua: an array, or (Lua's tables reach the page as objects when empty or sparse) the object's values
export function lines(v) {
  if (Array.isArray(v)) return v
  if (v && typeof v === "object") return Object.values(v).filter(x => typeof x === "string")
  return []
}

export function size(n) {
  if (!n) return ""
  if (n >= 1 << 20) return `${number(n / (1 << 20), 1)} MB`
  return `${Math.max(1, Math.round(n / 1024))} KB`
}

export function day(iso) {
  return typeof iso === "string" && iso ? date(iso.slice(0, 10)) : ""
}

// A message of the server or the Lua side: these in the player's language (addons.py, addonrun.py, addons.lua)
const OFFER_CHANGED = "The add-on offer changed or expired. Review the current offer and try again."
const REMOVAL_CHANGED = "The installed add-on changed in the meantime: nothing was removed. Look at it and press Remove again."
const NOT_REMOVED = "Not all of its files could be deleted. Close the programs that use them, then press Remove again."
export function actionText(text) {
  if (text === OFFER_CHANGED) return criticalText("addons.offerChanged", OFFER_CHANGED)
  if (text === REMOVAL_CHANGED) return criticalText("addons.removalChanged", REMOVAL_CHANGED)
  if (text === NOT_REMOVED) return criticalText("addons.notRemoved", NOT_REMOVED)
  return text || ""
}

export function progressText(st) {
  if (!st) return ""
  if (st.state === "progress" && st.total > 0) return `${st.text} ${Math.floor((100 * st.done) / st.total)} %`
  return actionText(st.text)
}

export function start() {
  if (users++ === 0) {
    poll()
    timer = setInterval(poll, 1500)
  }
}

export function stop() {
  if (--users <= 0) {
    users = 0
    if (timer) clearInterval(timer)
    timer = null
  }
}
