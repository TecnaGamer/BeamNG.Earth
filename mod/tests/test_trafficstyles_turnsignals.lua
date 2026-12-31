-- The in-car turn signals (lua/vehicle/extensions/beamngEarth/trafficstyles/turnSignals.lua) with the car's Lua mocked.
-- luajit mod/tests/test_trafficstyles_turnsignals.lua
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end
local V = {}
V.__index = V
local function P(x, y) return setmetatable({ x = x, y = y, z = 0 }, V) end
function V.length(a) return math.sqrt(a.x * a.x + a.y * a.y) end

-- the game's electrics as they are (electrics.lua), its states and quirks (set_warn_signal(0) leaves a 0 = true)
local L, R, W = false, false, false
electrics = { values = {} }
local function vals()
  local e = electrics.values
  e.turnsignal = W and 0 or R and 1 or L and -1 or 0
  e.signal_left_input, e.signal_right_input, e.hazard_enabled = L == true and 1 or 0, R == true and 1 or 0, W == true and 1 or W or 0
end
electrics.set_left_signal = function(s) if s and not L then L, R, W = true, false, false elseif not s and L then L = false end vals() end
electrics.set_right_signal = function(s) if s and not R then R, L, W = true, false, false elseif not s and R then R = false end vals() end
electrics.toggle_left_signal = function() L = W and true or not L if L then R, W = false, false end vals() end
electrics.toggle_right_signal = function() R = W and true or not R if R then L, W = false, false end vals() end
electrics.stop_turn_signal = function() if not W then L, R = false, false end vals() end
electrics.set_warn_signal = function(x) W, L, R = x, x, x vals() end
vals()
local stock = { electrics.toggle_left_signal, electrics.stop_turn_signal }

-- roads: a two-lane one-way motorway north (x 0) m0..m9 every 100 m, an exit at m5 (y 500) bearing right to x1, x2;
-- a street s0..s3 north at x 1000, side roads at s1 (y 100: east e1, west w1) and s2 (y 200: east e2, west w2)
local pos, graph = {}, {}
local function link(a, b, lanes, one)
  graph[a], graph[b] = graph[a] or {}, graph[b] or {}
  local e = { lanes = lanes, inNode = a, oneWay = one, drivability = 1 }
  graph[a][b], graph[b][a] = e, e
end
for k = 0, 9 do pos['m' .. k] = P(0, k * 100) if k > 0 then link('m' .. (k - 1), 'm' .. k, '++', true) end end
pos.x1, pos.x2 = P(10, 560), P(40, 640)
link('m5', 'x1', '+', true) link('x1', 'x2', '+', true)
for k = 0, 3 do pos['s' .. k] = P(1000, k * 100) if k > 0 then link('s' .. (k - 1), 's' .. k, '-+') end end
for k = 1, 2 do
  pos['e' .. k], pos['w' .. k] = P(1080, k * 100), P(920, k * 100)
  link('s' .. k, 'e' .. k, '-+') link('s' .. k, 'w' .. k, '-+')
