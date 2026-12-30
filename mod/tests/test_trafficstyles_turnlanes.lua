-- The in-car turn lanes (lua/vehicle/extensions/beamngEarth/trafficstyles/turnLanes.lua) with the car's Lua mocked.
-- luajit mod/tests/test_trafficstyles_turnlanes.lua  (traffic driver styles, ported from the add-on's tests)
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
function V:setAddScaled(a, n, s) self.x, self.y, self.z = a.x + n.x * s, a.y + n.y * s, a.z + n.z * s end

-- a road north (y up) with junctions: J1 at y 100 (on north: straight), J2 at y 200 (turn east: right), J3 at y 300
local positions = { s = P(0, 0), a = P(0, 50), j1 = P(0, 100), b = P(0, 150), j2 = P(0, 200), e = P(60, 200), w = P(-60, 200),
  j1e = P(40, 100), j1w = P(-40, 100), n = P(0, 260), seam = P(0.05, 200.02), e2 = P(120, 200), c = P(0, 180) }
local graph = { s = { a = 1 }, a = { s = 1, j1 = 1 }, j1 = { a = 1, b = 1, j1e = 1, j1w = 1 }, b = { j1 = 1, j2 = 1 },
  j2 = { b = 1, e = 1, w = 1, n = 1 }, e = { j2 = 1, e2 = 1 }, w = { j2 = 1 }, n = { j2 = 1 }, e2 = { e = 1 } }

local TL = require('beamngEarth/trafficstyles/turnLanes')

-- turnAhead
check('right turn at J2, 100 m from b', TL.turnAhead({ 's', 'a', 'j1', 'b', 'j2', 'e' }, 4, positions, graph, 100) == 1)
check('left turn at J2', TL.turnAhead({ 's', 'a', 'j1', 'b', 'j2', 'w' }, 4, positions, graph, 100) == -1)
check('straight on through J2: none', TL.turnAhead({ 's', 'a', 'j1', 'b', 'j2', 'n' }, 4, positions, graph, 100) == nil)
check('straight through J1, the turn at J2 further on: found', TL.turnAhead({ 's', 'a', 'j1', 'b', 'j2', 'e' }, 2, positions, graph, 160) == 1)
check('the turn past the look-ahead: none', TL.turnAhead({ 's', 'a', 'j1', 'b', 'j2', 'e' }, 1, positions, graph, 100) == nil)
check('a bend at a plain node (no junction): none', TL.turnAhead({ 'j2', 'e', 'e2' }, 2, positions, graph, 100) == nil)
local g2 = {}
for k, v in pairs(graph) do g2[k] = v end
g2.j2 = { b = 1, seam = 1, w = 1, n = 1 } g2.seam = { j2 = 1, e = 1 } g2.e = { seam = 1, e2 = 1 }
check('a seam just past the junction: the turn still seen', TL.turnAhead({ 'b', 'j2', 'seam', 'e' }, 1, positions, g2, 100) == 1)

-- the junction node itself (junctionLane): a right turn off a 4-lane one-way road (b -> j2, radius 6: lanes 3 m) into a
-- narrow road east; the AI's node along the mean normal (0.707, -0.707), 3 m out (2.1 m across the road in)
local jg = { b = { j2 = { lanes = '++++', inNode = 'b' } }, j2 = { b = 1, e = { lanes = '-+', inNode = 'j2' }, w = { lanes = '-+', inNode = 'j2' }, n = 1 },
  e = { j2 = 1 }, w = { j2 = 1 }, n = { j2 = 1 } }
local jr = { b = 6, j2 = 6 }
local function jnode(nx, ny, lat) local k = math.sqrt(nx * nx + ny * ny) return { posOrig = P(0, 200), pos = P(0, 200), normal = P(nx / k, ny / k), lateralXnorm = lat, halfWidth = 8.49 } end
local nd = jnode(1, -1, 3)
local jt = TL.junctionLane(nd, { 'b', 'j2', 'e' }, 2, positions, jg, jr)
check('junction, right turn: the turn point kept by the right lane', jt == 1 and math.abs(nd.lateralXnorm - 5.30) < 0.02
  and math.abs(nd.pos.x - 3.75) < 0.02 and math.abs(nd.pos.y - 196.25) < 0.02, nd.lateralXnorm)
check('junction: its lane limits round it', math.abs(nd.laneLimLeft - 3.80) < 0.02 and math.abs(nd.laneLimRight - 6.80) < 0.02, nd.laneLimLeft)
nd = jnode(1, 1, -1)
check('junction, left turn: kept by the left lane', TL.junctionLane(nd, { 'b', 'j2', 'w' }, 2, positions, jg, jr) == -1
  and math.abs(nd.lateralXnorm + 5.30) < 0.02, nd.lateralXnorm)
nd = jnode(1, -1, 6)
check('junction: already by the right lane, left be', TL.junctionLane(nd, { 'b', 'j2', 'e' }, 2, positions, jg, jr) == nil and nd.lateralXnorm == 6)
nd = jnode(1, 0, -2)
check('junction, straight on: left be', TL.junctionLane(nd, { 'b', 'j2', 'n' }, 2, positions, jg, jr) == nil and nd.lateralXnorm == -2)
local jg1 = { b = { j2 = { lanes = '-+', inNode = 'b' } }, j2 = jg.j2, e = jg.e, w = jg.w, n = jg.n }
nd = jnode(1, -1, -3)
check('junction off a road of one lane its way: left be', TL.junctionLane(nd, { 'b', 'j2', 'e' }, 2, positions, jg1, jr) == nil and nd.lateralXnorm == -3)
nd = jnode(1, -1, 3)
check('junction, the road width unknown: left be', TL.junctionLane(nd, { 'b', 'j2', 'e' }, 2, positions, jg, {}) == nil)

-- pickLane ('+' our way; 1 = leftmost)
check('right turn, "--++": lane 4', TL.pickLane('--++', 1) == 4)
check('left turn, "--++": lane 3', TL.pickLane('--++', -1) == 3)
check('right turn, "+++": lane 3; left: lane 1', TL.pickLane('+++', 1) == 3 and TL.pickLane('+++', -1) == 1)
check('one lane our way: nothing to pick', TL.pickLane('-+', 1) == nil)
check('no turn: nothing', TL.pickLane('+++', nil) == nil)

-- the lanes as the AI flips them (ai.lua getEdgeLaneConfig)
local lg = { a = { b = { lanes = '++-', inNode = 'b' } } }
check('lanes kept the other way round: flipped', TL._lanesInto(lg, 'a', 'b') == '+--')
lg.a.b.inNode = 'a'
check('lanes kept our way: as they are', TL._lanesInto(lg, 'a', 'b') == '++-')

-- apply: the plan after an AI frame. A road s - a - b - c - J2 with three lanes north ('+++', kept from the south end),
-- J2 a junction; the car at s.
local function edge(x, y, lanes) return { lanes = lanes or '+++', inNode = x, outNode = y } end
local function road(lanesAB)
  local g = {}
  local function link(x, y, l) g[x] = g[x] or {} g[y] = g[y] or {} local e = edge(x, y, l) g[x][y], g[y][x] = e, e end
  link('s', 'a') link('a', 'b', lanesAB) link('b', 'c') link('c', 'j2') link('j2', 'e') link('j2', 'w') link('j2', 'n')
  return g
end
local car = { pos = P(0, 0), vel = P(0, 0) }
obj = { getPosition = function() return car.pos end, getVelocity = function() return car.vel end }
objectId = 1
local objects = {}
mapmgr = { getObjects = function() return objects end }
local currentRoute
local bindContext
local function bindAiDebugContext() return currentRoute end
package.loaded.aiDebugDraw = { setContextBinder = function(fn) bindContext = fn end }
package.loaded.aiDebugDraw.setContextBinder(bindAiDebugContext)
ai = { mode = 'traffic' }
-- plan nodes in the leftmost lane (half width 6: lanes 4 m, lane 1 centre at -4); east is +x (the AI's normal, right)
local function node(idx, id)
  local p = positions[id]
  local nd = { pathidx = idx, posOrig = P(p.x, p.y), normal = P(1, 0), halfWidth = 6, laneLimLeft = -6, laneLimRight = -2,
    lateralXnorm = -4, pos = P(p.x - 4, p.y), nextNodeInPath = 'x', rangeLeft = 0, rangeRight = 1, rangeLaneCount = 3,
    rangeBestLane = 0 }
  return nd
end
local function plan(path)
  local pl = { node(1, path[1]) }
  for i = 2, #path do pl[i] = node(i, path[i]) end
  pl[#pl].nextNodeInPath = nil
  pl.planCount = #pl
  currentRoute = { path = path, plan = pl }
  return pl
end
mapmgr.mapData = { positions = positions, graph = road() }

local pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('a right turn ahead: node a (50 m off) in the rightmost lane', pl[2].lateralXnorm == 4 and pl[2].laneLimLeft == 2
  and pl[2].laneLimRight == 6 and pl[2].pos.x == 4 and pl[2].pos.y == 50, pl[2].lateralXnorm)
check('b and c too', pl[3].lateralXnorm == 4 and pl[4].lateralXnorm == 4)
check('its lane within the range set too (0 = leftmost)', pl[2].rangeBestLane == 2, pl[2].rangeBestLane)
check('the junction node itself left to the AI', pl[5].lateralXnorm == -4)
check('the car\'s own node left alone', pl[1].lateralXnorm == -4)
-- a node the AI put in between c and the junction (no next path node; its pathidx the junction's): moved too
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
local mid = node(5, 'j2')
mid.posOrig, mid.pos, mid.nextNodeInPath = P(0, 190), P(-4, 190), nil
table.insert(pl, 5, mid)
pl.planCount = #pl
TL.apply()
check('a node between c and the junction: moved', mid.lateralXnorm == 4, mid.lateralXnorm)
check('the junction node itself still left to the AI', pl[6].lateralXnorm == -4)
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
-- looked at once only
pl[2].lateralXnorm = -4
TL.apply()
check('a node looked at once only', pl[2].lateralXnorm == -4)

pl = plan({ 's', 'a', 'b', 'c', 'j2', 'w' })
TL.apply()
check('a left turn ahead: the leftmost lane (already there: left be)', pl[2].lateralXnorm == -4 and pl[3].lateralXnorm == -4)
for i = 2, 4 do pl[i].tdsKey = nil pl[i].lateralXnorm = 4 end
pl[2].posOrig.x = 0.01         -- (a new key)
TL.apply()
check('a left turn ahead from the right lane: leftmost', pl[2].lateralXnorm == -4, pl[2].lateralXnorm)

pl = plan({ 's', 'a', 'b', 'c', 'j2', 'n' })
TL.apply()
check('straight on: the stock lane', pl[2].lateralXnorm == -4 and pl[3].lateralXnorm == -4)

-- too near the car: left alone (no swerve)
car.pos = P(0, 40)
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('a node 10 m ahead: left alone', pl[2].lateralXnorm == -4 and pl[3].lateralXnorm == 4)
-- at 20 m/s: 50 m at least
car.pos, car.vel = P(0, 10), P(0, 20)
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('at 20 m/s a node 40 m ahead: left alone', pl[2].lateralXnorm == -4 and pl[3].lateralXnorm == 4)
car.pos, car.vel = P(0, 0), P(0, 0)

-- the rightmost lane taken near node a (a car 5 m behind it, in that lane): a left be, looked at again next frame
objects = { [1] = { pos = P(-4, 0), active = true }, [7] = { pos = P(4, 45), active = true } }
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('the lane taken near a node: left be', pl[2].lateralXnorm == -4 and pl[3].lateralXnorm == 4, pl[2].lateralXnorm)
check('our own car not counted', pl[3].lateralXnorm == 4)
objects[7].pos = P(4, 20)        -- (gone on past: 30 m behind node a)
TL.apply()
check('the lane free again: moved on the next frame', pl[2].lateralXnorm == 4, pl[2].lateralXnorm)
objects[7].pos = P(-4, 50)       -- (a car in our own lane does not matter)
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('a car in another lane: not in the way', pl[2].lateralXnorm == 4)
objects = {}

-- the lanes change at a node (in '+++', out '++++'): left to the AI
mapmgr.mapData.graph = road('++++')
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('lanes in and out differ: left to the AI', pl[2].lateralXnorm == -4 and pl[3].lateralXnorm == -4 and pl[4].lateralXnorm == 4)
-- one lane our way
mapmgr.mapData.graph = road()
for _, x in pairs(mapmgr.mapData.graph) do for _, e in pairs(x) do e.lanes = '-+' end end
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('one lane our way: left alone', pl[2].lateralXnorm == -4)
-- not traffic
mapmgr.mapData.graph = road()
ai.mode = 'chase'
pl = plan({ 's', 'a', 'b', 'c', 'j2', 'e' })
TL.apply()
check('another AI mode: left alone', pl[2].lateralXnorm == -4)
ai.mode = 'traffic'
-- no route yet
currentRoute = nil
check('no route: nothing', pcall(TL.apply))
check('changes counted', (TL.changed or 0) >= 4, TL.changed)


-- lane-change guard: a route lane change waits while the target lane has a car beside or closing from behind
do
  local N = P(0, 1)
  local function o(x, y, v, dy) return { pos = P(x, y), dirVec = P(0, dy or 1), vel = P(0, (dy or 1) * v), active = true } end
  local pos, vel = P(0, 0), P(0, 25)
  check('guard: beside on the right', TL.sideBusy(pos, N, vel, 4.6, 1, { [2] = o(3.6, 0, 25) }, 1) == 2)
  do   -- a semi ahead in the lane moved into: its position 20 m on, its box right beside
    local function lenOf(id) return id == 2 and 21 or 4.6 end
    check('guard: beside a semi\'s box', TL.sideBusy(pos, N, vel, 4.6, 1, { [2] = o(3.6, 20, 25) }, 1, lenOf) == 2)
    check('guard: a car that far on is not in the way', TL.sideBusy(pos, N, vel, 4.6, 1, { [3] = o(3.6, 20, 25) }, 1, lenOf) == nil)
  end
  check('guard: the left free', TL.sideBusy(pos, N, vel, 4.6, -1, { [2] = o(3.6, 0, 25) }, 1) == nil)
  check('guard: 30 m back 11 m/s faster', TL.sideBusy(pos, N, vel, 4.6, -1, { [2] = o(-3.6, -30, 36) }, 1) == 2)
  check('guard: 40 m back at our speed', TL.sideBusy(pos, N, vel, 4.6, -1, { [2] = o(-3.6, -40, 25) }, 1) == nil)
  check('guard: 10 m back slower: under its 1 s gap (the Mini, 2026-12-11)', TL.sideBusy(pos, N, vel, 4.6, -1, { [2] = o(-3.6, -10, 22) }, 1) == 2)
  check('guard: 30 m back slower: past its gap', TL.sideBusy(pos, N, vel, 4.6, -1, { [2] = o(-3.6, -32, 22) }, 1) == nil)
  check('guard: oncoming', TL.sideBusy(pos, N, vel, 4.6, 1, { [2] = o(3.6, 0, 25, -1) }, 1) == nil)
  check('guard: two lanes over', TL.sideBusy(pos, N, vel, 4.6, 1, { [2] = o(7.4, 0, 25) }, 1) == nil)
  check('guard: ourselves', TL.sideBusy(pos, N, vel, 4.6, 1, { [1] = o(3.6, 0, 25) }, 1) == nil)

  local sent
  car.pos, car.vel = P(0, 0), P(0, 25)
  obj.getDirectionVector = function() return P(0, 1) end
  obj.getId = function() return 1 end
  obj.queueGameEngineLua = function(_, s) sent = s end
  for k in pairs(objects) do objects[k] = nil end
  objects[2] = o(-3.6, -2, 25)
  positions.far = P(0, 300)
  local lc = { pathIdx = 2, side = -1 }
  local r = { path = { 's', 'far' }, laneChanges = { lc } }
  TL.guardLaneChange(r)
  check('guard: held', lc.side == 0 and lc.tdsSide == -1, lc.side)
  check('guard: reported', sent and sent:find('onLaneHold%(1, 2, %-1'), sent)
  objects[2] = o(-3.6, 40, 25)
  TL.guardLaneChange(r)
  check('guard: given back once clear', lc.side == -1 and lc.tdsSide == nil, lc.side)
  -- still taken at the fork: a new route, no late lane change
  local replans = 0
  beamngEarth_trafficstyles_revGuard = { replan = function() replans = replans + 1 return true end }
  objects[2] = o(-3.6, -2, 25)
  positions.far = P(0, 40)
  TL.guardLaneChange(r)
  check('guard: taken at the fork: no lane change', lc.side == 0, lc.side)
  check('guard: taken at the fork: a new route', replans == 1 and TL.guard.replans == 1, replans)
  check('guard: reported as a replan', sent and sent:find('"replan"', 1, true), sent)
  TL.guardLaneChange(r)
  check('guard: once per lane change', replans == 1, replans)
  objects[2] = o(-3.6, 40, 25)
  TL.guardLaneChange(r)
  check('guard: not given back after the replan', lc.side == 0, lc.side)
  -- free at the fork: the stock lane change
  local lc2 = { pathIdx = 2, side = 1 }
  objects[2] = nil
  TL.guardLaneChange({ path = { 's', 'far' }, laneChanges = { lc2 } })
  check('guard: free at the fork: left alone', lc2.side == 1 and replans == 1, lc2.side)
  beamngEarth_trafficstyles_revGuard = nil
  check('guard: one hold', TL.guard.holds == 1, TL.guard.holds)
end

-- U-turns off a fast road: a crossing through the median (BeamNG.Earth, AH7 2026-12-10) is not driven
do
  local pos = { s = P(0, 0), a = P(0, 50), j = P(0, 100), n = P(0, 160), w = P(-60, 100), u1 = P(-5, 96), u2 = P(-10, 60),
    u3 = P(-10, 0) }
  local g = { s = { a = 1 }, a = { s = 1, j = 1 }, j = { a = 1, n = 1, w = 1, u1 = 1 }, n = { j = 1 }, w = { j = 1 },
    u1 = { j = 1, u2 = 1 }, u2 = { u1 = 1, u3 = 1 }, u3 = { u2 = 1 } }
  local d, deg = TL.uturnAhead({ 's', 'a', 'j', 'u1', 'u2', 'u3' }, 1, pos, g, 400)
  check('uturn: the crossing through the median found', d and math.abs(d - 100) < 1 and deg > 150, tostring(d) .. ' ' .. tostring(deg))
  check('uturn: a left turn is not one', TL.uturnAhead({ 's', 'a', 'j', 'w' }, 1, pos, g, 400) == nil)
  check('uturn: straight on is not one', TL.uturnAhead({ 's', 'a', 'j', 'n' }, 1, pos, g, 400) == nil)
  check('uturn: past the look-ahead: none', TL.uturnAhead({ 's', 'a', 'j', 'u1', 'u2', 'u3' }, 1, pos, g, 60) == nil)

  local replans = 0
  beamngEarth_trafficstyles_revGuard = { replan = function() replans = replans + 1 return true end }
  local sentU
  obj.queueGameEngineLua = function(_, s2) sentU = s2 end
  local savedMd = mapmgr.mapData
  mapmgr.mapData = { positions = pos, graph = g }
  local fast = { path = { 's', 'a', 'j', 'u1', 'u2', 'u3' }, plan = { {}, { pathidx = 1, roadSpeedLimit = 27.8 } } }
  TL.avoidUturn(fast)
  check('uturn: on a 100 km/h road the route is planned again', replans == 1 and sentU and sentU:find('onUturnAhead', 1, true), sentU)
  TL.avoidUturn(fast)
  check('uturn: not again at once', replans == 1, replans)
  local slow = { path = fast.path, plan = { {}, { pathidx = 1, roadSpeedLimit = 13.9 } } }
  TL.UTURN_EVERY_S = -1
  TL.avoidUturn(slow)
  check('uturn: on a 50 km/h street it stays', replans == 1, replans)
  TL.UTURN_EVERY_S = 2
  mapmgr.mapData = savedMd
  beamngEarth_trafficstyles_revGuard = nil
end

-- a route folded back on itself (unfold)
do
  local ps, ts = { 'x', 'y' }, { intersection = { startIdx = 9 } }
  local function resetInternalStates() return ps, ts end
  local trafficPathState, trafficStates = ps, ts
  resetInternalStates = function() return trafficPathState, trafficStates end
  local fp = {}
  for k = 0, 9 do fp['r' .. k] = P(0, k * 100) end
  local ends = 10
  local prevAi, prevMap, prevObj = ai, mapmgr, obj
  ai = { mode = 'traffic', reset = function() return resetInternalStates() end,
    roadNaturalContinuation = function(_, b) local k = tonumber(b:sub(2)) return k + 1 < ends and 'r' .. (k + 1) or nil end }
  mapmgr = { mapData = { positions = fp, graph = {} } }
  local sentGE = {}
  obj = { getPosition = function() return P(0, 50) end, getId = function() return 5 end, queueGameEngineLua = function(_, s) sentGE[#sentGE + 1] = s end }
  local function route(lastPlan)
    return { path = { 'r0', 'r1', 'r2', 'r3', 'r4', 'r3', 'r2' }, plan = { {}, { pathidx = 2 }, { pathidx = lastPlan }, planCount = 3 },
      pathLength = { 0, 100, 200, 300, 400, 500, 600 }, laneChanges = { { pathIdx = 5, side = 1 } }, lastLaneChangeIdx = 6 }
  end
  check('fold: found', TL.foldAt(route(3).path, 2) == 5 and TL.foldAt({ 'r0', 'r1', 'r2' }, 2) == nil)
  local r = route(3)
  check('fold: cut', TL.unfold(r) == 'cut')
  check('fold: the road on instead, 400 m of it', table.concat(r.path, ' ') == 'r0 r1 r2 r3 r4 r5 r6 r7 r8', table.concat(r.path, ' '))
  check('fold: its lane change gone, the lengths from there on worked out again', #r.laneChanges == 0 and #r.pathLength == 5 and r.lastLaneChangeIdx == 5)
  check('fold: the AI goes on from the new end', table.concat(ps, ' ') == 'r3 r4 r5 r6 r7 r8', table.concat(ps, ' '))
  check('fold: junctions looked for from there again', ts.intersection.startIdx == 5)
  check('fold: the game told', sentGE[1] and sentGE[1]:find('onRouteFold%(%d+, 350, "cut"%)') ~= nil, sentGE[1])
  check('fold: nothing more to do', TL.unfold(r) == nil)
  local replans = 0
  beamngEarth_trafficstyles_revGuard = { replan = function() replans = replans + 1 return true end }
  r = route(6)
  check('fold inside the plan already: a new route', TL.unfold(r) == 'replan' and replans == 1 and #r.path == 7)
  beamngEarth_trafficstyles_revGuard = nil
  ends = 5
  r = route(3)
  check('fold where the road ends: left be', TL.unfold(r) == nil and #r.path == 7)
  ai, mapmgr, obj = prevAi, prevMap, prevObj
end

-- the plan's lane after a lane change (keepLane)
do
  local function nd(lat, best, open, rl, n, hw)
    return { lateralXnorm = lat, rangeBestLane = best, lanesOpen = open, rangeLeft = rl or 0, rangeRight = 1, rangeLaneCount = n or 4, halfWidth = hw or 7.2 }
  end
  local plan = { {}, nd(5.4, 2, true), nd(1.8, 2, true), nd(3.6, 2, true), nd(5.4, 2, nil), nd(1.9, 0, true, 0.5, 1, 3.6), planCount = 6 }
  check('lane kept: two nodes put right', TL.keepLane(plan) == 2)
  check('lane kept: moved over, the new lane', plan[2].rangeBestLane == 3)
  check('lane kept: already right', plan[3].rangeBestLane == 2)
  check('lane kept: half way over, in between', math.abs(plan[4].rangeBestLane - 2.5) < 1e-6)
  check('lane kept: not a node of a lane change', plan[5].rangeBestLane == 2)
  check('lane kept: one lane this way, nothing', plan[6].rangeBestLane == 0)
  local two = { {}, nd(5.4, 0, true, 0.5, 2, 7.2), planCount = 2 }
  TL.keepLane(two)
  check('lane kept: counted from the range of its way', two[2].rangeBestLane == 1)
  check('lane kept: nothing more to do', TL.keepLane(two) == 0)
end

-- Earth's winter AI swapped in and back: the route of the ai that drives, not the binder's
do
  local prev = ai
  local currentRoute = { mine = true }
  ai = { dumpCurrentRoute = function() return currentRoute end }
  check('route: of the ai that drives', TL.route() == currentRoute)
  currentRoute = nil
  check('route: it has none, not the old one either', TL.route() == nil)
  ai = prev
end

print(pass .. ' passed, ' .. fail .. ' failed')
if fail > 0 then os.exit(1) end
