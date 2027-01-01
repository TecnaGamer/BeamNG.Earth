-- luajit mod/tests/test_trafficstyles.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_ext.lua (from the project folder): the extension against stand-ins for the game's APIs.
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

-- the game's stand-ins
local cmds = {}
local saved = nil
ui_imgui = setmetatable({}, { __index = function() return function() return false end end })
function log() end
function jsonReadFile() return saved end
function jsonWriteFile(_, t) saved = t return true end
local function P(x, y) return { x = x, y = y, z = 0 } end
-- a straight road west -> east: a (0) - b (200, 90 km/h) - c (400, 50 km/h) - d (800, 50); and a side street off b
local nodes = {
  a = { pos = P(0, 0), links = {} }, b = { pos = P(200, 0), links = {} },
  c = { pos = P(400, 0), links = {} }, d = { pos = P(800, 0), links = {} }, s = { pos = P(200, 300), links = {} },
}
local function link(x, y, e) nodes[x].links[y] = e nodes[y].links[x] = e end
link('a', 'b', { speedLimit = 25 })
link('b', 'c', { speedLimit = 25, posted = 90 / 3.6 })
link('c', 'd', { speedLimit = 20, posted = 50 / 3.6 })
link('b', 's', { speedLimit = 8, posted = 30 / 3.6 })
map = { getMap = function() return { nodes = nodes } end }
be = { getPlayerVehicleID = function() return 99 end }
local traffic = {}
function getObjectByID(id)
  return { queueLuaCommand = function(_, c) cmds[id] = cmds[id] or {} table.insert(cmds[id], c) end,
           getPosition = function() return traffic[id] and traffic[id].pos or P(0, 0) end,
           jbeam = traffic[id] and traffic[id].jbeam, partConfig = traffic[id] and traffic[id].partConfig }