end
mapmgr = { mapData = { positions = pos, graph = graph }, rules = { rightHandDrive = false } }
local straightOn = { m4 = 'm6', s0 = 's2', s1 = 's3' }     -- (prev -> the road's own next node past the junction)
ai = { mode = 'traffic', roadNaturalContinuation = function(a) return straightOn[a] end }
playerInfo = { anyPlayerSeated = false }
local toGE = {}
local car = { pos = P(0, 0), dir = P(0, 1), v = 25, lat = 1.8 }
obj = { getPosition = function() return P(car.pos.x, car.pos.y) end, getDirectionVector = function() return car.dir end,
  getVelocity = function() return P(car.dir.x * car.v, car.dir.y * car.v) end, getId = function() return 7 end,
  queueGameEngineLua = function(_, s) toGE[#toGE + 1] = s end }
local route
beamngEarth_trafficstyles_turnLanes = { route = function() return route end }

local T = require('beamngEarth/trafficstyles/turnSignals')
local function sig() return W == true and 'H' or L == true and 'L' or R == true and 'R' or W and W ~= 0 and 'H' or '-' end
local function run(s) for _ = 1, math.floor(s / 0.05 + 0.5) do T.updateGFX(0.05) end end
-- on path (its nodes), the next one path[i], the car at x y (lat from the road's middle), lane changes lc
local function on(path, i, x, y, lat, lc, lanes)
  car.pos = P(x + (lat or 0), y)
  local len, l = { 0 }, 0
  for k = 2, #path do l = l + V.length(P(pos[path[k]].x - pos[path[k - 1]].x, pos[path[k]].y - pos[path[k - 1]].y)) len[k] = l end
  local n = { pathidx = i, posOrig = P(x, y + 10), normal = P(1, 0), halfWidth = 3.6, rangeLeft = 0, rangeRight = 1, rangeLaneCount = lanes or 2 }
  route = { path = path, plan = { { wp = nil }, n, planCount = 2 }, laneChanges = lc or {}, pathLength = len }
end
local mway = { 'm0', 'm1', 'm2', 'm3', 'm4', 'm5', 'm6', 'm7' }
local exit = { 'm0', 'm1', 'm2', 'm3', 'm4', 'm5', 'x1', 'x2' }

-- what is on the route
local nat = ai.roadNaturalContinuation
local function atn(path, j) return T.atNode(path, j, path[j - 1], pos, graph, nat, false) end
check('motorway straight on past an exit: nothing', atn(mway, 6) == nil)
local s, k = atn(exit, 6)
check('the exit: right, an exit', s == 1 and k == 'exit', tostring(s) .. tostring(k))
s, k = atn({ 's0', 's1', 'e1' }, 2)
check('a right turn', s == 1 and k == 'turn')
s, k = atn({ 's0', 's1', 'w1' }, 2)
check('a left turn', s == -1 and k == 'turn')
check('straight on over a crossing: nothing', atn({ 's0', 's1', 's2' }, 2) == nil)
check('a plain bend: nothing', T.atNode({ 'm5', 'x1', 'x2' }, 2, 'm5', pos, graph, nat, false) == nil)
local c = T.scan({ 's0', 's1', 's2', 'e2' }, 2, nil, 60, pos, graph, nat, false)
check('the turn past another street: that street known', c and c.node == 's2' and c.d == 160 and c.early == 60, c and c.early)

-- the AI's own calls do nothing, and what it left on goes out
electrics.toggle_right_signal()
on(mway, 2, 0, 50, 1.8)
run(0.3)
check('a signal with no reason: out', sig() == '-', sig())
electrics.toggle_right_signal()
check('the AI lights one: nothing', sig() == '-')
-- in the right lane, an exit 460 m ahead with the AI's lane change to the right: no lane there, no signal
on(exit, 2, 0, 40, 1.8, { { side = 1, pathIdx = 6, commit = true } })
run(2)
check('460 m before the exit, in the outer lane already: no signal', sig() == '-', sig())
check('the game told of the exit', toGE[#toGE] and toGE[#toGE]:find('onTurnAhead%(7, 1, 460, "exit"') ~= nil, toGE[#toGE])
on(exit, 5, 0, 390, 1.8, { { side = 1, pathIdx = 6, commit = true } })
run(0.3)
check('110 m before it: right', sig() == 'R', sig())
-- the route planned again, straight on now: out
on(mway, 5, 0, 395, 1.8)
run(2)
check('the route goes on straight now: out', sig() == '-', sig())
-- no route for a moment: kept; for longer: out
on(exit, 5, 0, 400, 1.8)
run(0.3) route = nil run(0.4)
check('no route for a moment: still on', sig() == 'R')
run(2)
check('no route for long: out', sig() == '-', sig())
-- in the left lane: the lane change signalled near the exit only
on(exit, 2, 0, 20, -1.8, { { side = 1, pathIdx = 6 } })
run(0.3)
check('480 m before the exit in the left lane, not moving over: not yet', sig() == '-')
on(exit, 5, 0, 330, -1.8, { { side = 1, pathIdx = 6 } })
run(0.3)
check('170 m: right', sig() == 'R')
on(exit, 5, 0, 330, -1.8, { { side = 0, tdsSide = 1, pathIdx = 6 } })
run(2)
check('... and while the lane is taken', sig() == 'R')
-- through the exit and off after it
on(exit, 6, 0, 480, 1.8) run(0.3)
on({ 'm4', 'm5', 'x1', 'x2' }, 3, 0, 505, 1) run(0.3)
check('at the exit: still on', sig() == 'R')
on({ 'm4', 'm5', 'x1', 'x2' }, 3, 3, 520, 0) run(2)
check('past the exit: out', sig() == '-', sig())

-- in town: a turn at the second street, not signalled before the first
car.v = 12
on({ 's0', 's1', 's2', 'e2' }, 2, 1000, 85, 1.8, nil, 1) run(0.3)
check('a turn past the next street: not yet', sig() == '-')
car.v = 25
on({ 's0', 's1', 's2', 'e2' }, 2, 1000, 85, 1.8, nil, 1) run(0.3)
check('... not at speed either, the first street still ahead', sig() == '-', sig())
car.v = 12
on({ 's0', 's1', 's2', 'e2' }, 3, 1000, 145, 1.8, nil, 1) run(0.3)
check('55 m before the turn: right', sig() == 'R')
car.v = 3
on({ 's1', 's2', 'e2' }, 2, 1000, 195, 1.8, nil, 1) run(0.3)
car.dir = P(0.7, 0.7)
on({ 's1', 's2', 'e2' }, 3, 1004, 199, 0, nil, 1) run(2)
check('in the turn: still on', sig() == 'R')
car.dir = P(1, 0)
on({ 's1', 's2', 'e2' }, 3, 1012, 199, 0, nil, 1) run(2)
check('round the corner and straight: out', sig() == '-', sig())
-- waiting at a red light with the turn ahead: on all the while
car.dir, car.v = P(0, 1), 0
on({ 's1', 's2', 'w2' }, 2, 1000, 185, 1.8, nil, 1) run(40)
check('standing at the light before a left turn: on', sig() == 'L')
on({ 's1', 's2', 's3' }, 2, 1000, 185, 1.8, nil, 1) run(2)
check('... out when it goes straight after all', sig() == '-')

-- the mod's moves
car.v = 25
on(mway, 2, 0, 50, 1.8) run(0.3)
T.move(-1, 4)
run(0.1)
check('the mod signals left', sig() == 'L')
T.move(-1, 5, -3.6)
run(1)
check('moving over: on', sig() == 'L')
on(mway, 2, 0, 80, -1.6) run(1)
check('in the new lane: out before its time is up', sig() == '-', sig())
T.move(1, 1.2) run(1)
check('a short one: on', sig() == 'R')
run(1)
check('... out when its time is up', sig() == '-')
T.move(1, 5) run(0.2) T.move(0) run(2)
check('called off: out', sig() == '-')
-- the game's set_warn_signal(0) (every respawn) leaves its states a true 0: lit all the same
electrics.set_warn_signal(0)
T.move(1, 5) run(0.2)
check('after set_warn_signal(0): lit', sig() == 'R', sig())
electrics.set_warn_signal(false)
run(0.2)
check('after an ai.reset (signals off): lit again', sig() == 'R')
electrics.set_warn_signal(true)
run(1)
check('hazard lights: left alone', sig() == 'H')
electrics.set_warn_signal(false) run(2)
check('hazards off: nothing left', sig() == '-')

-- the AI goes over by itself, its plan in the other lane
on(mway, 2, 0, 50, 1.8)
route.plan[2].lateralXnorm = 1.8
route.plan[3] = { pathidx = 2, posOrig = P(0, 80), normal = P(1, 0), halfWidth = 3.6, rangeLeft = 0, rangeRight = 1, rangeLaneCount = 2, lateralXnorm = 1.7 }
route.plan.planCount = 3
run(1)
check('in its lane: nothing', sig() == '-')
route.plan[3].lateralXnorm = -1.8
run(0.2)
check('the plan over the line: not on the first look', sig() == '-')
run(0.6)
check('... then lit', sig() == 'L', sig())
car.pos.x = -1.5 run(2)
check('... out in the new lane', sig() == '-', sig())
car.pos.x = 1.8 route.plan[3].halfWidth = 5 run(1)
check('the road widens: not a lane change', sig() == '-')
route.plan[3].halfWidth = 3.6 car.v = 2 run(1)
check('at a crawl: nothing', sig() == '-')
car.v = 25
-- the route planned again half way over
on(mway, 2, 0, 50, -1.8, { { pathIdx = 6, side = 1 } })
local vel0 = obj.getVelocity
obj.getVelocity = function() return P(1, 25) end
run(0.5)
check('moving over for the exit: lit', sig() == 'R', sig())
route.laneChanges = {} car.pos.x = -0.3 run(2.5)
check('the route lost it half way: lit on', sig() == 'R', sig())
car.pos.x = 1.7 obj.getVelocity = vel0 run(2)
check('... out once there', sig() == '-', sig())

-- a player at the wheel, another AI mode: the game's own signals
playerInfo.anyPlayerSeated = true
run(0.3) electrics.toggle_left_signal() run(1)
check('a player drives: their signal', sig() == 'L')
electrics.stop_turn_signal()
check('... and off by them', sig() == '-')
playerInfo.anyPlayerSeated = false
ai.mode = 'chase' run(0.3) electrics.toggle_left_signal() run(1)
check('a chasing car: the AI\'s own', sig() == 'L')
ai.mode = 'traffic' run(0.3)
check('traffic again: ours', sig() == '-')
T.onReset() run(0.3)
check('after a reset: works on', T.state().owned and T.state().err == nil, T.state().err)
T.move(1, 5) run(0.3)
T.onExtensionUnloaded()
check('unloaded: out, the game\'s functions back', sig() == '-' and electrics.toggle_left_signal == stock[1] and electrics.stop_turn_signal == stock[2])

print(string.format('%d passed, %d failed', pass, fail))
if fail > 0 then error('failed') end
