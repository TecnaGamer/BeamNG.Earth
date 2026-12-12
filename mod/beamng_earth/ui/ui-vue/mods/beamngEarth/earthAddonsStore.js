// The Add-ons page's state (EarthAddons.vue). Lua side: settings.lua's uiAddon* functions -> addons.lua; the server's
// addons.py lists the curated add-ons, sends an add-on's README and changelog as safe HTML (our own tags only, links
// as indexes into a list of https URLs) and downloads a release; addons.lua hands the file to the game's mod manager.
// The game's UI browser cannot fetch anything itself: everything comes through Lua.
import { criticalText, confirmationShown, t, date, number, notice } from "./i18n.js"
import { ref, computed } from "vue"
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
let openGeneration = 0
let viewGeneration = 0, pollSequence = 0, lastPoll = 0
let consentAttempt = 0
let consentKey = ""
let confirming = false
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
  const view = viewGeneration, sequence = ++pollSequence
  call("uiAddons()", res => {
    if (view !== viewGeneration || sequence <= lastPoll) return
    lastPoll = sequence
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
    if (consentFor.value && c?.noticeKey !== consentKey) {
      actionMsg.value = { ...actionMsg.value, [consentFor.value]: "the add-on notice changed: open it again" }
      cancelConsent()
    }
    if (c && c.detailSerial !== detailSerial) fetchDetail()
  })
}

function fetchDetail() {
  const id = openId.value, opened = openGeneration, view = viewGeneration
  if (!id) return
  call(`uiAddonDetail(${luaStr(id)})`, res => {
    if (view === viewGeneration && opened === openGeneration && res?.id === id && res.serial >= detailSerial) {
      detail.value = res
      detailSerial = res.serial
    }
  })
}

export function refresh() {
  call("uiAddonsRefresh()", () => setTimeout(poll, 300))
  if (openId.value) call(`uiAddonOpen(${luaStr(openId.value)}, true)`)
}

export function open(id) {
  openGeneration++
  cancelConsent()
  openId.value = id
  detail.value = null
  detailSerial = -1
  call(`uiAddonOpen(${luaStr(id)}, false)`)
}

export function back() {
  openGeneration++
  openId.value = ""
  detail.value = null
  cancelConsent()
}

export function offerRelease(card) {
  return criticalText("addons.offerRelease", "Version {version} · {file}", { version: card.latest, file: card.assetName })
}

export function installCopy(card) {
  if (!card) return null
  const title = criticalText("addons.install", "Install {name}?", { name: card.name })
  const attribution = criticalText("addons.thisAddOnIsMade", "This add-on is made by") + " " + card.author + criticalText("addons.notByBeamNGEarth", ", not by BeamNG.Earth.")
  const review = card.reviewed ? criticalText("addons.beamNGEarthHasLookedThrough", "BeamNG.Earth has looked through this version's files.") : criticalText("addons.beamNGEarthHasNotReviewed", "BeamNG.Earth has not reviewed this version.")
  const source = card.local ? criticalText("addons.itIsAFileOn", "It is a file on this computer (the local list).") : criticalText("addons.itIsDownloadedFromGithub", "It is downloaded from github.com/{repo}", { repo: card.repo })
  const access = card.kind === "companion" ? criticalText("addons.itIsAProgramThat", "It is a program that runs on this computer beside the game (with BeamNG.Earth's own Python), with the same access as any program you run.") : criticalText("addons.itRunsInsideYourGame", "It runs inside your game like any other mod you install, with the same access.")
  const details = [offerRelease(card), attribution, review, access, source]
  if (card.added) details.push(criticalText("addons.youAddedItYourselfIt", "You added it yourself: it is not on BeamNG.Earth's list and nobody has checked it."), criticalText("addons.installItOnlyIfYou", "Install it only if you trust its author."))
  const older = lines(card.oldFiles)
  if (older.length) details.push(criticalText("addons.theOlderCopiesInYour", "; the older copies {lines} in your mods folder are removed", { lines: older.join(", ") }))
  return {
    title,
    warning: typeof card.author === "string" && /[\p{L}\p{N}]/u.test(card.author) &&
      title && review && access && source && details.every(Boolean) ? details.join(" ") : "",
    accept: criticalText("addons.iAgreeInstall", "I agree, install"),
    cancel: criticalText("addons.cancel", "Cancel"),
  }
}