end
core_vehicles = { getModel = function(model)
  if model == 'simple_traffic' then return { configs = { bastion_sport = { Type = 'PropTraffic' },
    etk800_eu_base_sedan = { Type = 'PropTraffic' }, mystery_gt = { Type = 'PropTraffic' } } } end
  if model == 'bastion' then return { configs = { sport_A = { Power = 300, Weight = 1600, ['0-100 km/h'] = 5.5 },
    base_A = { Power = 180, Weight = 1700, ['0-100 km/h'] = 8.5 } } } end
  if model == 'etk800' then return { configs = { base_sedan_A = { Power = 150, Weight = 1500, ['0-100 km/h'] = 9.5 },
    ['856x_A'] = { Power = 400, Weight = 1650, ['0-100 km/h'] = 4.8 } } } end
  if model == 'bolide' then return { configs = { ['390gt'] = { Power = 420, Weight = 1300, ['0-100 km/h'] = 4.2 } } } end
  if model == 'covet' then return { configs = { base = { Power = 89, Weight = 1051, ['0-100 km/h'] = 12.4 } } } end
  return {}
end }
function vec3(x, y, z) return { x = x, y = y, z = z } end
local teleported = {}
local tpArgs
gameplay_traffic = { getTrafficData = function() return traffic end,
  forceTeleport = function(id, _, _, lo, hi) teleported[#teleported + 1] = id tpArgs = { id, lo, hi } return 'done' end }
local camPos, camFwd = P(0, 0), { x = 1, y = 0, z = 0 }
core_camera = { getPosition = function() return camPos end, getForward = function() return camFwd end }
local function car(id, n1, n2, x, speed)
  traffic[id] = { isAi = true, state = 'active', respawnCount = 0, speed = speed or 20, pos = P(x, 0),
    role = { name = 'standard', state = 'none', actionName = 'none', setAggression = function() end },
    tracking = { n1 = n1, n2 = n2, pos = P(x, 0), speedLimit = nodes[n1].links[n2].speedLimit } }
end
local earth = { ON = true }
package.loaded['beamngEarth/speeding'] = earth

-- (BeamNG.Earth's settings: the switch on, as a player who turned it on)
package.loaded['beamngEarth/settings'] = { get = function(k) if k == 'trafficStyles' then return true end end, set = function() end }
local M = require('beamngEarth/trafficstyles')
M.onExtensionLoaded()
local st = M.getSettings()
st.shares = { calm = 1, normal = 0, reckless = 0 }
st.calm.under = { 0, 0 }
local function last(id) local l = cmds[id] return l and l[#l] end
local function speedOf(c) return c and tonumber(c:match('setSpeed%(([%d%.]+)%)')) end

-- a calm driver on the 90 road (posted), far from the 50 sign
car(1, 'b', 'c', 210, 20)
M.onUpdate(0.6)
check('earth speeding switched off, nothing sent that tick', earth.ON == false and cmds[1] == nil)
M.onUpdate(0.6)
local s1 = speedOf(last(1))
check('calm: the posted limit, not the AI speed', s1 and math.abs(s1 * 3.6 - 90) < 0.1, last(1))
check('calm: limit mode, aggression sent', last(1) and last(1):find('setSpeedMode%("limit"%)') and last(1):find('setAggression'))
-- the same car near the 50 sign: brakes before it
traffic[1].tracking.pos, traffic[1].pos = P(380, 0), P(380, 0)
M.onUpdate(0.6)
local s2 = speedOf(last(1))
check('calm: slows before the lower limit ahead', s2 and s2 * 3.6 < 90 and s2 * 3.6 >= 49.9, last(1))
-- nothing new to say: not sent again at once
local nBefore = #cmds[1]
M.onUpdate(0.6)
check('unchanged cap not resent', #cmds[1] == nBefore)
-- resent after a while
for _ = 1, 9 do M.onUpdate(0.6) end
check('resent after RESEND_S', #cmds[1] > nBefore)

-- a slippery road: slower, softer, the AI told the grip; a dry one again: all of it taken back
do
  local grip = 0.4
  package.loaded['beamngEarth/winter'] = { AI_MARGIN = 1, aiParams = function()
    return grip and { staticFrictionCoefMult = 0.95 * grip } or nil end }
  local function sentSince(id, n, what)
    for i = n + 1, #cmds[id] do if cmds[id][i]:find(what, 1, true) then return cmds[id][i] end end
  end
  traffic[1].tracking.pos, traffic[1].pos = P(210, 0), P(210, 0)
  for _ = 1, 9 do M.onUpdate(0.6) end
  local n = #cmds[1]
  for _ = 1, 9 do M.onUpdate(0.6) end
  local s = sentSince(1, n, 'setSpeedMode("limit")')
  check('slippery: the cap lower', s and speedOf(s) * 3.6 < 75 and speedOf(s) * 3.6 > 45, s)
  local w = sentSince(1, 0, 'winterDrive.set(')
  check('slippery: the car told the grip', w ~= nil)
  check('slippery: the aggression held', s and tonumber(s:match('setAggression%(([%d%.]+)%)')) <= 0.28 + 1e-6, s)
  -- an icy spot in its way
  winterRoadGrip = { getSettings = function() return { on = true, traffic = true } end, getSpots = function()
    return { { x = 260, y = 0, z = 0, ux = 1, uy = 0, hl = 10, hw = 3, fs = 0.3 } } end }
  traffic[1].tracking.dirVec = { x = 1, y = 0, z = 0 }
  n = #cmds[1]
  M.onUpdate(0.6)
  local ice = sentSince(1, n, 'setSpeedMode("limit")')
  check('ice ahead: slower before it', ice and speedOf(ice) < speedOf(s), ice)
  winterRoadGrip = nil
  traffic[1].tracking.dirVec = nil
  grip = nil
  n = #cmds[1]
  M.onUpdate(0.6)
  check('dry again: the car\'s own planning back', sentSince(1, n, 'winterDrive.set(nil)') ~= nil)
  check('dry again: the full limit', speedOf(last(1)) and math.abs(speedOf(last(1)) * 3.6 - 90) < 0.1, last(1))
  package.loaded['beamngEarth/winter'] = nil
  traffic[1].tracking.pos, traffic[1].pos = P(380, 0), P(380, 0)
end

-- the road without a posted limit: the graph's speed limit
car(2, 'a', 'b', 50, 20)
M.onUpdate(0.6)
local s3 = speedOf(last(2))
check('no posted limit: the graph speed', s3 and math.abs(s3 - 25) < 0.05, last(2))

-- lookahead off: the cap stays the road's
st.lookahead = false
traffic[1].tracking.pos = P(395, 0)
M.reassign()
M.onUpdate(0.6)
check('lookahead off: the road\'s own limit', math.abs(speedOf(last(1)) * 3.6 - 90) < 0.1, last(1))
st.lookahead = true

-- a turn at the junction is not looked along: from a -> b the side street (90 degrees) is not ahead
car(3, 'a', 'b', 190, 20)
M.reassign()
M.onUpdate(0.6)
local s4 = speedOf(last(3))
check('the straight way on, not the side street', s4 and s4 * 3.6 > 80, last(3) .. ' (' .. tostring(s4 and s4 * 3.6) .. ' km/h)')

-- reckless: speed mode off
st.shares = { calm = 0, normal = 0, reckless = 1 }
M.reassign()
cmds = {}
M.onUpdate(0.6)
check('reckless: speed mode off', last(1) and last(1):find('setSpeedMode%("off"%)') and not last(1):find('setSpeed%('), last(1))
local yel = false
for _, cmd in ipairs(cmds[1] or {}) do if cmd:find('_tdsRunYellow = true', 1, true) then yel = true end end
check('reckless: the yellow-light wrapper sent, flag on', yel)
local back = false
for _, cmd in ipairs(cmds[1] or {}) do if cmd:find('_tdsStopBack = 3', 1, true) then back = true end end
check('the stop position moved back 3 m in the car', back)

-- normal: over the limit
st.shares = { calm = 0, normal = 1, reckless = 0 }
st.normal.overRoad = { 10, 10 }
st.lookahead = false
M.reassign()
M.onUpdate(0.6)
check('normal: +10 on the 90 road', math.abs(speedOf(last(1)) * 3.6 - 100) < 0.1, last(1))

-- a respawn: a new driver
local d1 = M.getCars()[1].d
traffic[1].respawnCount = 1
st.shares = { calm = 1, normal = 0, reckless = 0 }
M.onUpdate(0.6)
check('respawn: a new driver', M.getCars()[1].d ~= d1 and M.getCars()[1].d.style == 'calm')

-- not free: police, a chase, the player, fading out
traffic[1].role.name = 'police'
traffic[2].role.actionName = 'flee'
traffic[99] = traffic[3]
traffic[3] = nil
M.onUpdate(0.6)
local c = M.getCars()
check('police, actions, the player: left alone', c[1] == nil and c[2] == nil and c[99] == nil and c[3] == nil)

-- no pop-out: a car the camera sees is not teleported away (at most MAX_DEFER_S), one it does not see is
local S = require('beamngEarth/trafficstyles/styles')
traffic[1].role.name = 'standard'
traffic[1].pos = P(150, 0)                       -- 150 m in front of the camera (looking east)
M.onUpdate(0.1)
check('teleport wrapped', gameplay_traffic.forceTeleport ~= nil and gameplay_traffic.forceTeleport(1) == nil and #teleported == 0)
camFwd = { x = -1, y = 0, z = 0 }                -- the camera turned round: not seen now
check('unseen car teleported', gameplay_traffic.forceTeleport(1) == 'done' and teleported[1] == 1)
camFwd = { x = 1, y = 0, z = 0 }
gameplay_traffic.forceTeleport(1)
for _ = 1, 18 do M.onUpdate(0.5) end              -- 9 s held
check('a seen car let go after MAX_DEFER_S', gameplay_traffic.forceTeleport(1) == 'done' and #teleported == 2)
-- with BeamNG.Earth's ground known: held as long as it is well inside, let go at its edge
package.loaded['beamngEarth/terrainpatch'] = { block = function() return { -500, -500, 523, 523 } end }
gameplay_traffic.forceTeleport(1)
for _ = 1, 40 do M.onUpdate(0.5) end              -- 20 s
check('inside the ground: held past 8 s', gameplay_traffic.forceTeleport(1) == nil and #teleported == 2)
-- ... but hwTraffic handing back a game car it parked goes through at once, seen or not (hwcompat.lua)
local hwCall = load('local f, id = ... local ok, r = pcall(f, id) return r', '@/lua/ge/extensions/hwTraffic/worldtraffic.lua')
check('hwTraffic handing a parked car back: let through, seen', hwCall(gameplay_traffic.forceTeleport, 1) == 'done' and #teleported == 3)
table.remove(teleported)
check('... and anyone else still held', gameplay_traffic.forceTeleport(1) == nil and #teleported == 2)
traffic[1].pos = P(515, 0)                       -- 8 m from the edge
check('at the ground\'s edge: let go', gameplay_traffic.forceTeleport(1) == 'done' and #teleported == 3)
traffic[1].pos = P(150, 0)
-- already faded out by the traffic (invisible): never kept, it would drive on as a ghost
traffic[1].state = 'queued'
check('an invisible (faded out) car always goes', gameplay_traffic.forceTeleport(1) == 'done' and #teleported == 4)
traffic[1].state = 'active'
traffic[1].alpha = 0.4
check('a half faded one too', M._invisible(1) == true)
traffic[1].alpha = nil
check('a visible one is not invisible', M._invisible(1) == false)
table.remove(teleported)
package.loaded['beamngEarth/terrainpatch'] = nil
teleported = { 1, 1 }
castRayStatic = function() return 40 end          -- a building 40 m away
check('a car behind a building is teleported', gameplay_traffic.forceTeleport(1) == 'done' and #teleported == 3)
castRayStatic = nil
st.noPopOut = false
M.onUpdate(0.1)
check('no pop-out off: the stock function back', gameplay_traffic.forceTeleport(1) == 'done' and #teleported == 4)
st.noPopOut = true

-- the stock traffic's own respawn (tryRespawn in the vehicles' class): held for a seen car, not for an unseen one
local stockCalls = 0
local Cls = { tryRespawn = function(self) stockCalls = stockCalls + 1 end }
local sv = setmetatable({ isAi = true, state = 'active', respawnCount = 0, speed = 20, pos = P(150, 0), id = 30,
  role = { name = 'police', state = 'none', actionName = 'none' }, tracking = {},
  respawn = { finalRadius = 100 }, focusDist = 150 }, { __index = Cls })
traffic[30] = sv
M.onUpdate(0.1)
check('stock respawn wrapped', Cls.tryRespawn ~= nil and stockCalls == 0)
sv:tryRespawn()
check('stock respawn held for a seen car', stockCalls == 0)
camFwd = { x = -1, y = 0, z = 0 }
sv:tryRespawn()
check('stock respawn goes on for an unseen car', stockCalls == 1)
camFwd = { x = 1, y = 0, z = 0 }
sv.focusDist = 50                                  -- (within its radius: not a respawn, passed on)
sv:tryRespawn()
check('stock respawn: not due, passed on', stockCalls == 2)
st.noPopOut = false
M.onUpdate(0.1)
sv.focusDist = 150
sv:tryRespawn()
check('stock respawn unwrapped when off', stockCalls == 3)
st.noPopOut = true
traffic[30] = nil

-- the vehicle pool hiding cars when the active amount goes down: the unseen / far ones go first, not the one alongside
local hidden = {}
local PoolCls = {}
PoolCls.__index = PoolCls
function PoolCls:setMaxActiveAmount(amount)      -- (as core_vehicleActivePooling: the first of the active list go)
  self.maxActiveAmount = amount
  local diff = #self.activeVehs - amount
  local tmp = {}
  for i, v in ipairs(self.activeVehs) do tmp[i] = v end
  for i = 1, diff do hidden[#hidden + 1] = tmp[i] end
end
local pool = setmetatable({ activeVehs = { 70, 71, 72 }, maxActiveAmount = 3 }, PoolCls)
core_vehicleActivePooling = { getPool = function(name) return name == 'autoTraffic' and pool or nil end }
traffic[70] = { pos = P(3, 0) }                      -- 3 m in front of the camera: seen (the first in the list)
traffic[71] = { pos = P(-200, 0) }                   -- behind the camera
traffic[72] = { pos = P(300, 0) }                    -- far ahead, seen
camPos, camFwd = P(0, 0), { x = 1, y = 0, z = 0 }
castRayStatic = nil
M.onUpdate(0.1)
pool:setMaxActiveAmount(2)
check('pool: the unseen one hidden, not the one alongside', hidden[1] == 71 and #hidden == 1, table.concat(hidden, ','))
hidden = {}
pool.activeVehs = { 70, 72 }
pool:setMaxActiveAmount(1)
check('pool: only seen ones left: none goes yet', #hidden == 0 and pool.maxActiveAmount == 2, table.concat(hidden, ','))
local tries, wrappedSet = 0, pool.setMaxActiveAmount
pool.setMaxActiveAmount = function(...) tries = tries + 1 return wrappedSet(...) end
for _ = 1, 4 do M.onUpdate(0.1) end
check('... not looked at again every frame', tries == 0, tries)
for _ = 1, 16 do M.onUpdate(0.1) end                 -- (2 s in all: each try sets the next one's time)
check('... but about every 0.5 s', tries >= 3 and tries <= 4, tries)
check('... still seen: still there', #hidden == 0 and pool.maxActiveAmount == 2)
pool.setMaxActiveAmount = wrappedSet
traffic[72].pos = P(700, 0)
M.onUpdate(0.5)
check('... one out of sight: it goes, the amount as asked', hidden[1] == 72 and #hidden == 1 and pool.maxActiveAmount == 1, table.concat(hidden, ','))
traffic[72].pos = P(300, 0)
hidden = {}
pool.activeVehs = { 70, 72 }
pool:setMaxActiveAmount(0)
check('pool: none at all wanted (traffic off): at once', #hidden == 2)
st.noPopOut = false
M.onUpdate(0.1)
hidden = {}
pool.activeVehs = { 70, 72 }
pool:setMaxActiveAmount(1)
check('pool: off: the class order again', hidden[1] == 70 and rawget(pool, 'setMaxActiveAmount') == nil)
st.noPopOut = true
traffic[70], traffic[71], traffic[72] = nil, nil, nil
core_vehicleActivePooling = nil

-- the launch: a respawned car pushed on to its style's speed once placed
st.shares = { calm = 0, normal = 0, reckless = 1 }
st.lookahead = false
M.reassign()
car(7, 'b', 'c', 250, 0)
traffic[7].tracking.alignment = 1
M.onUpdate(0.6)
M.onUpdate(0.6)
traffic[7].respawnCount = 1
cmds[7] = {}
traffic[7].state = 'active'
M.onUpdate(0.6)                                   -- seen respawned: waits LAUNCH_AFTER_S
local launched = false
for _ = 1, 3 do M.onUpdate(0.6) end
for _, cmd in ipairs(cmds[7] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then launched = cmd end end
local lv = launched and tonumber(launched:match('_d%*([%d%.]+)'))
check('respawned reckless launched to the limit +15 %', lv and math.abs(lv * 3.6 - 103.5) < 0.2, launched)
check('the launch spread over 0.5 s, not the one-frame push', launched and launched:find('applyVelocity,_d%*[%d%.]+,0%.50%)') ~= nil, launched)
-- a mod car respawned: launched as well (its wrapper pushes it to 50 km/h and helps it on from there), once
do
  local function pushes(id)
    local n = 0
    for _, cmd in ipairs(cmds[id] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then n = n + 1 end end
    return n
  end
  local was, wasMax = st.modCars, st.modCarsMax
  st.modCars, st.modCarsMax = true, 1
  for _, speed in ipairs({ 0, 13 }) do
    car(77, 'b', 'c', 250, 0)
    traffic[77].tracking.alignment = 1
    M.getModCars().ids[77] = { model = 'talent' }
    M.onUpdate(0.6) M.onUpdate(0.6)
    traffic[77].respawnCount = 1
    cmds[77] = {}
    traffic[77].state = 'active'
    traffic[77].speed = speed
    for _ = 1, 4 do M.onUpdate(0.6) end
    if speed == 0 then check('respawned mod car: launched', pushes(77) == 1, pushes(77))
    else check('... not again over a push it has had', pushes(77) == 0, pushes(77)) end
    check('... still a mod car', M.getModCars().ids[77] ~= nil)
    M.getModCars().ids[77], traffic[77] = nil, nil
    M.onUpdate(0.6)
  end
  st.modCars, st.modCarsMax = was, wasMax
end
-- near a junction (b has 3 links): not pushed at all (a red light, a stop line, a blocked crossing are not looked at)
car(8, 'a', 'b', 195, 0)
traffic[8].tracking.alignment = 1
M.onUpdate(0.6)
traffic[8].respawnCount = 1
cmds[8] = {}
for _ = 1, 4 do M.onUpdate(0.6) end
local l8 = false
for _, cmd in ipairs(cmds[8] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l8 = cmd end end
check('near a junction: no push (it starts from standing)', not l8, l8)
check('near a junction: the car not given up on, its launch done with', M.getCars()[8] and M.getCars()[8].launch == nil)
-- the same just past the junction on the side street (a red light / a queue at the crossing behind it): no push
car(10, 's', 'b', 0, 0)
traffic[10].pos = P(200, 15) traffic[10].tracking.pos = traffic[10].pos
traffic[10].tracking.alignment = 1
M.onUpdate(0.6)
traffic[10].respawnCount = 1
cmds[10] = {}
for _ = 1, 4 do M.onUpdate(0.6) end
local l10 = false
for _, cmd in ipairs(cmds[10] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l10 = true end end
check('15 m from a crossing ahead (its light red or the crossing blocked): no push', not l10)
traffic[10] = nil
-- a car already at speed: not pushed
car(9, 'b', 'c', 300, 40)
traffic[9].tracking.alignment = 1
M.onUpdate(0.6)
traffic[9].respawnCount = 1
cmds[9] = {}
for _ = 1, 4 do M.onUpdate(0.6) end
local l9 = false
for _, cmd in ipairs(cmds[9] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l9 = true end end
check('not launched when already fast', not l9)
-- placed through states that are not 'active' (a newer build's preRoll, then fadeIn): let go meanwhile, back 'active'
-- with a new respawnCount still a respawned car, launched
car(19, 'b', 'c', 250, 0)
traffic[19].tracking.alignment = 1
M.onUpdate(0.6)
M.onUpdate(0.6)
traffic[19].respawnCount, traffic[19].state = 1, 'preRoll'
cmds[19] = {}
M.onUpdate(0.6)
traffic[19].state = 'fadeIn'
M.onUpdate(0.6)
traffic[19].state = 'active'
for _ = 1, 4 do M.onUpdate(0.6) end
local l19 = false
for _, cmd in ipairs(cmds[19] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l19 = cmd end end
check('respawned through preRoll and fadeIn: launched once active', l19 ~= false, l19)
-- ... but one let go and back with the same respawnCount (a role taken and given back) is not a respawn
cmds[19] = {}
traffic[19].state = 'queued'
M.onUpdate(0.6)
traffic[19].state = 'active'
traffic[19].speed = 0
for _ = 1, 4 do M.onUpdate(0.6) end
local l19b = false
for _, cmd in ipairs(cmds[19] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l19b = true end end
check('let go and back without a respawn: not launched', not l19b)
traffic[7], traffic[8], traffic[9], traffic[19] = nil, nil, nil, nil

-- a witness of another car's crash is not stopped in its lane (the stock role's pull-over undone); one hit itself is
car(20, 'b', 'c', 250, 20)
M.onUpdate(0.6)
local resets = 0
traffic[20].role.resetAction = function(self) resets = resets + 1 self.actionName = 'none' end
traffic[20].queuedFuncs = { laneChange = { timer = 0.25 }, setStopPoint = { timer = 0.25 } }
traffic[20].role.actionName = 'pullOver'
cmds[20] = {}
M.onTrafficAction(20, 'pullOver', { targetId = 21, data = { reason = 'otherCrash', useWarnSignal = true } })
check('a witness of a crash: its pull-over undone', resets == 1 and traffic[20].role.actionName == 'none', resets)
check('... its delayed lane change and stop point dropped', traffic[20].queuedFuncs.laneChange == nil
  and traffic[20].queuedFuncs.setStopPoint == nil)
local warnOff = false
for _, cmd in ipairs(cmds[20] or {}) do if cmd == 'electrics.set_warn_signal(0)' then warnOff = true end end
check('... its hazard lights off', warnOff)
M.onTrafficAction(20, 'pullOver', { targetId = 21, data = { reason = 'otherCollision' } })
check('a witness of a collision: undone too', resets == 2, resets)
M.onTrafficAction(20, 'pullOver', { targetId = 21, data = { reason = 'selfCollision' } })
check('a car hit itself still pulls over', resets == 2, resets)
M.onTrafficAction(20, 'pullOver', { targetId = 0, data = {} })
check('a car in contact (no reason) still pulls over', resets == 2, resets)
M.onTrafficAction(20, 'disabled', { targetId = 0, data = {} })
check('a disabled car stays disabled', resets == 2, resets)
traffic[20] = nil

-- which part of BeamNG.Earth's road tiles a slot_ object is (the log of a crash into one)
do
  local prevRoads = package.loaded['beamngEarth/roads']
  local o = { getId = function() return 77 end, getPosition = function() return { x = 10, y = 20, z = 5 } end,
    getWorldBox = function() return { minExtents = { x = 0, y = 0, z = 4 }, maxExtents = { x = 30, y = 0.5, z = 5.6 } } end }
  package.loaded['beamngEarth/roads'] = {
    geoKeysNear = function() return { 'k1', 'k2' } end,
    skinObjects = function(k, w) if k == 'k2' and w[1] == 'barrier' then return { 77 } end return {} end }
  local ep = M._earthPart(o, 5)
  check('earth part: a slot object found as its tile barrier, with its box', ep and ep.part == 'barrier' and ep.tile == 'k2'
    and ep.size == '30.0x0.5x1.6' and math.abs(ep.top - 0.6) < 0.02, ep and (tostring(ep.part) .. ' ' .. tostring(ep.size)))
  package.loaded['beamngEarth/roads'].skinObjects = function() return {} end
  ep = M._earthPart(o, 5)
  check('earth part: one in no road tile said so', ep and ep.part == 'notInRoads')
  package.loaded['beamngEarth/roads'] = prevRoads
end

-- a speed camera on the 90 road at x = 380: a calm car slows to its limit before it, a reckless one too
local CAMS = require('beamngEarth/trafficstyles/cameras')
CAMS._reset()
local lat0, lon0 = 0.05, 0.05
beamngEarth_api = { version = function() return 1 end, pose = function() return { lat = lat0, lon = lon0 } end,
  toGame = function(lat, lon) return (lon - lon0) * 111320, (lat - lat0) * 111320, 0 end, rebasing = function() return false end,
  notify = function() return true end }
local shippedCsv = string.format('%.7f\t%.7f\t60\t\n', lat0, lon0 + 380 / 111320)
CAMS._setFiles(function(p) return p:find('cameras_test') and CAMS._textFile(shippedCsv) or nil end,
  function(dir) return dir:find('/data/') and { dir .. 'cameras_test.csv' } or {} end)
for _ = 1, 3 do M.onUpdate(1) end
check('camera loaded near', #CAMS.near() == 1, #CAMS.near())
st.shares = { calm = 1, normal = 0, reckless = 0 }
st.lookahead = false
M.reassign()
car(11, 'b', 'c', 300, 25)
traffic[11].tracking.dirVec = { x = 1, y = 0, z = 0 }
cmds[11] = {}
M.onUpdate(0.6)
local s11 = speedOf(last(11))
check('calm: slows before a 60 camera on a 90 road', s11 and s11 * 3.6 < 89 and s11 * 3.6 >= 59.9, last(11))
st.shares = { calm = 0, normal = 0, reckless = 1 }
M.reassign()
M.onUpdate(0.6)
check('reckless: limit mode near the camera', last(11) and last(11):find('setSpeedMode%("limit"%)'), last(11))
traffic[11].tracking.pos, traffic[11].pos = P(450, 0), P(450, 0)      -- 70 m past it
M.onUpdate(0.6)
check('reckless: off again past the camera', last(11) and last(11):find('setSpeedMode%("off"%)'), last(11))
-- the speed sign: the player on the 90 road heading east at x = 100, the camera at 380 ahead
local pveh = { getPosition = function() return vec3(100, 0, 0) end, getVelocity = function() return vec3(20, 0, 0) end,
  getDirectionVector = function() return vec3(1, 0, 0) end }
getPlayerVehicle = function() return pveh end
map.findBestRoad = function() return 'b', 'c', 0 end
pveh.getPosition = function() return vec3(250, 0, 0) end
for _ = 1, 3 do M.onUpdate(0.6) end
local h = M._hud()
check('sign: the road\'s limit', h.num == 90, h.num)
check('sign: the camera ahead and its distance', h.cam and math.abs(h.cam - 130) < 2, h.cam)
pveh.getVelocity = function() return vec3(-20, 0, 0) end          -- (driving away from it: no camera line)
for _ = 1, 2 do M.onUpdate(0.6) end
check('sign: no camera behind', M._hud().cam == nil)
getPlayerVehicle, map.findBestRoad = nil, nil
traffic[11] = nil
beamngEarth_api = nil

-- a seen car heading for BeamNG.Earth's ground edge slows below the player's speed
st.shares = { calm = 0, normal = 1, reckless = 0 }
M.reassign()
package.loaded['beamngEarth/terrainpatch'] = { block = function() return { -500, -500, 330, 523 } end }   -- edge at x = 330
car(12, 'b', 'c', 270, 25)                       -- 60 m from it, heading east (out)
traffic[12].tracking.dirVec = { x = 1, y = 0, z = 0 }
camPos, camFwd = P(0, 0), { x = 1, y = 0, z = 0 }
cmds[12] = {}
M.onUpdate(0.6)
local s12 = speedOf(last(12))
check('near the ground\'s edge: slower, but not under 60 % of the 90 limit', s12 and s12 < 25 * 0.65 and s12 > 14.9, last(12))
traffic[12].tracking.dirVec = { x = -1, y = 0, z = 0 }   -- heading back in: no edge cap
M.onUpdate(0.6)
local s12b = speedOf(last(12))
check('heading in: its own cap again', s12b and s12b * 3.6 > 90, last(12))
package.loaded['beamngEarth/terrainpatch'] = nil
traffic[12] = nil

-- the style by the car: a hot Bolide mostly reckless, an economy Covet rarely
st.shares = { calm = 30, normal = 55, reckless = 15 }
st.matchCars = true
local reckBolide, reckCovet = 0, 0
for i = 1, 200 do
  car(20, 'b', 'c', 250, 20)
  traffic[20].jbeam, traffic[20].partConfig = 'bolide', 'vehicles/bolide/390gt.pc'
  car(21, 'b', 'c', 260, 20)
  traffic[21].jbeam, traffic[21].partConfig = 'covet', 'vehicles/covet/base.pc'
  M.reassign()
  M.onUpdate(0.6)
  local cs = M.getCars()
  if cs[20] and cs[20].d.style == 'reckless' then reckBolide = reckBolide + 1 end
  if cs[21] and cs[21].d.style == 'reckless' then reckCovet = reckCovet + 1 end
end
check('a hot car gets a reckless driver more often', reckBolide > 90 and reckCovet < 20, reckBolide .. ' / ' .. reckCovet)
check('the car known to the driver', M.getCars()[20].hp == 420 and M.getCars()[20].model == 'bolide')
traffic[20], traffic[21] = nil, nil

-- BeamNG.Earth's stand-in cars (simple_traffic): the data of the real model's matching configuration
local function infoOf(cfg)
  traffic[40] = { jbeam = 'simple_traffic', partConfig = 'vehicles/simple_traffic/' .. cfg .. '.pc' }
  local info = M._carInfo(40)
  traffic[40] = nil
  return info
end
local i1 = infoOf('bastion_sport')
check('simple_traffic bastion_sport: the real Bastion sport', i1 and i1.Power == 300 and i1.from == 'bastion', i1 and i1.Power)
local i2 = infoOf('etk800_eu_base_sedan')
check('simple_traffic etk800 base sedan: the base, not the 856x', i2 and i2.Power == 150, i2 and i2.Power)
local i3 = infoOf('mystery_gt')
check('simple_traffic, no real model: by its sporty name', i3 and i3['0-100 km/h'] == 6)
-- mod cars: their own figures; none: the model's nearest configuration that has them; none at all: brand or name
local stockGetModel = core_vehicles.getModel
core_vehicles.getModel = function(model)
  if model == 'audia7' then return { model = { key = 'audia7', Name = 'A/S/RS7 4GA C7', Brand = 'Audi AG', Type = 'Car' },
    configs = { ['2.0TFSI_Base'] = { Power = 220, Weight = 1940 }, ['4.0TFSI_RS7'] = { Power = 560, Weight = 1990 },
      ['4.0TFSI_RS7_custom'] = { Configuration = 'RS7 custom' } } } end
  if model == 'LXRGall' then return { model = { key = 'LXRGall', Name = 'Gallardo', Brand = 'Lamborghini', Type = 'Car' },
    configs = { LP_550_2 = { Configuration = 'LP-550-2' } } } end
  if model == 'renault_symbol' then return { model = { key = 'renault_symbol', Name = 'Symbol', Brand = 'Renault', Type = 'Car' },
    configs = { stock_16 = { Configuration = 'Factory 1.6 16v (M)' } } } end
  return stockGetModel(model)
end
local function modInfo(model, cfg)
  traffic[41] = { jbeam = model, partConfig = 'vehicles/' .. model .. '/' .. cfg .. '.pc' }
  local info = M._carInfo(41)
  traffic[41] = nil
  return info
end
local m1 = modInfo('audia7', '4.0TFSI_RS7')
check('mod car: its own figures', m1 and m1.Power == 560, m1 and m1.Power)
local m2 = modInfo('audia7', '4.0TFSI_RS7_custom')
check('mod car config with none: the model\'s nearest by name', m2 and m2.Power == 560, m2 and m2.Power)
local m3 = modInfo('LXRGall', 'LP_550_2')
check('mod car with no figures at all: hot by its brand', m3 and m3['0-100 km/h'] == 6)
check('mod car with no figures, plain name: nothing known', modInfo('renault_symbol', 'stock_16') == nil)

-- a bend ahead (a road turning 90 degrees 60 m on): a soft launch only
nodes.t1 = { pos = P(1000, 0), links = {} }
nodes.t2 = { pos = P(1060, 0), links = {} }
nodes.t3 = { pos = P(1060, 200), links = {} }
link('t1', 't2', { speedLimit = 25, posted = 90 / 3.6 })
link('t2', 't3', { speedLimit = 25, posted = 90 / 3.6 })
check('bend ahead seen', M._bendAhead(nodes, P(1005, 0), 't1', 't2', 150) > 80)
check('straight road: no bend', M._bendAhead(nodes, P(255, 0), 'b', 'c', 150) < 1)
st.shares = { calm = 0, normal = 1, reckless = 0 }
car(41, 't1', 't2', 1005, 0)
traffic[41].tracking.alignment = 1
M.onUpdate(0.6)
traffic[41].respawnCount = 1
cmds[41] = {}
for _ = 1, 4 do M.onUpdate(0.6) end
local l41 = false
for _, cmd in ipairs(cmds[41] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l41 = cmd end end
local l41v = l41 and tonumber(l41:match('_d%*([%d%.]+)'))
check('a 90 degree bend ahead: launched softly to 30 km/h', l41v and math.abs(l41v - 8.3) < 0.01, l41)
traffic[41] = nil
-- a car ahead in the lane: launched no faster than it
car(42, 'b', 'c', 230, 0)
traffic[42].tracking.alignment = 1
traffic[42].tracking.dirVec = { x = 1, y = 0, z = 0 }
car(43, 'b', 'c', 300, 12)                        -- 70 m ahead at 43 km/h
traffic[43].role.name = 'police'                  -- (not driven by the mod: just traffic)
M.onUpdate(0.6)
traffic[42].respawnCount = 1
cmds[42] = {}
for _ = 1, 4 do M.onUpdate(0.6) end
local l42
for _, cmd in ipairs(cmds[42] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l42 = tonumber(cmd:match('_d%*([%d%.]+)')) end end
check('launched no faster than the car ahead', l42 and math.abs(l42 - 12) < 0.01, l42)
traffic[42], traffic[43] = nil, nil
-- put back right in front of one coming up fast in its lane: launched at once, at that one's speed
car(44, 'b', 'c', 260, 0)
traffic[44].tracking.alignment = 1
traffic[44].tracking.dirVec = { x = 1, y = 0, z = 0 }
M.onUpdate(0.6)
car(45, 'b', 'c', 234, 23.5)                      -- 26 m behind at 85 km/h
traffic[45].vel = { x = 23.5, y = 0, z = 0 }
traffic[45].role.name = 'police'
traffic[44].respawnCount = 1
cmds[44] = {}
M.onUpdate(0.2)                                   -- seen respawned
M.onUpdate(0.2)                                   -- 0.2 s on: away already
local l44
for _, cmd in ipairs(cmds[44] or {}) do if cmd:find('pcall%(thrusters%.applyVelocity,_d') then l44 = tonumber(cmd:match('_d%*([%d%.]+)')) end end
check('closing fast behind: launched at once, at its speed', l44 and l44 >= 23.4, l44)
traffic[44], traffic[45] = nil, nil
-- (2026-12-09) put back 150 m ahead of the player doing 216 km/h, standing: put back again, farther (its flee launch
-- goes to 130 km/h at most)
tpArgs = nil
car(46, 'b', 'c', 360, 2)
traffic[46].tracking.alignment = 1
traffic[46].tracking.dirVec = { x = 1, y = 0, z = 0 }
local pl99 = traffic[99]
traffic[99] = { isAi = false, state = 'active', respawnCount = 0, speed = 60, pos = P(210, 0), vel = { x = 60, y = 0, z = 0 } }
M.onUpdate(0.2)
local cp46, cf46 = camPos, camFwd
camPos, camFwd = P(210, 0), { x = 1, y = 0, z = 0 }
traffic[46].respawnCount = 5
M.onUpdate(0.2)
M.onUpdate(0.2)
check('put back in front of him coming fast, in sight already: left there', tpArgs == nil)
camFwd = { x = -1, y = 0, z = 0 }
traffic[46].respawnCount = 1
M.onUpdate(0.2)
M.onUpdate(0.2)
check('put back right in front of him coming fast: again, farther', tpArgs and tpArgs[1] == 46 and tpArgs[2] >= 300,
  tpArgs and tpArgs[2])
tpArgs = nil
traffic[46].respawnCount = 4
traffic[99].vel, traffic[99].speed = { x = 25, y = 0, z = 0 }, 25
M.onUpdate(0.2)
M.onUpdate(0.2)
check('... not when its flee launch takes it to his speed (90 km/h)', tpArgs == nil)
traffic[99].vel, traffic[99].speed = { x = 60, y = 0, z = 0 }, 60
tpArgs = nil
traffic[46].respawnCount = 2
traffic[99].vel, traffic[99].speed = { x = 14, y = 0, z = 0 }, 14
M.onUpdate(0.2)
M.onUpdate(0.2)
check('... not when he comes at the limit', tpArgs == nil)
traffic[46].respawnCount = 3
traffic[99].vel, traffic[99].speed = { x = 60, y = 0, z = 0 }, 60
traffic[99].pos = P(210, 30)
M.onUpdate(0.2)
M.onUpdate(0.2)
check('... nor when he is on another road beside it', tpArgs == nil)
traffic[46], traffic[99] = nil, pl99
camPos, camFwd = cp46, cf46
for i = #teleported, 1, -1 do if teleported[i] == 46 then table.remove(teleported, i) end end
-- (2026-12-10, M-30) a mod car (launched softly) put back 20 m ahead of a reckless AI car doing 115 km/h: put back
-- again, farther (anyCar: every car behind counts); an ordinary car there is launched instead (above), not put back
car(47, 'b', 'c', 360, 2)
traffic[47].tracking.alignment = 1
traffic[47].tracking.dirVec = { x = 1, y = 0, z = 0 }
car(48, 'b', 'c', 340, 32)
traffic[48].vel = { x = 32, y = 0, z = 0 }
local cl47 = M._playerTooClose(traffic, 47, traffic[47].tracking, 2, false, true)
check('mod car right in front of a fast AI car: too close', cl47 and cl47 >= 29, cl47)
check('... only the player counts for one that can be launched', M._playerTooClose(traffic, 47, traffic[47].tracking, 2, true, false) == nil)
traffic[48].vel, traffic[48].speed = { x = 13, y = 0, z = 0 }, 13      -- (closing 11 m/s: under TOO_CLOSE_MIN_CLOSING_MS)
check('... not when that car comes not much faster', M._playerTooClose(traffic, 47, traffic[47].tracking, 2, false, true) == nil)
traffic[48].vel, traffic[48].speed = { x = 32, y = 0, z = 0 }, 32
traffic[48].pos = P(340, 30)
check('... nor from another road beside it', M._playerTooClose(traffic, 47, traffic[47].tracking, 2, false, true) == nil)
traffic[48].pos = P(340, 0)
tpArgs = nil
M.onUpdate(0.2)
traffic[47].respawnCount = 1
M.onUpdate(0.2)
M.onUpdate(0.2)
check('... an ordinary car there is launched, not put back', tpArgs == nil)
traffic[47], traffic[48] = nil, nil
for i = #teleported, 1, -1 do if teleported[i] == 47 then table.remove(teleported, i) end end

-- Germany: a motorway with no limit posted (120 by BeamNG.Earth's default), then a signed 100
do
  nodes.ab1 = { pos = P(-9000, 0), radius = 3.5, links = {} }
  nodes.ab2 = { pos = P(-7000, 0), radius = 3.5, links = {} }
  nodes.ab3 = { pos = P(-6000, 0), radius = 3.5, links = {} }
  link('ab1', 'ab2', { speedLimit = 33.33, lanes = '++', inNode = 'ab1', outNode = 'ab2', oneWay = true })
  link('ab2', 'ab3', { speedLimit = 27.78, lanes = '++', inNode = 'ab2', outNode = 'ab3', oneWay = true })
  local ngWas = package.loaded['beamngEarth/navgraph']
  local cc = 'DE'
  local ngT = ngWas or {}
  local graphWas = ngT.graph
  ngT.graph = function() return { rules = { country = cc } } end
  package.loaded['beamngEarth/navgraph'] = ngT
  local sharesWas, tuningWas = st.shares, st.earthTuning
  st.shares, st.earthTuning = { calm = 0, normal = 1, reckless = 0 }, false
  local function capAt(id, n1, n2, x)
    car(id, n1, n2, x, 30)
    M.onUpdate(0.6) M.onUpdate(0.6)
    local cap = speedOf(last(id))
    traffic[id] = nil
    M.onUpdate(0.6)
    return (cap or 0) * 3.6
  end
  local open = capAt(71, 'ab1', 'ab2', -8800)
  check('autobahn: a normal driver past 120 + 5', open >= 124.9 and open <= 170.1, open)
  local lookWas = st.lookahead
  st.lookahead = true
  local near = capAt(72, 'ab1', 'ab2', -7010)
  st.lookahead = lookWas
  check('autobahn: down for the 100 ahead', near < 125, near)
  st.autobahn = false
  local shutApi = M.api.openRoad({ speedLimit = 33.33, oneWay = true })
  local shut = capAt(73, 'ab1', 'ab2', -8800)
  check('autobahn: switched off, by the default limit', shut > 121 and shut < 133.1, shut)
  st.autobahn = true
  check('autobahn: the API says so', M.api.openRoad({ speedLimit = 33.33, oneWay = true }) == true
    and M.api.openRoad({ speedLimit = 27.8, oneWay = true }) == false and M.api.openRoad({ speedLimit = 33.3, oneWay = true, posted = 33.3 }) == false
    and M.api.openRoad(nil) == false and shutApi == false)
  cc = 'FR'
  check('autobahn: the API, not in France', M.api.openRoad({ speedLimit = 33.33, oneWay = true }) == false)
  local fr = capAt(74, 'ab1', 'ab2', -8800)
  check('autobahn: not in France', fr >= 122.9 and fr <= 135.1, fr)
  cc = 'DE'
  getPlayerVehicle = function() return { getPosition = function() return vec3(-8000, 0, 0) end,
    getVelocity = function() return vec3(30, 0, 0) end, getDirectionVector = function() return vec3(1, 0, 0) end } end
  map.findBestRoad = function() return 'ab1', 'ab2', 0 end
  M.onUpdate(0.6)
  check('autobahn: the sign shows no limit', M._hud().open == true)
  map.findBestRoad = function() return 'ab2', 'ab3', 0 end
  M.onUpdate(0.6)
  check('autobahn: a signed road its own sign again', M._hud().open == false and M._hud().num == 100, M._hud().num)
  getPlayerVehicle, map.findBestRoad = nil, nil
  ngT.graph = graphWas
  package.loaded['beamngEarth/navgraph'] = ngWas
  st.shares, st.earthTuning = sharesWas, tuningWas
  M.onUpdate(0.6)
end

-- lanes: a straight two-lane one-way road x 2000 -> 3000 (half width 3.5), and a two-way one 0 -> 1500 at y = 5000
nodes.m1 = { pos = P(2000, 0), radius = 3.5, links = {} }
nodes.m2 = { pos = P(3000, 0), radius = 3.5, links = {} }
link('m1', 'm2', { speedLimit = 30, posted = 110 / 3.6, lanes = '++', inNode = 'm1', outNode = 'm2', oneWay = true })
nodes.w1 = { pos = { x = 0, y = 5000, z = 0 }, radius = 3.5, links = {} }
nodes.w2 = { pos = { x = 1500, y = 5000, z = 0 }, radius = 3.5, links = {} }
link('w1', 'w2', { speedLimit = 25, posted = 90 / 3.6, lanes = '-+', inNode = 'w1', outNode = 'w2' })
map.objects = {}
map.getRoadRules = function() return { rightHandDrive = false } end
local function lanesCar(id, n1, n2, x, y, speed)
  car(id, n1, n2, x, speed)
  traffic[id].pos = { x = x, y = y, z = 0 }
  traffic[id].tracking.pos = traffic[id].pos
  traffic[id].tracking.dirVec = { x = 1, y = 0, z = 0 }
  traffic[id].tracking.alignment = 1
  map.objects[id] = { pos = traffic[id].pos, vel = { x = speed, y = 0, z = 0 } }
end
local function lastLaneShift(id)
  local s
  for _, cmd in ipairs(cmds[id] or {}) do
    local v = cmd:match('ai%.laneChange%(nil, [%d%.]+, (%-?[%d%.]+)%)')
    if v then s = tonumber(v) end
  end
  return s
end
local function sentCmd(id, pat)
  for _, cmd in ipairs(cmds[id] or {}) do if cmd:find(pat) then return true end end
  return false
end
-- the index of the first command sent to id with plain text txt (nil: none)
local function cmdAt(id, txt)
  for i, cmd in ipairs(cmds[id] or {}) do if cmd:find(txt, 1, true) then return i end end
  return nil
end
st.lookahead, st.lanes, st.overtake = false, true, true
camFwd = { x = -1, y = 0, z = 0 }                 -- (the camera looking away: no edge / pop-out effects here)
-- just (re)spawned, or its speed changing (a launch): no lane move yet
local LN = require('beamngEarth/trafficstyles/lanes')
st.shares = { calm = 0, normal = 1, reckless = 0 }
M.reassign()
lanesCar(49, 'm1', 'm2', 2650, 1.75, 25)          -- (away from the others' moves: one move per spot and lane)
cmds[49] = {}
for _ = 1, 6 do M.onUpdate(0.5) end
check('just spawned: no lane move for a while', lastLaneShift(49) == nil)
for i = 1, 8 do traffic[49].speed = 8 + i * 2.5 M.onUpdate(0.5) end
check('speeding up (launched): no lane move', lastLaneShift(49) == nil)
traffic[49].speed = 25
for _ = 1, 4 do M.onUpdate(0.5) end
check('settled, steady speed: moves right', lastLaneShift(49) ~= nil)
traffic[49], map.objects[49] = nil, nil
LN.SETTLE_S = 0                                    -- (the tests below look at other things)
-- respawns on a one-way road of two lanes put in the lane of a style drawn by the shares
local spawnOpts = {}
gameplay_traffic_trafficUtils = { finalizeSpawnPoint = function(pos, dir, n1, n2, opt)
  spawnOpts[#spawnOpts + 1] = { n1 = n1, n2 = n2, x = opt and opt.roadLateralXnorm }
  return pos, dir
end }
M.onUpdate(0.1)
for _ = 1, 20 do gameplay_traffic_trafficUtils.finalizeSpawnPoint(P(2500, 0), nil, 'm1', 'm2', { legalDirection = true }) end
local allOuter = #spawnOpts == 20
for _, o in ipairs(spawnOpts) do if not (o.x and math.abs(o.x - 0.5) < 1e-9) then allOuter = false end end
check('respawn on two lanes one way, all normal drivers: the right lane', allOuter, spawnOpts[1] and spawnOpts[1].x)
-- a car already on that spot in the right lane: the left lane; both taken: the game's own pick
map.objects[72] = { pos = { x = 2504, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }
spawnOpts = {}
gameplay_traffic_trafficUtils.finalizeSpawnPoint(P(2500, 0), nil, 'm1', 'm2', { legalDirection = true })
check('right lane spot taken: the left lane', spawnOpts[1] and spawnOpts[1].x and math.abs(spawnOpts[1].x + 0.5) < 1e-9,
  spawnOpts[1] and spawnOpts[1].x)
map.objects[73] = { pos = { x = 2497, y = 1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }
spawnOpts = {}
gameplay_traffic_trafficUtils.finalizeSpawnPoint(P(2500, 0), nil, 'm1', 'm2', { legalDirection = true })
check('both taken: the game own pick', spawnOpts[1] and spawnOpts[1].x == nil)
map.objects[72], map.objects[73] = nil, nil
spawnOpts = {}
gameplay_traffic_trafficUtils.finalizeSpawnPoint(P(500, 0), nil, 'b', 'c', { legalDirection = true })
check('a two-way road: the game\'s own pick', spawnOpts[1] and spawnOpts[1].x == nil)
spawnOpts = {}
gameplay_traffic_trafficUtils.finalizeSpawnPoint(P(2500, 0), { x = 1, y = 0, z = 0 }, 'm1', 'm2', {})
check('its own facing given: the game\'s own pick', spawnOpts[1] and spawnOpts[1].x == nil)
st.lanes = false
M.onUpdate(0.1)
spawnOpts = {}
gameplay_traffic_trafficUtils.finalizeSpawnPoint(P(2500, 0), nil, 'm1', 'm2', { legalDirection = true })
check('lanes off: the stock function back', spawnOpts[1] and spawnOpts[1].x == nil)
-- a respawn onto a viaduct whose graph runs 4 m under the deck (the rays: one-sided, as the game's): onto the deck
do
  local surfaces = { 169.33, 165.0, 149.7 }       -- the deck's top, a lower piece inside the bridge, the ground
  local prevEngine = rawget(_G, 'Engine')
  Engine = { castRay = function(a, b)
    if b.z >= a.z then return nil end
    for _, z in ipairs(surfaces) do if z < a.z and z >= b.z then return { obj = {}, pt = { x = a.x, y = a.y, z = z } } end end
  end }
  local z = M._deckLiftAt({ x = 0, y = 0, z = 165.69 })
  check('deck lift (rays): inside the bridge, onto the top', z and math.abs(z - 169.63) < 1e-6, z)
  surfaces = { 167.26, 149.7 }
  z = M._deckLiftAt({ x = 0, y = 0, z = 161.9 })
  check('deck lift (rays): under the deck in the air, onto the top', z and math.abs(z - 167.56) < 1e-6, z)
  surfaces = { 150.0 }
  check('deck lift (rays): an ordinary road: kept', M._deckLiftAt({ x = 0, y = 0, z = 150.3 }) == nil)
  surfaces = { 167.26, 149.7 }
  local p2 = gameplay_traffic_trafficUtils.finalizeSpawnPoint({ x = 2500, y = 0, z = 161.9 }, nil, 'm1', 'm2', { legalDirection = true })
  check('the respawn wrapper puts it on the deck (lanes off too)', p2 and math.abs(p2.z - 167.56) < 1e-6, p2 and p2.z)
  Engine = prevEngine
end
st.lanes = true
M.onUpdate(0.1)
-- a normal car in the left lane moves right
M.reassign()
lanesCar(50, 'm1', 'm2', 2200, 1.75, 25)          -- (y = +1.75: right of the way east is y < 0, so this is the left lane)
cmds[50] = {}
for _ = 1, 5 do M.onUpdate(0.5) end               -- (two looks: the speed seen steady)
local s50 = lastLaneShift(50)
check('normal in the left lane: moves right', s50 and math.abs(s50 - 3.5) < 0.01, s50)
-- a car comes up alongside in the right lane while the move is under way: back to the left lane
map.objects[70] = { pos = { x = 2203, y = -1.75, z = 0 }, vel = { x = 26, y = 0, z = 0 } }
cmds[50] = {}
for _ = 1, 2 do M.onUpdate(0.5) end
local s50b = lastLaneShift(50)
-- (the shift back reckoned from the AI's plan, moved into the right lane: the whole lane back, not the car's 0 m)
check('one alongside in the lane moved into: back', s50b and math.abs(s50b + 3.5) < 0.01 and M.getCars()[50].moving == nil, s50b)
map.objects[70] = nil
-- (the stand-in car does not really move: 4 s on it is still in the left lane, so the move "had no effect")
cmds[50] = {}
for _ = 1, 12 do M.onUpdate(0.5) end
check('a move with no effect: not tried again at once (no weaving)', lastLaneShift(50) == nil)
traffic[50], map.objects[50] = nil, nil
-- the road graph rebuilt part way through a move: the AI planned afresh from where the car is; the rest sent again, once
M.reassign()
lanesCar(77, 'm1', 'm2', 2850, 1.75, 25)
cmds[77] = {}
for _ = 1, 5 do M.onUpdate(0.5) end
check('reload: first the move', lastLaneShift(77) ~= nil, lastLaneShift(77))
M.onUpdate(0.5)
M.onNavgraphReloaded()
cmds[77] = {}
for _ = 1, 2 do M.onUpdate(0.5) end
local s77 = lastLaneShift(77)
check('reload part way through a move: the rest sent again', s77 and math.abs(s77 - 3.5) < 0.01, s77)
cmds[77] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
check('reload: sent again once only', lastLaneShift(77) == nil, lastLaneShift(77))
traffic[77], map.objects[77] = nil, nil
-- ... but not into a lane that has filled since: the move dropped, nothing sent
M.reassign()
lanesCar(78, 'm1', 'm2', 2950, 1.75, 25)
cmds[78] = {}
for _ = 1, 5 do M.onUpdate(0.5) end
check('reload, lane filled: first the move', lastLaneShift(78) ~= nil, lastLaneShift(78))
M.onUpdate(0.5)
map.objects[79] = { pos = { x = 2965, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- now in the right lane
M.onNavgraphReloaded()
cmds[78] = {}
for _ = 1, 2 do M.onUpdate(0.5) end
check('reload, lane filled: not sent again, the move dropped', lastLaneShift(78) == nil and M.getCars()[78].moving == nil,
  lastLaneShift(78))
traffic[78], map.objects[78], map.objects[79] = nil, nil, nil
M.reassign()
lanesCar(55, 'm1', 'm2', 2200, 1.75, 25)
map.objects[65] = { pos = { x = 2215, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- the right lane taken
cmds[55] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
check('right lane taken: stays', lastLaneShift(55) == nil)
traffic[55], map.objects[55], map.objects[65] = nil, nil, nil
-- a reckless car in the right lane, free road: moves left
st.shares = { calm = 0, normal = 0, reckless = 1 }
require('beamngEarth/trafficstyles/styles').KEEP_LEFT_SHARE = 0   -- (none drawn to keep left: the draw is random)
M.reassign()
lanesCar(51, 'm1', 'm2', 2200, -1.75, 25)
cmds[51] = {}
for _ = 1, 6 do M.onUpdate(0.5) end
check('reckless in the right lane, road free: stays right', lastLaneShift(51) == nil, lastLaneShift(51))
-- held by a slow one ahead, but the player coming up fast behind in its lane: no move out (the player pulls out to pass)
map.objects[60] = { pos = { x = 2230, y = -1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
map.objects[71] = { pos = { x = 2160, y = -1.75, z = 0 }, vel = { x = 50, y = 0, z = 0 } }
cmds[51] = {}
for _ = 1, 8 do M.onUpdate(0.5) end
check('held, one coming up fast behind in its lane: no pass move', lastLaneShift(51) == nil, lastLaneShift(51))
map.objects[71] = nil
M.getCars()[51].laneCd = 0
cmds[51] = {}
for _ = 1, 8 do M.onUpdate(0.5) end
local s51 = lastLaneShift(51)
check('held, nobody behind: passes on the left', s51 and math.abs(s51 + 3.5) < 0.01, s51)
map.objects[60] = nil
M.getCars()[51].laneCd, M.getCars()[51].keepNext, M.getCars()[51].keepCheck = 0, 1e9, nil
M.getCars()[51].moving = nil
-- held in the left lane by a slow car: goes round it on the right
traffic[51].pos = { x = 2400, y = 1.75, z = 0 }
traffic[51].tracking.pos = traffic[51].pos
map.objects[51].pos = traffic[51].pos
map.objects[60] = { pos = { x = 2430, y = 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
cmds[51] = {}
for _ = 1, 16 do M.onUpdate(0.5) end
local s51b = lastLaneShift(51)
check('reckless held in the left lane, the right one free, straight road: goes round on the right', s51b
  and math.abs(s51b - 3.5) < 0.01, s51b)
check('lane moves spread over 4 s of driving, at least 60 m', (function()
  for _, cmd in ipairs(cmds[50] or {}) do
    local d = cmd:match('ai%.laneChange%(nil, ([%d%.]+),')
    if d and tonumber(d) < 60 then return false end
  end
  return true
end)())
-- held in the right lane by a slow car, one 15 m behind in the left lane going slower than it: a reckless one cuts in
traffic[51], map.objects[51], map.objects[60] = nil, nil, nil
M.reassign()
lanesCar(53, 'm1', 'm2', 2600, -1.75, 25)
map.objects[66] = { pos = { x = 2630, y = -1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }   -- slow one ahead
map.objects[67] = { pos = { x = 2585, y = 1.75, z = 0 }, vel = { x = 22, y = 0, z = 0 } }    -- 15 m behind on the left
cmds[53] = {}
for _ = 1, 16 do M.onUpdate(0.5) end
local s53 = lastLaneShift(53)
check('reckless held, a slower one 15 m back in the next lane: cuts in front of it', s53 and math.abs(s53 + 3.5) < 0.01, s53)
traffic[53], map.objects[53], map.objects[66], map.objects[67] = nil, nil, nil, nil
-- a slow car 90 m ahead, coming up on it at 10 m/s: a reckless one passes from there, long before it has to brake
do
  local function far(id, gap, right)
    M.reassign()
    lanesCar(id, 'm1', 'm2', 2300, -1.75, 25)
    map.objects[66] = { pos = { x = 2300 + gap, y = -1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
    map.objects[67] = right and { pos = { x = 2300 + right, y = 1.75, z = 0 }, vel = { x = 16, y = 0, z = 0 } } or nil
    cmds[id] = {}
    for _ = 1, 10 do M.onUpdate(0.5) end
    local s = lastLaneShift(id)
    traffic[id], map.objects[id], map.objects[66], map.objects[67] = nil, nil, nil, nil
    return s
  end
  local a = far(153, 90)
  check('reckless, a slow one 90 m ahead: passes early', a and math.abs(a + 3.5) < 0.01, a)
  check('... not 125 m ahead (12 s off yet)', far(154, 125) == nil)
  check('... nor into a lane with another slow one in it', far(155, 90, 85) == nil)
  st.shares = { calm = 0, normal = 1, reckless = 0 }
  check('... and a normal driver does not', far(156, 90) == nil)
  st.shares = { calm = 0, normal = 0, reckless = 1 }
end
-- a lane not clear: no move
M.reassign()
lanesCar(52, 'm1', 'm2', 2800, 1.75, 25)
map.objects[64] = { pos = { x = 2830, y = 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }    -- slow one ahead
map.objects[61] = { pos = { x = 2810, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- alongside in the right lane
cmds[52] = {}
for _ = 1, 8 do M.onUpdate(0.5) end
check('held, but the other lane taken: stays', lastLaneShift(52) == nil)
traffic[52], map.objects[52], map.objects[61], map.objects[64] = nil, nil, nil, nil

-- moved right, got there, went back left by itself soon after: left alone (no to and fro), longer each time
st.shares = { calm = 0, normal = 1, reckless = 0 }
M.reassign()
lanesCar(59, 'm1', 'm2', 2100, 1.75, 25)
cmds[59] = {}
for _ = 1, 5 do M.onUpdate(0.5) end                -- (a normal driver signals a look first)
check('to and fro: first moved right', lastLaneShift(59) ~= nil)
traffic[59].pos = { x = 2130, y = -1.75, z = 0 }    -- (it got to the right lane)
traffic[59].tracking.pos, map.objects[59].pos = traffic[59].pos, traffic[59].pos
for _ = 1, 10 do M.onUpdate(0.5) end
traffic[59].pos = { x = 2300, y = 1.75, z = 0 }     -- (and went back left by itself)
traffic[59].tracking.pos, map.objects[59].pos = traffic[59].pos, traffic[59].pos
cmds[59] = {}
for _ = 1, 40 do M.onUpdate(0.5) end               -- 20 s
check('to and fro: gone back, not moved again for a while', lastLaneShift(59) == nil and M.getCars()[59].reverts == 1,
  M.getCars()[59].reverts)
traffic[59], map.objects[59] = nil, nil

-- half way over at the look after a move: one more shift to the nearer lane's centre, then settled
M.reassign()
lanesCar(74, 'm1', 'm2', 2100, 1.75, 25)
cmds[74] = {}
for _ = 1, 5 do M.onUpdate(0.5) end                -- (a normal driver signals a look first)
check('straddling: first moved right', lastLaneShift(74) ~= nil)
traffic[74].pos = { x = 2140, y = -0.6, z = 0 }     -- (1.15 m short of the right lane's centre: on the line)
traffic[74].tracking.pos, map.objects[74].pos = traffic[74].pos, traffic[74].pos
cmds[74] = {}
for _ = 1, 9 do M.onUpdate(0.5) end
local s74 = lastLaneShift(74)
check('straddling: shifted on to the right lane\'s centre', s74 and math.abs(s74 - 1.15) < 0.01, s74)
traffic[74].pos = { x = 2180, y = -1.75, z = 0 }
traffic[74].tracking.pos, map.objects[74].pos = traffic[74].pos, traffic[74].pos
for _ = 1, 9 do M.onUpdate(0.5) end
check('straddling: settled after the one fix', M.getCars()[74].keepCheck == nil and M.getCars()[74].keepOk ~= nil)
traffic[74], map.objects[74] = nil, nil

-- a move with no effect, again and again: the wait doubles, after 3 a long rest (no tug every 15 s)
M.reassign()
lanesCar(75, 'm1', 'm2', 2100, 1.75, 25)
local tries75 = 0
for _ = 1, 160 do                                  -- 80 s, the stand-in car never moving
  cmds[75] = {}
  M.onUpdate(0.5)
  if lastLaneShift(75) then tries75 = tries75 + 1 end
end
check('no effect again and again: 3 tries in 80 s, not 6', tries75 == 3, tries75)
check('no effect 3 times: left alone 4 min', M.getCars()[75].keepNext - M.getClock() > 150,
  M.getCars()[75].keepNext - M.getClock())
traffic[75], map.objects[75] = nil, nil

-- a normal driver behind a slow lorry on two lanes passes it (BeamNG.Earth's own overtaking is off with this mod)
st.shares = { calm = 0, normal = 1, reckless = 0 }
M.reassign()
lanesCar(76, 'm1', 'm2', 2300, -1.75, 25)
map.objects[77] = { pos = { x = 2330, y = -1.75, z = 0 }, vel = { x = 18, y = 0, z = 0 } }
cmds[76] = {}
for _ = 1, 6 do M.onUpdate(0.5) end
check('normal behind a slow lorry: not at once', lastLaneShift(76) == nil, lastLaneShift(76))
for _ = 1, 8 do M.onUpdate(0.5) end
local s76 = lastLaneShift(76)
check('normal behind a slow lorry: passes on the left after a while', s76 and math.abs(s76 + 3.5) < 0.01, s76)
traffic[76], map.objects[76], map.objects[77] = nil, nil, nil
-- one only a little slower: no pass for a normal driver
M.reassign()
lanesCar(78, 'm1', 'm2', 2300, -1.75, 30)
map.objects[79] = { pos = { x = 2330, y = -1.75, z = 0 }, vel = { x = 30.5, y = 0, z = 0 } }
cmds[78] = {}
for _ = 1, 16 do M.onUpdate(0.5) end
check('normal behind one a little slower than it wants: stays', lastLaneShift(78) == nil, lastLaneShift(78))
traffic[78], map.objects[78], map.objects[79] = nil, nil, nil

-- BeamNG.Earth's overtaking off while this mod keeps the lanes, back when not
local ovt = { enabled = true }
package.loaded['beamngEarth/overtake'] = ovt
for _ = 1, 3 do M.onUpdate(0.5) end
check('earth overtaking off with the lanes on', ovt.enabled == false)
st.lanes = false
for _ = 1, 3 do M.onUpdate(0.5) end
check('lanes off: earth overtaking back on', ovt.enabled == true)
st.lanes = true
for _ = 1, 3 do M.onUpdate(0.5) end

-- paused: the clock stands, nothing sent
local c0 = M.getClock()
cmds = {}
for _ = 1, 10 do M.onUpdate(0.5, 0) end
check('paused (physics standing): the clock stands', M.getClock() == c0, M.getClock() - c0)
check('paused: nothing sent', next(cmds) == nil)
simTimeAuthority = { getPause = function() return true end }
for _ = 1, 4 do M.onUpdate(0.5) end
check('paused (the game\'s pause): the clock stands', M.getClock() == c0)
simTimeAuthority = nil
M.onUpdate(0.5)
check('going again: the clock runs', M.getClock() > c0)

-- no lane moves in a bend: a road turning 30 degrees 100 m on
nodes.k1 = { pos = P(5000, 0), radius = 3.5, links = {} }
nodes.k2 = { pos = P(5100, 0), radius = 3.5, links = {} }
nodes.k3 = { pos = P(5300, 115), radius = 3.5, links = {} }
link('k1', 'k2', { speedLimit = 30, posted = 110 / 3.6, lanes = '++', inNode = 'k1', outNode = 'k2', oneWay = true })
link('k2', 'k3', { speedLimit = 30, posted = 110 / 3.6, lanes = '++', inNode = 'k2', outNode = 'k3', oneWay = true })
st.shares = { calm = 0, normal = 1, reckless = 0 }
M.reassign()
lanesCar(58, 'k1', 'k2', 5010, 1.75, 25)
cmds[58] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
check('a bend ahead: no lane move', lastLaneShift(58) == nil)
traffic[58], map.objects[58] = nil, nil

-- side by side at the same speed: the one in the right lane eases off, the one in the left speeds up
st.shares = { calm = 0, normal = 1, reckless = 0 }
M.reassign()
lanesCar(56, 'm1', 'm2', 2500, -1.75, 25)          -- (right lane, alongside one in the left lane)
map.objects[66] = { pos = { x = 2503, y = 1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }
cmds[56] = {}
for _ = 1, 12 do M.onUpdate(0.5) end
local c56 = M.getCars()[56]
check('abreast in the right lane: eases off', c56.abreastAdj and c56.abreastAdj < 0, c56.abreastAdj)
local s56 = speedOf(last(56))
check('abreast: the cap sent lower than its own', s56 and s56 < S.cap(c56.d, 110 / 3.6) - 1, s56)
traffic[56], map.objects[56] = nil, nil
M.reassign()
lanesCar(57, 'm1', 'm2', 2500, 1.75, 25)           -- (left lane, the other in the right one)
map.objects[66] = { pos = { x = 2503, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }
for _ = 1, 12 do M.onUpdate(0.5) end
local c57 = M.getCars()[57]
check('abreast in the left lane: speeds up', c57.abreastAdj and c57.abreastAdj > 0, c57.abreastAdj)
traffic[57], map.objects[57], map.objects[66] = nil, nil, nil
-- a reckless one in the outer lane, abreast: eased off from its speed when it began, once (not ever lower)
st.shares = { calm = 0, normal = 0, reckless = 1 }
M.reassign()
lanesCar(47, 'm1', 'm2', 2500, -1.75, 25)
map.objects[66] = { pos = { x = 2503, y = 1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }
for _ = 1, 12 do M.onUpdate(0.5) end
local c47 = M.getCars()[47]
local cap47 = c47.cap
check('reckless abreast in the outer lane: eased off 7 km/h', cap47 and math.abs(cap47 - (25 - 7 / 3.6)) < 0.05, cap47)
traffic[47].speed = 20                             -- (it slowed)
for _ = 1, 4 do M.onUpdate(0.5) end
check('...and not lower as it slows (it slid to 22 km/h)', c47.cap and math.abs(c47.cap - cap47) < 0.05, c47.cap)
traffic[47], map.objects[47], map.objects[66] = nil, nil, nil
st.shares = { calm = 0, normal = 1, reckless = 0 }

-- one lane each way: a reckless car held by a slow one passes on the oncoming lane, back in once past it
st.shares = { calm = 0, normal = 0, reckless = 1 }
M.reassign()
lanesCar(53, 'w1', 'w2', 200, 5000 - 1.75, 22)    -- (its lane: right of the way east, y < 5000)
map.objects[62] = { pos = { x = 225, y = 5000 - 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
cmds[53] = {}
for _ = 1, 8 do M.onUpdate(0.5) end
check('pass started: plan reset, then in-lane off and no speed cap (the reset turns both back on)',
  sentCmd(53, 'ai%.reset%(%) ai%.driveInLane%("off"%) ai%.setSpeedMode%("off"%)'), cmds[53] and cmds[53][1])
local s53 = lastLaneShift(53)
check('pass: moved to the oncoming lane', s53 and math.abs(s53 + 3.5) < 0.01, s53)
check('pass: the label says so', M.getCars()[53].pass ~= nil)
check('pass: left signal on, after the reset (the reset turns signals off)', cmdAt(53, 'electrics.set_left_signal(true)') ~= nil
  and cmdAt(53, 'electrics.set_left_signal(true)') > cmdAt(53, 'ai.reset() ai.driveInLane("off")'))
cmds[53] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
local nOff = 0
for _, cmd in ipairs(cmds[53] or {}) do if cmd:find('setSpeedMode%("off"%)') then nOff = nOff + 1 end end
check('pass: its speed mode ("off") sent again every tick (the reset puts "legal" back)', nOff >= 2, nOff)
-- past it: back in
traffic[53].pos = { x = 260, y = 5000 + 1.75, z = 0 }
traffic[53].tracking.pos, map.objects[53].pos = traffic[53].pos, traffic[53].pos
cmds[53] = {}
for _ = 1, 2 do M.onUpdate(0.5) end
local back53 = lastLaneShift(53)
check('past it: back to its lane over 4 s of driving, no reset yet', M.getCars()[53].pass and M.getCars()[53].pass.stage == 'back'
  and back53 and math.abs(back53 - 3.5) < 0.01 and not sentCmd(53, 'ai%.reset%(%)'), back53)
check('past it: right signal on for the way back', cmdAt(53, 'electrics.set_right_signal(true)') ~= nil)
check('the move back spread over 60 m at least', (function()
  for _, cmd in ipairs(cmds[53] or {}) do
    local d = cmd:match('ai%.laneChange%(nil, ([%d%.]+),')
    if d and tonumber(d) >= 60 then return true end
  end
  return false
end)())
traffic[53].pos = { x = 300, y = 5000 - 1.75, z = 0 }
traffic[53].tracking.pos, map.objects[53].pos = traffic[53].pos, traffic[53].pos
for _ = 1, 12 do M.onUpdate(0.5) end
check('back in its lane: its lane on again, plan reset', sentCmd(53, 'ai%.driveInLane%("on"%) ai%.reset%(%)') and M.getCars()[53].pass == nil)
traffic[53], map.objects[53] = nil, nil
-- a queue of two 22 m apart: the pass is of both; kept out on the oncoming lane; no headway in 5 s: given up, a long rest
map.objects[62] = nil
M.reassign()
lanesCar(67, 'w1', 'w2', 1000, 5000 - 1.75, 22)
map.objects[68] = { pos = { x = 1020, y = 5000 - 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
map.objects[69] = { pos = { x = 1042, y = 5000 - 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
cmds[67] = {}
for _ = 1, 8 do M.onUpdate(0.5) end
local p67 = M.getCars()[67].pass
check('queue: the pass is of its last car', p67 and p67.lead == 69 and p67.first == 68, p67 and p67.lead)
-- (the stand-in car does not move: still in its own lane, the move is sent again, then the pass given up as stuck)
cmds[67] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
local n67 = 0
for _, cmd in ipairs(cmds[67]) do if cmd:find('ai%.laneChange') then n67 = n67 + 1 end end
check('pass: off the oncoming lane, the move sent again', n67 >= 2, n67)
for _ = 1, 30 do M.onUpdate(0.5) end              -- (stuck after STUCK_S, the car passed let by (YIELD_MAX_S), back in over ~4 s)
local c67 = M.getCars()[67]
check('no headway: pass given up', c67.pass == nil and sentCmd(67, 'ai%.driveInLane%("on"%)'))
check('given up as stuck: no new try for a long while', c67.laneCd and c67.laneCd - M.getClock() > 15,
  c67.laneCd and (c67.laneCd - M.getClock()))
traffic[67], map.objects[67], map.objects[68], map.objects[69] = nil, nil, nil, nil
-- an oncoming car coming into reach while it signals (stage setup): checked again on the tick it pulls out, no move
M.reassign()
lanesCar(158, 'w1', 'w2', 600, 5000 - 1.75, 22)
map.objects[62] = { pos = { x = 625, y = 5000 - 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
cmds[158] = {}
local inSetup = false
for _ = 1, 16 do
  M.onUpdate(0.5)
  local p158 = M.getCars()[158] and M.getCars()[158].pass
  if p158 and p158.stage == 'setup' then inSetup = true break end
end
check('signalling: the pass set up, not out yet', inSetup and not sentCmd(158, 'ai%.laneChange'))
map.objects[63] = { pos = { x = 760, y = 5000 + 1.75, z = 0 }, vel = { x = -25, y = 0, z = 0 } }
cmds[158] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
check('oncoming during the signal: no lane change sent', not sentCmd(158, 'ai%.laneChange'), cmds[158] and table.concat(cmds[158], ' | '))
check('oncoming during the signal: the pass dropped, its own lane on again', M.getCars()[158].pass == nil
  and sentCmd(158, 'ai%.driveInLane%("on"%) ai%.reset%(%)'))
traffic[158], map.objects[158], map.objects[62], map.objects[63] = nil, nil, nil, nil
-- an oncoming car in the way: no pass
traffic[53], map.objects[53] = nil, nil
M.reassign()
lanesCar(54, 'w1', 'w2', 600, 5000 - 1.75, 22)
map.objects[62] = { pos = { x = 625, y = 5000 - 1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
map.objects[63] = { pos = { x = 900, y = 5000 + 1.75, z = 0 }, vel = { x = -25, y = 0, z = 0 } }
cmds[54] = {}
for _ = 1, 8 do M.onUpdate(0.5) end
check('oncoming car within reach: no pass', not sentCmd(54, 'driveInLane%("off"%)'))
-- a pass under way meets an oncoming car: back in, and behind the slow one
map.objects[63] = nil
for _ = 1, 8 do M.onUpdate(0.5) end
check('clear again: pass started', M.getCars()[54].pass ~= nil)
map.objects[63] = { pos = { x = 700, y = 5000 + 1.75, z = 0 }, vel = { x = -25, y = 0, z = 0 } }
cmds[54] = {}
for _ = 1, 3 do M.onUpdate(0.5) end
check('oncoming appears: pass aborted', M.getCars()[54].pass == nil and sentCmd(54, 'driveInLane%("on"%)'))
check('aborted: falls back behind the slow car', M.getCars()[54].abortCap and M.getCars()[54].abortCap < 15)
-- the car's role changes mid-pass: not left with in-lane off
map.objects[63] = nil
M.getCars()[54].abortUntil, M.getCars()[54].laneCd = 0, 0
for _ = 1, 30 do
  M.onUpdate(0.5)
  if M.getCars()[54] and M.getCars()[54].pass and M.getCars()[54].pass.stage == 'out' then break end
end
if M.getCars()[54] and M.getCars()[54].pass then
  cmds[54] = {}
  traffic[54].role.actionName = 'flee'
  M.onUpdate(0.6)
  check('role change mid-pass: in-lane on again', sentCmd(54, 'driveInLane%("on"%)'))
  traffic[54].role.actionName = 'none'
else
  check('role change mid-pass: (a new pass started first)', false, 'no pass to test')
end
traffic[54], map.objects[54], map.objects[62] = nil, nil, nil
camFwd = { x = 1, y = 0, z = 0 }

-- BeamNG.Earth's navgraph tuned while on, its own values back when off
local ng = { HALO_M = 0, FAST_HALO_M = 0, RESPAWN_M = { 60, 300 }, AHEAD_M = { 100, 200 }, ONCOMING_M = { 230, 170, 290 },
  LAUNCH_SHARE = 0.9 }
local ngOwnRespawn = ng.RESPAWN_M
ng.reloads = 0
ng.onReloaded = function() ng.reloads = ng.reloads + 1 end
local ngOwnCompact = function() return 1, 'ids' end
ng.compactShortEdges = ngOwnCompact
package.loaded['beamngEarth/navgraph'] = ng
M.onUpdate(0.6)
-- Earth's seam pass followed by ours (seams.lua), Earth told to apply its graph again
do
  check('seams: Earth\'s seam pass wrapped, its graph applied again', ng.compactShortEdges ~= ngOwnCompact and ng.reloads == 1)
  local function N(x) return { pos = { x = x, y = 0, z = 0 }, radius = 5, links = {} } end
  local nodes = { J = N(0), K = N(-20), L = N(-20), B = N(0.07), Q = N(50) }
  local function link(a, b) local e = { inNode = a, outNode = b, inPos = nodes[a].pos, outPos = nodes[b].pos } nodes[a].links[b], nodes[b].links[a] = e, e end
  link('K', 'J') link('L', 'J') link('J', 'B') link('B', 'Q')
  local r1, r2 = ng.compactShortEdges(nodes, {})
  check('seams: Earth\'s count plus ours, its second result kept', r1 == 2 and r2 == 'ids' and nodes.B == nil, r1)
  M.onUpdate(0.6)
  check('seams: not wrapped twice', ng.reloads == 1)
end
check('earth tuning: halo and respawn distances set', ng.HALO_M == 300 and ng.FAST_HALO_M == 650 and ng.RESPAWN_M[1] == 120
  and ng.AHEAD_M[1] == 180 and ng.ONCOMING_M[1] == 320 and ng.LAUNCH_SHARE == 1.0)
st.earthTuning = false
M.onUpdate(0.6)
check('earth tuning off: Earth\'s own values back', ng.HALO_M == 0 and ng.FAST_HALO_M == 0 and ng.RESPAWN_M == ngOwnRespawn
  and ng.AHEAD_M[1] == 100)
st.earthTuning = true
M.onUpdate(0.6)
check('earth tuning: a field Earth lacks is not added', ng.NOT_THERE == nil and ng.HALO_M == 300)
do
  local prevObj = getObjectByID
  getObjectByID = function(id)
    local o = prevObj(id)
    if id == 99 then o.getVelocity = function() return { x = 66, y = 0, z = 0 } end end
    return o
  end
  M.onUpdate(0.6)
  check('earth tuning: the player at 236 km/h, cars put back 287-451 m ahead', ng.AHEAD_M[1] == 287 and ng.AHEAD_M[2] == 451,
    ng.AHEAD_M[1])
  getObjectByID = prevObj
  M.onUpdate(0.6)
  check('... back to 180-300 m at traffic speed', ng.AHEAD_M[1] == 180 and ng.AHEAD_M[2] == 300)
end

-- switched off: back to legal, earth's speeding back on
traffic[1].role.name = 'standard'
M.onUpdate(0.6)
-- mod cars in the traffic: off by default; on: one spawned high above, put into the traffic, sent out of sight
local spawned, inserted, removedT, deleted = {}, {}, {}, {}
local trafficState = 'on'
gameplay_traffic.getState = function() return trafficState end
gameplay_traffic.insertTraffic = function(id, ignoreAi, ignorePool) inserted[#inserted + 1] = { id, ignoreAi, ignorePool } end
gameplay_traffic.removeTraffic = function(id) removedT[#removedT + 1] = id end
core_multiSpawn = { spawnGroup = function(group, n, opt) spawned[#spawned + 1] = { group = group, n = n, opt = opt } return 1 end }
function quat(x, y, z, w) return { x = x, y = y, z = z, w = w } end
local objAt = getObjectByID
getObjectByID = function(id)
  local o = objAt(id)
  if id >= 500 and id < 600 then
    if deleted[id] then return nil end
    o.delete = function() deleted[id] = true end
    o.getPosition = function() return P(0, 0) end
  end
  return o
end
core_vehicles.getModelList = function() return { models = {
  audia7 = { key = 'audia7', Type = 'Car', aggregates = { Source = { Mod = true } } },
  LXRGall = { key = 'LXRGall', Type = 'Car', aggregates = { Source = { Mod = true } } },
  etk800 = { key = 'etk800', Type = 'Car', aggregates = { Source = { ['BeamNG - Official'] = true } } },
} } end
check('mod cars: off by default', st.modCars == false and st.modCarsMax == 3)
for _ = 1, 30 do M.onUpdate(0.5) end
check('mod cars off: none spawned', #spawned == 0)
st.modCars, st.modCarsMax = true, 1
for _ = 1, 24 do M.onUpdate(0.5) end
local sp = spawned[1]
check('mod cars on: one spawned after a while', #spawned == 1 and sp.n == 1 and sp.opt.name == 'tdsModCars', #spawned)
check('a mod model, not a stock one', sp and (sp.group[1].model == 'audia7' or sp.group[1].model == 'LXRGall'),
  sp and sp.group[1].model)
check('spawned high above, out of sight', sp and sp.opt.customTransforms[1].pos.z >= 300)
teleported = {}
M.onVehicleGroupSpawned({ 500 }, 1, 'tdsModCars')
check('into the traffic, kept out of the pool', inserted[1] and inserted[1][1] == 500 and inserted[1][2] == false
  and inserted[1][3] == true)
check('sent out of sight like a respawn', teleported[1] == 500)
check('counted as ours', M.getModCars().ids[500] ~= nil)
check('Earth\'s tyre spin stood in for in it (a mod car stopped dead after every respawn)',
  sentCmd(500, 'beamngEarth_spawnMotion = { applyRollingSpeed = function%(%)'))
-- (the stand-in traffic data has no entry 500: give it one to see the pool switch and the fade watch)
traffic[500] = { isAi = true, state = 'queued', respawnCount = 0, speed = 25, pos = P(5000, 9000),
  role = { name = 'standard', state = 'none', actionName = 'none', setAggression = function() end },
  tracking = { pos = P(5000, 9000) } }
M.onVehicleGroupSpawned({ 500 }, 1, 'tdsModCars')
check('kept out of the traffic\'s pool swaps', traffic[500].enableAutoPooling == false)
teleported = {}
local alphaSet
local objAt2 = getObjectByID
getObjectByID = function(id)
  local o = objAt2(id)
  if id == 500 then o.setMeshAlpha = function(_, a) alphaSet = a end end
  return o
end
for _ = 1, 3 do M.onUpdate(1) end
check('faded out and still here: sent elsewhere', teleported[1] == 500, teleported[1])
for _ = 1, 3 do M.onUpdate(1) end
check('still not gone: made visible again', traffic[500].state == 'active' and traffic[500].alpha == 1 and alphaSet == 1,
  tostring(traffic[500].state) .. ' ' .. tostring(alphaSet))
getObjectByID = objAt2
traffic[500] = nil
for _ = 1, 60 do M.onUpdate(0.5) end
check('at most as many as set', #spawned == 1, #spawned)
M.onVehicleGroupSpawned({ 501 }, 2, 'someoneElse')
check('another group\'s cars: not ours', M.getModCars().ids[501] == nil)
st.modCars = false
M.onUpdate(1.1)
check('switched off: taken out of the traffic and deleted', removedT[1] == 500 and deleted[500] == true
  and next(M.getModCars().ids) == nil)
-- one too many for the adaptive amount: put to rest, woken when there is room again
do
  local ng0, obj0 = package.loaded['beamngEarth/navgraph'], getObjectByID
  local status, active = { enabled = true, base = 10, applied = 10 }, {}
  package.loaded['beamngEarth/navgraph'] = setmetatable({ trafficStatus = function() return status end }, { __index = ng0 })
  getObjectByID = function(id)
    local o = obj0(id)
    if o then o.setActive = function(_, a) active[id] = a end o.setPosRot = function() end end
    return o
  end
  st.modCars = true
  local n0 = #spawned
  for _ = 1, 30 do M.onUpdate(0.5) end
  M.onVehicleGroupSpawned({ 503 }, 3, 'tdsModCars')
  camPos, camFwd = P(9000, 9000), { x = 1, y = 0, z = 0 }
  for _ = 1, 6 do M.onUpdate(1) end
  status.applied = 0
  for _ = 1, 3 do M.onUpdate(1) end
  local mc = M.getModCars()
  check('fewer for now: at rest, not deleted', mc.ids[503] == nil and mc.rest and mc.rest[503] and active[503] == 0 and not deleted[503])
  status.applied = 10
  for _ = 1, 3 do M.onUpdate(1) end
  check('... room again: woken, none loaded anew', mc.ids[503] and not mc.rest[503] and active[503] == 1 and #spawned == n0 + 1, #spawned - n0)
  status.applied = 0
  for _ = 1, 6 do M.onUpdate(1) end
  st.modCars = false
  M.onUpdate(1.1)
  check('... switched off while at rest: deleted', deleted[503] == true)
  package.loaded['beamngEarth/navgraph'], getObjectByID = ng0, obj0
  camPos, camFwd = P(0, 0), { x = 1, y = 0, z = 0 }
end
st.modCars = true
for _ = 1, 30 do M.onUpdate(0.5) end
M.onVehicleGroupSpawned({ 502 }, 3, 'tdsModCars')
check('again on: a new one', M.getModCars().ids[502] ~= nil)
trafficState = 'off'
M.onTrafficStopped()
check('traffic stopped: ours deleted', deleted[502] == true and next(M.getModCars().ids) == nil)
st.modCars, trafficState = false, 'on'
-- hwTraffic's semis: only with its files there, on a road for one, none in BeamMP with shared traffic
do
  local fs0, mpc0, road0, map0 = rawget(_G, 'FS'), rawget(_G, 'MPCoreNetwork'), map.findClosestRoad, map.getMap
  local files = {}
  FS = { fileExists = function(_, p) return files[p] == true end, findFiles = function() return {} end }
  local limit = 13.9
  local nodesS = { sa = { pos = P(0, 0), radius = 4, links = {} }, sb = { pos = P(100, 0), radius = 4, links = {} } }
  nodesS.sa.links.sb = { inNode = 'sa', outNode = 'sb', lanes = '-+', speedLimit = limit }
  map.findClosestRoad = function() return 'sa', 'sb' end
  map.getMap = function() return { nodes = nodesS } end
  local n0 = #spawned
  local function run(s) for _ = 1, s * 2 do M.onUpdate(0.5) end end
  check('semis: on by default, two at most', st.hwSemis == true and st.hwSemisMax == 2)
  run(40)
  check('semis: none without hwTraffic', #spawned == n0)
  files['/vehicles/us_semi/hwt_articulated.pc'] = true
  run(60)
  check('semis: none while the player is in a side street', #spawned == n0, #spawned - n0)
  nodesS.sa.links.sb.speedLimit = 27.8
  run(20)
  local sp = spawned[n0 + 1]
  check('semis: one on a fast road, hwTraffic\'s own configuration', #spawned == n0 + 1 and sp.group[1].model == 'us_semi'
    and sp.group[1].config == 'hwt_articulated', #spawned - n0)
  M.onVehicleGroupSpawned({ 510 }, 1, 'tdsModCars')
  check('semis: counted as one, with its own push', M.getModCars().ids[510] and M.getModCars().ids[510].semi == true
    and sentCmd(510, 'dt = 1.5'))
  run(25)
  M.onVehicleGroupSpawned({ 511 }, 1, 'tdsModCars')
  run(60)
  check('semis: two at most', #spawned == n0 + 2, #spawned - n0)
  MPCoreNetwork = { isMPSession = function() return true end }
  check('semis: none wanted in BeamMP with shared traffic', M._semiWant() == 0)
  MPCoreNetwork = mpc0
  st.hwSemis = false
  M.onUpdate(1.1)
  check('semis: switched off, gone', next(M.getModCars().ids) == nil and deleted[510] and deleted[511])
  -- the road frame: a semi ahead is there down to its tail; round a semi itself, what is behind counts from its tail
  local g0 = getObjectByID
  getObjectByID = function(id)
    return { getJBeamFilename = function() return id >= 520 and id < 530 and 'us_semi' or 'etk800' end,
      getInitialLength = function() return id >= 520 and id < 530 and 21 or 4.6 end }
  end
  M._tails = {}
  local f = { dx = 1, dy = 0, rx = 0, ry = -1, lat = 0, r = 3.6, w = 3.6, n = 2, idx = 1 }
  local function ob(x, y) return { pos = P(x, y), vel = { x = 25, y = 0, z = 0 }, dirVec = { x = 1, y = 0, z = 0 } } end
  local o = M._othersIn(f, 1, P(0, 0), { [520] = ob(30, 0) })
  local near, far = 1e9, -1e9
  for _, q in ipairs(o) do near, far = math.min(near, q.ahead), math.max(far, q.ahead) end
  check('a semi 30 m ahead: its tail 11.5 m ahead', math.abs(near - 11.5) < 0.01 and far == 30, near .. ' ' .. far)
  o = M._othersIn(f, 1, P(0, 0), { [2] = ob(30, 0) })
  check('a car: one point', #o == 1 and o[1].ahead == 30)
  o = M._othersIn(f, 520, P(0, 0), { [2] = ob(-10, 0), [3] = ob(-30, 0) })
  table.sort(o, function(a, b) return a.id < b.id end)
  check('round a semi: beside its box is beside it, behind counts from its tail', o[1].ahead > -0.2 and math.abs(o[2].ahead + 11.5) < 0.01)
  getObjectByID, M._tails = g0, {}
  FS, map.findClosestRoad, map.getMap = fs0, road0, map0
end
for _ = 1, 6 do M.onUpdate(0.5) end               -- (the traffic's cars taken up again for the unload below)

-- invisible obstacles: a wall across the road at x 270 that the static ray hits, no tree drawn there
do
  local prevObj, prevRay = getObjectByID, castRayStatic
  local wall, reloadsN, asked = true, 0, nil
  local tiles = { t1 = { cx = 256, cy = 0, half = 128, made = { { getPosition = function() return P(300, 50) end } },
    madeShape = { 'art/trees/./beech_a' }, solid = { true } } }
  package.loaded['beamngEarth/trees'] = { debugTiles = function() return tiles end }
  package.loaded['beamngEarth/roads'] = { requestCollision = function(b) asked = b end, reloads = function() return reloadsN end }
  castRayStatic = function(o, d, len)
    if d.z == -1 then return o.z end                                -- (the ground at z 0)
    if wall and d.x > 0.5 and o.x < 270 and o.x + d.x * len >= 270 then return (270 - o.x) / d.x end
    return len + 1
  end
  getObjectByID = function(id)
    local o = prevObj(id)
    o.getDirectionVector = function() return { x = 1, y = 0, z = 0 } end
    o.getVelocity = function() return { x = 0, y = 0, z = 0 } end
    return o
  end
  st.obstacles, st.shares = true, { calm = 0, normal = 1, reckless = 0 }
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }          -- (the camera looking away: the car not seen)
  M.reassign()
  car(80, 'b', 'c', 250, 25)
  teleported = {}
  for _ = 1, 4 do M.onUpdate(0.5) end
  local function has(list, x) for _, v in ipairs(list) do if v == x then return true end end return false end
  check('invisible obstacle ahead, car not seen: put elsewhere', has(teleported, 80), #teleported)
  check('invisible obstacle: a collision rebuild asked for round it', asked and asked[1] < 270 and asked[4] > 270)
  check('invisible obstacle: watched for the next rebuild', #M._probes() == 1 and M._probes()[1].kind == 'unseen')
  wall, reloadsN = false, 1
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('after the rebuild: looked at again (gone), no longer watched', #M._probes() == 0)
  -- a tree drawn there: a real one, left alone
  wall, asked, teleported = true, nil, {}
  tiles.t1.made[2] = { getPosition = function() return P(270.4, 0.2) end }
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('a tree drawn there, in its lane: put elsewhere all the same (no rebuild asked)', has(teleported, 80)
    and asked == nil and M._probes()[1] and M._probes()[1].kind == 'tree')
  -- the tree's Forest moved (a rebase's ghost): drawn elsewhere, its collision here
  table.remove(M._probes(), 1)
  teleported = {}
  tiles.t1.ghost = true
  camPos, camFwd = P(240, 0), { x = 1, y = 0, z = 0 }          -- (now the player sees it)
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('a ghost Forest\'s tree, the car seen: held still, not put away', #teleported == 0 and M.getCars()[80].abortCap == 0
    and M.getCars()[80].obstHold ~= nil and M._probes()[1] and M._probes()[1].kind == 'ghostTree')
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('held: still held while seen', #teleported == 0 and M.getCars()[80].obstHold ~= nil)
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }            -- (the player looks away, far off)
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('held, the player looks away: put elsewhere', has(teleported, 80) and M.getCars()[80].obstHold == nil)
  -- held, the obstacle gone: let go
  M.getCars()[80].obstHold = { at = M.getClock(), untilT = M.getClock() + 20, o = { x = 252.4, y = 0, z = 0.75 },
    d = { x = 1, y = 0, z = 0 }, len = 17.6 }
  camPos, camFwd = P(240, 0), { x = 1, y = 0, z = 0 }
  wall, teleported = false, {}
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('held, the obstacle gone: let go', M.getCars()[80].obstHold == nil and #teleported == 0)
  traffic[80] = nil
  -- a box standing in the right lane of the two-lane road (x 2560, y 0.3 .. 3.5), the player looking on
  local box = true
  local rayW = castRayStatic
  castRayStatic = function(o, d, len)
    if box and d.z ~= -1 and d.x > 0.5 and o.x < 2560 and o.x + d.x * len >= 2560 and o.y > 0.3 and o.y < 3.5 then
      return (2560 - o.x) / d.x
    end
    return rayW(o, d, len)
  end
  wall = false
  local objW = getObjectByID
  getObjectByID = function(id)                     -- (the player's car beside it, at x 2470)
    local o = objW(id)
    if id == 99 then o.getPosition = function() return P(2470, 0) end end
    return o
  end
  lanesCar(81, 'm1', 'm2', 2500, 1.75, 15)
  camPos, camFwd = P(2480, 0), { x = 1, y = 0, z = 0 }
  teleported, cmds[81] = {}, {}
  for _ = 1, 3 do M.onUpdate(0.5) end
  check('a box in its lane, the left lane free: moves over instead of stopping', lastLaneShift(81) == 3.5
    and M.getCars()[81].obstHold == nil and #teleported == 0, tostring(lastLaneShift(81)))
  check('moved round it: no keep move back for a while', (M.getCars()[81].keepNext or 0) > M.getClock() + 4
    and M.getCars()[81].moving and M.getCars()[81].moving.dodge == true)
  -- a second car into the same box (known by then), the left lane taken: brakes to stop short of it
  lanesCar(82, 'm1', 'm2', 2505, 1.75, 15)
  lanesCar(83, 'm1', 'm2', 2507, -1.75, 15)
  cmds[82] = {}
  for _ = 1, 3 do M.onUpdate(0.5) end
  local c82 = M.getCars()[82]
  check('the box known, the left lane taken: held short of it, not moved', c82.obstHold ~= nil and lastLaneShift(82) == nil
    and c82.abortCap and c82.abortCap < 15 and #teleported == 0, tostring(c82.abortCap))
  -- the player's camera turned away: put elsewhere
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('stopped short of the box, the player looks away: put elsewhere', has(teleported, 82) and M.getCars()[82].obstHold == nil)
  -- a pit across the road at x 2540 .. 2560 (the ground 4 m down), the player looking on: stopped short of it
  for _, i in ipairs({ 81, 82, 83 }) do traffic[i], map.objects[i] = nil, nil end
  box = false
  local pitOn = true
  castRayStatic = function(o, d, len)
    if d.z == -1 and pitOn and o.x >= 2540 and o.x <= 2560 then return o.z + 4 end
    return rayW(o, d, len)
  end
  lanesCar(84, 'm1', 'm2', 2505, 1.75, 15)
  camPos, camFwd = P(2480, 0), { x = 1, y = 0, z = 0 }
  teleported, cmds[84] = {}, {}
  for _ = 1, 3 do M.onUpdate(0.5) end
  local c84 = M.getCars()[84]
  check('a pit ahead in its way, seen: stopping short of it (never driven round)', c84.obstHold ~= nil and c84.obstHold.pit
    and c84.abortCap and c84.abortCap < 15 and lastLaneShift(84) == nil and #teleported == 0, tostring(c84.abortCap))
  local pp = M._probes()[#M._probes()]
  check('a pit: watched for the next rebuild', pp and pp.kind == 'pit')
  pitOn = false
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('the pit filled in: let go', M.getCars()[84].obstHold == nil and #teleported == 0)
  pitOn = true
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('a pit ahead, not seen: put elsewhere', has(teleported, 84))
  -- stopping for a thing far off, one nearer in its way: it stops for that one
  pitOn = false
  local wallN = true
  castRayStatic = function(o, d, len)
    if wallN and d.z ~= -1 and d.x > 0.5 and o.x < 2530 and o.x + d.x * len >= 2530 then return (2530 - o.x) / d.x end
    return rayW(o, d, len)
  end
  camPos, camFwd = P(2480, 0), { x = 1, y = 0, z = 0 }
  M.getCars()[84].obstHold = { at = M.getClock(), untilT = M.getClock() + 20, o = { x = 2507.4, y = 1.75, z = 0.75 },
    d = { x = 1, y = 0, z = 0 }, len = 90, x = 2597.4, y = 1.75 }
  M.onUpdate(0.5)
  local h84 = M.getCars()[84].obstHold
  check('held for one far off, a nearer one in its way: stops short of that', h84 and math.abs((h84.dist or 0) - 22.6) < 0.5
    and M.getCars()[84].abortCap < 5, h84 and h84.len)
  wallN = false
  traffic[84], map.objects[84] = nil, nil
  -- a block at the lane's edge, y yA .. yB at x 2560 .. 2561, the car at y 1.75: the hit 1.3 m across at the car's right
  -- front ray when the car is turned 0.6 degrees to it; it drives past it (2026-12-23)
  local yA, yB, xA, level = 3.05, 4, 2560, nil
  castRayStatic = function(o, d, len)
    if d.z ~= -1 and d.x > 0.5 and o.x < xA and o.x + d.x * len >= xA then
      local t = (xA - o.x) / d.x
      local y = o.y + d.y * t
      if y >= yA and y <= yB then return t end
    end
    return rayW(o, d, len)
  end
  local dirY = 0.0105
  local objB = getObjectByID
  getObjectByID = function(id)
    local o = objB(id)
    if id == 85 then o.getDirectionVector = function() return { x = 1, y = dirY, z = 0 } end end
    return o
  end
  local prevLvl = rawget(_G, 'getCurrentLevelIdentifier')
  getCurrentLevelIdentifier = function() return level end
  local function try(lvl, a, b)
    level, yA, yB = lvl, a, b
    while #M._probes() > 0 do table.remove(M._probes()) end
    traffic[85], map.objects[85] = nil, nil
    for _ = 1, 2 do M.onUpdate(0.5) end
    lanesCar(85, 'm1', 'm2', 2505, 1.75, 15)
    lanesCar(86, 'm1', 'm2', 2507, -1.75, 15)                  -- (the left lane taken: no moving over)
    camPos, camFwd, teleported, asked = P(2480, 0), { x = 1, y = 0, z = 0 }, {}, nil
    for _ = 1, 3 do M.onUpdate(0.5) end
    local c = M.getCars()[85]
    return c and c.obstHold ~= nil, M._probes()[1] and M._probes()[1].kind
  end
  -- (drawn there, as BeamNG.Earth's list has it)
  tiles.t1 = { cx = 2560, cy = 0, half = 128, made = { { getPosition = function() return P(2560, 3.4) end } },
    madeShape = { 'jerseybarrier_3m' }, solid = { true } }
  local held, kind = try('beamng_earth', 3.05, 4)
  check('Earth: a block drawn past its side: driven past, not stopped for', not held and kind == 'tree', tostring(kind))
  held = try('beamng_earth', 2.2, 4)
  check('Earth: the block reaching into its way: stopped for', held)
  tiles.t1.made = {}
  held, kind = try('beamng_earth', 3.05, 4)
  check('Earth: nothing drawn there: an invisible one on the road, stopped for as before', held and kind == 'unseen', tostring(kind))
  held, kind = try('east_coast_usa', 3.05, 4)
  check('another map, the same: drawn, driven past, no rebuild asked for', not held and kind == 'drawn' and asked == nil, tostring(kind))
  held = try('east_coast_usa', 1, 2.5)
  check('another map, a thing standing in its lane: stopped for', held)
  check('off Earth by the level', M._offEarth() == true)
  level = 'beamng_earth'
  check('on Earth by the level; no level known: as on Earth', not M._offEarth() and (function() level = nil return not M._offEarth() end)())
  getCurrentLevelIdentifier = prevLvl
  for _, i in ipairs({ 85, 86 }) do traffic[i], map.objects[i] = nil, nil end
  castRayStatic, box, getObjectByID = rayW, false, objW
  for _, i in ipairs({ 81, 82, 83 }) do traffic[i], map.objects[i] = nil, nil end
  getObjectByID, castRayStatic = prevObj, prevRay
  package.loaded['beamngEarth/trees'], package.loaded['beamngEarth/roads'] = nil, nil
  camFwd = { x = -1, y = 0, z = 0 }
end

-- the simplified cars' full ones (topspec.lua): the line for the car
do
  local prev, asked = rawget(_G, 'core_vehicles'), 0
  core_vehicles = { getModel = function(m) asked = asked + 1 return m == 'etkc' and { configs = { kc6_360_A = { Power = 366, ['Top Speed'] = 68.9, ['Config Type'] = 'Factory' } } } or {} end }
  local a, b = M._topSpec('simple_traffic', 'etkc_kc6'), M._topSpec('simple_traffic', 'etkc_kc6')
  check('top speed: the full car\'s figures for a simplified one, looked up once', a == '_tdsTopSpec = { ms = 68.90, hp = 366 }' and b == a and asked == 1, a)
  check('top speed: none for a full car, a pack\'s, one with no full car', M._topSpec('etkc', 'kc6_360_A') == '_tdsTopSpec = false'
    and M._topSpec('agent_traffic_eu2', 'yeti_stock') == '_tdsTopSpec = false' and M._topSpec('simple_traffic', 'robotvan_stock') == '_tdsTopSpec = false')
  core_vehicles = prev
end

-- parked cars standing in a lane (parked.lua): a one-lane road x 5000 -> 5400, a spot 1.5 m off its middle
do
  local prevObj, prevGp, prevLvl = getObjectByID, rawget(_G, 'gameplay_parking'), rawget(_G, 'getCurrentLevelIdentifier')
  local link = { drivability = 1, lanes = '+', oneWay = true }
  local pnodes = { p1 = { pos = P(5000, 0), radius = 1.7, links = { p2 = link } }, p2 = { pos = P(5400, 0), radius = 1.7, links = {} } }
  local function spot(id, x, y)
    local s = { id = id, pos = P(x, y), rot = { x = 0, y = 0, z = -math.sin(math.pi / 4), w = math.cos(math.pi / 4) } }
    s.customFields = { tags = {}, addTag = function(c, t) c.tags[t] = 1 end, removeTag = function(c, t) c.tags[t] = nil end }
    return s
  end
  local bad, kerb, far, theirs = spot(1, 5200, -1.5), spot(2, 5210, -3), spot(3, 5380, -3), spot(4, 5250, 0)
  theirs.customFields.tags.banned = 1
  bad.vehicle = 901
  local spots = { bad, kerb, far, theirs }
  local where, moves, on = { [901] = P(5200, -1.5) }, {}, true
  local pdata = { [901] = { parkingSpotId = 1 } }
  gameplay_parking = { getState = function() return on end, getParkingSpots = function() return { objects = spots } end,
    getParkedCarsData = function() return pdata end, checkParkingSpot = function(_, s) return s ~= nil end,
    moveToParkingSpot = function(id, s) moves[#moves + 1] = s.id pdata[id].parkingSpotId = s.id s.vehicle = id where[id] = s.pos end }
  local still = { x = 0, y = 0, z = 0 }
  getObjectByID = function(id)
    if not where[id] then return prevObj(id) end
    return { getPosition = function() return where[id] end, getVelocity = function() return still end,
      getDirectionVector = function() return { x = 1, y = 0, z = 0 } end, getActive = function() return true end, isReady = function() return true end }
  end
  local level = 'east_coast_usa'
  getCurrentLevelIdentifier = function() return level end
  local clockWas = M.getClock()
  local function step(s, data, pp)
    for _ = 1, math.floor(s / 0.5) do
      M.onUpdate(0.5)                              -- (st.parked off: the tick's own look, on the test's other map)
      M._parkedTick(data or {}, pnodes, pp or P(5190, 0))
    end
  end
  camPos, camFwd = P(5170, 0), { x = 1, y = 0, z = 0 }
  st.parked = false
  step(2)
  check('parked: another map than Earth, nothing touched', bad.customFields.tags.banned == nil and #moves == 0)
  level = 'beamng_earth'
  step(2)
  check('parked: the spot in the lane banned, the one at the kerb and far off not', bad.customFields.tags.banned == 1
    and kerb.customFields.tags.banned == nil and far.customFields.tags.banned == nil)
  check('parked: in sight, nobody behind it: left there', #moves == 0)
  where[902] = P(5188, 0)
  step(4, { [902] = { isAi = true } })
  check('parked: a car waiting behind it, not yet 6 s', #moves == 0)
  step(4, { [902] = { isAi = true } })
  check('parked: waited 6 s: put on a free spot 120-400 m off, in sight too', #moves == 1 and moves[1] == 3, moves[1])
  -- out of sight: at once
  moves, pdata[901], where[901], bad.vehicle, far.vehicle = {}, { parkingSpotId = 1 }, P(5200, -1.5), 901, nil
  camPos, camFwd = P(4000, 0), { x = -1, y = 0, z = 0 }
  step(1.5, {}, P(5060, 0))
  check('parked: not seen: put elsewhere at once', #moves == 1 and (moves[1] == 2 or moves[1] == 3), #moves)
  -- no free spot: stays
  moves, pdata[901], where[901] = {}, { parkingSpotId = 1 }, P(5200, -1.5)
  kerb.vehicle, far.vehicle = 7, 8
  step(2, {}, P(5060, 0))
  check('parked: no free spot: stays where it is', #moves == 0)
  -- the graph loaded anew, the road gone from there: the ban taken back, somebody else's kept
  pnodes = { p1 = { pos = P(5000, 90), radius = 1.7, links = { p2 = link } }, p2 = { pos = P(5400, 90), radius = 1.7, links = {} } }
  M._parkedGraph()
  step(2)
  check('parked: another graph, the spot clear on it: the ban taken back', bad.customFields.tags.banned == nil)
  check('parked: a ban of somebody else\'s kept', theirs.customFields.tags.banned == 1)
  pnodes.p1.pos, pnodes.p2.pos = P(5000, 0), P(5400, 0)
  M._parkedGraph()
  step(2)
  local again = bad.customFields.tags.banned
  M._parkedOff()
  check('parked: switched off: our bans taken back', again == 1 and bad.customFields.tags.banned == nil and theirs.customFields.tags.banned == 1)
  check('parked: the clock ran', M.getClock() > clockWas)
  -- the tick looks by itself while switched on
  local looks, tickWas = 0, M._parkedTick
  M._parkedTick = function() looks = looks + 1 end
  M.onUpdate(0.5)
  local off = looks
  st.parked = true
  M.onUpdate(0.5)
  check('parked: looked for by the tick when switched on only', off == 0 and looks == 1, off .. ' ' .. looks)
  M._parkedTick = tickWas
  getObjectByID, gameplay_parking, getCurrentLevelIdentifier = prevObj, prevGp, prevLvl
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
end

-- the rays follow the ground: the grade grows from 1.2 % to 3.7 % at x 100, a 0.85 m parapet across the road at x 127
-- (the Southeast Chord, 2026-12-04: a straight ray hit the asphalt's rise first and saw the parapet only 9-27 m short)
do
  local prevRay = castRayStatic
  local function gnd(x) return x < 100 and 0.012 * x or 1.2 + 0.037 * (x - 100) end
  castRayStatic = function(o, d, len)
    if d.z == -1 then local g = gnd(o.x) return (o.z >= g) and (o.z - g) or (len + 1) end
    local t = 0
    while t <= len do
      local x, z = o.x + d.x * t, o.z + d.z * t
      if x >= 127 and z < gnd(127) + 0.85 and o.x < 127 then return t end
      if z < gnd(x) then return t end
      t = t + 0.05
    end
    return len + 1
  end
  local function from(x)
    local gl = math.sqrt(1 + 0.012 * 0.012)
    local o, hit, hz, bz = M._castAhead(P(x, 0, gnd(x)), { x = 1 / gl, y = 0, z = 0.012 / gl }, gnd(x), 120)
    return hit and (o.x + hit) or nil, hz and bz and (hz - bz) or nil
  end
  for _, x in ipairs({ 20, 40, 60, 80 }) do
    local at, h = from(x)
    check('rays over a growing grade: the parapet seen from ' .. (127 - x) .. ' m', at and math.abs(at - 127) < 0.6
      and h and h > 0.35, tostring(at) .. ' ' .. tostring(h))
  end
  local wallOff = true
  local rayP = castRayStatic
  castRayStatic = function(o, d, len)
    if d.z ~= -1 and o.x < 127 and o.x + d.x * len >= 127 and wallOff then
      local r = rayP(o, d, len) if r <= len and o.x + d.x * r >= 126.9 then return len + 1 end return r
    end
    return rayP(o, d, len)
  end
  check('rays over a growing grade, nothing standing: the road itself no obstacle', from(20) == nil)
  -- a gap in the deck just past the parapet, the road under it 4 m down: a piece's end in the gap is not followed down
  local gnd0 = gnd
  gnd = function(x) if x > 127.3 and x < 135 then return gnd0(x) - 4 end return gnd0(x) end
  castRayStatic = rayP
  local at = from(20)
  check('a gap past the parapet (a piece ends in it): the rays keep the grade, the parapet seen', at and math.abs(at - 127) < 0.6,
    tostring(at))
  castRayStatic = prevRay
end

-- the game's map keeps each link on one node only; the graphpath has both ways (2026-12-04)
do
  local ns = { p = { pos = P(0, 0), links = {} }, a = { pos = P(100, 0), links = {} }, b = { pos = P(200, 0), links = {} } }
  local e1, e2 = { oneWay = true, inNode = 'p', speedLimit = 20 }, { oneWay = true, inNode = 'a', speedLimit = 10 }
  ns.a.links.p, ns.b.links.a = e1, e2
  local mw = map
  check('one-sided links, no graphpath: only the side kept', M._linksOf(ns, 'a').b == nil and M._linksOf(ns, 'a').p == e1)
  map = { getMap = mw.getMap, getGraphpath = function()
    return { graph = { p = { a = {} }, a = { p = {}, b = {} }, b = { a = {} } } } end }
  local l = M._linksOf(ns, 'a')
  check('one-sided links with the graphpath: both ways, with the edges', l.p == e1 and l.b == e2)
  check('a bend looked for past a node whose way on is kept on the next node', M._bendAhead(ns, P(10, 0), 'p', 'a', 150) ~= nil)
  map = mw
end

-- face-offs: two cars nose to nose at x 300, standing still
do
  local objW = getObjectByID
  local dirs = { [90] = { x = 1, y = 0, z = 0 }, [91] = { x = -1, y = 0, z = 0 } }
  getObjectByID = function(id)
    local o = objW(id)
    if dirs[id] then o.getDirectionVector = function() return dirs[id] end end
    return o
  end
  car(90, 'b', 'c', 300, 0)
  car(91, 'b', 'c', 307, 0)
  traffic[91].pos = P(307, 0.8)
  camPos, camFwd = P(280, 0), { x = 1, y = 0, z = 0 }        -- (both seen)
  teleported, cmds[90], cmds[91] = {}, {}, {}
  local function has(list, x) for _, v in ipairs(list) do if v == x then return true end end return false end
  local function nudged(id) for _, c in ipairs(cmds[id] or {}) do if c:find('ai.laneChange(nil, 6.0, 1.00)', 1, true) then return true end end return false end
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('face-off, under 6 s: nothing yet', not nudged(90) and #teleported == 0)
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('face-off, both seen: each moved to its right', nudged(90) and nudged(91) and #teleported == 0)
  for _ = 1, 40 do M.onUpdate(0.5) end
  check('face-off still there 20 s on: one put elsewhere', has(teleported, 90) or has(teleported, 91), #teleported)
  -- the player not seeing them: one put elsewhere at once
  teleported = {}
  M.getCars()[90].stillSince, M.getCars()[91].stillSince = nil, nil
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
  for _ = 1, 16 do M.onUpdate(0.5) end
  check('face-off unseen: put elsewhere, no waiting', #teleported >= 1)
  traffic[90], traffic[91] = nil, nil
  getObjectByID = objW
  -- an insurance exchange with another traffic car: let go 5 s on; with the player: left to the game (a slow road)
  local reset = {}
  car(92, 'b', 'c', 300, 0)
  car(93, 'b', 's', 320, 0)
  for _, i in ipairs({ 92, 93 }) do
    traffic[i].role.actionName = 'askInsurance'
    traffic[i].role.resetAction = function(self) reset[i] = true self.actionName = 'none' end
  end
  M.onTrafficAction(92, 'askInsurance', { targetId = 77, data = {} })
  M.onTrafficAction(93, 'askInsurance', { targetId = 99, data = {} })
  for _ = 1, 6 do M.onUpdate(0.5) end
  check('insurance with a traffic car: still waiting under 5 s', not reset[92])
  for _ = 1, 6 do M.onUpdate(0.5) end
  check('insurance with a traffic car: let go 5 s on', reset[92] == true)
  check('insurance with the player: left to the game', not reset[93])
  traffic[92], traffic[93] = nil, nil
  -- on a fast road (90 km/h here) the player's exchange and the pull-over after its own bump go too, 6 s on
  car(96, 'b', 'c', 340, 0)
  car(97, 'b', 'c', 360, 0)
  traffic[96].role.actionName = 'askInsurance'
  traffic[97].role.actionName = 'pullOver'
  traffic[97].role.flags = { askInsurance = 1 }
  for _, i in ipairs({ 96, 97 }) do
    traffic[i].role.resetAction = function(self) reset[i] = true self.actionName = 'none' end
  end
  M.onTrafficAction(96, 'askInsurance', { targetId = 99, data = {} })
  M.onTrafficAction(97, 'pullOver', { targetId = 99, data = { reason = 'selfCollision' } })
  for _ = 1, 10 do M.onUpdate(0.5) end
  check('fast road: not under 6 s', not reset[96] and not reset[97])
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('fast road: the exchange with the player let go', reset[96] == true)
  check('fast road: the pull-over after its bump let go, no exchange after', reset[97] == true
    and traffic[97].role.flags.askInsurance == nil)
  traffic[96], traffic[97] = nil, nil
  camFwd = { x = -1, y = 0, z = 0 }
end

-- backing up into the car behind: the car holds its brakes (revGuard.lua) and tells; forward, at last elsewhere
do
  local function has(list, x) for _, v in ipairs(list) do if v == x then return true end end return false end
  local function sentFront(id) for _, c in ipairs(cmds[id] or {}) do if c:find('revGuard.front()', 1, true) then return true end end return false end
  local loaded = false
  for _, c in ipairs(cmds[1] or {}) do if c:find('extensions.load("beamngEarth_trafficstyles_revGuard")', 1, true) then loaded = true end end
  check('the in-car guard loaded with the speed', loaded)
  car(94, 'b', 'c', 300, 0)
  car(95, 'b', 'c', 290, 0)
  camPos, camFwd = P(280, 0), { x = 1, y = 0, z = 0 }        -- (both seen)
  teleported, cmds[94], cmds[95] = {}, {}, {}
  M._revHold(94, true, 95, 1.5)
  for _ = 1, 6 do M.onUpdate(0.5) end
  check('held from backing up, under 4 s: nothing yet', not sentFront(94) and #teleported == 0)
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('held 4 s, seen: sent forward', sentFront(94) and #teleported == 0)
  -- let go a moment, held again: the time goes on
  local at0 = M._revHolds()[94] and M._revHolds()[94].at
  M._revHold(94, false)
  M.onUpdate(0.5)
  M._revHold(94, true, 95, 1.0)
  check('let go under REV_FORGET_S and held again: same hold', at0 ~= nil and M._revHolds()[94] and M._revHolds()[94].at == at0)
  for _ = 1, 32 do M.onUpdate(0.5) end
  check('held 20 s in all, both seen: one put elsewhere', has(teleported, 94) or has(teleported, 95), #teleported)
  check('the hold forgotten then', M._revHolds()[94] == nil)
  -- out of sight: elsewhere 4 s on
  teleported = {}
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
  M._revHold(94, true, 95, 1.0)
  for _ = 1, 9 do M.onUpdate(0.5) end
  check('held, unseen: put elsewhere 4 s on', has(teleported, 94) and not sentFront(95))
  -- given back to the game: the guard taken out of the car
  M._revHold(95, true, 99, 1.0)
  traffic[94], traffic[95] = nil, nil
  for _ = 1, 3 do M.onUpdate(0.5) end
  check('car gone from the traffic: hold forgotten', M._revHolds()[95] == nil)
  -- turning round on a fast road ("road"), seen: never sent forward; put elsewhere 8 s on, in sight too
  car(96, 'b', 'c', 300, 0)
  camPos, camFwd = P(280, 0), { x = 1, y = 0, z = 0 }
  teleported, cmds[96] = {}, {}
  M._revHold(96, true, 0, 0, 'road')
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('turning round on a fast road, seen, 6 s: not sent forward, still there', not sentFront(96) and not has(teleported, 96))
  for _ = 1, 5 do M.onUpdate(0.5) end
  check('... 8 s on: put elsewhere, in sight too', has(teleported, 96) and not sentFront(96))
  -- unseen: 4 s on
  teleported = {}
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
  M._revHold(96, true, 0, 0, 'road')
  for _ = 1, 9 do M.onUpdate(0.5) end
  check('turning round on a fast road, unseen: put elsewhere 4 s on', has(teleported, 96))
  traffic[96] = nil
  camFwd = { x = -1, y = 0, z = 0 }
end

-- a crash action waiting on another traffic car let go 15 s on; a broken car with a queue behind it put elsewhere
do
  local objW = getObjectByID
  getObjectByID = function(id)
    local o = objW(id)
    o.getDirectionVector = function() return { x = 1, y = 0, z = 0 } end
    return o
  end
  local reset = {}
  car(110, 'b', 'c', 300, 0)
  car(111, 'b', 'c', 330, 0)
  for _, i in ipairs({ 110, 111 }) do
    traffic[i].role.actionName = 'pullOver'
    traffic[i].role.flags = { askInsurance = 1 }
    traffic[i].role.resetAction = function(self) reset[i] = true self.actionName = 'none' end
  end
  traffic[110].role.targetId, traffic[111].role.targetId = 77, 99      -- (99: the player)
  for _ = 1, 20 do M.onUpdate(0.5) end
  check('pulled over for another traffic car: still waiting under 15 s', not reset[110])
  for _ = 1, 14 do M.onUpdate(0.5) end
  check('pulled over for another traffic car: let go 15 s on, its insurance wait dropped', reset[110] == true
    and traffic[110].role.flags.askInsurance == nil)
  check('pulled over for the player: left to the game', not reset[111])
  traffic[110], traffic[111] = nil, nil
  -- a wreck at x 400 heading +x, two cars standing behind it, one more far back
  car(112, 'b', 'c', 400, 0)
  traffic[112].role.actionName, traffic[112].damage = 'disabled', 40000
  car(113, 'b', 'c', 392, 0)
  car(114, 'b', 'c', 384, 0)
  camPos, camFwd = P(420, 0), { x = -1, y = 0, z = 0 }       -- (all seen)
  teleported = {}
  local function has(x) for _, v in ipairs(teleported) do if v == x then return true end end return false end
  for _, i in ipairs({ 113, 114 }) do traffic[i].role.actionName = 'none' end
  -- (2026-12-07) a broken car with no damage to speak of, seen: given BLOCK_GIVEUP_S (25 s)
  traffic[112].damage = 0
  for _ = 1, 34 do M.onUpdate(0.5) end
  check('a seen broken car with a queue: still there 17 s on', not has(112))
  for _ = 1, 18 do M.onUpdate(0.5) end
  check('a seen broken car with a queue: put elsewhere 25 s on', has(112))
  check('the cars queued behind it: left', not has(113) and not has(114))
  -- a seen wreck (WRECK_DMG or more): 15 s on, in sight too (letting its action go does not move it)
  teleported = {}
  traffic[112].damage = 40000
  for _ = 1, 26 do M.onUpdate(0.5) end
  check('a seen wreck with a queue: still there 13 s on', not has(112))
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('a seen wreck with a queue: put elsewhere 15 s on', has(112))
  -- out of sight: 15 s on
  teleported = {}
  camPos, camFwd = P(0, 0), { x = -1, y = 0, z = 0 }
  for _ = 1, 34 do M.onUpdate(0.5) end
  check('an unseen wreck with a queue: put elsewhere 15 s on', has(112))
  -- a car merely waiting (no crash, no damage) with a queue: left alone (a red light)
  teleported = {}
  traffic[112].role.actionName, traffic[112].damage = 'none', 0
  for _ = 1, 40 do M.onUpdate(0.5) end
  check('a sound car standing at the head of a queue: left alone', not has(112))
  -- pulled over for the player, across its lane, a queue behind it: let go 15 s on (in sight)
  teleported, reset = {}, {}
  camPos, camFwd = P(420, 0), { x = -1, y = 0, z = 0 }
  traffic[112].role.actionName, traffic[112].damage, traffic[112].role.targetId = 'pullOver', 1500, 99
  traffic[112].role.flags = { askInsurance = 1 }
  traffic[112].role.resetAction = function(self) reset[112] = true self.actionName = 'none' end
  for _ = 1, 34 do M.onUpdate(0.5) end
  check('pulled over for the player with a queue behind it: let go 15 s on', reset[112] == true and not has(112))
  for i = 112, 114 do traffic[i] = nil end
  -- a wreck (2609 damage, no crash action, throttle on but not moving) with only the player standing behind it, seen:
  -- the player counts in the queue, and with nothing to let go it is put elsewhere 15 s on, in sight too
  local pVel, pPos = { x = 0, y = 0, z = 0 }, P(392, 0)
  getObjectByID = function(id)
    local o = objW(id)
    o.getDirectionVector = function() return { x = 1, y = 0, z = 0 } end
    if id == 99 then
      o.getPosition = function() return pPos end
      o.getVelocity = function() return pVel end
    end
    return o
  end
  car(115, 'b', 'c', 400, 0)
  traffic[115].damage = 2609
  teleported = {}
  camPos, camFwd = P(420, 0), { x = -1, y = 0, z = 0 }
  for _ = 1, 26 do M.onUpdate(0.5) end
  check('a seen wreck, the player waiting behind: still there 13 s on', not has(115))
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('a seen wreck, the player waiting behind: put elsewhere 15 s on', has(115))
  check('the player never put elsewhere', not has(99))
  -- the player driving past (not standing): not a queue
  teleported = {}
  pVel = { x = 8, y = 0, z = 0 }
  for _ = 1, 40 do M.onUpdate(0.5) end
  check('the player driving, not waiting: the wreck left (no queue)', not has(115))
  -- the player standing beside it, in the next lane: not behind it
  pVel, pPos = { x = 0, y = 0, z = 0 }, P(392, 6)
  for _ = 1, 40 do M.onUpdate(0.5) end
  check('the player standing in the next lane: not a queue', not has(115))
  traffic[115] = nil
  getObjectByID = objW
  camFwd = { x = -1, y = 0, z = 0 }
end

-- BeamNG.Earth's solid trees removed: a rebuild sooner, its roll wait only under 58 km/h, its own values back after
local roadsE = { RELOAD_EVERY_S = 6, requests = 0, n = 0 }
do
  local prevObj = getObjectByID
  local origDefer = function(speed, ms) return speed ~= nil and speed >= 0.1 and speed < 25 and (ms or 0) < 30000 end
  roadsE.deferWhileRolling = origDefer
  roadsE.requestCollision = function() roadsE.requests = roadsE.requests + 1 end
  roadsE.reloads = function() return roadsE.n end
  local function item(x, y) return { getPosition = function() return P(x, y) end } end
  local a, b, far = item(20, 5), item(40, -5), item(3000, 0)
  local tile = { cx = 0, cy = 0, made = { a, b, far }, solid = { true, true, true } }
  local treesE = { debugTiles = function() return { t = tile } end, FAR_ONLY = { conifer_clump = true, deciduous_clump = true },
    NO_COLLIDE = { tuft = true }, refreshes = 0 }
  treesE.refresh = function() treesE.refreshes = treesE.refreshes + 1 end
  roadsE.treesE = treesE
  package.loaded['beamngEarth/trees'] = treesE
  package.loaded['beamngEarth/roads'] = roadsE
  getObjectByID = function(id)
    local o = prevObj(id)
    o.getDirectionVector = function() return { x = 1, y = 0, z = 0 } end
    o.getVelocity = function() return { x = 0, y = 0, z = 0 } end
    return o
  end
  st.obstacles = true
  car(81, 'a', 'b', 50, 20)
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('stale trees: nothing gone, Earth\'s own values', roadsE.RELOAD_EVERY_S == 6 and roadsE.requests == 0
    and roadsE.deferWhileRolling(20, 0) == true)
  check('Earth\'s far clumps made non-colliding, its tiles refreshed once', treesE.NO_COLLIDE.conifer_clump == true
    and treesE.NO_COLLIDE.deciduous_clump == true and treesE.NO_COLLIDE.tuft == true and treesE.refreshes == 1, treesE.refreshes)
  tile.made[2], tile.solid[2] = nil, nil                       -- (a solid tree near the player removed)
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('a solid tree gone near: a rebuild asked for, in 1 s', roadsE.requests >= 1 and roadsE.RELOAD_EVERY_S == 1)
  check('... the roll wait only under 58 km/h', roadsE.deferWhileRolling(20, 0) == false and roadsE.deferWhileRolling(10, 0) == true)
  roadsE.n = 1                                                 -- (the rebuild ran)
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('rebuilt: Earth\'s own values back', roadsE.RELOAD_EVERY_S == 6 and roadsE.deferWhileRolling(20, 0) == true)
  local before = roadsE.requests
  tile.made[3], tile.solid[3] = nil, nil                       -- (one 3 km away gone: harms nobody near)
  for _ = 1, 2 do M.onUpdate(0.5) end
  check('a solid tree gone far off: nothing asked', roadsE.requests == before and roadsE.RELOAD_EVERY_S == 6)
  traffic[81] = nil
  getObjectByID = prevObj
  roadsE.origDefer = origDefer
end

-- one lane each way: a normal driver passes a slow car too, after a while; a calm one never
do
  local function passStarted(id) return M.getCars()[id] and M.getCars()[id].pass ~= nil end
  st.shares = { calm = 0, normal = 1, reckless = 0 }
  M.reassign()
  lanesCar(84, 'w1', 'w2', 900, 5000 - 1.75, 22)
  map.objects[85] = { pos = { x = 925, y = 5000 - 1.75, z = 0 }, vel = { x = 12, y = 0, z = 0 } }
  for _ = 1, 6 do M.onUpdate(0.5) end
  check('normal behind a slow car, one lane each way: not at once', not passStarted(84))
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('normal behind a slow car: passes on the oncoming lane after a while', passStarted(84))
  traffic[84], map.objects[84], map.objects[85] = nil, nil, nil
  st.shares = { calm = 1, normal = 0, reckless = 0 }
  M.reassign()
  lanesCar(86, 'w1', 'w2', 900, 5000 - 1.75, 22)
  map.objects[87] = { pos = { x = 925, y = 5000 - 1.75, z = 0 }, vel = { x = 12, y = 0, z = 0 } }
  for _ = 1, 20 do M.onUpdate(0.5) end
  check('calm behind a slow car: never passes on the oncoming lane', not passStarted(86))
  traffic[86], map.objects[86], map.objects[87] = nil, nil, nil
end

-- a mod car not bumped at its respawn waits the usual stuck time
do
  local MCm = require('beamngEarth/trafficstyles/modcars')
  check('stuck wait: no bump, the usual', M._stuckAfter(987654) == MCm.STUCK_S and MCm.BUMP_STUCK_S < MCm.STUCK_S)
end

-- out on the oncoming lane: driven at the pass plan's speed ("set"), only once mostly on that lane
do
  local rc = { d = { style = 'reckless' }, pass = { stage = 'setup', v = 33, inLane = true, clear = true } }
  check('pass speed: not while still setting up', M.passSpeed(rc, 27.8) == nil)
  rc.pass.stage, rc.pass.inLane = 'out', false
  check('pass speed: not before it is on the oncoming lane', M.passSpeed(rc, 27.8) == nil)
  rc.pass.inLane = true
  check('pass speed: reckless, the plan\'s speed (no cap)', M.passSpeed(rc, 27.8) == 33)
  check('pass speed: a hazard\'s cap kept', M.passSpeed(rc, 27.8, 20) == 20)
  rc.pass.clear = false
  check('pass speed: not with a car ahead it would run into', M.passSpeed(rc, 27.8) == nil)
  rc.pass.clear = true
  local fr = { lat = 1.75, w = 3.5 }
  check('pass clear: the car passed 9 m ahead, 1.5 m to the side: not clear',
    not M.passClear(fr, { { ahead = 9, lat = 0.25, v = 31 } }, 40.8))
  check('pass clear: beside it a lane over: clear', M.passClear(fr, { { ahead = 4, lat = -1.75, v = 31 } }, 40.8))
  check('pass clear: one far ahead: clear', M.passClear(fr, { { ahead = 60, lat = 1.75, v = 31 } }, 33))
  check('pass clear: one behind: clear', M.passClear(fr, { { ahead = -10, lat = 1.75, v = 31 } }, 40))
  local nc = { d = { style = 'normal' }, pass = { stage = 'out', v = 45, inLane = true, clear = true } }
  check('pass speed: normal, PASS_CAP_SHARE of the limit at most', math.abs(M.passSpeed(nc, 20) - 20 * 1.3) < 1e-9)
  check('pass speed: going back in, none', M.passSpeed({ d = rc.d, pass = { stage = 'back', v = 33, inLane = true, clear = true } }, 27.8) == nil)
end

-- the road frame along the car's heading, whichever way round the tracking has its nodes
do
  local f1 = M._roadFrame(nodes, { n1 = 'm1', n2 = 'm2', pos = P(2500, -1.75), dirVec = { x = 1, y = 0, z = 0 } })
  local f2 = M._roadFrame(nodes, { n1 = 'm2', n2 = 'm1', pos = P(2500, -1.75), dirVec = { x = 1, y = 0, z = 0 } })
  check('road frame: nodes the wrong way round, the same frame (along the heading)', f1 and f2 and f2.dx > 0.99
    and f2.idx == f1.idx and math.abs(f2.lat - f1.lat) < 1e-9 and f2.o == f1.o, f2 and (f2.idx .. ' ' .. f2.lat))
end

-- BeamMP: the traffic and parked cars kept local (not sent to the server), the player's own cars synced as before
do
  local sent, rebuilt = {}, 0
  local groupsSpawned = {}
  local prevMs = core_multiSpawn
  MPCoreNetwork = { isMPSession = function() return true end }
  MPVehicleGE = { onVehicleSpawned = function(id) sent[#sent + 1] = id end }
  extensions = { hookUpdate = function(name) if name == 'onVehicleSpawned' then rebuilt = rebuilt + 1 end end }
  local origGroup = function(group, amount, options) groupsSpawned[#groupsSpawned + 1] = options and options.name end
  core_multiSpawn = { spawnGroup = origGroup }
  st.mpLocalTraffic = true
  M.onUpdate(0.1)
  check('BeamMP: wrapped, the hook cache rebuilt', rebuilt == 1 and core_multiSpawn.spawnGroup ~= origGroup)
  core_multiSpawn.spawnGroup({}, 10, { name = 'autoTraffic' })
  MPVehicleGE.onVehicleSpawned(901)
  MPVehicleGE.onVehicleSpawned(902)
  M.onVehicleGroupSpawned({ 901, 902 }, 1, 'autoTraffic')
  core_multiSpawn.spawnGroup({}, 3, { name = 'autoParking' })
  MPVehicleGE.onVehicleSpawned(903)
  M.onVehicleGroupSpawned({ 903 }, 2, 'autoParking')
  MPVehicleGE.onVehicleSpawned(904)                            -- (the player's own car, no group spawning)
  check('BeamMP: traffic and parked cars not sent, the player own car sent', #sent == 1 and sent[1] == 904
    and groupsSpawned[1] == 'autoTraffic' and groupsSpawned[2] == 'autoParking', table.concat(sent, ','))
  core_multiSpawn.spawnGroup({}, 2, { name = 'someMission' })
  MPVehicleGE.onVehicleSpawned(905)
  M.onVehicleGroupSpawned({ 905 }, 3, 'someMission')
  check('BeamMP: another group cars sent', sent[#sent] == 905)
  check('local group names', M._mpLocalName('autoTraffic') and M._mpLocalName('autoTrafficReserve_x_1')
    and M._mpLocalName('autoParking') and M._mpLocalName('tdsModCars') and not M._mpLocalName('someMission'))
  st.mpLocalTraffic = false
  M.onUpdate(0.1)
  check('BeamMP: switched off, both put back', core_multiSpawn.spawnGroup == origGroup and rebuilt == 2)
  MPCoreNetwork, MPVehicleGE, extensions, core_multiSpawn = nil, nil, nil, prevMs
  st.mpLocalTraffic = true
end

-- turn signals for the mod's own lane moves
do
  local function firstShiftTick(id, maxTicks)
    -- -> the tick of the first signal on, the tick of the first lane move (cmds kept)
    local sigT, moveT
    for k = 1, maxTicks do
      M.onUpdate(0.5)
      if not sigT and (cmdAt(id, 'set_right_signal(true)') or cmdAt(id, 'set_left_signal(true)')) then sigT = k end
      if not moveT and lastLaneShift(id) then moveT = k end
    end
    return sigT, moveT
  end
  -- a normal driver keeping right: signals first, about a second before it moves; off once the move is over
  st.shares = { calm = 0, normal = 1, reckless = 0 }
  M.reassign()
  lanesCar(91, 'm1', 'm2', 2300, 1.75, 25)
  cmds[91] = {}
  local sigT, moveT = firstShiftTick(91, 10)
  check('signal: normal keeps right, signals first', sigT and moveT and moveT - sigT >= 2, tostring(sigT) .. ' ' .. tostring(moveT))
  check('signal: the right one', cmdAt(91, 'set_right_signal(true)') ~= nil and cmdAt(91, 'set_left_signal(true)') == nil)
  check('signal: not over hazard lights', sentCmd(91, 'hazard_enabled'))
  local function offSent(id, side)
    for _, cmd in ipairs(cmds[id] or {}) do if cmd:find('turnSignals.move(0) else electrics.set_' .. side .. '_signal(false)', 1, true) then return true end end
    return false
  end
  check('signal: off first, then on (a traffic car lit only so, in game)', sentCmd(91, 'set_right_signal%(false%) electrics%.set_right_signal%(true%)'))
  check('signal: still on during the move', not offSent(91, 'right'))
  for _ = 1, 14 do M.onUpdate(0.5) end
  check('signal: off once the move is over', offSent(91, 'right') and M.getCars()[91].sig == nil)
  traffic[91], map.objects[91] = nil, nil
  -- signalled, then the lane filled before it went: no move, the signal off
  M.reassign()
  lanesCar(93, 'm1', 'm2', 2600, 1.75, 25)
  cmds[93] = {}
  local sig93
  for _ = 1, 10 do
    M.onUpdate(0.5)
    if cmdAt(93, 'set_right_signal(true)') then sig93 = true break end
  end
  map.objects[94] = { pos = { x = 2600, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- (alongside on the right)
  for _ = 1, 8 do M.onUpdate(0.5) end               -- (waits SIGNAL_WAIT_S for it to clear, then gives up)
  check('signal: lane filled while signalling: no move, signal off', sig93 and lastLaneShift(93) == nil
    and offSent(93, 'right') and M.getCars()[93].sigPend == nil)
  traffic[93], map.objects[93], map.objects[94] = nil, nil, nil
  -- a reckless one held: the signal half a second before the move
  st.shares = { calm = 0, normal = 0, reckless = 1 }
  M.reassign()
  lanesCar(92, 'm1', 'm2', 2200, -1.75, 25)
  map.objects[95] = { pos = { x = 2230, y = -1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
  cmds[92] = {}
  local s92, m92 = firstShiftTick(92, 12)
  check('signal: reckless signals just before it moves', s92 and m92 and m92 - s92 == 1 and cmdAt(92, 'set_left_signal(true)') ~= nil,
    tostring(s92) .. ' ' .. tostring(m92))
  traffic[92], map.objects[92], map.objects[95] = nil, nil, nil
  -- held, the player just following it in its lane at its speed: it passes (the Phaeton, 2026-12-02); gaining: it waits
  M.reassign()
  lanesCar(96, 'm1', 'm2', 2500, -1.75, 25)
  map.objects[97] = { pos = { x = 2530, y = -1.75, z = 0 }, vel = { x = 15, y = 0, z = 0 } }
  map.objects[99] = { pos = { x = 2470, y = -1.75, z = 0 }, vel = { x = 28, y = 0, z = 0 } }   -- the player, gaining
  cmds[96] = {}
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('held, the player gaining behind in its lane: no move', lastLaneShift(96) == nil, lastLaneShift(96))
  map.objects[99].vel = { x = 25.8, y = 0, z = 0 }                                               -- now just following
  M.getCars()[96].laneCd = 0
  for _ = 1, 8 do M.onUpdate(0.5) end
  local s96 = lastLaneShift(96)
  check('held, the player just following in its lane: passes', s96 and math.abs(s96 + 3.5) < 0.01, s96)
  traffic[96], map.objects[96], map.objects[97], map.objects[99] = nil, nil, nil, nil
  -- a reckless one with a car on its tail in its lane, the lane ahead free: drives harder; a car ahead: back to its own
  M.reassign()
  lanesCar(98, 'm1', 'm2', 2300, -1.75, 25)
  local aggr98 = function()
    local a
    for _, cmd in ipairs(cmds[98] or {}) do local x = cmd:match('ai%.setAggression%(([%d%.]+)%)') if x then a = tonumber(x) end end
    return a
  end
  for _ = 1, 4 do M.onUpdate(0.5) end
  local own98 = M.getCars()[98].d.aggression
  map.objects[89] = { pos = { x = 2288, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- 12 m behind, keeping up
  cmds[98] = {}
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('pushed: drives harder', aggr98() and math.abs(aggr98() - LN.pushAggr(own98)) < 0.002, tostring(aggr98()) .. ' own ' .. own98)
  map.objects[88] = { pos = { x = 2340, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- one 40 m ahead now
  cmds[98] = {}
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('pushed, but a car ahead in its lane: its own aggression again', aggr98() and math.abs(aggr98() - own98) < 0.002, aggr98())
  traffic[98], map.objects[98], map.objects[88], map.objects[89] = nil, nil, nil, nil
  -- the player behind in its lane honks or flashes: any style moves over to the right lane, and stays there a while
  local vbData, registered = { horn = 0, highbeam = 0 }, {}
  core_vehicleBridge = { vehicleData = {}, getCachedVehicleData = function(_, k) return vbData[k] end,
    registerValueChangeNotification = function(veh, k)
      registered[#registered + 1] = k
      core_vehicleBridge.vehicleData[veh:getId()] = { data = {} }
    end }
  local origGet = getObjectByID
  getObjectByID = function(id) local o = origGet(id) o.getId = function() return id end return o end
  st.shares = { calm = 1, normal = 0, reckless = 0 }
  M.reassign()
  lanesCar(87, 'm1', 'm2', 2700, 1.75, 25)                    -- (the left lane)
  M.onUpdate(0.5)
  M.getCars()[87].keepNext = 1e9                               -- (no keep move of its own)
  map.objects[99] = { pos = { x = 2660, y = 1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }   -- the player 40 m behind
  cmds[87] = {}
  for _ = 1, 6 do M.onUpdate(0.5) end
  check('cue: the player horn and high beams watched', registered[1] == 'horn' and registered[2] == 'highbeam')
  check('cue: nothing pressed, it stays', lastLaneShift(87) == nil, lastLaneShift(87))
  vbData.highbeam = 1                                          -- a flash
  M.onUpdate(0.1)
  vbData.highbeam = 0
  for _ = 1, 4 do M.onUpdate(0.5) end
  local s87 = lastLaneShift(87)
  check('flashed at: moves over to the right lane, signalling', s87 and math.abs(s87 - 3.5) < 0.01
    and sentCmd(87, 'set_right_signal%(true%)'), s87)
  local cd87 = M.getCars()[87].laneCd - M.getClock()
  check('flashed at: stays right a while, but may pass again after 6 s', cd87 > 3 and cd87 <= 6, cd87)
  traffic[87], map.objects[87] = nil, nil
  -- flashed at with one in the right lane 5 m behind it: waits; that one 14 m back at its speed (the Passat, in game
  -- 2026-12-02): moves over in front of it, the flash still remembered 6 s on
  M.reassign()
  lanesCar(85, 'm1', 'm2', 2900 - 400, 1.75, 25)
  M.onUpdate(0.5)
  M.getCars()[85].keepNext = 1e9
  map.objects[99] = { pos = { x = 2485, y = 1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }    -- the player 15 m behind
  map.objects[84] = { pos = { x = 2495, y = -1.75, z = 0 }, vel = { x = 24, y = 0, z = 0 } }   -- right lane, 5 m behind it
  for _ = 1, 6 do M.onUpdate(0.5) end
  cmds[85] = {}
  vbData.highbeam = 1
  M.onUpdate(0.1)
  vbData.highbeam = 0
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('flashed, one just behind in the right lane: waits', lastLaneShift(85) == nil, lastLaneShift(85))
  map.objects[84].pos = { x = 2486, y = -1.75, z = 0 }                                          -- now 14 m behind
  for _ = 1, 4 do M.onUpdate(0.5) end
  local s85 = lastLaneShift(85)
  check('flash remembered, 14 m of room behind in the right lane: moves over', s85 and math.abs(s85 - 3.5) < 0.01, s85)
  traffic[85], map.objects[85], map.objects[84] = nil, nil, nil
  -- honked at, but the player is in the other lane: no move
  M.reassign()
  lanesCar(86, 'm1', 'm2', 2400, 1.75, 25)
  M.onUpdate(0.5)
  M.getCars()[86].keepNext = 1e9
  map.objects[99] = { pos = { x = 2370, y = -1.75, z = 0 }, vel = { x = 25, y = 0, z = 0 } }
  for _ = 1, 4 do M.onUpdate(0.5) end
  cmds[86] = {}
  vbData.horn = 1
  for _ = 1, 4 do M.onUpdate(0.5) end
  vbData.horn = 0
  check('honked at from the other lane: stays', lastLaneShift(86) == nil, lastLaneShift(86))
  traffic[86], map.objects[86], map.objects[99] = nil, nil, nil
  getObjectByID, core_vehicleBridge = origGet, nil
end

-- the push cap of a car just respawned: by the car ahead in its lane (Earth's own launch looks at none)
do
  local function capOf(id)
    local got = nil
    for _, c in ipairs(cmds[id] or {}) do
      local v = c:match('^_tdsPushCap = ([%d%.]+)$')
      if v then got = tonumber(v) elseif c == '_tdsPushCap = false' then got = 'nil' end
    end
    return got
  end
  local function pc(id, x, speed, rc)
    traffic[id] = { isAi = true, state = 'active', respawnCount = rc or 0, speed = speed, pos = P(x, 5000),
      dirVec = { x = 1, y = 0, z = 0 }, role = { name = 'standard', state = 'none', actionName = 'none', setAggression = function() end } }
  end
  -- a stock car standing 30 m ahead: the one put back behind it gets 18 m closed in 4 s at most
  pc(710, 6030, 0) pc(711, 6000, 0)
  M._pushCapUpdate()
  traffic[711].respawnCount = 1
  cmds[711] = {}
  M._pushCapUpdate()
  check('push cap: a car standing 30 m ahead -> 4.5 m/s', capOf(711) == 4.5, capOf(711))
  -- a mod car respawned 20 m ahead in the same second: its 14 m/s + 8 m in 4 s
  M._setModCar(710, true)
  traffic[710].respawnCount = 1
  cmds[711] = {}
  M._pushCapUpdate() M._pushCapUpdate()       -- (seen as respawned in this frame or the next)
  check('push cap: a mod car respawned 30 m ahead -> 14 + 4.5', capOf(711) == 18.5, capOf(711))
  -- two stock cars put back together: the one ahead's launch not known yet, so its measured speed (standing): the one
  -- behind, 20 m back, gets no push (S.pushCap 2 m/s, under PUSHCAP_MIN_MS) until then
  M._setModCar(710, nil)
  pc(712, 6300, 0) pc(713, 6280, 0)
  M._pushCapUpdate()
  traffic[712].respawnCount, traffic[713].respawnCount = 1, 1
  cmds[712], cmds[713] = {}, {}
  M._pushCapUpdate()
  check('push cap: two stock cars respawned together -> the one behind not pushed', capOf(713) == 0, capOf(713))
  check('push cap: ... the one ahead not capped by the one behind it', capOf(712) == nil, capOf(712))
  -- the same pair the other way round (ids swapped: another pairs() order): the same answer
  pc(813, 6900, 0) pc(812, 6880, 0)
  M._pushCapUpdate()
  traffic[812].respawnCount, traffic[813].respawnCount = 1, 1
  cmds[812], cmds[813] = {}, {}
  M._pushCapUpdate()
  check('push cap: the same whichever comes first', capOf(812) == 0 and capOf(813) == nil, tostring(capOf(812)) .. ' ' .. tostring(capOf(813)))
  traffic[812], traffic[813] = nil, nil
  -- a chain of three put back together: each capped by the one ahead, the same whatever the order
  pc(901, 7300, 0) pc(902, 7270, 0) pc(903, 7240, 0)
  M._setModCar(901, true)
  M._pushCapUpdate()
  for i = 901, 903 do traffic[i].respawnCount = 1 cmds[i] = {} end
  M._pushCapUpdate() M._pushCapUpdate() M._pushCapUpdate()
  check('push cap: a chain: behind the mod car 18.5, behind that one 23', capOf(902) == 18.5 and capOf(903) == 23,
    tostring(capOf(902)) .. ' ' .. tostring(capOf(903)))
  M._setModCar(901, nil)
  for i = 901, 903 do traffic[i] = nil end
  -- the next lane (3.5 m off) and a car going the other way: not looked at
  pc(714, 6620, 0) traffic[714].pos = P(6620, 5003.5)
  pc(715, 6640, 0) traffic[715].dirVec = { x = -1, y = 0, z = 0 }
  pc(716, 6600, 0)
  M._pushCapUpdate()
  traffic[716].respawnCount = 1
  cmds[716] = {}
  M._pushCapUpdate()
  check('push cap: the next lane and the other way not looked at', capOf(716) == nil, capOf(716))
  -- a respawn jump read as speed (06.12, a car 12 km away put back ahead in the same frame: 866774 km/h): no such cap
  pc(720, 8030, 240770) pc(721, 8000, 0)
  M._pushCapUpdate()
  traffic[720].respawnCount, traffic[721].respawnCount = 1, 1
  cmds[720], cmds[721] = {}, {}
  M._pushCapUpdate()
  check('push cap: a jump read as speed, just respawned -> taken as standing (4.5)', capOf(721) == 4.5, capOf(721))
  -- ... and one not respawned with such a speed: left out
  pc(722, 8530, 1e9) pc(723, 8500, 0)
  M._pushCapUpdate()
  traffic[723].respawnCount = 1
  cmds[723] = {}
  M._pushCapUpdate()
  check('push cap: a car ahead with no road speed, not respawned -> not looked at', capOf(723) == nil, capOf(723))
  for i = 720, 723 do traffic[i] = nil end
  -- taken off 3 s after the placing
  for _ = 1, 8 do M.onUpdate(0.5) end
  check('push cap: taken off after 3 s', capOf(711) == 'nil', capOf(711))
  for i = 710, 716 do traffic[i] = nil end
end

-- hwTraffic 0.12.1 beside it (hwcompat.lua, its issue #117): its pool cars are never this mod's drivers, and a car that
-- goes over to it is handed over clean, with no AI command that would undo its own
do
  local hwReal = { byVid = {}, byTrailer = {}, pool = {} }
  hwTraffic_main = { isEnabled = function() return true end }
  package.loaded['hwTraffic/real'] = hwReal
  st.shares = { calm = 1, normal = 0, reckless = 0 }
  M.reassign()
  local function sent(id, pat)
    for _, c in ipairs(cmds[id] or {}) do if c:find(pat, 1, true) then return true end end
    return false
  end
  -- one of ours first, with the soft launch and its helpers in it
  car(920, 'b', 'c', 230, 20)
  cmds[920] = {}
  for _ = 1, 3 do M.onUpdate(0.6) end
  check('hw: a game car driven as usual first', sent(920, '_tdsSoftPush2') and sent(920, 'setSpeedMode("limit")'))
  -- taken by hwTraffic while still in the game's list (its takeoverMode 'protect'): handed over, then left alone
  hwReal.byVid[920] = { vid = 920 }
  cmds[920] = {}
  M.onUpdate(0.6)
  check('hw, still listed: handed over (helpers, soft launch, gear helper out)', sent(920, 'beamngEarth_trafficstyles_revGuard')
    and sent(920, 'thrusters.applyVelocity = _tdsSoftPush2') and sent(920, 'beamngEarth_trafficstyles_launchGear')
    and sent(920, '_tdsRunYellow, _tdsStopBack = nil, nil'), cmds[920] and table.concat(cmds[920], ' | '))
  check('hw, still listed: no speed or mode of ours sent to it', not sent(920, 'setSpeedMode') and not sent(920, 'ai.reset')
    and not sent(920, 'setAggression'))
  check('hw, still listed: not one of our drivers', M.getCars()[920] == nil)
  cmds[920] = {}
  for _ = 1, 6 do M.onUpdate(0.6) end
  check('hw, still listed: nothing more sent to it', next(cmds[920] or {}) == nil, cmds[920] and cmds[920][1])
  -- one taken out of the list (its default takeoverMode 'remove'): handed over the same way
  hwReal.byVid[920] = nil
  car(921, 'b', 'c', 260, 20)
  for _ = 1, 3 do M.onUpdate(0.6) end
  check('hw: the next car driven by us', M.getCars()[921] ~= nil)
  hwReal.byVid[921] = { vid = 921 }
  traffic[921] = nil
  cmds[921] = {}
  local h0 = M.getHwHanded()
  M.onUpdate(0.6)
  check('hw, out of the list: handed over clean', sent(921, 'thrusters.applyVelocity = _tdsSoftPush2')
    and sent(921, 'beamngEarth_trafficstyles_turnLanes') and not sent(921, 'setSpeedMode') and M.getHwHanded() == h0 + 1)
  -- a car that left the list without hwTraffic taking it: nothing sent to it
  hwReal.byVid[921] = nil
  traffic[920] = nil
  cmds[920] = {}
  M.onUpdate(0.6)
  check('gone, not taken by hwTraffic: nothing sent', next(cmds[920] or {}) == nil)
  -- hwTraffic switched off: its cars are anyone's again
  hwTraffic_main.isEnabled = function() return false end
  hwReal.byVid[922] = { vid = 922 }
  car(922, 'b', 'c', 290, 20)
  for _ = 1, 3 do M.onUpdate(0.6) end
  check('hw off: a car in its list driven by us as any other', M.getCars()[922] ~= nil)
  traffic[922] = nil
  M.onUpdate(0.6)
  hwTraffic_main, package.loaded['hwTraffic/real'] = nil, nil
end

-- the game's traffic given back after hwTraffic took its last car (it stops itself and deletes its pool): set up again
-- as BeamNG.Earth does once the player is off hwTraffic's highways; not when the player switched it off
do
  local onHw = true
  local hwWorld = { state = 'on', target = 2, active = 0, parked = { [930] = true }, W = { cor = {} },
    onHighway = function() return onHw and 1 or nil end }
  hwTraffic_main = { isEnabled = function() return true end }
  package.loaded['hwTraffic/worldtraffic'] = hwWorld
  package.loaded['hwTraffic/real'] = { byVid = {}, byTrailer = {}, pool = {} }
  local pobj = { getPosition = function() return P(0, 0) end, getDirectionVector = function() return { x = 1, y = 0, z = 0 } end,
    getID = function() return 99 end }
  be.getPlayerVehicle = function() return pobj end
  local state, setups = 'on', {}
  gameplay_traffic.getState = function() return state end
  gameplay_traffic.setupTraffic = function(amount, opts) setups[#setups + 1] = { amount = amount, opts = opts } state = 'spawning' end
  ng.choice = { traffic = true, police = true, trafficAmount = 11 }
  ng.trafficRegionKey, ng.REGIONS = 'northAmerica', { northAmerica = { 'US' } }
  local askedCc
  ng.regionalGroupParams = function(cc) askedCc = cc return { filters = {} } end
  ng.GROUP_SIZE = 40
  core_multiSpawn = { createGroup = function(n, params) return { { model = 'x' }, n = n } end }
  local saved = {}
  for id, v in pairs(traffic) do saved[id] = v traffic[id] = nil end
  -- two cars left on the tick before, then hwTraffic parks them: the game stops its traffic
  car(931, 'b', 'c', 200, 20) car(932, 'b', 'c', 260, 20)
  M.onUpdate(0.6) M.onUpdate(0.6)
  traffic[931], traffic[932] = nil, nil
  state = 'off'
  M.onTrafficStopped()
  for _ = 1, 20 do M.onUpdate(0.5) end
  check('traffic lost to hwTraffic: nothing while the player is on its highway', #setups == 0, #setups)
  onHw = false
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('... nor while its budget for game cars is still its highway one (2)', #setups == 0, #setups)
  hwWorld.target = 10
  for _ = 1, 4 do M.onUpdate(0.5) end
  check('... not at once off it (3 s)', #setups == 0, #setups)
  for _ = 1, 6 do M.onUpdate(0.5) end
  check('... then set up again, once, as BeamNG.Earth: its amount and police', #setups == 1 and setups[1].amount == 11
    and setups[1].opts.police == true, #setups)
  check('... with the region\'s vehicles', setups[1] and setups[1].opts.vehGroup and setups[1].opts.vehGroup.n == 40
    and askedCc == 'US')
  check('... counted', M.getHwBacks() == 1)
  for _ = 1, 10 do M.onUpdate(0.5) end
  check('... and only once', #setups == 1)
  -- lost again soon after (the new cars parked too): not set up again within HW_BACK_COOL_S
  state = 'on'
  car(935, 'b', 'c', 200, 20)
  M.onUpdate(0.6) M.onUpdate(0.6)
  traffic[935] = nil
  state = 'off'
  M.onTrafficStopped()
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('lost again within 2 min: left as it is (no loop)', #setups == 1, #setups)
  for _ = 1, 250 do M.onUpdate(0.5) end      -- (past the cool-down)
  -- the player switching the traffic off (a full list on the tick before): left off
  state = 'on'
  for i = 940, 945 do car(i, 'b', 'c', 100 + i - 940, 20) end
  M.onUpdate(0.6) M.onUpdate(0.6)
  for i = 940, 945 do traffic[i] = nil end
  state = 'off'
  M.onTrafficStopped()
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('switched off by the player (full list): left off', #setups == 1, #setups)
  -- two cars left but hwTraffic holding none it parked: not its doing, left off
  state = 'on'
  hwWorld.parked = {}
  car(950, 'b', 'c', 200, 20)
  M.onUpdate(0.6) M.onUpdate(0.6)
  traffic[950] = nil
  state = 'off'
  M.onTrafficStopped()
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('stopped with nothing parked by hwTraffic: left off', #setups == 1, #setups)
  -- BeamNG.Earth's traffic off: not set up
  hwWorld.parked = { [930] = true }
  state = 'on'
  ng.choice.traffic = false
  car(951, 'b', 'c', 200, 20)
  M.onUpdate(0.6) M.onUpdate(0.6)
  traffic[951] = nil
  state = 'off'
  M.onTrafficStopped()
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('BeamNG.Earth\'s traffic off: not set up', #setups == 1, #setups)
  -- without hwTraffic: never
  ng.choice.traffic = true
  state = 'on'
  car(952, 'b', 'c', 200, 20)
  M.onUpdate(0.6) M.onUpdate(0.6)
  traffic[952] = nil
  hwTraffic_main = nil
  state = 'off'
  M.onTrafficStopped()
  for _ = 1, 12 do M.onUpdate(0.5) end
  check('without hwTraffic: never', #setups == 1, #setups)
  for id, v in pairs(saved) do traffic[id] = v end
  package.loaded['hwTraffic/worldtraffic'], package.loaded['hwTraffic/real'] = nil, nil
  be.getPlayerVehicle, gameplay_traffic.getState, gameplay_traffic.setupTraffic, core_multiSpawn = nil, nil, nil, nil
  ng.choice, ng.trafficRegionKey, ng.REGIONS, ng.regionalGroupParams, ng.GROUP_SIZE = nil, nil, nil, nil, nil
  M.onUpdate(0.6)
end

-- the API for another traffic mod (API.md): drivers, the model's terms, helpers into its cars, the adaptive share
do
  local A = M.api
  check('api: version 1, on', A and A.version == 1 and A.enabled() == true)
  local seq, i = { 0.99, 0.5, 0.95, 0.2 }, 0
  local d = A.driver(function() i = i + 1 return seq[(i - 1) % #seq + 1] end, nil)
  check('api: a driver from the caller random numbers', d and d.style and d.aggression and i >= 2, d and d.style)
  check('api: a driver with no random function still made', A.driver(nil, nil).style ~= nil)
  check('api: the model terms', A.model({ style = 'calm', under = 0 }).v0f == 1)
  cmds = {}
  check('api: equip a car of another mod', A.equip(7001, { style = 'reckless' }) == true and A.guests()[7001] ~= nil)
  local all = table.concat(cmds[7001] or {}, '\n')
  check('api: equip sends the light hook, a reckless yellow, the stop line and the helpers',
    all:find('_tdsSigV', 1, true) and all:find('_tdsRunYellow = true', 1, true) and all:find('_tdsStopBack = 3', 1, true)
    and all:find('beamngEarth_trafficstyles_revGuard', 1, true), all)
  check('api: no speed or mode commands into it', not all:find('setSpeed', 1, true) and not all:find('setMode', 1, true))
  local mine = next(M.getCars())
  check('api: one of our own cars is not equipped', mine == nil or A.equip(mine, {}) == false)
  cmds = {}
  check('api: unequip', A.unequip(7001) == true and A.guests()[7001] == nil)
  all = table.concat(cmds[7001] or {}, '\n')
  check('api: unequip clears the flags and unloads the helpers', all:find('_tdsRunYellow, _tdsStopBack = nil, nil', 1, true)
    and all:find('extensions.unload("beamngEarth_trafficstyles_revGuard")', 1, true), all)
  check('api: unequip twice: nothing', A.unequip(7001) == false)
  A.equip(7002, nil)
  check('api: equip with no driver: a normal one, no yellow run', A.guests()[7002].style == 'normal'
    and table.concat(cmds[7002] or {}, '\n'):find('_tdsRunYellow = false', 1, true))
  local ngA = package.loaded['beamngEarth/navgraph']
  local prevTS = ngA and ngA.trafficStatus
  check('api: amount without Earth adaptive state: 1', A.amount().share == 1)
  if ngA then
    ngA.trafficStatus = function() return { enabled = true, base = 10, applied = 4 } end
    check('api: amount 4 of 10 -> 0.4', math.abs(A.amount().share - 0.4) < 1e-9 and A.amount().enabled)
    ngA.trafficStatus = function() return { enabled = false } end
    check('api: amount off -> 1', A.amount().share == 1 and A.amount().enabled == false)
    ngA.trafficStatus = prevTS
  end
end

cmds = {}
-- the API for another traffic mod (the add-on's API.md, version 1): drivers, the model's terms, the stop line and the
-- yellow in its cars, the adaptive share
do
  local A = M.api
  check('api: version 1, on', A and A.version == 1 and A.enabled() == M.enabled() and M.enabled() == true)
  local sq, i = { 0.99, 0.5, 0.95, 0.2 }, 0
  local d = A.driver(function() i = i + 1 return sq[(i - 1) % #sq + 1] end, nil)
  check('api: a driver from the caller random numbers', d and d.style and d.aggression and i >= 2, d and d.style)
  check('api: a driver with no random function still made', A.driver(nil, nil).style ~= nil)
  check('api: the model terms', A.model({ style = 'calm', under = 0 }).v0f == 1)
  cmds = {}
  check('api: equip a car of another mod', A.equip(7001, { style = 'reckless' }) == true and A.guests()[7001] ~= nil)
  local all = table.concat(cmds[7001] or {}, '|')
  check('api: equip sends the light hook, a reckless yellow and the stop line',
    all:find('_tdsSigV', 1, true) and all:find('_tdsRunYellow = true', 1, true) and all:find('_tdsStopBack = 3', 1, true), all)
  check('api: no speed or mode commands into it', not all:find('setSpeed', 1, true) and not all:find('setMode', 1, true))
  local mine = next(M.getCars())
  check('api: one of our own cars is not equipped', mine == nil or A.equip(mine, {}) == false)
  cmds = {}
  check('api: unequip', A.unequip(7001) == true and A.guests()[7001] == nil)
  check('api: unequip takes the light hook out', table.concat(cmds[7001] or {}, '|'):find('mapmgr.setSignals = _tdsSigOrig', 1, true)
    and not M._sigHooked()[7001])
  check('api: unequip twice: nothing', A.unequip(7001) == false)
  A.equip(7002, nil)
  check('api: equip with no driver: a normal one, no yellow run', A.guests()[7002].style == 'normal'
    and table.concat(cmds[7002] or {}, '|'):find('_tdsRunYellow = false', 1, true) and M._sigHooked()[7002] == true)
  local ngA = package.loaded['beamngEarth/navgraph']
  local prevTS = ngA and ngA.trafficStatus
  if ngA then
    ngA.trafficStatus = nil
    check('api: amount without the adaptive state: 1', A.amount().share == 1)
    ngA.trafficStatus = function() return { enabled = true, base = 10, applied = 4 } end
    check('api: amount 4 of 10 -> 0.4', math.abs(A.amount().share - 0.4) < 1e-9 and A.amount().enabled)
    ngA.trafficStatus = function() return { enabled = false } end
    check('api: amount off -> 1', A.amount().share == 1 and A.amount().enabled == false)
    ngA.trafficStatus = prevTS
  end
  cmds[7002] = {}
  -- (review of PR #1620) a car with the light hook in whose driver record is gone: still taken out on unload
  M._sigHooked()[7003] = true
  cmds[7003] = {}
end

-- calibrated US stop positions are resent to already-hooked cars when the road graph reloads
do
  local gWas = ng.currentGraph
  ng.currentGraph = function() return { signals = {
    { j = 'old', kind = 'stop', calibrated = true, app = { { 'n0', 1.0, 2.0, 3.0, 0, 1, 0 } } } } } end
  cmds = {}
  check('reload: guest hooked with the old calibrated stop', M.api.equip(7005, { style = 'normal' }) == true
    and table.concat(cmds[7005] or {}, '\n'):find('1.00,2.00,3.00', 1, true) ~= nil)
  cmds[7005] = {}
  ng.currentGraph = function() return { signals = {
    { j = 'new', kind = 'stop', calibrated = true, app = { { 'n1', 11.5, 22.25, 0.0, 0, 1, 0 } } } } } end
  M.onNavgraphReloaded()
  local sent = table.concat(cmds[7005] or {}, '\n')
  check('reload: already-hooked car gets the new calibrated US stop position',
    sent:find('11.50,22.25,0.00', 1, true) ~= nil and sent:find('1.00,2.00,3.00', 1, true) == nil, sent)
  check('reload: the update is the calibration list assignment', sent:find('_tdsCalibrated=', 1, true) ~= nil, sent)
  M.api.unequip(7005)
  cmds[7005] = nil
  ng.currentGraph = gWas
end

-- the exit on its route: over to its lane in time, no move away from it
do
  st.on, st.lanes = true, true
  st.shares = { calm = 0, normal = 1, reckless = 0 }
  local function drive(id, n, side, dist)
    for _ = 1, n do
      M.onTurnAhead(id, side, dist, 'exit', 900)
      M.onUpdate(0.5)
    end
  end
  M.reassign()
  lanesCar(381, 'm1', 'm2', 2100, 1.75, 25)
  drive(381, 16, -1, 300)
  check('a left exit ahead: a normal driver stays in the left lane', lastLaneShift(381) == nil, lastLaneShift(381))
  traffic[381], map.objects[381] = nil, nil
  M.reassign()
  lanesCar(382, 'm1', 'm2', 2400, -1.75, 25)
  M.onUpdate(0.5) cmds[382] = {}
  drive(382, 18, -1, 300)
  check('... from the right lane: over to the left one', lastLaneShift(382) == -3.5, lastLaneShift(382))
  check('... signalled left, through the car\'s own signals', sentCmd(382, 'turnSignals%.move%(%-1') or sentCmd(382, 's%.move%(%-1'))
  traffic[382], map.objects[382] = nil, nil
  M.reassign()
  lanesCar(383, 'm1', 'm2', 2700, -1.75, 25)
  M.onUpdate(0.5) cmds[383] = {}
  drive(383, 18, -1, 60)
  check('... 60 m before it: no late move', lastLaneShift(383) == nil, lastLaneShift(383))
  traffic[383], map.objects[383] = nil, nil
  M.onTurnAhead(999, 1, 50)                                         -- (a car not known: nothing)
end

M.onExtensionUnloaded()
check('unload: the guest helpers out', M.api.guests()[7002] == nil
  and table.concat(cmds[7002] or {}, '|'):find('mapmgr.setSignals = _tdsSigOrig', 1, true) ~= nil)
check('unload: the light hook out of a car with no driver record too', table.concat(cmds[7003] or {}, '|'):find('mapmgr.setSignals = _tdsSigOrig', 1, true) ~= nil)
check('unload: no car left hooked', next(M._sigHooked()) == nil)
check('unload: Earth\'s roll wait back', roadsE.deferWhileRolling == roadsE.origDefer)
check('unload: the far clumps Earth\'s own again (its own no-collide groups kept)', roadsE.treesE.NO_COLLIDE.conifer_clump == nil
  and roadsE.treesE.NO_COLLIDE.tuft == true)
package.loaded['beamngEarth/trees'], package.loaded['beamngEarth/roads'] = nil, nil
check('unload: legal again', last(1) == 'ai.setSpeedMode("legal")', last(1))
check('unload: the guest helpers out', M.api.guests()[7002] == nil
  and table.concat(cmds[7002] or {}, '\n'):find('beamngEarth_trafficstyles_revGuard', 1, true) ~= nil)
check('unload: earth speeding back on', earth.ON == true)
check('unload: earth overtaking back on', ovt.enabled == true)
-- the car ahead of a launch at its live place: hwTraffic's hand-over left its traffic data position behind (a car 20 m
-- ahead counted as behind: launched to 115 km/h into it, in game 2026-12-10); the player and soft bodies count too
do
  local function veh(id, x, y, vx, active)
    return { getId = function() return id end, getActive = function() return active ~= false end,
      getPosition = function() return { x = x, y = y, z = 0 } end, getVelocity = function() return { x = vx, y = 0, z = 0 } end }
  end
  local objs = { veh(1, 0, 0, 25), veh(2, 20, 0, 18), veh(3, 60, 1, 30), veh(4, 30, 3.5, 0), veh(5, 15, 0, 0, false) }
  local oc, og = be.getObjectCount, be.getObject
  be.getObjectCount = function() return #objs end
  be.getObject = function(_, i) return objs[i + 1] end
  local tr = { pos = { x = 0, y = 0, z = 0 }, dirVec = { x = 1, y = 0, z = 0 } }
  -- car 2 is in the traffic data at its stale place, 30 m behind
  local tdata = { [1] = { pos = { x = 0, y = 0 }, speed = 25 }, [2] = { pos = { x = -30, y = 0 }, speed = 28 } }
  local a = M._carAhead(tdata, 1, tr, 120)
  check('launch: the car ahead at its live place and speed', a and math.abs(a - 18) < 0.01, a)
  objs[2] = veh(2, -10, 0, 18)
  a = M._carAhead(tdata, 1, tr, 120)
  check('launch: a vehicle not in the data (player, soft body) in the lane counts', a and math.abs(a - 30) < 0.01, a)
  objs[3] = veh(3, 60, 3.2, 30)
  check('launch: a car parked at the kerb (not traffic, 3.5 m over) does not count; an inactive one neither',
    M._carAhead(tdata, 1, tr, 120) == nil)
  be.getObjectCount, be.getObject = oc, og
  check('launch: no engine list: the traffic data as before', math.abs((M._carAhead({ [2] = { pos = { x = 20, y = 0 }, speed = 9 } }, 1, tr, 120) or 0) - 9) < 0.01)
end

-- a mod car sent off hwTraffic's highway goes behind the camera, not onto the player's road ahead (2026-12-11)
do
  local got
  local gtS = { forceTeleport = function(id, pos, dir) got = { id = id, pos = pos, dir = dir } end }
  local camS = rawget(_G, 'core_camera')
  core_camera = { getPosition = function() return vec3(1, 2, 3) end, getForward = function() return vec3(0, 1, 0) end }
  M._sendBehind(gtS, 7)
  check('mod car off hw: sent behind the camera', got and got.id == 7 and got.dir and got.dir.y < 0 and got.pos.x == 1, got and got.dir)
  core_camera = nil
  M._sendBehind(gtS, 8)
  check('mod car off hw: no camera: the game\'s own place', got.id == 8 and got.dir == nil)
  core_camera = camS
end

-- a respawn spot never in front of a car coming up (P-176, 2026-12-11: a Renault set 29 m before an Alfa launched to 115)
do
  local function veh(id, x, y, vx)
    return { getId = function() return id end, getActive = function() return true end,
      getPosition = function() return { x = x, y = y, z = 0 } end, getVelocity = function() return { x = vx, y = 0, z = 0 } end,
      getDirectionVector = function() return { x = 1, y = 0, z = 0 } end }
  end
  local id, along = M._spawnDanger(29, 0, { veh(5, 0, 0, 30) })
  check('spawn: 29 m before a car at 30 m/s: taken', id == 5 and math.abs(along - 29) < 0.1, id)
  check('spawn: 29 m before a standing car: free', M._spawnDanger(29, 0, { veh(5, 0, 0, 0) }) == nil)
  check('spawn: 150 m before a car at 30 m/s: free', M._spawnDanger(150, 0, { veh(5, 0, 0, 30) }) == nil)
  check('spawn: 95 m before a car at 25 m/s, along its road: one put facing it closes at both speeds',
    M._spawnDanger(100, 0, { veh(5, 0, 0, 25) }, -1, 0) ~= nil and M._spawnDanger(100, 0, { veh(5, 0, 0, 25) }) == nil)
  check('spawn: a car crossing the road there: its own speed only', M._spawnDanger(100, 0, { veh(5, 0, 0, 25) }, 0, 1) == nil)
  check('spawn: behind a car: free', M._spawnDanger(-20, 0, { veh(5, 0, 0, 30) }) == nil)
  check('spawn: on a road 20 m to the side: free', M._spawnDanger(29, 20, { veh(5, 0, 0, 30) }) == nil)
  -- the search moved on along the road: the second spot further on is taken
  local calls = {}
  local origS = M._origSafeSpawn
  M._origSafeSpawn = function(_, _, minD) calls[#calls + 1] = minD; return { pos = { x = (minD or 100) - 71, y = 0 } }, true end
  local objs = { veh(5, 0, 0, 30) }
  local oc, og = be.getObjectCount, be.getObject
  be.getObjectCount = function() return #objs end
  be.getObject = function(_, i) return objs[i + 1] end
  local sd = M._safeSpawn(nil, nil, 100, 500, nil, {})
  check('spawn: the spot in front of the car moved on', sd and sd.pos.x > 105 and #calls == 2, sd and sd.pos.x)
  objs = {}
  calls = {}
  sd = M._safeSpawn(nil, nil, 100, 500, nil, {})
  check('spawn: nobody coming: the game\'s own spot', sd.pos.x == 29 and #calls == 1)
  be.getObjectCount, be.getObject = oc, og
  M._origSafeSpawn = origS
end

-- a car put back at the loaded ground's edge: Earth took it away again at once, over and over (logs of 2026-12)
do
  local ng0, tp0, gt0, orig0, gob, cam0 = package.loaded['beamngEarth/navgraph'], package.loaded['beamngEarth/terrainpatch'],
    gameplay_traffic, M._origSafeSpawn, getObjectByID, core_camera
  package.loaded['beamngEarth/navgraph'] = { GUARD_M = 40 }
  package.loaded['beamngEarth/terrainpatch'] = { block = function() return { -512, -512, 512, 512 } end }
  local pos = { x = 0, y = 0, z = 0 }
  local onWas, pop = st.on, st.noPopOut
  st.on, st.noPopOut = true, true
  getObjectByID = function() return { getPosition = function() return pos end, queueLuaCommand = function() end } end
  core_camera = { getPosition = function() return vec3(250, 0, 0) end, getForward = function() return vec3(-1, 0, 0) end }
  -- the game's search: one road along x, the spot at the distance asked for that way; none along y but a side road
  local nSearch = 0
  M._origSafeSpawn = function(p, d, lo)
    nSearch = nSearch + 1
    return { pos = vec3(p.x + d.x * (lo + 130), p.y + d.y * (lo + 130), 0), dir = vec3(1, 0, 0) }, true
  end
  local moved = 0
  local fixed = true
  gameplay_traffic = { getTrafficData = function() return {} end, forceTeleport = function(_, p, d, lo, hi)
    moved = moved + 1
    local s = (fixed and M._safeSpawn or M._origSafeSpawn)(p, d, lo, hi, nil, {})
    pos = s.pos
  end }
  M._wrapTeleport(true)
  local function minute()      -- Earth's look every 0.5 s: within 40 m of the edge: away with it, behind the camera
    moved, pos = 0, vec3(500, 0, 0)
    for _ = 1, 120 do
      M.onUpdate(0.5)
      if 512 - math.abs(pos.x) < 40 or 512 - math.abs(pos.y) < 40 then
        gameplay_traffic.forceTeleport(5, vec3(250, 0, 0), vec3(1, 0, 0), 120, 300)
      end
    end
    return moved
  end
  local n = minute()
  check('edge: put back once, inside the ground', n == 1 and math.abs(pos.x) < 457 and math.abs(pos.y) < 457, n)
  fixed = false
  M._edgeAt = {}
  n = minute()
  check('edge: no spot inside: at most every 2 s past the edge, 6 s before it (120 a minute before)', n <= 30, n)
  M.EDGE_AGAIN_S, M.EDGE_AGAIN_OUT_S = 0, 0
  n = minute()
  check('edge: (the loop itself, without the fix)', n >= 119, n)
  M.EDGE_AGAIN_S, M.EDGE_AGAIN_OUT_S = 6, 2
  -- well inside: the game's own spot, searched once
  nSearch = 0
  local s = M._safeSpawn(vec3(0, 0, 0), vec3(1, 0, 0), 120, 300, nil, {})
  check('edge: inside: the game\'s own spot, one search', s.pos.x == 250 and nSearch == 1, nSearch)
  -- the game's last resort, 10 km away: not taken while there is one near
  local far = true
  local o1 = M._origSafeSpawn
  M._origSafeSpawn = function(...) if far then far = false return { pos = vec3(11000, 0, 1), dir = vec3(1, 0, 0) }, true end return o1(...) end
  M.edgeHeld.noneAt = nil
  s = M._safeSpawn(vec3(0, 0, 0), vec3(1, 0, 0), 120, 300, nil, {})
  check('edge: never 10 km away while there is a road near', math.abs(s.pos.x) < 400 and math.abs(s.pos.y) < 400, s.pos.x)
  M._origSafeSpawn = o1
  -- BeamMP: another player counts as one who sees, and nothing is put down on top of them
  MPVehicleGE = { getPlayers = function() return { { isLocal = true, activeVehicleID = '0-0' }, { activeVehicleID = '1-0' }, { activeVehicleID = '1-9' } } end,
    getVehicles = function() return { ['0-0'] = { gameVehicleID = 1, isLocal = true }, ['1-0'] = { gameVehicleID = 70 } } end }
  getObjectByID = function(id) return { getPosition = function() return id == 70 and vec3(260, 0, 0) or pos end, queueLuaCommand = function() end } end
  M._mpCars = nil
  check('mp: near another player', M._mpNear(300, 0, 150) and not M._mpNear(-300, 0, 150) and not M._mpNear(300, 0, 150, 70))
  s = M._safeSpawn(vec3(0, 0, 0), vec3(1, 0, 0), 120, 300, nil, {})
  check('mp: not put down on another player', (s.pos.x - 260) ^ 2 + s.pos.y ^ 2 > 110 ^ 2, s.pos.x)
  pos, moved = vec3(330, 60, 0), 0                      -- behind the camera's back, 90 m from the other player
  gameplay_traffic.forceTeleport(6, vec3(250, 0, 0), vec3(1, 0, 0), 120, 300)
  check('mp: a car another player sees is kept', moved == 0)
  MPVehicleGE, M._mpCars = nil, nil
  gameplay_traffic.forceTeleport(6, vec3(250, 0, 0), vec3(1, 0, 0), 120, 300)
  check('mp: alone: taken away unseen as before', moved == 1)
  M._wrapTeleport(false)
  package.loaded['beamngEarth/navgraph'], package.loaded['beamngEarth/terrainpatch'] = ng0, tp0
  gameplay_traffic, M._origSafeSpawn, getObjectByID, core_camera = gt0, orig0, gob, cam0
  st.on, st.noPopOut = onWas, pop
  M._wrapTeleport(true)
end

-- Earth's traffic lights carry on across its graph applies (each one starts every sequence over: P-176, 2026-12-12)
do
  local function seq(name)
    return { name = name, active = true, totalDuration = 50, timelineTimes = { 0, 20, 23, 25, 45, 48 }, currStep = 0,
      setStep = function(self, k) self.currStep, self.dt = k, self._deltaTime end }
  end
  local a, b, lvl = seq('bne_n1'), seq('bne_n2'), seq('levelSeq')
  local oldTs = rawget(_G, 'core_trafficSignals')
  core_trafficSignals = { getSequences = function() return { a, b, lvl } end }
  local onWas = st.on
  st.on = true
  M.sigClock = 1000
  local n = M.onTrafficSignalsReset()
  local pA = (1000 + M._sigOffset('bne_n1', 50)) % 50
  check('signals: Earth junctions set, a level\'s own left', n == 2 and lvl.currStep == 0, n)
  check('signals: the step where the cycle is', a.currStep == M._sigStepAt(a.timelineTimes, pA)
    and math.abs(a.dt - (pA - a.timelineTimes[a.currStep])) < 1e-6, a.currStep)
  check('signals: neighbours not in step', M._sigOffset('bne_n1', 50) ~= M._sigOffset('bne_n2', 50))
  -- 10 s on, another apply: the same junction 10 s further on its cycle
  a.currStep = 0
  M.sigClock = 1010
  M.onTrafficSignalsReset()
  local pA2 = (1010 + M._sigOffset('bne_n1', 50)) % 50
  check('signals: carried on after the next apply', a.currStep == M._sigStepAt(a.timelineTimes, pA2), a.currStep)
  -- the cycle's length changed at an apply (the junction's roads clipped otherwise): the same step, as long into it
  a.currStep = 0
  M.sigClock = 1013
  local q = (M._sigRec['bne_n1'].p + 3) % 50
  local kq = M._sigStepAt(a.timelineTimes, q)
  local into = q - a.timelineTimes[kq]
  a.totalDuration, a.timelineTimes = 80, { 0, 35, 38, 40, 75, 78 }
  M.onTrafficSignalsReset()
  local intoNew = M._sigRec['bne_n1'].p - a.timelineTimes[kq]
  check('signals: a new cycle length keeps the step', a.currStep == kq and math.abs(intoNew - math.min(into, (a.timelineTimes[kq + 1] or 80) - a.timelineTimes[kq] - 0.05)) < 1e-6, a.currStep .. ' ' .. kq)
  check('signals: step lookup', M._sigStepAt({ 0, 20, 23 }, 0) == 1 and M._sigStepAt({ 0, 20, 23 }, 21) == 2
    and M._sigStepAt({ 0, 20, 23 }, 49) == 3)
  st.on = false
  a.currStep = 0
  check('signals: styles off, left alone', M.onTrafficSignalsReset() == 0 and a.currStep == 0)
  st.on = onWas
  core_trafficSignals = oldTs
end

-- headlights lost by the game's refresh switched on again; high beams flashed to be let by
do
  local sent = {}
  local og = getObjectByID
  getObjectByID = function(id) return { queueLuaCommand = function(_, cmd) sent[#sent + 1] = { id, cmd } end } end
  M.lightsAt = -1e9
  local n = M._lightsWatch({
    [1] = { state = 'active', headlights = true, queuedFuncs = {} },
    [2] = { state = 'active', headlights = true, queuedFuncs = { headlights = { timer = 2 } } },
    [3] = { state = 'active', headlights = false, queuedFuncs = {} },
    [4] = { state = 'fadeOut', headlights = true, queuedFuncs = {} } })
  check('lights: the one lit with nothing waiting told again', n == 1 and sent[1][1] == 1 and sent[1][2] == M.LIGHTS_CMD, n)
  check('lights: not again at once', M._lightsWatch({ [1] = { state = 'active', headlights = true, queuedFuncs = {} } }) == 0)
  -- flash: inner lane (lane 1 of 1,2 in right-hand traffic), held behind a slower one
  local f = { mine = { 1, 2 } }
  local c = { d = { style = 'reckless' } }
  local lead = { id = 9, v = 22 }
  check('flash: inner lane', M._innerMost(f, 1, false) and not M._innerMost(f, 2, false) and M._innerMost(f, 2, true))
  check('flash: not at once', M._flashWant(c, f, 1, false, lead, 25, 22, 33, 100) == false)
  check('flash: after held 3 s', M._flashWant(c, f, 1, false, lead, 25, 22, 33, 103.5) == true)
  check('flash: far back, no', M._flashWant({ d = { style = 'reckless' }, flashHeld = 0 }, f, 1, false, lead, 80, 22, 33, 103) == false)
  check('flash: outer lane, no', M._flashWant({ d = { style = 'reckless' }, flashHeld = 0 }, f, 2, false, lead, 25, 22, 33, 103) == false)
  check('flash: calm, never', M._flashWant({ d = { style = 'calm' }, flashHeld = 0 }, f, 1, false, lead, 25, 22, 33, 103) == false)
  check('flash: lead at what it wants, no', M._flashWant({ d = { style = 'normal' }, flashHeld = 0 }, f, 1, false, { id = 9, v = 32 }, 25, 30, 33, 103) == false)
  sent = {}
  M.flashQ = {}
  M._flash(7, c, 9)
  check('flash: twice, slowly', #M.flashQ == 4 and M.flashQ[1].cmd == M.FLASH_ON and M.flashQ[4].cmd == M.FLASH_END
    and math.abs(M.flashQ[3].t - M.flashQ[1].t - 1.0) < 1e-6)
  check('flash: the car ahead cued', M.flashCue[9] and M.flashCue[9].by == 7)
  check('flash: cooldown', M._flashWant(c, f, 1, false, lead, 25, 22, 33, 105) == false)
  M._flashRun()
  check('flash: first on sent now, the rest later', #sent == 1 and sent[1][2] == M.FLASH_ON and #M.flashQ == 3, #sent)
  getObjectByID = og
  M.flashQ, M.flashCue = {}, {}
end

-- calibrated US stop entries (navgraph's graph.signals[].calibrated) are passed to the car's sighook by position;
-- a non-US stop or a traffic light is not marked
do
  local gWas = ng.currentGraph
  ng.currentGraph = function() return { signals = {
    { j = 's1', kind = 'stop', calibrated = true, app = { { 'n1', 10.5, 20.25, 0.0, 0, 1, 0 } } },
    { j = 's2', kind = 'stop', app = { { 'n2', 30.0, 40.0, 0.0, 0, 1, 0 } } },
    { j = 's3', kind = 'signal', calibrated = true, app = { { 'n3', 50.0, 60.0, 0.0, 0, 1, 0 } } } } } end
  local keys = M._calibratedStopKeys()
  local code = M._calibratedStopCode()
  check('calibrated US stop: its position marked, non-US stop and traffic light not',
    keys['10.50,20.25,0.00'] == true and keys['30.00,40.00,0.00'] == nil and keys['50.00,60.00,0.00'] == nil)
  check('calibrated US stop: the car code lists only that position',
    code:find('"10.50,20.25,0.00"=true', 1, true) ~= nil and code:find('30.00,40.00,0.00', 1, true) == nil
      and code:find('50.00,60.00,0.00', 1, true) == nil, code)
  ng.currentGraph = function() return { signals = { { j = 's2', kind = 'stop', app = { { 'n2', 30.0, 40.0, 0.0, 0, 1, 0 } } } } } end
  check('no calibrated stop (outside the US): no list in the car', M._calibratedStopCode() == '_tdsCalibrated=nil',
    M._calibratedStopCode())
  ng.currentGraph = function() return nil end
  check('no graph: no list either', M._calibratedStopCode() == '_tdsCalibrated=nil')
  ng.currentGraph = gWas
end

check('unload: earth tuning undone', ng.HALO_M == 0 and ng.RESPAWN_M == ngOwnRespawn)
check('unload: Earth\'s seam pass its own again, its graph applied again', ng.compactShortEdges == ngOwnCompact and ng.reloads == 2)

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
