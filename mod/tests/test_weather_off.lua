-- luajit mod/tests/test_weather_off.lua
-- beamngEarth/weather.lua with the weather Off (mode 'manual'): once the wind-down is over, a frame makes no engine
-- call and allocates nothing; only the frames where a timer is due (the 0.25 s 3D map / view fog check, the 1 s
-- gravity, the 5 s ground height) do that timer's work (tq265). Every engine entry point is counted: the scenetree's
-- lookups by name (ge_utils.lua scenetree.__index -> findObject, as in the game), core_environment, the camera, the
-- player vehicle and the rays. Allocations are read from the Lua heap (collector stopped, JIT off).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local check = T.check
jit.off()

local E = { calls = 0, lookups = 0, warns = 0 }   -- (lookups: of MissionGroup)
local function hit() E.calls = E.calls + 1 end
function log(level) if level == 'W' or level == 'E' then E.warns = E.warns + 1 end end

-- the scenetree as the game builds it: methods, and any other name looked up through findObject
local plain = scenetree
local store = { MissionGroup = plain.MissionGroup }
local methods = {}
for _, k in ipairs({ 'findObject', 'findObjectById', 'findClassObjects' }) do
  local f = plain[k]
  methods[k] = function(...) hit(); return f(...) end
end
scenetree = setmetatable({}, { __index = function(_, k)
  if methods[k] then return methods[k] end
  hit()
  if k == 'MissionGroup' then E.lookups = E.lookups + 1 end
  return store[k]
end, __newindex = function(_, k, v) store[k] = v end })

local env = { fog = 4e-5, fogH = 1000, ground = vec3(0, 0, 0), gravity = -9.81 }
core_environment = {}
local function engine(name, f) core_environment[name] = function(...) hit(); if env.fail == name then error('injected ' .. name) end return f(...) end end
engine('getCloudCover', function() return 0.5 end); engine('setCloudCover', function() end)
engine('getCloudCirrusCoverage', function() return 0 end); engine('setCloudCirrusCoverage', function() end)
engine('getCloudCirrusDensity', function() return 0 end); engine('setCloudCirrusDensity', function() end)
engine('getWindSpeed', function() return 0 end); engine('setWindSpeed', function() end)
engine('getCloudWindDirection', function() return vec3(1, 0, 0) end); engine('setCloudWindDirection', function() end)
engine('getFogDensity', function() return env.fog, {} end); engine('setFogDensity', function(v) env.fog = v end)
engine('getFogAtmosphereHeight', function() return env.fogH end); engine('setFogAtmosphereHeight', function(v) env.fogH = v end)
engine('getGroundWind', function() return vec3(env.ground.x, env.ground.y, 0) end)
engine('setGroundWind', function(x, y, z) env.ground = vec3(x, y, z) end)
engine('getGravity', function() return env.gravity end); engine('setGravity', function(v) env.gravity = v end)
engine('getCloudAltitudeKm', function() return 1.5 end)
core_camera = {
  getPositionXYZ = function() hit(); return 0, 0, 10 end,
  getPosition = function() hit(); return vec3(0, 0, 10) end,
}
local veh = {}
function veh:getPosition() hit(); return vec3(0, 0, 4000) end
function veh:getID() return 1 end
function getPlayerVehicle() hit(); return veh end
function castRayStatic(from) hit(); return from.z - 3990 end
function getAllVehicles() hit(); return {} end
function getObjectByID() hit(); return nil end
local settings = { viewDistanceMode = 'horizon', viewDistanceKm = 20 }
beamngEarth_settings = { get = function(k) return settings[k] end }
beamngEarth_sky = { setRealUtcOffset = function() end, setCloudFollow = function() end, setCloudAboveKm = function() end }
guihooks = { trigger = function() end }

local tod = S.newObject('TimeOfDay'); tod:registerObject('tod'); tod.latitude = 40
local li = S.newObject('LevelInfo'); li:registerObject('theLevelInfo')
function li:getTemperatureCurveC() return { { 0, 15 }, { 1, 15 } } end
function li:setTemperatureCurveC() end
function li:setEditorDirty() end
store.theLevelInfo = li
for _, name in ipairs({ 'bngEarthRain', 'bngEarthSnow' }) do
  local o = S.newObject('Precipitation'); o:registerObject(name)
  function o:setPercentage(p) self.pct = p end
  function o:postApply() end
end
local sun = S.newObject('ScatterSky'); sun:registerObject('sunsky'); sun:setField('brightness', 0, '1')
function sun:postApply() end

