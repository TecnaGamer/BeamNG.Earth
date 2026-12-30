-- luajit mod/tests/test_trafficstyles_onoff.lua  (traffic driver styles: off changes nothing; switched off, all put back)
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

-- the game's stand-ins: nothing of it may change while the styles are off
local cmds, messages, hookUpdates, saved = {}, {}, {}, nil
ui_imgui = setmetatable({ BoolPtr = function(v) return { [0] = v } end },
  { __index = function() return function() return false end end })
function log() end
function jsonReadFile() return saved end
function jsonWriteFile(_, t) saved = t return true end
function ui_message(text) messages[#messages + 1] = text end
extensions = { hookUpdate = function(name) hookUpdates[#hookUpdates + 1] = name end }
be = { getPlayerVehicleID = function() return 99 end }
local traffic = {}
function getObjectByID(id)
  return { queueLuaCommand = function(_, c) cmds[id] = cmds[id] or {} table.insert(cmds[id], c) end,
           getPosition = function() return { x = 0, y = 0, z = 0 } end }
end
local function P(x, y) return { x = x, y = y, z = 0 } end
local nodes = { a = { pos = P(0, 0), links = {} }, b = { pos = P(400, 0), links = {} } }
nodes.a.links.b = { speedLimit = 25 } nodes.b.links.a = nodes.a.links.b
map = { getMap = function() return { nodes = nodes } end }
local ownTeleport = function() return 'teleported' end
gameplay_traffic = { getTrafficData = function() return traffic end, forceTeleport = ownTeleport }
local ownFinalize = function() end
gameplay_traffic_trafficUtils = { finalizeSpawnPoint = ownFinalize }
local speeding = { ON = true }
local overtake = { enabled = true }
local ng = { HALO_M = 0, FAST_HALO_M = 0, RESPAWN_M = { 60, 300 }, AHEAD_M = { 100, 200 }, LAUNCH_SHARE = 0.9 }
local ngOwn = {}
for k, v in pairs(ng) do ngOwn[k] = v end
package.loaded['beamngEarth/speeding'] = speeding
package.loaded['beamngEarth/overtake'] = overtake
package.loaded['beamngEarth/navgraph'] = ng
local switch = false
package.loaded['beamngEarth/settings'] = { get = function(k) if k == 'trafficStyles' then return switch end end,
  set = function(k, v) if k == 'trafficStyles' then switch = v end end,
  trafficStylesOff = function() messages[#messages + 1] = 'settings' end }

local function untouched(what)
  check(what .. ': forceTeleport the game\'s own', gameplay_traffic.forceTeleport == ownTeleport)
  check(what .. ': finalizeSpawnPoint the game\'s own', gameplay_traffic_trafficUtils.finalizeSpawnPoint == ownFinalize)
  check(what .. ': Earth\'s speeding and overtaking on', speeding.ON == true and overtake.enabled == true)
  local same = true
  for k, v in pairs(ngOwn) do if ng[k] ~= v then same = false end end
  check(what .. ': Earth\'s navgraph values its own', same)
end

-- a fresh start with the setting off
local M = require('beamngEarth/trafficstyles')
M.onExtensionLoaded()
check('off at start: no per-frame hook, no events', M.onUpdate == nil and M.onTrafficAction == nil
  and M.onTrafficVehicleCrashed == nil and M.onAiReport == nil and M.onNavgraphReloaded == nil and M._hooked() == false)
untouched('off at start')
traffic[1] = { isAi = true, state = 'active', respawnCount = 0, speed = 20, pos = P(100, 0),
  role = { name = 'standard', state = 'none', actionName = 'none', setAggression = function() end },
  tracking = { n1 = 'a', n2 = 'b', pos = P(100, 0), speedLimit = 25, dirVec = { x = 1, y = 0, z = 0 } } }
M.setEnabled(false)                 -- (settings.lua applying the saved value: nothing to do)
check('off, applied again: still unhooked, nothing sent', M.onUpdate == nil and next(cmds) == nil)
M.toggleWindow()
check('off: the window key opens nothing, says where to switch it on', #messages == 1 and messages[1]:find('settings'))
check('off: no window drawn (no hook to draw it)', M.onUpdate == nil)
untouched('off, window key')

-- switched on: hooked, the module at work
M.setEnabled(true)
check('on: hooked (onUpdate and the events)', M.onUpdate ~= nil and M.onTrafficAction ~= nil and M._hooked() == true)
local hookedOnUpdate = false
for _, n in ipairs(hookUpdates) do if n == 'onUpdate' then hookedOnUpdate = true end end
check('on: the game told to look at the hooks again', hookedOnUpdate)
for _ = 1, 4 do M.onUpdate(0.6) end
check('on: Earth\'s speeding off, navgraph tuned, the respawn guard in', speeding.ON == false and ng.HALO_M == 300
  and gameplay_traffic.forceTeleport ~= ownTeleport)
local patchedSent = false
for _, c in ipairs(cmds[1] or {}) do if c:find('_tdsSoftPush2', 1, true) then patchedSent = true end end
check('on: the soft launch put into the car', patchedSent)
-- a live push cap on a car at the moment it is switched off
cmds[2] = nil
M._setModCar(3, true)
traffic[2] = { isAi = true, state = 'active', respawnCount = 0, speed = 0, pos = P(200, 0), dirVec = { x = 1, y = 0, z = 0 },
  role = { name = 'standard', state = 'none', actionName = 'none' }, tracking = { n1 = 'a', n2 = 'b', pos = P(200, 0) } }
traffic[4] = { isAi = true, state = 'active', respawnCount = 0, speed = 5, pos = P(215, 0), dirVec = { x = 1, y = 0, z = 0 },
  role = { name = 'standard', state = 'none', actionName = 'none' }, tracking = { n1 = 'a', n2 = 'b', pos = P(215, 0) } }
M._pushCapUpdate()
traffic[2].respawnCount = 1
M._pushCapUpdate()
M._pushCapUpdate()
local capSet = false
for _, c in ipairs(cmds[2] or {}) do if c:find('_tdsPushCap = %d') then capSet = true end end
check('on: a push cap set on the respawned car', capSet, cmds[2] and cmds[2][#cmds[2]])

-- switched off: everything back at once, then unhooked
cmds = {}
M.setEnabled(false)
check('off: unhooked', M.onUpdate == nil and M.onTrafficAction == nil and M._hooked() == false)
untouched('switched off')
local function sentTo(id, pat)
  for _, c in ipairs(cmds[id] or {}) do if c:find(pat, 1, true) then return true end end
  return false
end
check('off: the car\'s launch put back (UNPATCH)', sentTo(1, 'thrusters.applyVelocity = _tdsSoftPush2'))
check('off: the live push cap taken off', sentTo(2, '_tdsPushCap = false'))
check('off: the car given back, legal speed', sentTo(1, 'ai.setSpeedMode("legal")'))
check('off: no cars held', next(M.getCars()) == nil)
check('off: the mod car forgotten', next(M.getModCars().ids) == nil)
cmds = {}
M.setEnabled(false)
check('off again: nothing more sent', next(cmds) == nil)

-- on, then unloaded: put back the same way
M.setEnabled(true)
for _ = 1, 4 do M.onUpdate(0.6) end
check('on again: at work', speeding.ON == false and gameplay_traffic.forceTeleport ~= ownTeleport)
cmds = {}
M.onExtensionUnloaded()
untouched('unloaded')
check('unloaded: the car\'s launch put back', sentTo(1, 'thrusters.applyVelocity = _tdsSoftPush2'))

-- the window's own On writes the setting back
switch = false
M.setEnabled(true, true)
check('window On: the setting written', switch == true and M.onUpdate ~= nil)
M.setEnabled(false, true)
check('window Off: the setting written, unhooked', switch == false and M.onUpdate == nil)
untouched('window Off')

-- (review of PR #1620) the window's own On unticked: switched off, and nothing below it in the window runs that frame
M.setEnabled(true, true)
M.toggleWindow()
local widgets, ends = {}, 0
rawset(ui_imgui, 'Begin', function() return true end)
rawset(ui_imgui, 'End', function() ends = ends + 1 end)
rawset(ui_imgui, 'Checkbox', function(label, p)
  if label == 'On##tds_on' then p[0] = false return true end
  widgets[#widgets + 1] = label
  return false
end)
rawset(ui_imgui, 'SliderInt', function(label) widgets[#widgets + 1] = label return false end)
rawset(ui_imgui, 'Button', function(label) widgets[#widgets + 1] = label return false end)
M.onUpdate(0.1)
check('window Off: switched off from the window, the setting written', M.enabled() == false and switch == false
  and M.onUpdate == nil)
check('window Off: the window closed once, nothing below On drawn that frame', ends == 1 and #widgets == 0,
  ends .. ' ' .. table.concat(widgets, ','))
untouched('window Off, in the window')

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
