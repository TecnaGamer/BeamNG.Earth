-- The in-car guard (lua/vehicle/extensions/beamngEarth/trafficstyles/revGuard.lua) with the car's Lua mocked.
-- luajit mod/tests/test_trafficstyles_revguard.lua  (traffic driver styles, ported from the add-on's tests)
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end

local V = {}
V.__index = V
local function vec(x, y, z) return setmetatable({ x = x, y = y, z = z or 0 }, V) end
function V.__sub(a, b) return vec(a.x - b.x, a.y - b.y, a.z - b.z) end
function V:dot(b) return self.x * b.x + self.y * b.y + self.z * b.z end
function V:cross(b) return vec(self.y * b.z - self.z * b.y, self.z * b.x - self.x * b.z, self.x * b.y - self.y * b.x) end

-- the stock AI's locals, reached the way the guard reaches them
local twt = { state = 0, dirState = { 0, 0 } }
twt.reset = function() twt.state = 0 twt.dirState[1], twt.dirState[2] = 0, 0 end
local internalState = { egoCannotMoveTime = 0.5, egoForceGoFrontTime = 0 }
local trafficStates = { block = { timer = 7, timerLimit = 10 } }
local currentRoute = { path = { 'a', 'b' } }
local bindContext
local function bindAiDebugContext() return twt, function() return currentRoute end end
package.loaded.aiDebugDraw = { setContextBinder = function(fn) bindContext = fn end }
package.loaded.aiDebugDraw.setContextBinder(bindAiDebugContext)
local function resetInternalStates() return internalState, trafficStates end

local frames = 0
local stockUpdate = function() frames = frames + 1 end
ai = { mode = 'traffic', updateGFX = stockUpdate, reset = function() resetInternalStates() end }

local simT = 0
local inputs, geCalls = {}, {}
input = { event = function(name, v) inputs[name] = v end }
objectId = 1
local me = { pos = vec(0, 0), dir = vec(0, 1), vel = vec(0, 0), len = 4.6, wid = 2 }
local others = {}
obj = {
  getDirectionVector = function() return me.dir end,
  getDirectionVectorUp = function() return vec(0, 0, 1) end,
  getVelocity = function() return me.vel end,
  getObjectCenterPosition = function(_, id) return id == 1 and me.pos or others[id].pos end,
  getObjectInitialLength = function(_, id) return id == 1 and me.len or 4.5 end,
  getObjectInitialWidth = function(_, id) return id == 1 and me.wid or 1.9 end,
  queueGameEngineLua = function(_, s) geCalls[#geCalls + 1] = s end,
  getSimTime = function() return simT end,
}
mapmgr = { getObjects = function()
  local t = {}
  for id, o in pairs(others) do t[id] = { active = true, vel = o.vel } end
  t[1] = { active = true, vel = me.vel }
  return t
end, mapData = { graph = { far1 = { x = 1, y = 1 }, far2 = {}, far3 = {} }, positions = { far1 = vec(500, 500) }, radius = { far1 = 3 } } }

local G = require('beamngEarth/trafficstyles/revGuard')
-- held where it stands: on the parking brake (the brake pedal of a standing car is its reverse throttle, arcade gearbox)
local function parked() return inputs.parkingbrake == 1 and inputs.brake == 0 and inputs.throttle == 0 end
local function frame()
  simT = simT + 0.05
  inputs = {}
  G.updateGFX()        -- (the extension hook, after the AI)
  ai.updateGFX(0.05)
end

frame()
check('ai.updateGFX wrapped, the stock one still run', ai.updateGFX ~= stockUpdate and frames == 1)
-- driving forward, a car 3 m behind: nothing done
others[2] = { pos = vec(0, -7.5), vel = vec(0, 0) }
frame()
check('going forward: no brakes from the guard', inputs.brake == nil and #geCalls == 0)
-- the three-point turn's reverse leg, a car 3 m behind its rear bumper
twt.state, twt.dirState[1] = 1, -1
frame()
check('backing up, a car 2.95 m behind: brakes on', parked())
check('the mod told: held, by which car', geCalls[1] and geCalls[1]:find('_revHold(1, true, 2, ', 1, true), geCalls[1])
frame()
check('told once only', #geCalls == 1)
-- the one behind is 8 m back, standing: free to back up
others[2].pos = vec(0, -12.0)
frame()
check('8 m clear behind: no brakes, the mod told it is over', inputs.brake == nil and geCalls[2] and geCalls[2]:find('_revHold(1, false', 1, true))
-- 8 m back but coming up at 2 m/s: within GAP_M + 2 s of closing
others[2].vel = vec(0, 2)
frame()
check('8 m back, closing at 2 m/s: brakes on', parked())
others[2].vel = vec(0, 0)
-- a car beside, in the next lane over (4.5 m to the side): not in the way
others[2].pos = vec(4.5, -7)
frame()
check('a car in the next lane: not in the way', inputs.brake == nil)
-- a car in front only
others[2].pos = vec(0, 6)
frame()
check('a car in front only: not in the way', inputs.brake == nil)
-- rolling back on its own (no turn), the car behind close
twt.state, twt.dirState[1] = 0, 0
others[2].pos = vec(0, -7.5)
me.vel = vec(0, -0.6)
frame()
check('rolling back at 0.6 m/s, car behind: brakes on', parked())
me.vel = vec(0, 0)
-- another AI mode (a police chase): left alone
ai.mode = 'chase'
twt.state, twt.dirState[1] = 1, -1
frame()
check('not traffic: left alone', inputs.brake == nil)
ai.mode = 'traffic'
-- the AI setting its own updateGFX again (a mode change): wrapped again next frame
local again = function() frames = frames + 1 end
ai.updateGFX = again
frame()
check('wrapped again after the AI set its own', ai.updateGFX ~= again)
-- sent forward: the stock way out
check('front(): the turn ended, forward for 2 s', G.front() == true and twt.state == 0 and internalState.egoForceGoFrontTime == 2
  and internalState.egoCannotMoveTime == 0)
-- on a junction: no backing up at all, a car behind or not; the route planned again forward, then forward
twt.reset()
others = {}
frame()
mapmgr.mapData = { graph = { j = { a = 1, b = 1, c = 1 }, a = { j = 1 } }, positions = { j = vec(3, 8), a = vec(0, -40) },
  radius = { j = 5, a = 3 } }
twt.state, twt.dirState[1] = 1, -1
geCalls = {}
simT = simT + 1
frame()
check('on a junction, nobody behind: backing up gets the brakes', parked())
check('the mod told why: the junction', geCalls[1] and geCalls[1]:find('"junction"', 1, true), geCalls[1])
check('sent out of the turn forward (the stock way out)', twt.state == 0 and internalState.egoForceGoFrontTime == 2)
-- the AI back at the same turn right away: held, no second fix yet
twt.state, twt.dirState[1] = 1, -1
internalState.egoForceGoFrontTime = 0
frame()
check('back at the turn at once: brakes, not sent forward yet', parked() and internalState.egoForceGoFrontTime == 0)
for _ = 1, 62 do twt.state, twt.dirState[1] = 1, -1 frame() end
check('still at it 3 s on: sent forward', internalState.egoForceGoFrontTime == 2)
-- the junction node 20 m away: off the junction, the turn may back up again (nobody behind)
mapmgr.mapData.positions.j = vec(0, 30)
twt.state, twt.dirState[1] = 1, -1
simT = simT + 1
frame()
check('off the junction, nobody behind: backing up allowed', inputs.brake == nil)

-- on a fast road (here: a 90 km/h limit): no turning round at all, its first swing forward too; the route planned again
-- from here, facing the car's way (its plan's reRoute flag), its blocked timer cleared
currentRoute = { path = { 'a', 'b' }, plan = {} }
mapmgr.mapData = { graph = { h1 = { h2 = { speedLimit = 25, lanes = '-+', oneWay = false } }, h2 = {} },
  positions = { h1 = vec(0, -100), h2 = vec(0, 100) }, radius = { h1 = 5, h2 = 5 } }
mapmgr.findClosestRoad = function() return 'h1', 'h2', 2 end
others = {}
twt.reset()
trafficStates.block.timer = 7
twt.state, twt.dirState[1] = 1, 1          -- (the forward swing)
geCalls = {}
simT = simT + 5
frame()
check('fast road, the forward swing of the turn: brakes on', parked())
check('the mod told why: the road', geCalls[1] and geCalls[1]:find('"road"', 1, true), geCalls[1])
check('the route planned again from here (reRoute), its blocked timer cleared, the turn ended',
  currentRoute.plan.reRoute == true and trafficStates.block.timer == 0 and twt.state == 0)
-- the AI braking into a turn at 20 m/s (its scan begun): not held at speed
twt.reset()
twt.sampleCounter = 3
me.vel = vec(0, 20)
simT = simT + 5
frame()
check('the scan of the turn begun at 20 m/s: no full brakes from the guard', inputs.brake == nil)
me.vel = vec(0, 2)
frame()
check('... at 2 m/s, rolling forward: the foot brake', inputs.brake == 1 and inputs.parkingbrake == 0)
me.vel = vec(0, 0)
twt.sampleCounter = 0
-- a 50 km/h two-lane road: the stock turn left be (nobody behind)
mapmgr.mapData.graph.h1.h2.speedLimit = 13.9
twt.state, twt.dirState[1] = 1, -1
simT = simT + 5
frame()
check('a 50 km/h road, one lane each way: turning round left be', inputs.brake == nil)
-- one lane each way but two one way ('++-'): fast
mapmgr.mapData.graph.h1.h2.lanes = '++-'
twt.state, twt.dirState[1] = 1, -1
simT = simT + 5
frame()
check('two lanes one way: no turning round', parked())
-- a one-way road
mapmgr.mapData.graph.h1.h2.lanes, mapmgr.mapData.graph.h1.h2.oneWay = '+', true
twt.state, twt.dirState[1] = 1, -1
simT = simT + 5
frame()
check('a one-way road: no turning round', parked())
-- the road far off (over 15 m): not the car's
mapmgr.findClosestRoad = function() return 'h1', 'h2', 30 end
twt.state, twt.dirState[1] = 1, -1
simT = simT + 5
frame()
check('no road within 15 m: left be', inputs.brake == nil)
mapmgr.findClosestRoad = nil
twt.reset()
frame()

-- the turn lanes loaded: run after each AI frame, from the same wrapper; their errors kept on them
local applied = 0
beamngEarth_trafficstyles_turnLanes = { apply = function() applied = applied + 1 end }
frame()
check('the turn lanes set after the AI frame', applied == 1)
beamngEarth_trafficstyles_turnLanes.apply = function() error('boom') end
frame()
check('a turn lanes error kept on them, the guard goes on', beamngEarth_trafficstyles_turnLanes.err ~= nil and G.err == nil)
beamngEarth_trafficstyles_turnLanes = nil

-- another ai.lua swapped in (Earth's winter one) and back
do
  local stock, n1, n2 = ai, 0, 0
  local stockUpd = function() n1 = n1 + 1 end
  ai.updateGFX = stockUpd
  frame()
  local twt = { state = 0, reset = function() n2 = n2 + 1 end }
  local currentRoute = { plan = {} }
  local other = 0
  ai = { mode = 'traffic', updateGFX = function() other = other + 1 return twt.state end, reset = function() end, dumpCurrentRoute = function() return currentRoute end }
  frame()
  check('swapped: the other ai runs, the first has its own update back', other == 1 and stock.updateGFX == stockUpd)
  check('swapped: planned again on its route, its turn ended', G.replan() and currentRoute.plan.reRoute == true and n2 == 1)
  ai = stock
  local was = n1
  frame()
  check('swapped back: the stock one runs, once a frame', n1 == was + 1 and other == 1)
  ai.updateGFX = again
  frame()
end

-- unloaded: the AI's own update back
G.onExtensionUnloaded()
check('unloaded: ai.updateGFX given back', ai.updateGFX == again)
check('no errors inside', G.err == nil, G.err)

print(pass .. ' passed, ' .. fail .. ' failed')
if fail > 0 then os.exit(1) end