local W = require('beamngEarth/weather')
local function run(seconds, dt)
  for _ = 1, math.floor(seconds / dt + 0.5) do W.onUpdate(dt) end
end

-- One window of frames: the frames that made an engine call, the MissionGroup lookups, and the frames that allocated
-- with no engine call (none may: a frame with no timer due must do nothing at all). The arrays are filled before.
local function window(seconds, dt)
  local n = math.floor(seconds / dt + 0.5)
  local callFrames, bad, look0 = 0, 0, E.lookups
  collectgarbage('collect'); collectgarbage('stop')
  for _ = 1, n do
    local c0, k0 = E.calls, collectgarbage('count')
    W.onUpdate(dt)
    local k1 = collectgarbage('count')
    if E.calls ~= c0 then callFrames = callFrames + 1 elseif k1 ~= k0 then bad = bad + 1 end
  end
  collectgarbage('restart')
  return { frames = n, callFrames = callFrames, allocNoCall = bad, lookups = E.lookups - look0 }
end
-- the most frames a window of `seconds` may have with an engine call: the timers' firings (+2 for the phases)
local function timerBound(seconds)
  return math.ceil(seconds / 0.25) + math.ceil(seconds / W.GRAVITY_CHECK_S) + math.ceil(seconds / W.GROUND_CHECK_S) + 2
end

------------------------------------------------------------------------------------------
-- 1. rain shown, then Off: after the wind-down, the frames between timers make no engine call and allocate nothing

W.onClientStartMission()
W.setPresetChoice('rain')
W.setMode('preset')
run(W.GRACE_S + 10, 0.05)
check(W.rainNow > 0, 'rain shown before Off: ' .. tostring(W.rainNow))
local warns0 = E.warns
W.setMode('manual')
-- the wind-down: the first Off frame still looks the level up (the wet look and the rain objects wind down)
local l0 = E.lookups
W.onUpdate(0.05)
check(E.lookups - l0 == 1, 'the first Off frame (wind-down) keeps the level lookup: ' .. (E.lookups - l0))
run(600, 0.1)                 -- (every fade over: precip, wet look, aquaplane)
check(W.rainNow == 0, 'Off: no rain shown')
local w = window(2, 0.005)
check(w.lookups == 0, 'Off, wound down: no MissionGroup lookup in ' .. w.frames .. ' frames (got ' .. w.lookups .. ')')
check(w.callFrames <= timerBound(2), string.format('Off, wound down: %d of %d frames made an engine call (timers allow %d)',
  w.callFrames, w.frames, timerBound(2)))
check(w.allocNoCall == 0, 'Off, wound down: ' .. w.allocNoCall .. ' frames allocated with no timer due')
check(E.warns == warns0, 'no warning logged in Off: ' .. (E.warns - warns0))

-- 2. on (a preset): the level lookup every frame, as before
do
  W.setMode('preset')
  local before = E.lookups
  run(1, 0.01)
  check(E.lookups - before == 100, 'weather on: the level looked up every frame: ' .. (E.lookups - before))
end

-- 3. the level gone with the weather on: update stops at the lookup (no other engine call)
do
  store.MissionGroup = nil
  local c0, l1 = E.calls, E.lookups
  run(1, 0.01)
  check(E.calls - c0 == E.lookups - l1 and E.lookups - l1 == 100, 'on, no MissionGroup: nothing past the lookup: '
    .. (E.calls - c0) .. ' calls, ' .. (E.lookups - l1) .. ' lookups')
  store.MissionGroup = plain.MissionGroup
end

-- 4. injected failure in Off: an engine getter the view fog check reads throws at every timer; the frame's pcall takes
-- it, and the frames between timers still make no call and allocate nothing (nothing is recorded that could go stale)
do
  W.setMode('manual')
  run(600, 0.1)
  settings.viewDistanceMode = 'fixed'
  env.fail = 'getFogDensity'
  local w4 = window(2, 0.005)
  check(w4.lookups == 0 and w4.callFrames <= timerBound(2) and w4.allocNoCall == 0,
    string.format('Off with a failing getter: %d lookups, %d call frames, %d allocating frames', w4.lookups, w4.callFrames,
      w4.allocNoCall))
  env.fail = nil
  settings.viewDistanceMode = 'horizon'
end

-- 5. Off with the level object gone (never the case in the game: onClientEndMission clears S first): no error escapes
do
  store.MissionGroup = nil
  local ok = pcall(run, 1, 0.01)
  check(ok, 'Off, no MissionGroup: no error escapes onUpdate')
  store.MissionGroup = plain.MissionGroup
end

T.done('test_weather_off')
