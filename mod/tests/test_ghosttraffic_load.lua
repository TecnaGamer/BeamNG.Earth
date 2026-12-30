-- luajit mod/tests/test_ghosttraffic_load.lua  (settings.lua M.APPLY.ghostTraffic: the hybrid traffic is loaded only
-- while its setting is on: off, on and off in a running level, a level change, a BeamMP session; the real modules)
local dir = arg[0]:match('^(.*)[/\\]') or '.'
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
math.randomseed(2335)
local NAME, PATH = 'beamngEarth_ghosttraffic', 'beamngEarth/ghosttraffic'
local settings = require('beamngEarth/settings')
beamngEarth_settings = settings
local nav = require('beamngEarth/navgraph')
local foci = require('beamngEarth/collisionfoci')

-- the game's extensions.lua, what matters here: load requires, unload calls the hook and forgets that one file
local loads = 0
extensions = {
  load = function(n)
    if n ~= NAME or rawget(_G, n) then return end
    loads = loads + 1
    local m = require(PATH)
    rawset(_G, n, m)
    m.onExtensionLoaded()
  end,
  unload = function(n)
    local m = n == NAME and rawget(_G, n)
    if not m then return end
    m.onExtensionUnloaded()
    rawset(_G, n, nil)
    package.loaded[PATH] = nil
  end,
}
local function yes() return true end
beamngEarth_api = { inWorld = yes, ready = yes, collisionReady = yes, rebasing = function() return false end }
core_camera = { getPosition = function() return vec3(0, 0, 0) end, getForward = function() return vec3(1, 0, 0) end }
function getPlayerVehicle() end
be = { getObjectCount = function() return 0 end, getSurfaceHeightBelow = function() return 0 end,
  getPlayerVehicleID = function() return -1 end }
function FS:fileExists(f) return f:find('simple_traffic', 1, true) ~= nil or f:find('/beamngEarth/ambient/', 1, true) ~= nil end
loadJsonMaterialsFile = yes
local net = { nodes = {}, edges = {}, anchor = 0 }
for i = -8, 8 do
  net.nodes[i] = { i * 50, 0, 0, 3.5 }
  if i > -8 then net.edges[#net.edges + 1] = { i - 1, i, 0, 1, 1, 13, 1, 3.5 } end
end
nav.graph = function() return net end
require('beamngEarth/roads').enabled = true

local function modules()
  local n = 0
  for k in pairs(package.loaded) do
    if type(k) == 'string' and (k == PATH or k:find('beamngEarth/ghosts/', 1, true)) then n = n + 1 end
  end
  return n
end
local function drawn() return #S.liveOf('TSStatic') end
-- core.lua's onUpdate: the global looked up each frame
local function frames(n)
  for _ = 1, n do
    local h = rawget(_G, NAME)
    if h and h.wantsFrame() then h.advanceFrame(.05, .05) end
  end
  return rawget(_G, NAME) and rawget(_G, NAME).stats()
end

-- off
T.check(settings.defaults().ghostTraffic == false, 'off by default')
settings.applyAll()
frames(20)
T.check(loads == 0 and modules() == 0 and rawget(_G, NAME) == nil and drawn() == 0, 'off: nothing loaded, nothing drawn')
T.check(type(foci.vehicles()) == 'table' and modules() == 0, 'off: the collision foci work and load nothing')
local f = assert(io.open(dir .. '/../beamng_earth/scripts/beamng_earth/modScript.lua', 'rb'))
local text = f:read('*a')
f:close()
T.check(not text:find("setExtensionUnloadMode('" .. NAME, 1, true), 'modScript: not loaded at the start')

-- on in a running level, applied again, and off
local roadsOfOthers = package.loaded['beamngEarth/ghostroads']
T.check(roadsOfOthers ~= nil, 'navgraph has its ghostroads')
settings.set('ghostTraffic', true)
local st = frames(60)
T.check(loads == 1 and st.ghosts > 0 and drawn() > 0, 'on in a running level: cars')
settings.applyAll()
T.check(loads == 1, 'applied again: not loaded twice')
settings.set('ghostTraffic', false)
T.check(rawget(_G, NAME) == nil and modules() == 0 and drawn() == 0 and #S.liveOf('SpotLight') == 0,
  'off: every object and module gone at once')
T.check(package.loaded['beamngEarth/ghostroads'] == roadsOfOthers, 'off: navgraph\'s ghostroads kept')
T.check(type(foci.vehicles()) == 'table' and modules() == 0, 'off again: the collision foci still work')
settings.set('ghostTraffic', true)
T.check(frames(60).ghosts > 0 and loads == 2, 'on again')

-- the level is left: the hook, then the game unloads it (not a 'manual' extension); its objects went with the level
rawget(_G, NAME).onClientEndMission()
S.objects = {}
extensions.unload(NAME)
T.check(rawget(_G, NAME) == nil and type(foci.vehicles()) == 'table', 'level left: unloaded, no error')
-- the next level starts with it on
settings.onClientPostStartMission()
T.check(rawget(_G, NAME) ~= nil and loads == 3, 'a level started with it on: loaded')
rawget(_G, NAME).onClientStartMission()
T.check(frames(60).ghosts > 0 and drawn() > 0, 'a level started with it on: cars')

-- a BeamMP session: all of it away, back after
local session = true
MPCoreNetwork = { isMPSession = function() return session end }
st = frames(5)
T.check(st.status == 'Single player only' and st.ghosts == 0 and st.real == 0 and drawn() == 0, 'BeamMP session: no cars')
settings.set('ghostTraffic', false)
settings.set('ghostTraffic', true)
T.check(frames(40).ghosts == 0 and drawn() == 0, 'switched on in a session: no cars')
session = false
T.check(frames(60).ghosts > 0, 'the session over: cars again')
settings.set('ghostTraffic', false)
T.check(modules() == 0 and drawn() == 0, 'off at the end: nothing left')
T.done('test_ghosttraffic_load')
