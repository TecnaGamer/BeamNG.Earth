-- luajit mod/tests/test_settings.lua  (the pause-menu settings, settings.lua; docs/DEVTOOLS.md)
-- Defaults (= today's behaviour), load / save round trip through jsonReadFile / jsonWriteFile,
-- validation (clamping, types, enums, unknown keys, broken files), applying values through the
-- module that owns them, the "page exists" rule that turns the imgui window into a hidden HUD, and
-- the page's bridge calls.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local rebase = require('beamngEarth/rebase')
local ui = require('beamngEarth/ui')
local settings = require('beamngEarth/settings')

-- in-memory settings files
local files, writes = {}, 0
function jsonReadFile(path)
  local f = files[path]
  if f == 'THROW' then error('broken json') end
  return f
end
function jsonWriteFile(path, data, pretty)
  writes = writes + 1
  local copy = {}
  for k, v in pairs(data) do copy[k] = v end
  files[path] = copy
  return true
end
FS = { fileExists = function(_, p) return files[p] ~= nil end }

local dist0, vis0, compact0 = rebase.distance, ui.visible, ui.compact

------------------------------------------------------------------------------------------
-- defaults

local vals, warn = settings.load()
local d = settings.defaults()
T.check(#warn == 0, 'no file: no warnings')
local same = true
for k, v in pairs(d) do
  if vals[k] ~= v and k ~= 'quality' and k ~= 'qualityDetected' then same = false end
end
T.check(same, 'no file: every value is its default (but the quality, picked from the hardware)')
T.check(vals.quality == 'high', 'no file, no GPU info: the High preset (= the old defaults)')

-- the quality presets
T.check(settings.detectQuality({ name = 'AMD Custom GPU 0932 (RADV VANGOGH)', memoryMB = 6144 }) == 'medium',
  'a Steam Deck gets Medium')
T.check(settings.detectQuality({ name = 'Intel UHD 620', memoryMB = 1024 }) == 'low', 'a small GPU gets Low')
T.check(settings.detectQuality({ name = 'AMD Radeon RX 7900 XTX', memoryMB = 24560 }) == 'high', 'a big GPU gets High')
T.check(settings.detectQuality({ name = 'AMD Radeon RX 7900 XTX', memoryMB = 24560 }, 8 * 1073741824 - 300e6) == 'low',
  'an 8 GB PC gets Low whatever its GPU (the server lean tier)')
T.check(settings.detectQuality({ name = 'AMD Radeon RX 7900 XTX', memoryMB = 24560 }, 16 * 1073741824) == 'high',
  'a 16 GB PC: by its GPU')
T.check(settings.detectQuality({ name = 'AMD Custom GPU 0932 (RADV VANGOGH)', memoryMB = 6144 }, 15.5e9) == 'medium',
  'a Steam Deck (16 GB) keeps Medium')
do
  local pick, why = settings.detectQuality(nil, 4 * 1073741824)
  T.check(pick == 'low' and why:find('4 GB', 1, true) ~= nil, 'a 4 GB PC: Low, and why ' .. tostring(why))
  local old = settings.LOW_RAM_GB
  settings.LOW_RAM_GB = 0
  T.check(settings.detectQuality(nil, 4 * 1073741824) == 'high', 'LOW_RAM_GB = 0: the memory not counted')
  settings.LOW_RAM_GB = old
end
for _, p in ipairs(settings.PRESET_ORDER) do
  for _, k in ipairs(settings.PRESET_KEYS) do
    T.check(settings.validate(k, settings.PRESETS[p][k]) == settings.PRESETS[p][k], p .. ' preset: valid ' .. k)
  end
end
for _, k in ipairs(settings.PRESET_KEYS) do
  T.check(settings.PRESETS.high[k] == d[k], 'High is the old default of ' .. k)
end
T.check(d.rebaseDistance == rebase.DEFAULT_DISTANCE and d.skyMode == 'real' and d.clouds == true
  and d.viewDistanceMode == 'horizon' and d.viewDistanceKm == 100 and d.hudVisible == false,
  'defaults (15 km rebase, real sky, clouds on, the real horizon (2026-10-11), 100 km fixed, HUD hidden with the page)')
for _, k in ipairs(settings.ORDER) do T.check(settings.SCHEMA[k] ~= nil, 'ORDER key in SCHEMA: ' .. k) end
local n = 0
for k in pairs(settings.SCHEMA) do if not settings.HIDDEN[k] then n = n + 1 end end
T.check(n == #settings.ORDER, 'every SCHEMA key is in ORDER (or HIDDEN)')
-- the one-time welcome: due in our level until seen, then not again
T.check(settings.get('welcomeSeen') == 0, 'welcome not seen yet')
T.check(settings.uiWelcomeDone().ok and settings.get('welcomeSeen') == settings.WELCOME_VERSION, 'seen: stored')
-- the telemetry choice (TELEMETRY.md): asked until made; the boxes start as the region says (nothing ticked before the
-- hello named it); the sub-switches are off with the main one; the choice is the server's consent version
T.check(settings.privacyNeeded(), 'telemetry choice: needed before one is made')
local p0 = settings.uiPrivacy()
T.check(p0.needed and not p0.known and p0.telemetry == false and p0.perf == false and p0.net == false,
  'before the hello: nothing ticked')
settings.serverPrivacy('perf_off', 1)
local p1 = settings.uiPrivacy()
T.check(p1.known and p1.telemetry and p1.net and p1.perf == false, 'perf_off: performance unticked')
settings.serverPrivacy('all', 1)
T.check(settings.uiPrivacy().perf == true, 'all: everything ticked')
settings.serverPrivacy('bogus', 'x')
T.check(settings.privacyRegion == 'all' and settings.telemetryConsent == 1, 'bad region / consent ignored')
settings.uiWelcomeDone({ telemetry = false, perf = true, net = true })
T.check(settings.get('telemetry') == false and settings.get('telemetryPerf') == false and settings.get('telemetryNet') == false
  and settings.get('telemetryChoice') == 1 and not settings.privacyNeeded(), 'main off: the parts off too, choice made')
local p2 = settings.uiPrivacy()
T.check(not p2.needed and p2.telemetry == false, 'after the choice: the saved values')
settings.serverPrivacy('all', 2)
T.check(settings.privacyNeeded() and settings.uiPrivacy().telemetry == false, 'a new consent version asks again (an off switch stays off)')
settings.uiWelcomeDone({ telemetry = true, perf = false, net = true })
T.check(settings.get('telemetry') and not settings.get('telemetryPerf') and settings.get('telemetryNet')
  and settings.get('telemetryChoice') == 2, 'choice saved with the new version')
settings.serverPrivacy('all', 3)
local p3 = settings.uiPrivacy()
T.check(p3.needed and p3.telemetry and p3.perf == false and p3.net, 'asked again: the boxes as chosen before, not the region\'s')
settings.serverPrivacy('neutral', 1)

------------------------------------------------------------------------------------------
-- validation

T.check(settings.validate('rebaseDistance', '12000') == 12000, 'number from a string')
T.check(settings.validate('rebaseDistance', 99999) == rebase.MAX_DISTANCE, 'number clamped to max')
T.check(settings.validate('rebaseDistance', -5) == rebase.MIN_DISTANCE, 'number clamped to min')
T.check(settings.validate('rebaseDistance', 'abc') == nil, 'not a number refused')
T.check(settings.validate('rebaseDistance', 0 / 0) == nil, 'NaN refused')
T.check(settings.validate('rebaseDistance', math.huge) == nil, 'inf refused')
T.check(settings.validate('clouds', 'false') == false and settings.validate('clouds', 1) == true, 'booleans from strings / 0-1')
T.check(settings.validate('clouds', 'maybe') == nil, 'non-boolean refused')
T.check(settings.validate('skyMode', 'manual') == 'manual' and settings.validate('skyMode', 'night') == nil, 'enum values')
do
  T.check(d.seasonDate == 'real' and settings.isRestartKey('seasonDate'), 'season date follows today by default')
  for _, bad in ipairs({ '02-30', '04-31', '00-15', '13-01', '10-00', '1-01', '01-01x', 'manual', 101, false, {} }) do
    T.check(settings.validate('seasonDate', bad) == nil, 'invalid season date refused: ' .. tostring(bad))
  end
  for _, date in ipairs({ '02-29', '10-27', 'real' }) do
    T.check(settings.uiSet('seasonDate', date).ok and settings.load().seasonDate == date, 'season date saved: ' .. date)
  end
end
local v, e = settings.validate('nope', 1)
T.check(v == nil and e:match('unknown'), 'unknown key refused')

------------------------------------------------------------------------------------------
-- load: valid values taken, the rest default with a warning

files[settings.FILE] = { version = 1, rebaseDistance = 30000, skyMode = 'night', clouds = false, extra = 3,
  viewDistanceKm = '250' }
vals, warn = settings.load()
T.check(vals.rebaseDistance == rebase.MAX_DISTANCE and vals.clouds == false and vals.viewDistanceKm == 250,
  'load: valid values taken (clamped, from strings)')
T.check(vals.skyMode == 'real', 'load: an invalid enum keeps the default')
T.check(#warn == 2, 'load: warnings for the invalid enum and the unknown key (' .. #warn .. ')')
files[settings.FILE] = 'THROW'
vals, warn = settings.load()
T.check(vals.clouds == true and #warn == 1 and warn[1]:match('unreadable'), 'load: a broken file -> defaults + warning')
files[settings.FILE] = 42
vals, warn = settings.load()
T.check(vals.clouds == true and #warn == 1, 'load: a non-object file -> defaults + warning')
files[settings.FILE] = nil

-- A previous capture must never start automatically on a later session.
files[settings.FILE] = { version = 1, runtimeProfiler = true, profilerMode = 'full' }
vals, warn = settings.load()
T.check(vals.runtimeProfiler == false and vals.profilerMode == 'essential' and #warn == 0,
  'load always starts with profiling off and minimal Essential mode')
settings.set('runtimeProfiler', true)
T.check(settings.get('runtimeProfiler') == true and files[settings.FILE].runtimeProfiler == false,
  'explicit opt-in starts this session but saves the disabled state')
settings.set('clouds', false)
T.check(settings.get('runtimeProfiler') == true and files[settings.FILE].runtimeProfiler == false,
  'saving another setting does not persist the active capture')
vals = settings.load()
T.check(vals.runtimeProfiler == false, 'a new session starts with profiling off')
files[settings.FILE] = nil

------------------------------------------------------------------------------------------
-- set: validated, saved, applied through the owner

local coreCalls, skyCalls = {}, {}
beamngEarth_core = { setRebaseDistance = function(m) coreCalls[#coreCalls + 1] = m; return rebase.setDistance(m) end }
local skyMode, clouds = 'real', true
beamngEarth_sky = { getMode = function() return skyMode end,
  setMode = function(m) skyCalls[#skyCalls + 1] = 'mode ' .. m; skyMode = m end,
  setClouds = function(on) skyCalls[#skyCalls + 1] = 'clouds ' .. tostring(on); clouds = on; beamngEarth_sky.CLOUDS_ENABLED = on end,
  CLOUDS_ENABLED = true }
settings.load()
writes = 0
local r = settings.set('rebaseDistance', 9000)
T.check(r.ok and r.value == 9000 and rebase.distance == 9000 and coreCalls[#coreCalls] == 9000,
  'set rebaseDistance: applied through beamngEarth_core.setRebaseDistance')
T.check(writes == 1 and files[settings.FILE].rebaseDistance == 9000 and files[settings.FILE].version == settings.VERSION,
  'set: saved with the version')
r = settings.set('rebaseDistance', 'x')
T.check(not r.ok and r.value == 9000 and writes == 1, 'set invalid: refused, nothing saved')
settings.set('skyMode', 'manual')
settings.set('clouds', false)
T.check(skyMode == 'manual' and clouds == false and #skyCalls == 2, 'sky mode and clouds applied through beamngEarth_sky')
settings.set('skyMode', 'manual')
T.check(#skyCalls == 2, 'an unchanged sky mode is not re-applied')
-- round trip
local saved = files[settings.FILE]
vals = settings.load()
T.check(vals.rebaseDistance == 9000 and vals.skyMode == 'manual' and vals.clouds == false, 'save -> load round trip')
T.check(saved.hudVisible == false and saved.devOutlineKm == 3, 'every value is written')
-- real weather and gravity: through beamngEarth_weather (defaults = its own: real, gravity on)
T.check(settings.get('weatherMode') == 'real' and settings.get('realGravity') == true, 'weather defaults: real, real gravity on')
local wCalls, wMode = {}, 'real'
beamngEarth_weather = { GRAVITY_ENABLED = true,
  setMode = function(m) wCalls[#wCalls + 1] = 'mode ' .. m; wMode = m end, getMode = function() return wMode end,
  setGravityEnabled = function(on) wCalls[#wCalls + 1] = 'gravity ' .. tostring(on); beamngEarth_weather.GRAVITY_ENABLED = on end,
  statusLine = function() return 'Weather (real): 20 C' end, gravityLine = function() return '9.78676 m/s2, EGM2008 (server)' end }
settings.set('weatherMode', 'manual')
settings.set('realGravity', false)
T.check(wCalls[1] == 'mode manual' and wCalls[2] == 'gravity false', 'weather mode and gravity applied through beamngEarth_weather')
settings.set('realGravity', false)
T.check(#wCalls == 2, 'an unchanged gravity switch is not re-applied')
T.check(not settings.set('weatherMode', 'stormy').ok, 'weather mode: only real / manual')
-- 'auto' (the old default) is real now: set and loaded as 'real', without a warning
r = settings.set('weatherMode', 'auto')
T.check(r.ok and r.value == 'real' and wMode == 'real' and files[settings.FILE].weatherMode == 'real', "set('auto') = real")
files[settings.FILE].weatherMode = 'auto'
vals, warn = settings.load()
T.check(vals.weatherMode == 'real' and #warn == 0, "a saved 'auto' loads as 'real' without a warning (" .. #warn .. ')')
T.check(#settings.SCHEMA.weatherMode.values == 3 and settings.validate('weatherMode', 'auto') == 'real'
  and settings.validate('weatherMode', 'preset') == 'preset', 'weather values: real, preset, manual (Off)')
-- the Weather page's other choices reach beamngEarth_weather (the weather plan, phase A)
do
  local got = {}
  local w = beamngEarth_weather
  w.setPresetChoice = function(v) got.preset = v end
  w.setIntensity = function(v) got.intensity = v end
  w.setChangeSpeed = function(v) got.change = v end
  w.setShowPrecip = function(v) got.show = v end
  w.setRainVisibility = function(v) got.vis = v end
  w.setRealPart = function(p, v) got[p] = v end
  w.setFogLimit = function(v) got.fogLimit = v end
  T.check(settings.set('weatherPreset', 'storm').ok and got.preset == 'storm', 'preset applied')
  T.check(not settings.set('weatherPreset', 'tornado').ok, 'an unknown preset is refused')
  T.check(settings.set('weatherIntensity', 2).value == 1.5 and got.intensity == 1.5, 'intensity clamped to 150 %')
  T.check(settings.set('weatherChange', '0').ok and got.change == 0, 'change speed: instant (a number)')
  T.check(settings.set('weatherPrecip', false).ok and got.show == false, 'show rain and snow')
  T.check(settings.set('rainVisibility', 2).ok and got.vis == 2, 'rain visibility')
  T.check(settings.set('realFog', false).ok and got.fog == false, 'real fog left out')
  T.check(settings.set('realWind', false).ok and got.wind == false and settings.set('realClouds', false).ok and got.clouds == false
    and settings.set('realPrecip', false).ok and got.precip == false, 'real wind, clouds, rain and snow left out')
  T.check(settings.set('fogLimit', '500').ok and got.fogLimit == 500, 'fog cap as metres')
  T.check(settings.get('weatherPreset') == 'storm' and settings.SCHEMA.weatherPreset.default == 'rain'
    and settings.SCHEMA.rainVisibility.default == 1.3 and settings.SCHEMA.weatherChange.default == '60', 'weather defaults')
  local okW, wmod = pcall(require, 'beamngEarth/weather')
  T.check(okW and table.concat(wmod.PRESET_ORDER, ',') == table.concat(settings.SCHEMA.weatherPreset.values, ','),
    'the page\'s presets are weather.lua\'s, in its order')
  for _, k in ipairs({ 'weatherPreset', 'weatherIntensity', 'weatherChange', 'weatherPrecip', 'rainVisibility', 'realClouds',
      'realFog', 'realWind', 'realPrecip', 'fogLimit' }) do
    settings.set(k, settings.SCHEMA[k].default)
  end
end
-- the switch to manual when the weather (time) is changed in the game: weather.lua / sky.lua set
-- their own mode, then save it here; applying it again is not needed (and not done)
local nCalls, nSky = #wCalls, #skyCalls
wMode, skyMode = 'manual', 'manual'
local rw, rs = settings.set('weatherMode', 'manual'), settings.set('skyMode', 'manual')
T.check(rw.ok and rs.ok and files[settings.FILE].weatherMode == 'manual' and files[settings.FILE].skyMode == 'manual',
  'switch to manual: saved')
T.check(#wCalls == nCalls and #skyCalls == nSky, 'switch to manual: the mode is not applied again')
T.check(settings.uiState().settings.weatherMode == 'manual' and settings.uiState().settings.skyMode == 'manual',
  'switch to manual: the page reads it (uiState, polled every 2 s)')
T.check(settings.load().weatherMode == 'manual', 'switch to manual: kept for the next start')
settings.set('weatherMode', 'real')
settings.set('skyMode', 'real')
T.check(wCalls[#wCalls] == 'mode real' and skyCalls[#skyCalls] == 'mode real', 'Real again from the page: applied')
-- Real chosen while already real (the dropdown, a reset to defaults): applied as before, which clears
-- a gravity change made in the game (weather.lua keeps it until setMode('real'))
nCalls = #wCalls
settings.set('weatherMode', 'real')
T.check(#wCalls == nCalls + 1 and wCalls[#wCalls] == 'mode real', 'Real while real: applied again (the gravity override)')
settings.set('realGravity', true)
-- without the core extension: straight to rebase.lua
beamngEarth_core = nil
settings.set('rebaseDistance', 7000)
T.check(rebase.distance == 7000, 'rebaseDistance without the core extension: rebase.setDistance')

------------------------------------------------------------------------------------------
-- view distance: only in our level, the default never touches the engine

local post = 0
scenetree.theLevelInfo = { visibleDistance = 100000, postApply = function() post = post + 1 end }
local level = 'west_coast_usa'
function getCurrentLevelIdentifier() return level end
settings.set('viewDistanceKm', 300)
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and post == 0, 'view distance: the horizon default never touches it')
settings.set('viewDistanceMode', 'fixed')
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and post == 0, 'view distance: other levels untouched')
level = 'beamng_earth'
settings.onClientPostStartMission()
T.check(scenetree.theLevelInfo.visibleDistance == 300000 and post == 1, 'view distance: applied in our level, with postApply')
settings.set('viewDistanceMode', 'horizon')
settings.set('viewDistanceKm', 200)

T.check(scenetree.theLevelInfo.visibleDistance == 100000 and post == 2, 'horizon after fixed: the level\'s 100 km back once')
settings.set('viewDistanceMode', 'fixed')
T.check(scenetree.theLevelInfo.visibleDistance == 200000 and post == 3, 'fixed again: 200 km')
do  -- the 3D map open: no fixed distance (its view reaches as far as its eye), the fixed one back when it closes
  local post0, active = post, true
  beamngEarth_map3d = { isActive = function() return active end }
  settings.set('viewDistanceKm', 1)
  T.check(settings.fixedViewM() == nil, 'map open: no fixed view distance')
  settings.reapplyView()
  T.check(scenetree.theLevelInfo.visibleDistance == 100000, 'map open: the level\'s distance, not 1 km')
  active = false
  T.check(settings.fixedViewM() == 1000, 'map closed: 1 km')
  scenetree.theLevelInfo.visibleDistance = 900000     -- (a globe view raised it meanwhile)
  settings.reapplyView()
  T.check(scenetree.theLevelInfo.visibleDistance == 1000, 'map closed: the fixed 1 km back, whatever was set meanwhile')
  settings.set('viewDistanceKm', 100)                 -- (the default value, fixed)
  active = true
  settings.reapplyView()
  scenetree.theLevelInfo.visibleDistance = 900000     -- (a globe view raised it)
  active = false
  settings.reapplyView()
  T.check(scenetree.theLevelInfo.visibleDistance == 100000, 'map closed: a fixed 100 km (the default value) back too')
  beamngEarth_map3d = nil
  settings.set('viewDistanceKm', 200)
  post = post0                                        -- (the checks below count postApply calls from here)
end
settings.uiReset()
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and post == 4, 'reset (horizon): back to 100 km (applied, it had changed)')
settings.onClientPostStartMission()
T.check(post == 4, 'the default at level start: the engine is not touched')

------------------------------------------------------------------------------------------
-- the page: compact HUD, hidden unless hudVisible

ui.visible, ui.compact = true, false
T.check(not settings.pageExists() and not settings.hudHiddenAtStart() and ui.compact == false,
  'no page: the window stays as before')
ui_pause_actions = { getVisibleModTabs = function()
  return { { tabId = 'mod:mods', buttons = { { id = 'taa-standalone-settings' }, { id = settings.BUTTON_ID } } } }
end }
T.check(settings.pageExists(), 'page: found in the pause menu registry')
T.check(settings.hudHiddenAtStart() == true and ui.compact and ui.visible == false, 'page: compact HUD, hidden at start')
settings.set('hudVisible', true)
T.check(ui.visible == true, 'hudVisible on: shown at once')
T.check(settings.hudHiddenAtStart() == false and ui.visible == true, 'hudVisible on: shown at level start')
settings.set('hudVisible', false)
T.check(ui.visible == false, 'hudVisible off: hidden at once')
ui_pause_actions = nil
T.check(settings.setPageExists(true) and settings.pageExists(), 'index.js can say the page exists')
T.check(settings.uiShowHud(true) == true and ui.visible, 'uiShowHud')

------------------------------------------------------------------------------------------
-- bridge calls

local devCalls = {}
beamngEarth_dev = { set = function(nm, on) devCalls[#devCalls + 1] = nm .. '=' .. tostring(on) end,
  preset = function(nm) devCalls[#devCalls + 1] = 'preset ' .. nm end,
  setParam = function(nm, v) devCalls[#devCalls + 1] = nm .. ':' .. v end,
  state = function() return { active = true } end }
local stTbl = { sessionId = 'abc', anchorId = 3, anchor = { lat = 1, lon = 2 }, status = 'ok', inOurLevel = true,
  player = { lat = 1.1, lon = 2.2, dist = 500 } }
beamngEarth_core = { _state = function() return stTbl end, attribution = function() return 'credits' end }
local s = settings.uiState()
T.check(s.settings.rebaseDistance == settings.get('rebaseDistance') and #s.schema == #settings.ORDER, 'uiState: settings + schema')
T.check(s.status.connection == 'disconnected' and s.status.session == 'abc' and s.status.anchorId == 3
  and s.status.attribution == 'credits' and s.status.dist == 500, 'uiState: status from the core')
T.check(s.dev and s.dev.active, 'uiState: dev state')
T.check(s.status.weather == 'Weather (real): 20 C' and s.status.gravity:match('EGM2008'),
  'uiState: server features (weather, gravity)')
T.check(s.status.deshadow == nil and s.status.colormatch == nil, 'uiState: no imagery rows (left the About page)')
T.check(settings.uiDevSet('tint', true).active and devCalls[1] == 'tint=true', 'uiDevSet forwards')
settings.uiDevPreset('lod')
T.check(devCalls[2] == 'preset lod', 'uiDevPreset forwards')
settings.uiSet('devOutlineKm', 5)
T.check(devCalls[3] == 'outlineKm:5', 'dev radius applied to the dev module')
do
  local before = writes
  local applyGlow, liveGlow = settings.APPLY.streetLampGlow
  settings.APPLY.streetLampGlow = function(v) liveGlow = v end
  settings.uiSet('streetLampGlow', 45)
  settings.onUpdate(0.20)
  settings.uiSet('streetLampGlow', 0)
  settings.uiSet('streetLampBrightness', 30)
  settings.uiSet('streetLampBeam', 120)
  settings.onUpdate(0.20)
  T.check(liveGlow == 0 and writes == before, 'lamp slider drag applies live and postpones the write')
  settings.onUpdate(0.10)
  local file = files[settings.FILE]
  T.check(writes == before + 1 and file.streetLampGlow == 0 and file.streetLampBrightness == 30
    and file.streetLampBeam == 120, 'one write keeps the final values of all three sliders')
  settings.APPLY.streetLampGlow = applyGlow

  settings.uiSet('streetLampGlow', 10)
  settings.set('streetLampBrightness', 40)
  settings.onUpdate(1)
  T.check(writes == before + 2 and files[settings.FILE].streetLampGlow == 10, 'an immediate save covers the pending drag')
  settings.uiSet('streetLampGlow', 15)
  settings.onExit()
  settings.onExtensionUnloaded()
  T.check(writes == before + 3 and files[settings.FILE].streetLampGlow == 15, 'exit and unload flush the last drag once')

  local write = jsonWriteFile
  jsonWriteFile = function() return false end
  settings.uiSet('streetLampGlow', 20)
  settings.onUpdate(1)
  T.check(settings.uiState().status.lampSaveError and files[settings.FILE].streetLampGlow == 15,
    'the page reports a failed slider save')
  jsonWriteFile = write
  settings.uiSet('streetLampGlow', 25)
  settings.onUpdate(1)
  T.check(not settings.uiState().status.lampSaveError and files[settings.FILE].streetLampGlow == 25,
    'the next successful save clears the error')
end
local res = settings.uiReset()
T.check(res.rebaseDistance == rebase.DEFAULT_DISTANCE and files[settings.FILE].rebaseDistance == rebase.DEFAULT_DISTANCE,
  'uiReset: defaults saved')

------------------------------------------------------------------------------------------
-- the download cache (server cache.py): the cap setting, the usage line, the clear button

T.check(settings.defaults().cacheCapGb == 20 and settings.cacheCapGb() == 20, 'cache cap: 20 GB by default')
T.check(settings.validate('cacheCapGb', '7') == 7 and settings.validate('cacheCapGb', 12.5) == 12.5
  and settings.validate('cacheCapGb', 'unlimited') == 0 and settings.validate('cacheCapGb', -3) == 0
  and settings.validate('cacheCapGb', 'lots') == nil,
  'cache cap: any number of GB typed (the old choices and "unlimited" (0) still read)')
local capsSent, clears, queries, connected = {}, 0, 0, true
local cacheInfo = nil
beamngEarth_core = { _state = function() return stTbl end,
  cacheSetCap = function(gb) capsSent[#capsSent + 1] = gb; return connected end,
  cacheClear = function() clears = clears + 1; return connected end,
  cacheQuery = function() queries = queries + 1; return connected end,
  cacheState = function() return cacheInfo end }
settings.uiSet('cacheCapGb', '50')
settings.uiSet('cacheCapGb', 'unlimited')
T.check(capsSent[1] == 50 and capsSent[2] == 0 and files[settings.FILE].cacheCapGb == 0,
  'cache cap: saved, sent to the server in GB (unlimited = 0)')
settings.applyAll()
T.check(capsSent[3] == 0, 'cache cap: applied with the rest (the level start)')
T.check(settings.cacheLine(nil) == 'no information from the server', 'cache line: no server (or one without a cache)')
T.check(settings.cacheLine({ usedBytes = 3e9, capBytes = 20e9, files = 10, ready = true, managed = true,
  pinnedBytes = 1.5e9 }) == '3.0 GB of 20 GB, 10 files, 1.5 GB in saved areas (Clear cache keeps them)',
  'cache line: the saved areas\' share')
T.check(settings.cacheLine({ usedBytes = 1.23e9, capBytes = 20e9, files = 34877, ready = true, managed = true })
  == '1.2 GB of 20 GB, 34877 files', 'cache line: used of cap')
T.check(settings.cacheLine({ usedBytes = 45e6, capBytes = 0, files = 9, ready = true, managed = true })
  == '45 MB, 9 files (no limit)', 'cache line: unlimited, small')
T.check(settings.cacheLine({ usedBytes = 3e9, capBytes = 5e9, files = 1, ready = false, managed = true })
  == 'counting files... (3.0 GB so far)', 'cache line: the server is still counting')
T.check(settings.cacheLine({ usedBytes = 3e9, capBytes = 5e9, files = 2, ready = true, managed = false })
  :match('newer version'), 'cache line: a cache from a newer version is left alone')
cacheInfo = { usedBytes = 1.23e9, capBytes = 20e9, files = 10, ready = true, managed = true, clears = 1, clearedBytes = 5e8 }
local q0 = queries
local st1 = settings.uiState().status.cache
T.check(st1.line == '1.2 GB of 20 GB, 10 files' and st1.clears == 1 and st1.clearedText == '0.5 GB',
  'uiState: the cache line and the last clear')
for _ = 1, settings.CACHE_POLL - 1 do settings.uiState() end
T.check(queries - q0 == 1, 'uiState: fresh numbers asked once per CACHE_POLL polls (' .. (queries - q0) .. ')')
local r = settings.uiCacheClear()
T.check(r.ok and clears == 1, 'uiCacheClear: sent')
connected = false
r = settings.uiCacheClear()
T.check(not r.ok and r.error == 'server not connected', 'uiCacheClear: not connected')
beamngEarth_core.cacheClear = function() return false, 'the server has no download cache' end
r = settings.uiCacheClear()
T.check(not r.ok and r.error == 'the server has no download cache', 'uiCacheClear: core\'s reason shown')
beamngEarth_core = nil
r = settings.uiCacheClear()
T.check(not r.ok and r.error == 'mod not loaded', 'uiCacheClear: no core')
settings.uiReset()
T.check(settings.get('cacheCapGb') == 20, 'uiReset: the cap back to 20 GB')

------------------------------------------------------------------------------------------
-- the compact HUD draws (permissive imgui stub)

local drawnText = {}
ui_imgui = setmetatable({
  BoolPtr = function(v) return { [0] = v } end, DoublePtr = function(v) return { [0] = v } end,
  FloatPtr = function(v) return { [0] = v } end, Begin = function() return true end,
  Button = function() return false end, TextUnformatted = function(t) drawnText[#drawnText + 1] = t end,
}, { __index = function() return function() end end })
beamngEarth_dev = { isActive = function() return false end, toggleLast = function() end }
ui.visible, ui.compact = true, true
local view = { connection = 'connected', anchorId = 2, dist = 1200, toRebase = 13800, farText = 'Far tiles: 300 live',
  status = 'ok', defaultLat = 1, defaultLon = 2, rebaseDistance = 15000, rebaseMin = 2000, rebaseMax = 16000, attribution = 'c' }
local okDraw, errDraw = pcall(ui.draw, view, { teleport = function() end, setRebaseDistance = function(m) return m end })
local joined = table.concat(drawnText, '\n')
T.check(okDraw and joined:match('rebase in 13.8 km') and joined:match('pause menu > BeamNG.Earth'),
  'compact HUD: status line and the settings hint (' .. tostring(errDraw) .. ')')
ui.compact, drawnText = false, {}
okDraw = pcall(ui.draw, view, { teleport = function() end, setRebaseDistance = function(m) return m end })
T.check(okDraw and table.concat(drawnText, '\n'):match('Anchor: #2'), 'full window still draws')

------------------------------------------------------------------------------------------
-- the page's own copy of the defaults (earthSettingsStore.js settingsSchema: its reset buttons and
-- "default" labels) agrees with SCHEMA for every persisted setting it lists

do
  local f = io.open(dir .. '/../beamng_earth/ui/ui-vue/mods/beamngEarth/earthSettingsStore.js', 'r')
  local page = f and f:read('*a') or ''
  if f then f:close() end
  local defs, seen = settings.defaults(), 0
  for id, val in page:gmatch('{ id: "(%w+)", type: "%w+",[^\n]-default: ([^,]+),') do
    if settings.SCHEMA[id] then
      seen = seen + 1
      local v = val:match('^"(.*)"$')
      if v == nil then
        if val == 'true' then v = true elseif val == 'false' then v = false else v = tonumber(val) end
      end
      T.check(v == defs[id], 'page default of ' .. id .. ' (' .. tostring(val) .. ') = settings.lua\'s (' .. tostring(defs[id]) .. ')')
    end
  end
  T.check(seen >= 10, 'page defaults compared (' .. seen .. ')')
end

------------------------------------------------------------------------------------------
-- the world map's tile files (settings.mapTiles -> core.requestMapTiles -> server map_tiles)
do
  local sent = {}
  local core0, fs0 = beamngEarth_core, FS
  beamngEarth_core = { requestMapTiles = function(list) sent[#sent + 1] = list; return true end }
  local have = {}
  FS = { fileExists = function(_, p) return have[p] == true end }
  T.check(settings.mapTilePath('sat', 3, 2, 1) == '/temp/beamngEarth/maptiles2/3/2/1.jpg', 'sat tiles where they were')
  T.check(settings.mapTilePath('map', 3, 2, 1) == '/temp/beamngEarth/maptiles2/map/3/2/1.jpg', 'map layer path')
  T.check(settings.mapTilePath('labels', 3, 2, 1) == '/temp/beamngEarth/maptiles2/labels/3/2/1.png', 'labels layer path')
  have[settings.mapTilePath('sat', 5, 1, 1)] = true
  local list = { { 5, 1, 1 }, { 5, 2, 1, 'map' }, { 5, 2, 1, 'labels' }, { 5, 3, 1, 'osm' }, { 'x', 1, 1 } }
  local ready = settings.mapTiles(list)
  T.check(#ready == 1 and ready[1] == 'sat/5/1/1', 'ready keys carry the layer')
  T.check(#sent == 1 and #sent[1] == 2 and sent[1][1][4] == 'map' and sent[1][2][4] == 'labels',
    'the missing ones asked, in order, unknown layers and bad tiles left out')
  settings.mapTiles(list)
  T.check(#sent == 1, 'the same missing list is not sent again at once')
  have[settings.mapTilePath('map', 5, 2, 1)] = true
  ready = settings.mapTiles(list)
  T.check(#ready == 2 and #sent == 2 and #sent[2] == 1 and sent[2][1][4] == 'labels', 'a changed list goes out at once')
  have[settings.mapTilePath('labels', 5, 2, 1)] = true
  settings.mapTiles(list)
  T.check(#sent == 3 and #sent[3] == 0, 'nothing missing any more: an empty list cancels the last one')
  settings.mapTiles(list)
  T.check(#sent == 3, 'and only once')
  -- a sat tile with only its stand-in there (server maptiles.PROV_DIR): shown from its own path, still asked for
  T.check(settings.mapTilePath('satp', 3, 2, 1) == '/temp/beamngEarth/maptiles2/prov/3/2/1.jpg', 'stand-in path')
  have[settings.mapTilePath('satp', 6, 1, 1)] = true
  ready = settings.mapTiles({ { 6, 1, 1 }, { 6, 2, 1 } })
  T.check(#ready == 1 and ready[1] == 'satp/6/1/1', 'a stand-in comes back as satp')
  T.check(#sent == 4 and #sent[4] == 2 and sent[4][1][2] == 1, 'the tile with a stand-in is still asked for')
  have[settings.mapTilePath('sat', 6, 1, 1)] = true
  ready = settings.mapTiles({ { 6, 1, 1 } })
  T.check(#ready == 1 and ready[1] == 'sat/6/1/1', 'the real tile once it is there')
  beamngEarth_core, FS = core0, fs0
end

-- the Feedback buttons: the menu goes to play first, the report runs FEEDBACK_FRAMES frames later
do
  local states, calls = {}, {}
  local gh0, rep0 = rawget(_G, 'guihooks'), rawget(_G, 'beamngEarth_report')
  _G.guihooks = { trigger = function(name, d) if name == 'ChangeState' then states[#states + 1] = d.state end end }
  _G.beamngEarth_report = { note = function() calls[#calls + 1] = 'note' end,
                            profiler = function() calls[#calls + 1] = 'profiler' end }
  T.check(settings.feedback('nope').error ~= nil and #states == 0, 'feedback: an unknown kind does nothing')
  T.check(settings.feedback('report').ok and states[1] == 'play', 'feedback: the menu closes at once')
  for _ = 1, settings.FEEDBACK_FRAMES - 1 do settings.onUpdate() end
  T.check(#calls == 0, 'feedback: not while the menu may still show')
  settings.onUpdate()
  T.check(calls[1] == 'note' and #calls == 1, 'feedback: the report window after the frames')
  settings.feedback('profiler')
  for _ = 1, settings.FEEDBACK_FRAMES + 2 do settings.onUpdate() end
  T.check(calls[2] == 'profiler' and #calls == 2, 'feedback: the profiler, once')
  _G.guihooks, _G.beamngEarth_report = gh0, rep0
end

-- leave the shared modules as found
rebase.distance, ui.visible, ui.compact, ui.hudHidden = dist0, vis0, compact0, false
-- a text setting: the dismissed update notice's version (core.lua drawUpdateNotice), not on the page
do
  local st = require('beamngEarth/settings')
  T.check(st.validate('updateDismissed', '1.5.1') == '1.5.1', 'updateDismissed: a version string')
  T.check(st.validate('updateDismissed', {}) == nil, 'updateDismissed: a table is refused')
  T.check(#st.validate('updateDismissed', string.rep('x', 100)) == 40, 'updateDismissed: at most maxLen characters')
  T.check(st.HIDDEN.updateDismissed, 'updateDismissed: not on the settings page')
end

-- the world server's share of the CPU (GitHub #529): on the page, the defaults as before (server cpupin.player_settings)
do
  local st = require('beamngEarth/settings')
  T.check(st.SCHEMA.serverCores.kind == 'enum' and st.SCHEMA.serverCores.default == 'auto', 'serverCores: auto by default')
  T.check(st.SCHEMA.serverPriority.kind == 'enum' and st.SCHEMA.serverPriority.default == 'low', 'serverPriority: low by default')
  T.check(st.validate('serverCores', '2') == '2' and st.validate('serverPriority', 'normal') == 'normal', 'the choices')
  local on = {}
  for _, k in ipairs(st.ORDER) do on[k] = true end
  T.check(on.serverCores and on.serverPriority, 'both on the settings page')
end

-- the 3dmr.eu models' switch: on the page, on by default (server cpupin.player_settings reads it when it starts)
do
  local st = require('beamngEarth/settings')
  T.check(st.SCHEMA.models3dmr.kind == 'bool' and st.SCHEMA.models3dmr.default == true, 'models3dmr: on by default')
  local on = {}
  for _, k in ipairs(st.ORDER) do on[k] = true end
  T.check(on.models3dmr, 'models3dmr on the settings page')
end

-- "Borrow game cores when behind" (GitHub #1643): on the page, on by default (= as before), a restart setting (server
-- cpupin.player_settings reads it when it starts); a value outside the grammar keeps the default
do
  local st = require('beamngEarth/settings')
  local s = st.SCHEMA.serverBorrowCores
  T.check(s and s.kind == 'bool' and s.default == true, 'serverBorrowCores: on by default')
  T.check(st.defaults().serverBorrowCores == true, 'serverBorrowCores: in the defaults')
  local on, restart = {}, {}
  for _, k in ipairs(st.ORDER) do on[k] = true end
  for _, k in ipairs(st.RESTART_KEYS) do restart[k] = true end
  T.check(on.serverBorrowCores and not st.HIDDEN.serverBorrowCores, 'serverBorrowCores on the settings page')
  T.check(restart.serverBorrowCores, 'serverBorrowCores needs a server restart')
  T.check(st.validate('serverBorrowCores', false) == false and st.validate('serverBorrowCores', 'false') == false
    and st.validate('serverBorrowCores', 0) == false, 'serverBorrowCores: off by the grammar')
  T.check(st.validate('serverBorrowCores', 'no') == nil and st.validate('serverBorrowCores', '0') == nil
    and st.validate('serverBorrowCores', 2) == nil, 'serverBorrowCores: other values refused (the default kept)')
end

-- the map holds off the car's controls (the user, 2026-10-21: the controller drove the car behind the map): the stock
-- groups and every driving action by name
do
  local filter = { createActionTemplate = function(groups) return { 'camera_1', 'funBoom' } end }
  local actions = { getActiveActions = function() return {
    accelerate = { cat = 'vehicle' }, steering = { cat = 'vehicle' }, pickup__toggleBed = { cat = 'vehicle_specific' },
    bigMapZoom = { cat = 'gameplay' }, funBoom = { cat = 'vehicle' } } end }
  local got = {}
  for _, a in ipairs(settings.mapBlockedActions(filter, actions)) do got[a] = (got[a] or 0) + 1 end
  T.check(got.accelerate == 1 and got.steering == 1 and got.pickup__toggleBed == 1, 'map: driving actions blocked')
  T.check(got.camera_1 == 1 and got.funBoom == 1 and not got.bigMapZoom, 'map: the stock groups, once each; its own kept')
  got = {}
  for _, a in ipairs(settings.mapBlockedActions(filter, nil)) do got[a] = true end
  T.check(got.accelerate and got.steering and got.brake, 'map: the fallback list without the action list')
end

-- X and Y on the map: the vehicle triggers they are bound to go to the map while it is open, as before after
do
  local sent, orig = {}, {}
  local vt = { onActionEvent = function(id, v) orig[#orig + 1] = id end }
  local saved = { core_vehicleTriggers = rawget(_G, 'core_vehicleTriggers'), freeroam_bigMapMode = rawget(_G, 'freeroam_bigMapMode'),
    guihooks = rawget(_G, 'guihooks'), pushActionMap = rawget(_G, 'pushActionMap'), popActionMap = rawget(_G, 'popActionMap') }
  core_vehicleTriggers, freeroam_bigMapMode = vt, {}
  guihooks = { trigger = function(name, d) if name == settings.MAP_INPUT_EVENT then sent[#sent + 1] = d.kind end end }
  pushActionMap, popActionMap = function() end, function() end
  settings.mapControls(true)
  vt.onActionEvent(1, 1) vt.onActionEvent(2, 1) vt.onActionEvent(0, 1)
  T.check(sent[1] == 'pad_x' and sent[2] == 'pad_y' and #orig == 1 and orig[1] == 0, 'map open: X / Y to the map, others as before')
  settings.mapControls(false)
  vt.onActionEvent(1, 1)
  T.check(#sent == 2 and orig[2] == 1, 'map closed: the triggers as before')
  for k, v in pairs(saved) do rawset(_G, k, v) end
end

-- Handled BigMap inputs stop before the menus' overlapping bindings (#766); the original policy is restored.
do
  local saved = { freeroam_bigMapMode = rawget(_G, 'freeroam_bigMapMode'), guihooks = rawget(_G, 'guihooks'),
    pushActionMap = rawget(_G, 'pushActionMap'), popActionMap = rawget(_G, 'popActionMap') }
  local find = scenetree.findObject
  for _, previous in ipairs({false, true}) do
    local am, sent = { trapHandledEvents = previous }, {}
    local originalZoom = function() end
    freeroam_bigMapMode = { zoomInOut = originalZoom }
    scenetree.findObject = function(name) if name == 'BigMapActionMap' then return am end end
    guihooks = { trigger = function(name, d) if name == settings.MAP_INPUT_EVENT then sent[#sent + 1] = d.kind end end }
    pushActionMap, popActionMap = function() end, function() end
    settings.mapControls(true)
    settings.mapControls(true) -- opening twice must not replace the saved policy
    freeroam_bigMapMode.zoomInOut(1, true)
    -- The lower menu map receives the input only when the top action map allows a handled event through.
    if not am.trapHandledEvents then freeroam_bigMapMode.onChangeUiFilter(1, 1) end
    T.check(#sent == 1 and sent[1] == 'zoom_trigger', 'map zoom does not also cycle the cache layer')
    freeroam_bigMapMode.onChangeUiFilter(1, -1)
    T.check(sent[2] == 'filter', 'a dedicated bumper still cycles the cache layer')
    settings.mapControls(false)
    T.check(am.trapHandledEvents == previous and freeroam_bigMapMode.zoomInOut == originalZoom,
      'map close restores action-map policy and stock callbacks')
  end
  scenetree.findObject = find
  for k, v in pairs(saved) do rawset(_G, k, v) end
end

-- The map's hold on the controls goes when the map stops asking for its state (its close lost, GitHub #252) or a level
-- starts, never while it asks
do
  local pops, popped = 0, {}
  local filter = { createActionTemplate = function() return {} end, setGroup = function() end,
    addAction = function(_, group, on) popped[#popped + 1] = on end }
  local saved = { core_input_actionFilter = rawget(_G, 'core_input_actionFilter'), freeroam_bigMapMode = rawget(_G, 'freeroam_bigMapMode'),
    pushActionMap = rawget(_G, 'pushActionMap'), popActionMap = rawget(_G, 'popActionMap'), clock = os.clock }
  local now = 100
  os.clock = function() return now end
  core_input_actionFilter, freeroam_bigMapMode = filter, {}
  pushActionMap, popActionMap = function() end, function() pops = pops + 1 end
  settings.mapOpened(true)
  T.check(popped[1] == true, 'map open: the driving actions blocked')
  for _ = 1, 8 do now = now + 1; pcall(settings.uiMapState); settings.onUpdate() end
  T.check(pops == 0 and settings.isMapOpen(), 'map asking every second: held (pops ' .. pops .. ', open ' .. tostring(settings.isMapOpen()) .. ')')
  now = now + settings.MAP_LOST_S + 0.5
  settings.onUpdate()
  T.check(pops == 1 and popped[#popped] == false and not settings.isMapOpen(), 'map silent: the controls given back')
  settings.mapOpened(true)
  settings.onClientPostStartMission()
  T.check(pops == 2 and popped[#popped] == false, 'a level start: given back')
  os.clock = saved.clock
  saved.clock = nil
  for k, v in pairs(saved) do rawset(_G, k, v) end
end

-- mapControls(false) and onExtensionUnloaded release BigMap and beamngEarthMapBlocked even when mapCtl is nil
do
  local popArgs, filterArgs = {}, {}
  local origEnter, origToggle = function() end, function() end
  local bm = { enterBigMap = origEnter, toggleBigMap = origToggle }
  local saved = {
    core_input_actionFilter = rawget(_G, 'core_input_actionFilter'),
    freeroam_bigMapMode = rawget(_G, 'freeroam_bigMapMode'),
    popActionMap = rawget(_G, 'popActionMap'),
  }
  core_input_actionFilter = {
    addAction = function(dev, name, on) filterArgs[#filterArgs + 1] = { dev, name, on } end,
  }
  freeroam_bigMapMode = bm
  popActionMap = function(name) popArgs[#popArgs + 1] = name end

  settings.mapControls(false)
  T.check(#popArgs == 1 and popArgs[1] == 'BigMap', 'mapControls(false) with nil mapCtl pops BigMap')
  T.check(#filterArgs == 1 and filterArgs[1][1] == 0 and filterArgs[1][2] == 'beamngEarthMapBlocked' and filterArgs[1][3] == false,
    'mapControls(false) with nil mapCtl clears beamngEarthMapBlocked filter')

  settings.redirectBigMap(true)
  T.check(bm.enterBigMap ~= origEnter and bm.toggleBigMap ~= origToggle, 'redirectBigMap(true) wraps BigMap handlers')
  settings.onExtensionUnloaded()
  T.check(#popArgs == 2 and popArgs[2] == 'BigMap', 'onExtensionUnloaded pops BigMap')
  T.check(#filterArgs == 2 and filterArgs[2][2] == 'beamngEarthMapBlocked' and filterArgs[2][3] == false,
    'onExtensionUnloaded clears beamngEarthMapBlocked filter')
  T.check(not settings.isMapOpen(), 'onExtensionUnloaded clears mapOpen')
  T.check(bm.enterBigMap == origEnter and bm.toggleBigMap == origToggle,
    'onExtensionUnloaded restores BigMap handlers')

  for k, v in pairs(saved) do rawset(_G, k, v) end
end

-- The map's other players in a BeamMP session: none is nil, not an empty table (it reaches EarthMap.vue as {}, not
-- [], and the map's .map() threw every second: the map stopped drawing in multiplayer; PR #509 by Astel123457).
do
  local b0, m0 = package.loaded['beamngEarth/beammp'], package.loaded['beamngEarth/mpsession']
  local others = {}
  package.loaded['beamngEarth/beammp'] = { inSession = function() return true end }
  package.loaded['beamngEarth/mpsession'] = { others = function() return others end }
  local ok, st = pcall(settings.uiMapState)
  T.check(ok and st.others == nil, 'map in a session, no other players: others nil')
  others = { { name = 'a', lat = 1, lon = 2 } }
  ok, st = pcall(settings.uiMapState)
  T.check(ok and type(st.others) == 'table' and #st.others == 1, 'map in a session, one other player: listed')
  package.loaded['beamngEarth/beammp'], package.loaded['beamngEarth/mpsession'] = b0, m0
end

-- #44: dashboard visibility is a persisted player setting.
do
  local dashboard0, settingsFile0 = rawget(_G, 'beamngEarth_dashboard'), files[settings.FILE]
  beamngEarth_dashboard = nil
  settings.load()
  settings.set('dashboardSatellite', false)
  T.check(files[settings.FILE].dashboardSatellite == false, '#44: dashboard visibility off is persisted')
  T.check(settings.load().dashboardSatellite == false, '#44: dashboard visibility off survives reload')
  settings.set('dashboardSatellite', true)
  T.check(files[settings.FILE].dashboardSatellite == true, '#44: dashboard visibility on is persisted')
  beamngEarth_dashboard = dashboard0
  files[settings.FILE] = settingsFile0
  settings.load()
end

-- #565: independent distant lights are opt-in and survive the settings round trip.
do
  local visual0, settingsFile0 = package.loaded['beamngEarth/trafficvisuals'], files[settings.FILE]
  local independent
  package.loaded['beamngEarth/trafficvisuals'] = { setWithoutTraffic = function(v) independent = v end }
  files[settings.FILE] = { version = 1 }
  T.check(settings.load().distantTrafficWithoutTraffic == false, 'older settings retain traffic-following lights')
  T.check(settings.set('distantTrafficWithoutTraffic', true).ok and independent == true,
    'independent lights apply through the renderer')
  T.check(files[settings.FILE].distantTrafficWithoutTraffic == true
      and settings.load().distantTrafficWithoutTraffic == true, 'independent lights survive reload')
  settings.set('distantTrafficWithoutTraffic', false)
  T.check(independent == false, 'traffic-following lights can be restored')
  package.loaded['beamngEarth/trafficvisuals'], files[settings.FILE] = visual0, settingsFile0
  settings.load()
end


do
  local visual0, settingsFile0 = package.loaded['beamngEarth/trafficvisuals'], files[settings.FILE]
  local quality
  package.loaded['beamngEarth/trafficvisuals'] = { setQuality = function(v) quality = v end }
  files[settings.FILE] = { version = 1, quality = 'low' }
  T.check(settings.load().distantTrafficQuality == 'low', 'an older Low preset gets the light traffic pool')
  files[settings.FILE] = { version = 1, quality = 'custom' }
  T.check(settings.load().distantTrafficQuality == 'high', 'Custom keeps the dense traffic default')
  for _, v in ipairs({ 'low', 'medium', 'high' }) do
    T.check(settings.set('distantTrafficQuality', v).ok and quality == v, 'traffic quality applies: ' .. v)
    T.check(settings.load().distantTrafficQuality == v, 'traffic quality survives reload: ' .. v)
  end
  T.check(not settings.set('distantTrafficQuality', 'ultra').ok, 'unknown traffic quality is rejected')
  package.loaded['beamngEarth/trafficvisuals'], files[settings.FILE] = visual0, settingsFile0
  settings.load()
end

-- presets: picking one sets its knobs; moving a knob makes it Custom (or the preset it now matches)
local r = settings.setQuality('low')
T.check(r.ok and settings.get('quality') == 'low' and settings.get('trees') == 'low' and settings.get('groundCover') == false,
  'Low sets its knobs')
settings.set('rocks', false)
T.check(settings.get('quality') == 'custom', 'a knob moved off the preset: Custom')
settings.set('rocks', true)
T.check(settings.get('quality') == 'low', 'moved back: the preset again')
settings.set('quality', 'ultra')
T.check(settings.get('trees') == 'high' and settings.get('nightLights') == 'many', 'Ultra through set()')
T.check(settings.validate('quality', 'bogus') == nil, 'an unknown preset is refused')

-- an older file with a knob changed and no quality: kept, Custom (the first run never overrides the player)
files[settings.FILE] = { version = 1, groundCover = false }
local v2 = settings.load()
T.check(v2.groundCover == false and v2.quality == 'custom', 'an old changed knob: kept, quality Custom')
files[settings.FILE] = { version = 1, groundCover = false, rocks = false, trees = 'low', nightLights = 'few',
  groundCoverDensity = 'low', viewDistanceMode = 'fixed', viewDistanceKm = 40 }
local v3 = settings.load()
T.check(v3.quality == 'custom' or v3.quality == 'low', 'old knobs that match no preset stay theirs')
-- town signs on by default (version 2, 2026-11-10): a version-1 file's false was the old default, a version-2 one's a choice
files[settings.FILE] = nil
T.check(settings.load().townSigns == true, 'no file: town signs on')
files[settings.FILE] = { version = 1, townSigns = false }
T.check(settings.load().townSigns == true, 'a version-1 file: on (false was the old default)')
files[settings.FILE] = { version = 2, townSigns = false }
T.check(settings.load().townSigns == false, 'a version-2 file: the player turned them off')
files[settings.FILE] = nil

-- the Experimental page (2026-11-15: the server's BNE_* build switches, server/experimental.py FEATURES): every switch
-- a bool, on the settings page, off by default but for M.DEFAULT_ON (road signs, guard rails at drops, rock faces:
-- on by default since version 5, tq279; a file older than version 5 had their false as the old default, a version-5
-- file's false is the player's); road signs a real switch since version 3
do
  local exp = { 'roadSigns', 'expNlRoadSigns', 'expRoadRevamp', 'expSurfaceOverlay', 'expNewSidewalks', 'expEuScenery', 'expDropRails', 'expEntranceFlares', 'expPriorityStops',
    'expRoadBumps', 'expRoughDirt', 'expRuralBank', 'expWearStrips', 'expGradeGuard', 'expTerrainBumps', 'expRoadFollow', 'expCliffWalls',
    'expTunnelLids', 'expAiTunnels', 'expRailCollide', 'expCatenary', 'expRailCrossings', 'expRailTunnels',
    'expRailCurves', 'expWatertight', 'expCanadaLidar', 'expStaleRevisit', 'expWinter', 'expWetRoads', 'expPuddlesV2',
    'expLeafCycle', 'expLocalSnow', 'expLocalRoadState',
    'expNodeMarkings', 'expRoadEnds', 'expCalming', 'expModelLod', 'expFullSpeed' }
  local inOrder, defaultOn = {}, {}
  for _, k in ipairs(settings.ORDER) do inOrder[k] = true end
  exp[#exp + 1] = 'standalonePaths'
  exp[#exp + 1] = 'localPois'
  exp[#exp + 1] = 'expStorefronts'
  exp[#exp + 1] = 'expPitches'
  for k, since in pairs(settings.DEFAULT_ON) do defaultOn[k] = true; T.check(since == 5, 'default on since version 5: ' .. k) end
  T.check(defaultOn.roadSigns and defaultOn.expDropRails and defaultOn.expCliffWalls, 'default on: the three plan-neutral switches')
  T.check(defaultOn.expWinter and defaultOn.expWetRoads and defaultOn.expLeafCycle and defaultOn.expLocalSnow
    and defaultOn.expLocalRoadState and not defaultOn.expPuddlesV2,
    'default on: the weather switches (tq279 commit 2), New puddles (server) not (a keyed build switch)')
  -- the Weather page's New puddle look: a mod setting, on by default from the same version with the same migration
  T.check(settings.CLIENT_DEFAULT_ON.weatherPuddleLook == 5 and settings.SCHEMA.weatherPuddleLook.default == true,
    'New puddle look on by default since version 5')
  files[settings.FILE] = { version = 4, weatherPuddleLook = false, expWinter = false, expLocalSnow = false }
  local vw = settings.load()
  T.check(vw.weatherPuddleLook == true and vw.expWinter == true and vw.expLocalSnow == true,
    'a version-4 file\'s weather false: the old default, turned on once')
  files[settings.FILE] = { version = 5, weatherPuddleLook = false, expWinter = false, expWetRoads = true }
  vw = settings.load()
  T.check(vw.weatherPuddleLook == false and vw.expWinter == false and vw.expWetRoads == true and vw.expLeafCycle == true,
    'a version-5 file\'s weather false is kept, the missing ones on')
  for _, k in ipairs(exp) do
    local s = settings.SCHEMA[k]
    T.check(s and s.kind == 'bool' and s.default == (defaultOn[k] == true),
      'experimental ' .. k .. ': a bool, ' .. (defaultOn[k] and 'on' or 'off') .. ' by default')
    T.check(inOrder[k] and not settings.HIDDEN[k], 'experimental ' .. k .. ': on the settings page')
  end
  for k in pairs(defaultOn) do T.check(settings.SCHEMA[k] ~= nil, 'default on: ' .. k .. ' is a setting') end
  T.check(settings.VERSION == 5, 'settings version 5: the default-on switches')
  files[settings.FILE] = nil
  local v0 = settings.load()
  T.check(v0.roadSigns == true and v0.expDropRails == true and v0.expCliffWalls == true and v0.expRoadBumps == false,
    'no file: the default-on switches on, the others off')
  files[settings.FILE] = { version = 2, roadSigns = true, expRoadBumps = true }
  local v = settings.load()
  T.check(v.roadSigns == true, 'a version-2 file: road signs on (the default since version 5)')
  T.check(v.expRoadBumps == true, 'a version-2 file: another experimental switch is the player\'s')
  files[settings.FILE] = { version = 4, roadSigns = false, expDropRails = false, expCliffWalls = false, expRoadBumps = false }
  v = settings.load()
  T.check(v.roadSigns and v.expDropRails and v.expCliffWalls and v.expRoadBumps == false,
    'a version-4 file\'s false: the old default, turned on once (the v5 migration); another switch stays off')
  files[settings.FILE] = { version = 5, roadSigns = false, expDropRails = false, expCliffWalls = true }
  v = settings.load()
  T.check(v.roadSigns == false and v.expDropRails == false and v.expCliffWalls == true, 'a version-5 file\'s false is kept')
  -- a v4 file turned on by the migration, a switch turned off on the page: saved as version 5, kept at the next load
  files[settings.FILE] = { version = 4, expDropRails = false }
  settings.load()
  T.check(settings.uiSet('expDropRails', false).ok, 'turned off on the page')
  T.check(files[settings.FILE].version == 5 and files[settings.FILE].expDropRails == false, 'saved as version 5 with false')
  T.check(settings.load().expDropRails == false and settings.load().roadSigns == true, 'the off sticks; the others stay on')
  -- a failed save of an Experimental switch: refused, the last saved value kept (Codex r277 #6)
  local w0 = jsonWriteFile
  jsonWriteFile = function() return false end
  local r = settings.uiSet('expCliffWalls', false)
  jsonWriteFile = w0
  T.check(r.ok == false and settings.get('expCliffWalls') == true, 'a failed save: refused, still on')
  -- (Codex r279-flip3 #3) every restart-bound setting: a failed save keeps the file's value and says so; a preset that
  -- moves the Ground grid, the first run's preset and the reset keep the file's restart-bound values too
  for _, k in ipairs(settings.RESTART_KEYS) do
    local s = settings.SCHEMA[k]
    T.check(s ~= nil, 'restart key in SCHEMA: ' .. k)
    if s then
      local was = settings.get(k)
      local other = was
      if s.kind == 'bool' then other = not was
      elseif k == 'seasonDate' then other = was == 'real' and '10-27' or 'real'
      elseif s.kind == 'enum' then for _, v in ipairs(s.values) do if v ~= was then other = v; break end end
      elseif s.kind == 'hex' then other = was == '#303030' and '#555555' or '#303030'
      elseif s.kind == 'number' then other = was == s.min and s.max or s.min end
      jsonWriteFile = function() return false end
      local rk = settings.uiSet(k, other)
      jsonWriteFile = w0
      T.check(other ~= was and rk.ok == false and type(rk.error) == 'string' and settings.get(k) == was and rk.value == was,
        'a failed save keeps ' .. k)
    end
  end
  settings.uiSet('quality', 'ultra')
  local grid0 = settings.get('groundGrid')
  jsonWriteFile = function() return false end
  local rq = settings.setQuality('low')
  local rr = (function() settings.set('groundSource', 'generated'); return settings.uiReset() end)()
  jsonWriteFile = w0
  T.check(rq.ok == false and rq.error and settings.get('groundGrid') == grid0 and settings.PRESETS.low.groundGrid ~= grid0,
    'a failed preset save keeps the Ground grid')
  T.check(settings.get('expCliffWalls') == true and settings.get('groundGrid') == grid0, 'a failed reset keeps them too')
  T.check(settings.fileVersion({ version = '5' }) == 1 and settings.fileVersion({ version = 5.5 }) == 5.5
    and settings.fileVersion({ version = math.huge }) == 1 and settings.fileVersion({ version = true }) == 1,
    'fileVersion: a finite number only')
  -- per switch (Codex r277 #8): one made default-on later (version 6) migrates a version-5 false, the version-5 ones not
  settings.DEFAULT_ON.expRailCurves = 6
  files[settings.FILE] = { version = 5, roadSigns = false, expRailCurves = false }
  v = settings.load()
  T.check(v.roadSigns == false and v.expRailCurves == true, 'a v5 file: only the version-6 group migrates')
  settings.DEFAULT_ON.expRailCurves = nil
  -- the fixtures shared with the server (server/tests/test_experimental.py: experimental.value() of the same files)
  local J = dofile(dir .. '/minijson.lua')
  local fh = assert(io.open(dir .. '/fixtures/exp_defaults.json', 'r'))
  local fx = J.decode(fh:read('*a'))
  fh:close()
  T.check(#fx.cases >= 10, 'the shared fixtures read')
  for _, c in ipairs(fx.cases) do
    if c.unreadable then files[settings.FILE] = 'THROW' else files[settings.FILE] = c.file end
    local got = settings.load()
    for k, want in pairs(c.expect) do
      T.check(got[k] == want, 'fixture "' .. c.name .. '": ' .. k .. ' ' .. tostring(want) .. ' (got ' .. tostring(got[k]) .. ')')
    end
  end
  files[settings.FILE] = nil
  settings.load()
end

-- the Ground (2026-11-27: the generated ground the default, the Experimental "Generated ground" retired): a Graphics
-- page setting, generated by default; a version-3 file's expGenGround = false (the old default) gets the new default
-- and no warning; a version-4 file's choice of the photos is kept
do
  local s = settings.SCHEMA.groundSource
  T.check(s and s.kind == 'enum' and s.default == 'generated', 'groundSource: generated by default')
  local inOrder = {}
  for _, k in ipairs(settings.ORDER) do inOrder[k] = true end
  T.check(inOrder.groundSource and not settings.HIDDEN.groundSource, 'groundSource on the page')
  T.check(settings.SCHEMA.expGenGround == nil and not inOrder.expGenGround and settings.RETIRED.expGenGround,
    'expGenGround retired')
  T.check(settings.SCHEMA.expSubseaTunnels == nil and not inOrder.expSubseaTunnels and settings.RETIRED.expSubseaTunnels,
    'expSubseaTunnels retired: these tunnels are always built')
  T.check(settings.VERSION >= 4, 'settings version 4: the generated ground by default')
  files[settings.FILE] = nil
  T.check(settings.load().groundSource == 'generated', 'no file: generated')
  files[settings.FILE] = { version = 3, expGenGround = false }
  local v, warnings = settings.load()
  T.check(v.groundSource == 'generated' and #warnings == 0, 'a version-3 file with the old default: generated, no warning')
  files[settings.FILE] = { version = 3, expGenGround = true }
  T.check(settings.load().groundSource == 'generated', 'a version-3 file that chose it: generated')
  files[settings.FILE] = { version = 3, groundSource = 'photos' }
  T.check(settings.load().groundSource == 'generated', 'a version-3 file: generated (the server reads it so too)')
  files[settings.FILE] = { version = 4, groundSource = 'photos' }
  T.check(settings.load().groundSource == 'photos', 'a version-4 file: the player chose the photos')
  files[settings.FILE] = { version = 4, groundSource = 'generated' }
  T.check(settings.load().groundSource == 'generated', 'a version-4 file: generated')
  files[settings.FILE] = nil
  settings.load()
end

-- the map's preload of a place: picked (the box) or pointed at (hover: the light part), to core.preloadPlace
do
  local calls = {}
  local core0 = beamngEarth_core
  beamngEarth_core = { preloadPlace = function(lat, lon, hover) calls[#calls + 1] = { lat, lon, hover }; return true end }
  T.check(settings.uiMapPreload(40.5, '-73.25').ok == true, 'a pick goes to the core')
  T.check(calls[1][1] == 40.5 and calls[1][2] == -73.25 and calls[1][3] == false, 'a pick: not a hover')
  settings.uiMapPreload(40.5, -73.25, true)
  T.check(calls[2][3] == true, 'a hover says so')
  beamngEarth_core = nil
  T.check(settings.uiMapPreload(1, 2, true).ok == false, 'no core: nothing')
  beamngEarth_core = core0
end
-- Presets tune cliff detail without changing the player's category choices.
for name, detail in pairs({ low = 'low', medium = 'medium', high = 'normal', ultra = 'high', extreme = 'extreme' }) do
  T.check(settings.PRESETS[name].cliffDetail == detail, 'cliff detail follows ' .. name)
  T.check(settings.PRESETS[name].naturalCliffs == nil and settings.PRESETS[name].cliffRoadCuts == nil,
    'presets preserve cliff category choices')
  T.check(settings.PRESETS[name].cliffTextures == nil, 'presets never opt into a texture download')
end

-- The 2D map pauses the game while open (mapPause, on by default; report 5 of 2026-11-28): only a pause we made is let
-- go, never in a BeamMP session, never when the player had paused already.
do
  T.check(settings.SCHEMA.mapPause and settings.SCHEMA.mapPause.default == true, 'mapPause is on by default')
  local function fake(mp, paused)
    local h = { paused_ = paused, calls = {} }
    function h.mpSession() return mp end
    function h.paused() return h.paused_ end
    function h.carHeld() return false end
    function h.pause(on) h.paused_ = on; h.calls[#h.calls + 1] = on end
    return h
  end
  local h = fake(false, false)
  T.check(settings.mapHold(true, h) == true and h.paused_ and settings.mapPausedByUs(), 'open: paused')
  T.check(settings.mapHold(true, h) == false and #h.calls == 1, 'a second open does not pause again')
  T.check(settings.mapHold(false, h) == true and not h.paused_ and not settings.mapPausedByUs(), 'close: resumed')
  T.check(settings.mapHold(false, h) == false and #h.calls == 2, 'a second close does nothing')
  h = fake(true, false)
  T.check(settings.mapHold(true, h) == false and #h.calls == 0 and not settings.mapPausedByUs(), 'BeamMP: never paused')
  T.check(settings.mapHold(false, h) == false and #h.calls == 0, 'BeamMP: nothing resumed')
  h = fake(false, true)
  T.check(settings.mapHold(true, h) == false and #h.calls == 0, 'already paused by the player: left alone')
  T.check(settings.mapHold(false, h) == false and h.paused_, 'and still paused after the close')
  local was = settings.get('mapPause')
  settings.set('mapPause', false)
  h = fake(false, false)
  T.check(settings.mapHold(true, h) == false and #h.calls == 0, 'switched off: no pause')
  settings.set('mapPause', was)
end

-- Report 5 review: the pause is armed when the map opens, whether or not the stock big map mode exists; with the close
-- never arriving (a UI reload) the watchdog frees it, and so does the next mission start.
do
  local function fake(paused)
    local h = { paused_ = paused, calls = {} }
    function h.mpSession() return false end
    function h.paused() return h.paused_ end
    function h.carHeld() return false end
    function h.pause(on) h.paused_ = on; h.calls[#h.calls + 1] = on end
    return h
  end
  local savedHold, realClock = package.loaded['beamngEarth/simhold'], os.clock
  local now = 1000
  os.clock = function() return now end
  _G.freeroam_bigMapMode = nil
  local h = fake(false)
  package.loaded['beamngEarth/simhold'] = h
  settings.mapOpened(true)
  T.check(h.paused_ and settings.mapPausedByUs(), 'no big map mode: the map still pauses')
  settings.onUpdate()
  T.check(h.paused_, 'inside MAP_LOST_S: still paused')
  now = now + settings.MAP_LOST_S + 1
  settings.onUpdate()
  T.check(not h.paused_ and not settings.mapPausedByUs(), 'no close, no heartbeat: the watchdog resumes')
  -- a heartbeat keeps it
  now = now + 10
  settings.mapOpened(true)
  now = now + settings.MAP_LOST_S - 1
  settings.uiMapState()
  now = now + settings.MAP_LOST_S - 1
  settings.onUpdate()
  T.check(h.paused_, 'the map asking keeps the pause')
  -- the mission start gives it back too
  settings.onClientPostStartMission()
  T.check(not h.paused_ and not settings.mapPausedByUs(), 'a level start resumes')
  settings.mapOpened(false)
  os.clock = realClock
  package.loaded['beamngEarth/simhold'] = savedHold
end

-- power plants: on by default (the user, 2026-11-28); the light presets (Low, and Medium: the Steam Deck's first-run
-- pick) use the lightest plume detail, the others the default
do
  T.check(settings.SCHEMA.powerPlants.default == true, 'power plants on by default')
  T.check(settings.SCHEMA.plumeDetail.default == 'high', 'plume detail defaults to the High preset\'s')
  T.check(settings.PRESETS.low.plumeDetail == 'low', 'Low: the lightest plume detail')
  T.check(settings.PRESETS.medium.plumeDetail == 'low', 'Medium (the Steam Deck\'s): the lightest plume detail')
  T.check(settings.PRESETS.high.plumeDetail == 'high' and settings.PRESETS.ultra.plumeDetail == 'high'
    and settings.PRESETS.extreme.plumeDetail == 'high', 'High and up: the high detail')
  local q = settings.detectQuality({ name = 'AMD Custom GPU 0405 (RADV VANGOGH)', memoryMB = 1024 }, 16e9)
  T.check(q == 'medium' and settings.PRESETS[q].plumeDetail == 'low', 'a Steam Deck starts on the lightest plumes')
end
-- tq250/tq257/tq266: the maps' ONE GPS write: the stops go to gps.setQueue (its refusal comes back as the error), one point is
-- a plain destination, none is Clear; every write needs the GPS state's revision
do
  local savedGps = package.loaded['beamngEarth/gps']
  local got, cleared, rev = nil, false, 41
  package.loaded['beamngEarth/gps'] = {
    stopsRev = function() return rev end,
    clear = function() cleared, rev = true, rev + 1 end,
    setQueue = function(points)
      got = points
      if #points > 11 then return false, 'at most 11 points' end
      rev = rev + 1
      return true
    end }
  local r = settings.uiMapRoute({ { 1, 2, 'Stop' }, { 3, 4, 'Home' } }, 41)
  T.check(r.ok == true and r.error == nil and got[2][3] == 'Home' and r.rev == 42, 'stops and destination passed through')
  local many = {}
  for k = 1, 12 do many[k] = { k, k, '' } end
  r = settings.uiMapRoute(many, 42)
  T.check(r.ok == false and r.error == 'at most 11 points' and not r.stale and r.rev == 42, 'a refusal says why')
  got = nil
  for _, bad in ipairs({ { nil, 'missing' }, { '42', 'a string' }, { 42.5, 'a fraction' }, { 0 / 0, 'NaN' },
    { 41, 'an older one' } }) do
    r = settings.uiMapRoute({ { 1, 2, 'Home' } }, bad[1])
    T.check(not r.ok and r.stale and r.rev == 42 and got == nil, 'revision ' .. bad[2] .. ': refused, nothing written')
  end
  r = settings.uiMapRoute({}, 41)
  T.check(not r.ok and r.stale and not cleared, 'Clear from an older revision: refused, the GPS stays')
  r = settings.uiMapRoute({}, 42)
  T.check(r.ok and cleared and r.rev == 43 and got == nil, 'Clear: the GPS cleared, the new revision back')
  r = settings.uiMapRoute({ { 5, 6, 'Plain' } }, 43)
  T.check(r.ok and #got == 1 and got[1][3] == 'Plain' and r.rev == 44, 'one point: a plain destination')
  T.check(settings.uiMapGps == nil, 'no unconditional GPS write left for the maps')
  package.loaded['beamngEarth/gps'] = savedGps
end
-- tq255/tq257 (Codex r250a P2 #3, r250b P2 #5): with the real GPS, an edit made from a state the GPS has changed since
-- (a stop passed, another edit taken first) is refused, not written over it; the poll has the revision with no route
do
  local gps = require('beamngEarth/gps')
  gps.clear()
  local st0 = settings.uiMapState()
  T.check(st0.gps == nil and type(st0.gpsRev) == 'number' and st0.gpsRev == gps.stopsRev(),
    'no destination: the poll still has the revision')
  local r = settings.uiMapRoute({ { 1, 1, 'A' }, { 2, 2, 'B' }, { 3, 3, 'Home' } }, st0.gpsRev)
  T.check(r.ok and type(r.rev) == 'number' and r.rev ~= st0.gpsRev and gps.status().queue == true,
    'stops set as a queue: the new revision comes back')
  local rev = gps.status().stopsRev
  T.check(rev == r.rev, 'status() has the same revision')
  r = settings.uiMapRoute({ { 2, 2, 'B' }, { 3, 3, 'Home' } }, rev)       -- (remove A, from the polled list)
  T.check(r.ok and r.rev ~= rev, 'an edit from the current list is taken')
  r = settings.uiMapRoute({ { 2, 2, 'B' }, { 1, 1, 'A' }, { 3, 3, 'Home' } }, rev)   -- (a second edit, same list)
  T.check(not r.ok and r.stale and #gps.status().waypoints == 1, 'an edit from an older list is refused, A stays gone')
  r = settings.uiMapRoute({}, rev)
  T.check(not r.ok and r.stale and gps.status() ~= nil, 'Clear from an older list: refused')
  r = settings.uiMapRoute({}, gps.stopsRev())
  T.check(r.ok and gps.status() == nil, 'Clear from the current one: cleared')
  gps.clear()
end
-- tq266 (Codex v266c P2): Pre-cache route: the estimate is of the GPS leg it was made for. No planned route (Clear, or
-- the next leg still planning: the server still holds the last one): no estimate; a confirmation made from another GPS
-- revision (Clear, a stop reached, an edit) is refused stale before the server is asked
do
  local savedGps, savedCore = package.loaded['beamngEarth/gps'], rawget(_G, 'beamngEarth_core')
  local rev, planned, sent = 7, nil, {}
  package.loaded['beamngEarth/gps'] = { stopsRev = function() return rev end, route = function() return planned end }
  beamngEarth_core = {
    requestRoutePlan = function() sent[#sent + 1] = 'plan' return true end,
    routeAdd = function(_, _, _, _, _, routeVer) sent[#sent + 1] = routeVer return true end }
  local r = settings.uiRoutePlan(200, 'data')
  T.check(r.error and not r.id and #sent == 0, 'no planned route: no estimate asked')
  planned = { version = 1, points = { { 0, 0 }, { 1, 0 } } }
  r = settings.uiRoutePlan(200, 'data')
  T.check(r.id and r.gpsRev == 7 and sent[1] == 'plan', 'an estimate carries the GPS revision it was made for')
  rev = 8                                       -- (Clear, a stop reached, an edit)
  r = settings.uiRouteAdd(200, 'x', 'data', false, 5, 7)
  T.check(r.stale and r.error and not r.id and #sent == 1, 'a confirmation from an older GPS revision: refused, stale')
  r = settings.uiRouteAdd(200, 'x', 'data', false, 5, nil)
  T.check(r.stale and #sent == 1, 'none given: refused')
  r = settings.uiRouteAdd(200, 'x', 'data', false, 5, 8)
  T.check(r.id and sent[2] == 5, 'from the current revision: sent, with its routeVer')
  package.loaded['beamngEarth/gps'], beamngEarth_core = savedGps, savedCore
end
do  -- the dependent switches as in effect (M.NEEDS, server experimental.NEEDS; Codex r279-weather P2)
  local v = { expWinter = false, expLeafCycle = true, expLocalSnow = true, expLocalRoadState = false, roadSigns = true,
    expNlRoadSigns = true, trees = 'high' }
  local e = settings.effectiveValues(v)
  T.check(e.expLeafCycle == false and e.expLocalSnow == false and e.expLocalRoadState == false and e.expWinter == false,
    'Winter off: its rows off in effect')
  T.check(v.expLeafCycle == true and v.expLocalSnow == true, 'the saved choices themselves kept')
  T.check(e.expNlRoadSigns == true and e.trees == 'high', 'the others as they are')
  e = settings.effectiveValues({ roadSigns = false, expNlRoadSigns = true, expWinter = true, expLeafCycle = true })
  T.check(e.expNlRoadSigns == false and e.expLeafCycle == true, 'Road signs off: the Dutch signs off in effect')
  T.check(next(settings.effectiveValues(nil)) == nil, 'no values: none')
  for k, need in pairs(settings.NEEDS) do
    T.check(settings.SCHEMA[k] ~= nil and settings.SCHEMA[need] ~= nil, 'NEEDS names settings: ' .. k)
  end
end

-- propDistance (tq383 stage 1, opt-in): a stored knob, default 'normal', in ORDER (applied at start) but in no preset
-- and not on the page; the file's version stays 5 (no migration); trees.setPropDistance applies it
do
  local trees = require('beamngEarth/trees')
  local s = settings.SCHEMA.propDistance
  T.check(s and s.kind == 'enum' and s.default == 'normal' and #s.values == 3 and s.values[1] == 'normal'
    and s.values[2] == 'far' and s.values[3] == 'farther', 'propDistance: an enum normal / far / farther, default normal')
  local inOrder, inPreset = false, false
  for _, k in ipairs(settings.ORDER) do if k == 'propDistance' then inOrder = true end end
  for _, k in ipairs(settings.PRESET_KEYS) do if k == 'propDistance' then inPreset = true end end
  T.check(inOrder and not settings.HIDDEN.propDistance, 'propDistance: in ORDER (applied at start), not HIDDEN')
  T.check(not inPreset, 'propDistance: not a preset knob')
  for _, p in ipairs(settings.PRESET_ORDER) do
    T.check(settings.PRESETS[p].propDistance == nil, p .. ' preset: no propDistance (stage 1)')
  end
  T.check(settings.VERSION == 5, 'propDistance: the settings version stays 5')
  files[settings.FILE] = nil
  T.check(settings.load().propDistance == 'normal', 'no file: propDistance normal')
  files[settings.FILE] = { version = 5, quality = 'high' }
  T.check(settings.load().propDistance == 'normal', 'a version-5 file without it: normal')
  settings.apply('propDistance')
  T.check(trees.propDistance == 'normal' and rawequal(trees.capsNow, trees.GROUP_MAX_M),
    'applied at normal: trees\' caps are the registry itself')
  local q0 = settings.get('quality')
  local r = settings.set('propDistance', 'far')
  T.check(r.ok and settings.get('propDistance') == 'far' and trees.propDistance == 'far', 'set far: stored and applied')
  T.check(settings.get('quality') == q0, 'set far: the preset label unchanged (' .. tostring(settings.get('quality')) .. ')')
  T.check(files[settings.FILE].version == 5 and files[settings.FILE].propDistance == 'far', 'saved as version 5 with far')
  for _, bad in ipairs({ 'max', 'FAR', 'near', 1, true }) do
    local rb = settings.set('propDistance', bad)
    T.check(not rb.ok and settings.get('propDistance') == 'far' and trees.propDistance == 'far',
      'propDistance ' .. tostring(bad) .. ': refused, far kept')
  end
  files[settings.FILE] = { version = 5, quality = 'high', propDistance = 'farther' }
  local v, warn = settings.load()
  T.check(v.propDistance == 'farther' and #warn == 0 and v.quality == 'high', 'a version-5 file with farther: loaded as is')
  settings.applyAll()
  T.check(trees.propDistance == 'farther', 'applyAll: trees at farther')
  T.check(settings.matchingPreset() == 'high', 'farther does not stop the file matching High (not a preset knob)')
  files[settings.FILE] = { version = 5, propDistance = 'bogus' }
  v, warn = settings.load()
  T.check(v.propDistance == 'normal' and #warn == 1, 'a bad value in the file: normal, one warning')
  settings.set('propDistance', 'normal')
  T.check(trees.propDistance == 'normal' and rawequal(trees.capsNow, trees.GROUP_MAX_M), 'back to normal: the registry')
  T.check(files[settings.FILE].version == 5, 'still version 5')
end
-- the server memory line: raising Max RAM is asked for only where it can help (server memwatch._note; GitHub #1695)
do
  local function line(setting, limitGb, effGb)
    return settings.memoryLine({ usedMB = 26000, limitMB = limitGb * 1024, effMB = effGb * 1024, setting = setting,
      processes = 12, tooLow = true })
  end
  local function has(s, what) return s:find(what, 1, true) ~= nil end
  T.check(has(line(0, 24, 24), 'raise it') and has(line(24, 24, 24), 'raise it'), 'Auto and 24 GB: raise it')
  for _, c in ipairs({ { 32, 32 }, { 48, 48 }, { 48, 26.8 }, { 16, 13.4 } }) do
    local s = line(c[1], c[2], c[2])
    T.check(has(s, 'highest limit') and not has(s, 'raise it'), 'nothing higher to pick: ' .. c[1] .. ' GB')
  end
  local s = line(32, 32, 8)
  T.check(has(s, 'close other programs') and not has(s, 'raise it'), 'the computer short of memory: not Max RAM')
  T.check(not has(settings.memoryLine({ usedMB = 1, limitMB = 2, effMB = 2, setting = 32 }), 'slowly'), 'not over: nothing')
end
-- the maps' switch for the turn announcements: a chime is a chime again, the next day too
do
  settings.uiSet('navVoice', 'chime')
  settings.uiGpsVoice(false)
  T.check(settings.get('navVoice') == 'off' and files[settings.FILE].navVoiceOn == 'chime', 'off, the chime in the file')
  settings.load()
  settings.uiGpsVoice(true)
  T.check(settings.get('navVoice') == 'chime', 'on again: the chime')
  settings.uiSet('navVoice', 'voice')
end
-- the GPS voice: which, how fast and how loud; the Test button says an example with them
do
  local nav, said, oldGh = require('beamngEarth/navhud'), nil, rawget(_G, 'guihooks')
  guihooks = { trigger = function(name, p) if name == nav.HOOK then said = p end end }
  settings.uiVoiceTest()
  T.check(said and type(said.text) == 'string' and said.voice == '' and said.speed == 100 and said.volume == 100,
    'the example as the settings start (its words: test_navhud)')
  settings.uiSet('navVoiceName', 'Microsoft Zira - English (United States)')
  settings.uiSet('navVoiceSpeed', 135); settings.uiSet('navVoiceVolume', 40)
  settings.uiVoiceTest()
  T.check(said.voice == 'Microsoft Zira - English (United States)' and said.speed == 135 and said.volume == 40, 'the example as they are set')
  T.check(settings.uiSet('navVoiceSpeed', 900).value == 200 and settings.uiSet('navVoiceVolume', -5).value == 0, 'kept in range')
  settings.uiReset()
  settings.uiVoiceTest()
  T.check(said.voice == '' and said.speed == 100 and said.volume == 100, 'reset: as they start')
  guihooks = oldGh
end
do
  local key = 'autodriveSpeedOffsetMph'
  local gps = require('beamngEarth/gps')
  settings.uiReset()
  T.check(settings.get(key) == 0, 'cruise offset defaults to the road limit')
  T.check(settings.uiGpsSpeedOffset(1).value == 5 and settings.uiGpsSpeedOffset(1).value == 10,
    'consecutive increment requests accumulate without waiting for a UI poll')
  T.check(settings.uiGpsSpeedOffset(-1).value == 5, 'decrement is exactly 5 mph')
  T.check(settings.uiGpsSpeedOffset(3).ok == false and settings.get(key) == 5, 'invalid step does not change the offset')
  settings.uiSet(key, '-10')
  for _, bad in ipairs({'invalid', math.huge, -math.huge, 0/0}) do
    T.check(not settings.uiSet(key, bad).ok and settings.get(key) == -10, 'invalid offset is rejected')
  end
  settings.load(); settings.applyAll()
  gps.setDestination(40, -75, 'offset test')
  T.check(settings.get(key) == -10 and gps.status().speedOffsetMph == -10, 'saved offset reloads and reaches GPS')
  gps.clear(); gps.setDestination(41, -76, 'next drive')
  T.check(gps.status().speedOffsetMph == -10, 'new destinations retain the cruise preference')
  settings.uiSet(key, 100)
  T.check(settings.uiGpsSpeedOffset(1).value == 100, 'increment stops at the upper bound')
  settings.uiSet(key, -100)
  T.check(settings.uiGpsSpeedOffset(-1).value == -100, 'decrement stops at the lower bound')
  T.check(settings.uiGpsSpeedOffset(0).value == 0 and gps.status().speedOffsetMph == 0, 'map reset restores the limit')
  -- metric units: steps of 10 km/h, whole ones however often they are pressed, never past the range
  local metric = gps.metric
  gps.metric = function() return true end
  local function kmh() return settings.get(key) * 1.609344 end
  settings.uiGpsSpeedOffset(1); settings.uiGpsSpeedOffset(1)
  T.check(math.abs(kmh() - 20) < 1e-9, 'metric: two presses are 20 km/h (' .. kmh() .. ')')
  for _ = 1, 30 do settings.uiGpsSpeedOffset(1) end
  T.check(math.abs(kmh() - 160) < 1e-9, 'metric: the last whole step within the range (' .. kmh() .. ')')
  for _ = 1, 16 do settings.uiGpsSpeedOffset(-1) end
  T.check(math.abs(kmh()) < 1e-9, 'metric: and back to the limit exactly')
  settings.uiSet(key, 5); settings.uiGpsSpeedOffset(1)
  T.check(math.abs(kmh() - 20) < 1e-9, 'metric: an offset chosen in mph goes to the nearest whole step first (' .. kmh() .. ')')
  gps.metric = metric
  settings.uiGpsSpeedOffset(1); settings.uiReset()
  T.check(settings.get(key) == 0 and gps.status().speedOffsetMph == 0, 'reset all settings also resets the live offset')
  gps.clear()
end
-- The map key before the map is there (GitHub #377, #1698): said, and the map opens by itself; never a screen the game
-- does not know yet
do
  local saved = { ui_router = rawget(_G, 'ui_router'), ui_message = rawget(_G, 'ui_message'), clock = os.clock,
    beamngEarth_map3d = rawget(_G, 'beamngEarth_map3d') }
  local now, went, said = 1000, {}, {}
  os.clock = function() return now end
  ui_router = { navigate = function(s) went[#went + 1] = s end }
  ui_message = function(t) said[#said + 1] = t end
  local car, flown = false, 0
  beamngEarth_map3d = { isActive = function() return false end, canEnter = function() return car end,
    enter = function() flown = flown + 1 end }
  local welcome = settings.welcomeSuppressed
  settings.welcomeSuppressed = true          -- (its own screen a moment after a level start)
  settings.mapOpened(false)
  settings.set('mapStyle', '2d')
  settings.setPageExists(true)
  settings.setMapReady('pending')
  settings.toggleMap()
  T.check(#went == 0 and #said == 1 and settings._mapWaiting(), 'not ready: said, no screen opened')
  now = now + 10; settings.onUpdate()
  T.check(#went == 0, 'still being registered after 10 s: still waiting')
  settings.setMapReady(true); settings.onUpdate()
  T.check(#went == 1 and went[1] == settings.MAP_ROUTE and not settings._mapWaiting(), 'ready: the map opens by itself')
  settings.onUpdate()
  T.check(#went == 1, 'once')
  settings.toggleMap()
  T.check(#went == 2 and #said == 1, 'ready: the key opens it at once')
  -- never there: given up after a minute, and said
  settings.setMapReady('pending'); settings.toggleMap()
  now = now + settings.MAP_WAIT_S + 1; settings.onUpdate()
  T.check(#went == 2 and not settings._mapWaiting() and #said == 3, 'given up and said')
  settings.setMapReady(true); settings.onUpdate()
  T.check(#went == 2, 'not opened long after the key')
  -- it could not be registered
  settings.setMapReady(false); settings.toggleMap()
  T.check(#went == 2 and #said == 4 and not settings._mapWaiting(), 'failed: said, no empty screen')
  settings.setMapReady('pending'); settings.toggleMap(); settings.setMapReady(false); settings.onUpdate()
  T.check(#went == 2 and not settings._mapWaiting() and #said == 6, 'failed while waited for: said')
  -- the 3D map starts at the car
  settings.setMapReady(true); settings.set('mapStyle', '3d')
  settings.toggleMap()
  T.check(flown == 0 and #went == 3 and went[3] == settings.MAP_ROUTE, 'no car yet: the 2D map')
  local r = settings.uiOpen3d()
  T.check(r.ok == false and r.error ~= nil and #went == 3, "the 2D map's 3D button without a car: said, the 2D map stays")
  car = true
  settings.toggleMap()
  T.check(flown == 1 and #went == 3, 'with one: the 3D map')
  T.check(settings.uiOpen3d().ok and flown == 2, 'the button too')
  -- the 3D map's own key waits too, and opens the 3D map whatever the map key's style
  settings.set('mapStyle', '2d')
  local toggled, n0 = 0, #went
  beamngEarth_map3d.toggle = function() toggled = toggled + 1 end
  settings.setMapReady(false); settings.toggleMap3d()
  T.check(toggled == 0 and not settings._mapWaiting(), 'the 3D key, failed: said, nothing opened')
  settings.setMapReady('pending'); settings.toggleMap3d()
  T.check(toggled == 0 and settings._mapWaiting(), 'the 3D key, not ready: waits')
  settings.setMapReady(true); settings.onUpdate()
  T.check(toggled == 1 and #went == n0, 'then the 3D map')
  car = false; settings.toggleMap3d()
  T.check(toggled == 1, 'the 3D key without a car: said')
  -- the level left meanwhile: nothing opens over the main menu
  settings.setMapReady('pending'); settings.toggleMap(); settings.onClientEndMission()
  settings.setMapReady(true); settings.onUpdate()
  T.check(#went == n0, 'the level left: the key is forgotten')
  -- the welcome page is registered with the map: held back until then, and the map does not take its place
  local nav, level = #went, rawget(_G, 'getCurrentLevelIdentifier')
  getCurrentLevelIdentifier = function() return settings.LEVEL_ID end
  settings.welcomeSuppressed = false
  settings.set('welcomeSeen', 0)
  settings.setMapReady('pending')
  settings.onClientPostStartMission(); settings.toggleMap()
  now = now + settings.WELCOME_DELAY_S + 1; settings.onUpdate()
  T.check(#went == nav, 'the welcome page: not before its screen is there')
  settings.setMapReady(false); settings.onUpdate()
  T.check(#went == nav, 'nor after a load that ran out of time')
  settings.setMapReady('pending'); settings.toggleMap()
  settings.setMapReady(true); settings.onUpdate(); settings.onUpdate()
  T.check(#went == nav + 1 and went[#went] == settings.WELCOME_ROUTE and not settings._mapWaiting(),
    'then the welcome page, and not the map over it')
  -- nor over the 3D map, which would come back over it: once that is closed
  local open3 = true
  beamngEarth_map3d.isActive = function() return open3 end
  settings.onClientPostStartMission()
  now = now + settings.WELCOME_DELAY_S + 1; settings.onUpdate()
  T.check(#went == nav + 1, 'the welcome page: not over the open 3D map')
  open3 = false; settings.onUpdate()
  T.check(#went == nav + 2 and went[#went] == settings.WELCOME_ROUTE, 'after it')
  settings.set('welcomeSeen', settings.WELCOME_VERSION)
  settings.welcomeSuppressed = true
  getCurrentLevelIdentifier = level
  -- the map's date
  local core = rawget(_G, 'beamngEarth_core')
  beamngEarth_core = { mapDataDate = function() return '2026-12-16' end }
  T.check(settings.uiMapState().mapDate == '2026-12-16', "the world's map data date for the maps")
  beamngEarth_core = core
  -- the 2D map's places and city border (GitHub #2236)
  T.check(settings.uiMapExtras('places', 48, 11, 16, 1).error, 'without the core: said')
  local asks = {}
  beamngEarth_core = { requestMapExtras = function(id, what, lat, lon, zoom, r)
      if #asks == 2 then return false end
      asks[#asks + 1] = { id, what, lat, lon, zoom, r } return true end,
    takeMapExtras = function(id) return { rows = { id } } end }
  local first, second = settings.uiMapExtras('places', 48, 11, 16, 1.5), settings.uiMapExtras('border', 48, 11, 11, 1)
  T.check(first.id and second.id and first.id ~= second.id, 'each ask its own number')
  T.check(asks[1][2] == 'places' and asks[1][6] == 1.5 and asks[2][2] == 'border', 'handed on')
  T.check(settings.uiMapExtras('places', 48, 11, 16, 1).error, 'not connected: said')
  T.check(settings.uiMapExtrasResult(second.id).rows[1] == second.id, 'and its answer')
  beamngEarth_core = core
  -- the minimap's zoom, by its keys (GitHub #1186)
  local mv, zoom0 = require('beamngEarth/minimapview'), settings.get('minimapZoom')
  settings.set('minimapZoom', 'normal')
  settings.minimapZoom(1)
  T.check(settings.get('minimapZoom') == 'farther' and mv.zoom == 'farther', 'a key: a step farther, kept and at once')
  settings.minimapZoom(-1); settings.minimapZoom(-1)
  T.check(settings.get('minimapZoom') == 'closer' and mv.factor() < 1, 'and closer')
  settings.set('minimapNames', false)
  T.check(mv.names == false, 'the names switched off')
  settings.set('minimapNames', true); settings.set('minimapZoom', zoom0)
  settings.welcomeSuppressed = welcome
  os.clock = saved.clock; saved.clock = nil
  ui_router, ui_message, beamngEarth_map3d = saved.ui_router, saved.ui_message, saved.beamngEarth_map3d
end
-- the road colour (antslake, PR #1669): off by default, a colour checked before it is kept
do
  T.check(settings.SCHEMA.roadAppearance.default == 'original', 'the road colour is off by default')
  T.check(settings.validate('roadColor', ' 1122aa ') == '#1122AA', 'a colour without its #: kept in one form')
  T.check(settings.validate('roadColor', '#12345') == nil and settings.validate('roadColor', 5) == nil, 'not a colour: refused')
end
T.done('test_settings')
