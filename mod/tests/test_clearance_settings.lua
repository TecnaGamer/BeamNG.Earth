-- The clearance helpers' settings (PR #1281): both off by default, nothing queued to a vehicle or loaded while off; on
-- loads and binds that helper alone, in traffic and Autodrive cars only; off unloads it and gives back what it held.
local dir = arg[0]:match('^(.*)[/\\]') or '.'
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local S = require('beamngEarth/settings')
local gps = require('beamngEarth/gps')
function jsonReadFile() return nil end
function jsonWriteFile() return true end
FS = { fileExists = function() return false end }
beamngEarth_settings = S
local V = dir .. '/../beamng_earth/lua/vehicle/extensions/beamngEarth/'
local files = { beamngEarth_oncomingClearance = 'oncomingClearance', beamngEarth_maneuverClearance = 'maneuverClearance' }
local parameters = { awarenessForceCoef = .25 }
local map = { graph = {}, positions = {}, radius = {} }
local function vehicle(mode)
  local ve
  ve = setmetatable({ mapmgr = { mapData = map, getObjects = function() return {} end }, ai = { mode = mode }, extensions = {
    load = function(name) ve[name] = setfenv(assert(loadfile(V .. files[name] .. '.lua')), ve)() end,
    unload = function(name) ve[name].onExtensionUnloaded(); ve[name] = nil end } }, { __index = _G })
  return ve
end
local cars, sent = { vehicle('traffic'), vehicle('manual'), vehicle('disabled') }, 0
be = { queueAllObjectLua = function(_, code)
  sent = sent + 1
  for _, ve in ipairs(cars) do setfenv(assert(loadstring(code)), ve)() end
end }
local function loaded(name)
  local n = 0
  for _, ve in ipairs(cars) do if rawget(ve, name) then n = n + 1 end end
  return n
end
local ON, MAN = 'beamngEarth_oncomingClearance', 'beamngEarth_maneuverClearance'
T.check(S.get('narrowRoadAvoidance') == false and S.get('reversingYield') == false, 'both off by default')
T.check(S.clearanceCommand() == '', 'nothing to queue with both off')
T.check(not gps.aiCommand({ 'a', 'b' }):find('Clearance', 1, true), 'nor with an Autodrive start')
T.check(S.set('reversingYield', true).ok and loaded(MAN) == 2 and loaded(ON) == 0,
  'on: that helper alone, in the traffic and the Autodrive car, not in one the player drives')
T.check(cars[1][MAN].status().bound, 'bound to its map')
T.check(gps.aiCommand({ 'a', 'b' }):find(MAN, 1, true) and not gps.aiCommand(nil):find(MAN, 1, true),
  'an Autodrive start loads it in a car that had no AI before; a stop does not')
T.check(S.set('narrowRoadAvoidance', true).ok and loaded(ON) == 2 and loaded(MAN) == 2, 'the other one too')
T.check(S.set('reversingYield', false).ok and loaded(MAN) == 0 and loaded(ON) == 2, 'off unloads that one')
T.check(S.set('narrowRoadAvoidance', false).ok and loaded(ON) == 0 and S.clearanceCommand() == '', 'and the other')
T.check(sent == 4, 'one command a change')
T.done('clearance settings')