export function removeCopy(card) {
  if (!card) return null
  return {
    warning: card.kind === "companion" ? criticalText("addons.removeAndItsOwnData", "Remove {name} and its own data (its recorded drives) from this computer?", { name: card.name }) : criticalText("addons.removeFromYourModsFolder", "Remove {name} from your mods folder? Its own saves stay.", { name: card.name }),
    accept: criticalText("addons.remove", "Remove"),
    cancel: criticalText("addons.cancel", "Cancel"),
  }
}

export function confirmRemove(card, root, target) {
  if (card === openCard.value && card?.installed && target && target === card.removalTarget &&
      confirmationShown(root, removeCopy(card))) manage(card, "uninstall", target)
}

function canInstall(card) {
  return card === openCard.value && card?.canInstall === true && connected.value && !inMp.value &&
    typeof card.offer === "string" && /^[a-f0-9]{32}$/.test(card.offer) &&
    !card.busy && card.status?.state !== "progress"
}

export function install(card) {
  if (!canInstall(card)) return
  if (card.consented) {
    call(`uiAddonInstall(${luaStr(card.id)}, false, ${luaStr(card.offer)})`, res => answer(card.id, res))
  } else if (typeof card.noticeKey === "string" && card.noticeKey) {
    cancelConsent()
    consentFor.value = card.id
    consentKey = card.noticeKey
  }
}

export function confirmInstall(card, root) {
  if (confirming || !canInstall(card) || consentFor.value !== card.id || card.noticeKey !== consentKey ||
      !confirmationShown(root, installCopy(card))) return
  const attempt = consentAttempt
  confirming = true
  call(`uiAddonPrepareInstall(${luaStr(card.id)}, ${luaStr(consentKey)})`, res => {
    if (attempt !== consentAttempt) return
    const current = openCard.value
    if (!canInstall(current) || current.id !== card.id || current.noticeKey !== consentKey ||
        !confirmationShown(root, installCopy(current))) { cancelConsent(); return }
    cancelConsent()
    if (res?.ok !== true || !Number.isSafeInteger(res.ticket) || res.ticket <= 0) {
      answer(card.id, res)
      return
    }
    call(`uiAddonInstall(${luaStr(card.id)}, ${res.ticket})`, result => answer(card.id, result))
  })
}

export function cancelConsent() {
  consentAttempt++
  consentFor.value = consentKey = ""
  confirming = false
}

// Add from GitHub: the pasted repository put on the player's own list (the server reads it on GitHub)
export function addRepo(text) {
  const t = String(text || "").trim()
  if (!t) return
  call(`uiAddonAdd(${luaStr(t)})`, res => {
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

export function manage(card, op, target) {
  const identity = target ? `, ${luaStr(target)}` : ""
  call(`uiAddonManage(${luaStr(card.id)}, ${luaStr(op)}${identity})`, res => answer(card.id, res))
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

const offerErrors = {
  "The add-on offer changed or expired. Review the current offer and try again.": "addons.offerChanged",
  "Could not verify the current add-on offer. Refresh the list and try again.": "addons.offerUnavailable",
  "The add-on install timed out. Refresh the list and try again.": "addons.offerTimeout",
  "the add-on notice changed: open it again": "addons.offerChanged",
}
export function actionText(text) {
  const key = Object.hasOwn(offerErrors, text) ? offerErrors[text] : null
  return key ? criticalText(key, text) : text || ""
}

export function progressText(st) {
  if (!st) return ""
  if (st.state === "progress" && st.total > 0) return `${st.text} ${Math.floor((100 * st.done) / st.total)} %`
  return actionText(st.text)
}

export function start() {
  if (users++ === 0) {
    viewGeneration++
    poll()
    timer = setInterval(poll, 1500)
  }
}

export function stop() {
  if (--users <= 0) {
    cancelConsent()
    users = 0
    viewGeneration++
    if (timer) clearInterval(timer)
    timer = null
  }
}
