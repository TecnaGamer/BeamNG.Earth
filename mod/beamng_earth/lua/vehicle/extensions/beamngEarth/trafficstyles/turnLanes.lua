-- Traffic Driver Styles, in the car (a traffic car's own Lua): the right lane for a turn.
-- The stock AI picks each plan node's lane (ai.lua getBestLane) from where the car already is, the way of the lane
-- and a slight liking for the left lanes; the turn ahead does not come into it. An ETK 800 turned right from the far
-- left lane across the others (Moscow, 2026-12-04). The car's sandbox lets no AI local be replaced, so the plan is
-- set right after each AI frame instead (apply, run by revGuard's wrapper): a plan node with a turn at a junction
-- within LOOK_M after it (more than TURN_DEG off straight) is put in the rightmost lane of the car's way for a right
-- turn, the leftmost for a left one. That is the rule everywhere, whichever side the traffic keeps to. Straight on,
-- or with one lane its way, the stock lane stands.
local M = {}

M.LOOK_M = 150        -- how far past the node a turn is looked for (room for a lane change or two)
M.TURN_DEG = 35       -- a turn: the way out this far off the way in
M.SEG_MIN_M = 4       -- the ways in and out measured over this much road at least (short seams point any way)

M.err = nil

local function upv(f, name)
  if type(f) ~= 'function' then return nil end
  for i = 1, 200 do
    local n, v = debug.getupvalue(f, i)
    if not n then return nil end
    if n == name then return v end
  end
end

-- Pure: the number of roads at a node of graph
local function degree(graph, id)
  local n = 0
  for _ in pairs(graph[id] or {}) do n = n + 1 end
  return n
end

-- Pure-ish (positions with .x .y): the way into path[j] (from SEG_MIN_M back at least) and out of it, unit, x y
local function wayAt(path, j, positions, back)
  local p = positions[path[j]]
  local k = j
  local q
  repeat
    k = k + (back and -1 or 1)
    q = positions[path[k]]
  until not q or (q.x - p.x) ^ 2 + (q.y - p.y) ^ 2 >= M.SEG_MIN_M ^ 2
  if not q then return nil end
  local dx, dy = q.x - p.x, q.y - p.y
  if back then dx, dy = -dx, -dy end
  local l = math.sqrt(dx * dx + dy * dy)
  if l < 1e-6 then return nil end
  return dx / l, dy / l
end

-- Pure-ish: the first turn at a junction on path from index idx on, within lookM: 1 right, -1 left, nil none.
-- Straight through a junction goes on looking.
function M.turnAhead(path, idx, positions, graph, lookM)
  lookM = lookM or M.LOOK_M
  if not (path and idx and positions[path[idx]]) then return nil end
  local dist = 0
  local cosMax = math.cos(math.rad(M.TURN_DEG))
  for j = idx, #path - 1 do
    if j > idx then
      local a, b = positions[path[j - 1]], positions[path[j]]
      if not (a and b) then return nil end
      dist = dist + math.sqrt((b.x - a.x) ^ 2 + (b.y - a.y) ^ 2)
    end
    if dist > lookM then return nil end
    if j > 1 and degree(graph, path[j]) >= 3 then
      local ix, iy = wayAt(path, j, positions, true)
      local ox, oy = wayAt(path, j, positions, false)
      if ix and ox and ix * ox + iy * oy < cosMax then
        return (ix * oy - iy * ox) < 0 and 1 or -1      -- (cross < 0: clockwise, a right turn)
      end
    end
  end
  return nil
end

-- Pure-ish: the first U-turn on path from index idx on, within lookM: the heading from the way into a junction to the
-- way UTURN_SPAN_M on along the path turned more than UTURN_DEG. -> distance (m), degrees | nil.
M.UTURN_DEG = 120
M.UTURN_SPAN_M = 40
function M.uturnAhead(path, idx, positions, graph, lookM)
  if not (path and idx and positions[path[idx]]) then return nil end
  local dist = 0
  local cosMax = math.cos(math.rad(M.UTURN_DEG))
  for j = idx, #path - 1 do
    if j > idx then
      local a, b = positions[path[j - 1]], positions[path[j]]
      if not (a and b) then return nil end
      dist = dist + math.sqrt((b.x - a.x) ^ 2 + (b.y - a.y) ^ 2)
    end
    if dist > lookM then return nil end
    if j > 1 and degree(graph, path[j]) >= 3 then
      local ix, iy = wayAt(path, j, positions, true)
      -- the way out over the span: from the junction to the path node UTURN_SPAN_M on (or the last one)
      local p, run, k = positions[path[j]], 0, j
      while path[k + 1] and positions[path[k + 1]] and run < M.UTURN_SPAN_M do
        local q0, q1 = positions[path[k]], positions[path[k + 1]]
        run = run + math.sqrt((q1.x - q0.x) ^ 2 + (q1.y - q0.y) ^ 2)
        k = k + 1
      end
      local q = positions[path[k]]
      if ix and q and k > j then
        local dx, dy = q.x - p.x, q.y - p.y
        local l = math.sqrt(dx * dx + dy * dy)
        local ox, oy = wayAt(path, j, positions, false)
        local far = l > 1 and (ix * dx + iy * dy) / l < cosMax
        local sharp = ox and (ix * ox + iy * oy) < math.cos(math.rad(100))
        if far or sharp then
          local c = l > 1 and math.max(-1, math.min(1, (ix * dx + iy * dy) / l)) or -1
          return dist, math.deg(math.acos(c))
        end
      end
    end
  end
  return nil
end

-- Pure: the lane (1 = leftmost) for turn in laneConfig ('+' its way, '-' the other): the rightmost '+' for a right
-- turn, the leftmost for a left one; nil with fewer than two '+' lanes.
function M.pickLane(laneConfig, turn)
  if not (turn and type(laneConfig) == 'string') then return nil end
  local first, last, n = nil, nil, 0
  for i = 1, #laneConfig do
    if laneConfig:byte(i) == 43 then
      first = first or i
      last = i
      n = n + 1
    end
  end
  if n < 2 then return nil end
  return turn > 0 and last or first
end

-- The lanes of the road into path node id from prev, its way '+' (ai.lua getEdgeLaneConfig, as it flips them)
local function lanesInto(graph, prev, id)
  local e = graph[prev] and graph[prev][id]
  if not (e and type(e.lanes) == 'string') then return nil end
  if e.inNode == prev then return e.lanes end
  local t = {}
  for i = #e.lanes, 1, -1 do
    local b = e.lanes:byte(i)
    t[#t + 1] = b == 43 and '-' or b == 45 and '+' or '0'
  end
  return table.concat(t)
end
M._lanesInto = lanesInto

-- The junction itself: the AI puts a path node with roads of 3 or more on the lane of the narrower of the roads in and
-- out, along the mean of their normals (ai.lua planAhead, "retain the narrowest range"). A right turn from the right lane
-- of a wide road into a narrow two-way one (one lane each way) got its turn point ~3 m left of the right lane, and the
-- car swung into the next lane before the turn, into the car there (Moscow, prospekt Mira, 2026-12-06: a Lansdale and
-- an ETK). Pure-ish (nd: the plan node, with posOrig, normal, lateralXnorm, halfWidth; positions/graph/radius the map's):
-- for a turn at path node idx off a road of two lanes or more its way, the node is kept no further than JUNC_SLACK of a
-- lane across from the lane for the turn (the rightmost for a right turn, the leftmost for a left one), measured across
-- the road in. Returns the turn (1 / -1) when it moved the node.
M.JUNC_SLACK = 0.25
function M.junctionLane(nd, path, idx, positions, graph, radius)
  local id, prev = path[idx], path[idx - 1]
  if not (id and prev and nd and nd.normal and nd.posOrig and nd.halfWidth) then return nil end
  if degree(graph, id) < 3 or not path[idx + 1] then return nil end
  local ix, iy = wayAt(path, idx, positions, true)
  local ox, oy = wayAt(path, idx, positions, false)
  if not (ix and ox) or ix * ox + iy * oy >= math.cos(math.rad(M.TURN_DEG)) then return nil end
  local turn = (ix * oy - iy * ox) < 0 and 1 or -1
  local lanes = lanesInto(graph, prev, id)
  local want = lanes and M.pickLane(lanes, turn)
  if not want then return nil end
  local r = radius and tonumber(radius[prev]) or nil
  if not (r and r > 0) then return nil end
  local w = 2 * r / #lanes
  local target = -r + (want - 0.5) * w                       -- (the turn lane's middle, across the road in: + right)
  local rx, ry = iy, -ix                                     -- (right of the way in)
  local dotN = nd.normal.x * rx + nd.normal.y * ry           -- (the node's normal across the road in)
  if dotN < 0.2 then return nil end
  local across = (nd.lateralXnorm or 0) * dotN
  local lat
  if turn > 0 and across < target - M.JUNC_SLACK * w then lat = (target - M.JUNC_SLACK * w) / dotN
  elseif turn < 0 and across > target + M.JUNC_SLACK * w then lat = (target + M.JUNC_SLACK * w) / dotN end
  if not lat then return nil end
  local hw = nd.halfWidth
  lat = math.max(-hw, math.min(hw, lat))
  nd.tdsFrom = nd.lateralXnorm or 0
  nd.lateralXnorm = lat
  nd.laneLimLeft, nd.laneLimRight = math.max(-hw, lat - 0.5 * w), math.min(hw, lat + 0.5 * w)
  if nd.pos and nd.pos.setAddScaled then nd.pos:setAddScaled(nd.posOrig, nd.normal, lat) end
  return turn
end

-- the AI's current route: through the debug-draw binder, which holds it (read only: the car's sandbox lets no
-- upvalue be set)
-- BeamNG.Earth swaps the car's `ai` for one of its own on ice and back again (winterAi.lua), and the binder stays with
-- the one loaded last: so the route of the `ai` that drives now (its own dumpCurrentRoute holds it) comes first. In game
-- 2026-12-28, 2 of 8 cars drove by the stock AI while the binder gave a route of the winter one, minutes old: no signals
-- for their turns and no turn lanes.
local function route()
  local f = ai and ai.dumpCurrentRoute
  if type(f) == 'function' then
    for i = 1, 60 do
      local n, v = debug.getupvalue(f, i)
      if not n then break end
      if n == 'currentRoute' then return v end
    end
  end
  local dd = package.loaded.aiDebugDraw
  local binder = dd and upv(dd.setContextBinder, 'bindContext')
  return binder and upv(binder, 'currentRoute')
end
M.route = route     -- (turnSignals.lua reads it too)

-- Another car in the lane at plan node nd (lateral x, lane width w): BUSY_BACK_M behind it to BUSY_AHEAD_M ahead
M.BUSY_BACK_M = 25
M.BUSY_AHEAD_M = 10
local function laneBusy(nd, x, w, objs)
  local nx, ny = nd.normal.x, nd.normal.y
  for oid, o in pairs(objs) do
    if oid ~= objectId and o.pos and o.active ~= false then
      local rx, ry = o.pos.x - nd.posOrig.x, o.pos.y - nd.posOrig.y
      local along = -rx * ny + ry * nx         -- (the way of travel: the normal, which points right, turned left)
      if along > -M.BUSY_BACK_M and along < M.BUSY_AHEAD_M and math.abs(rx * nx + ry * ny - x) < 0.5 * w + 1 then
        return true
      end
    end
  end
  return false
end
M._laneBusy = laneBusy

-- Lane-change guard (2026-12-10 drive, M-30: "one changed lanes right into me"). Where the route leaves the road's
-- natural continuation ai.lua plans a lane change (route.laneChanges) up to 600 m ahead at speed and looks at the target
-- lane only within 100 m of the fork and only from 1.2 car lengths behind: a car coming up fast behind in that lane, or
-- one beside us further from the fork, is not seen. While one is there the lane change waits (its side set to 0, given
-- back once the lane is clear). Still taken within GUARD_EXIT_M of the fork: the car plans a new route from where it
-- is (revGuard.replan) instead of changing lanes late. (First version gave it back to the stock check there: a Roamer
-- held from moving left for the player braked for its left turn in the right lane, then moved over at 40 km/h 60 m
-- before the turn into a VAZ coming up in that lane, which the stock check, 1.2 car lengths back, did not see; in game
-- 2026-12-10, AH7 Uzbekistan.)
M.GUARD_ON = true
M.GUARD_BEHIND_S = 3.0      -- a car closing from behind this many seconds back keeps the lane closed
M.GUARD_BEHIND_M = 4        -- and always this much behind our rear
M.GUARD_AHEAD_M = 6         -- ahead of our front
-- ... and a car behind in that lane keeps it closed until it is GUARD_GAP_S of its own speed back: 2026-12-11, a Mini
-- held from moving in front of the player (22 m/s, the Mini faster) was let go once he was 8.6 m behind, moved over 9 m
-- in front of him braking for a slow car, and he ran into it.
M.GUARD_GAP_S = 1.0
M.GUARD_LAT_MIN, M.GUARD_LAT_MAX = 1.2, 6.5
M.GUARD_EXIT_M = 60
M.guard = { holds = 0, frees = 0, replans = 0, noReplan = 0 }

-- Pure: the first object in the target lane (side +1 right, -1 left) of a car at pos heading dir moving at vel,
-- length len; objects {id = {pos, vel, dirVec}}. Returns id, along (m, + ahead), closing (m/s, + when it is faster).
-- lenOf(id) (optional): the other one's length; a semi's position is just behind its nose, its box 18 m back from there
M.LONG_M, M.NOSE_M = 15, 2.5
function M.sideBusy(pos, dir, vel, len, side, objects, selfId, lenOf)
  if not (pos and dir and objects and side and side ~= 0) then return nil end
  local dx, dy = dir.x, dir.y
  local dn = math.sqrt(dx * dx + dy * dy)
  if dn < 1e-6 then return nil end
  dx, dy = dx / dn, dy / dn
  local rx, ry = dy, -dx                      -- right of the heading (z up)
  local evA = vel and (vel.x * dx + vel.y * dy) or 0
  len = len or 4.6
  for id, v in pairs(objects) do
    local p, vd = v.pos, v.dirVec
    if id ~= selfId and p and vd and v.active ~= false and (vd.x * dx + vd.y * dy) > 0.7
        and math.abs((p.z or 0) - (pos.z or 0)) < 4 then
      local ox, oy = p.x - pos.x, p.y - pos.y
      local lat = (ox * rx + oy * ry) * side
      if lat > M.GUARD_LAT_MIN and lat < M.GUARD_LAT_MAX then
        local along = ox * dx + oy * dy
        local ovA = v.vel and (v.vel.x * dx + v.vel.y * dy) or evA
        local closing = ovA - evA
        local behind = len + M.GUARD_BEHIND_M + math.max(0, closing) * M.GUARD_BEHIND_S + math.max(0, ovA) * M.GUARD_GAP_S
        local ahead = len + M.GUARD_AHEAD_M + math.max(0, -closing)
        if along >= ahead and along < ahead + 30 and lenOf then
          local okL, l = pcall(lenOf, id)
          if okL and type(l) == 'number' and l >= M.LONG_M then ahead = ahead + l - M.NOSE_M end
        end
        if along > -behind and along < ahead then return id, along, closing end
      end
    end
  end
  return nil
end

function M.guardLaneChange(r)
  if not M.GUARD_ON then return end
  local lc = r and r.laneChanges and r.laneChanges[1]
  if not lc then return end
  if lc.tdsSide and lc.side ~= 0 then lc.tdsSide = nil end    -- the AI set a side itself meanwhile
  local side = lc.tdsSide or lc.side
  if not side or side == 0 then return end
  local pos, dir, vel = obj:getPosition(), obj:getDirectionVector(), obj:getVelocity()
  local md = mapmgr.mapData
  local ex = md and md.positions and r.path and md.positions[r.path[lc.pathIdx or 0] or '']
  local nearExit = ex and ((ex.x - pos.x) ^ 2 + (ex.y - pos.y) ^ 2) < M.GUARD_EXIT_M ^ 2
  M.len = M.len or (obj.getInitialLength and obj:getInitialLength()) or 4.6
  local id, along, closing = M.sideBusy(pos, dir, vel, M.len, side, mapmgr.getObjects() or {}, objectId,
    obj.getObjectInitialLength and function(oid) return obj:getObjectInitialLength(oid) end or nil)
  if id and nearExit then
    -- the lane never came free before the fork: a new route from here, not a late lane change
    if not lc.tdsReplan then
      lc.tdsReplan = true
      lc.tdsSide, lc.side = lc.tdsSide or side, 0
      local rg = rawget(_G, 'beamngEarth_trafficstyles_revGuard')
      local okR, did = false, false
      if rg and type(rg.replan) == 'function' then okR, did = pcall(rg.replan) end
      if okR and did then M.guard.replans = M.guard.replans + 1 else M.guard.noReplan = M.guard.noReplan + 1 end
      obj:queueGameEngineLua(string.format(
        'if beamngEarth_trafficstyles and beamngEarth_trafficstyles.onLaneHold then beamngEarth_trafficstyles.onLaneHold(%d, %d, %d, %.1f, %.1f, %s) end',
        objectId or obj:getId(), tonumber(id) or -1, side, along or 0, closing or 0, (okR and did) and '"replan"' or '"noReplan"'))
    end
  elseif id then
    if not lc.tdsSide then
      lc.tdsSide, lc.side = side, 0
      M.guard.holds = M.guard.holds + 1
      obj:queueGameEngineLua(string.format(
        'if beamngEarth_trafficstyles and beamngEarth_trafficstyles.onLaneHold then beamngEarth_trafficstyles.onLaneHold(%d, %d, %d, %.1f, %.1f) end',
        objectId or obj:getId(), tonumber(id) or -1, side, along or 0, closing or 0))
    end
  elseif lc.tdsSide and not lc.tdsReplan then
    lc.side, lc.tdsSide = lc.tdsSide, nil
    M.guard.frees = M.guard.frees + 1
  end
end

-- No U-turns off a fast road (2026-12-10, AH7 Uzbekistan: BeamNG.Earth's graph has crossings through the median of a
-- 100 km/h road; a traffic car routed through one braked from 100 to 15 km/h on the road and moved into the fast lane
-- in front of the player, who hit it). A route with a U-turn within UTURN_LOOK_M while the road ahead is a fast one
-- (UTURN_FAST_MS) is planned again from where the car is (revGuard.replan, at most every UTURN_EVERY_S).
M.UTURN_LOOK_M = 400
M.UTURN_FAST_MS = 19          -- about 70 km/h
M.UTURN_EVERY_S = 2
M.uturns = { replans = 0, seen = 0 }
local uturnAt = -1e9
function M.avoidUturn(r)
  local plan, path = r.plan, r.path
  local md = mapmgr.mapData
  local p2 = plan and plan[2]
  if not (p2 and p2.pathidx and path and md and md.positions and md.graph) then return end
  local lim = tonumber(p2.roadSpeedLimit) or 0
  if lim < M.UTURN_FAST_MS then return end
  local d, deg = M.uturnAhead(path, p2.pathidx, md.positions, md.graph, M.UTURN_LOOK_M)
  if not d then return end
  M.uturns.seen = M.uturns.seen + 1
  local now = os.clock()
  if now - uturnAt < M.UTURN_EVERY_S then return end
  uturnAt = now
  local rg = rawget(_G, 'beamngEarth_trafficstyles_revGuard')
  local okR, did = false, false
  if rg and type(rg.replan) == 'function' then okR, did = pcall(rg.replan) end
  if okR and did then M.uturns.replans = M.uturns.replans + 1 end
  obj:queueGameEngineLua(string.format(
    'if beamngEarth_trafficstyles and beamngEarth_trafficstyles.onUturnAhead then beamngEarth_trafficstyles.onUturnAhead(%d, %.0f, %.0f, %.1f, %s) end',
    objectId or obj:getId(), d, deg or 0, lim, tostring(okR and did == true)))
end

-- A route that folds back on itself (A B C B A). ai.lua's path finder now and then turns round in the middle of a road,
-- a one-way motorway too, and drives back the way it came: in game 2026-12-28, 6 % of the time on a motorway with no
-- junction near, 50 to 500 m ahead. The road's own way on is then a "fork" to ai.lua: a lane change and a turn signal to
-- the right 600 m before it, for nothing (16 of the 20 lane changes the AI had planned there), and, left to it, a
-- U-turn. The part from the fold on is replaced by the road's own way on (ai.roadNaturalContinuation) before the AI's
-- plan gets there; a fold inside the plan already: a new route (revGuard.replan). Where the road ends, it is left be.
M.UNFOLD_M = 400           -- the road followed this far past the fold
M.folds = { cut = 0, replans = 0 }
-- Pure: the first fold on path from index i on: k with path[k - 1] == path[k + 1]
function M.foldAt(path, i)
  for k = math.max(2, i), #path - 1 do if path[k - 1] == path[k + 1] then return k end end
  return nil
end
-- Pure-ish: the road on from path[k] by natural(from, to), over m at least -> { node ids after path[k] } (empty: it ends)
function M.wayOn(path, k, positions, natural, m)
  local out, seen = {}, {}
  for i = 1, k do seen[path[i]] = true end
  local a, b, run = path[k - 1], path[k], 0
  while run < m and #out < 40 do
    local n = natural(a, b)
    local p, q = positions[b], n and positions[n]
    if not (p and q) or seen[n] then break end
    out[#out + 1], seen[n] = n, true
    run = run + math.sqrt((q.x - p.x) ^ 2 + (q.y - p.y) ^ 2)
    a, b = b, n
  end
  return out
end
local foldAtT = -1e9
function M.unfold(r)
  local plan, path = r.plan, r.path
  local p2, md = plan and plan[2], mapmgr.mapData
  if not (p2 and p2.pathidx and path and md and md.positions and ai.roadNaturalContinuation) then return end
  local k = M.foldAt(path, p2.pathidx)
  if not k then return end
  local on = M.wayOn(path, k, md.positions, function(a, b)
    local ok, n = pcall(ai.roadNaturalContinuation, a, b)
    return ok and n or nil
  end, M.UNFOLD_M)
  if not on[1] then return end
  local last = plan[plan.planCount or #plan]
  local reset = upv(ai.reset, 'resetInternalStates')
  local ps = upv(reset, 'trafficPathState')     -- (the path the AI planned last: it goes on from that one's end)
  local did
  if type(ps) == 'table' and last and last.pathidx and last.pathidx < k then
    for i = #path, k + 1, -1 do path[i] = nil end
    for i, id in ipairs(on) do path[k + i] = id end
    for i = r.pathLength and #r.pathLength or 0, k + 1, -1 do r.pathLength[i] = nil end
    for i = r.laneChanges and #r.laneChanges or 0, 1, -1 do
      if r.laneChanges[i].pathIdx >= k then table.remove(r.laneChanges, i) end
    end
    if r.lastLaneChangeIdx and r.lastLaneChangeIdx > k then r.lastLaneChangeIdx = k end
    for i = #ps, 1, -1 do ps[i] = nil end
    ps.aborting = nil
    for i = k - 1, #path do ps[#ps + 1] = path[i] end
    local ts = upv(reset, 'trafficStates')
    local tsi = type(ts) == 'table' and ts.intersection
    if type(tsi) == 'table' and tonumber(tsi.startIdx) and tsi.startIdx > k then tsi.startIdx = k end
    M.folds.cut = M.folds.cut + 1
    did = 'cut'
  else
    local now = os.clock()
    if now - foldAtT < M.UTURN_EVERY_S then return end
    foldAtT = now
    local rg = rawget(_G, 'beamngEarth_trafficstyles_revGuard')
    local okR, done = false, false
    if rg and type(rg.replan) == 'function' then okR, done = pcall(rg.replan) end
    if not (okR and done) then return end
    M.folds.replans = M.folds.replans + 1
    did = 'replan'
  end
  local p, c = md.positions[path[k]], obj:getPosition()
  obj:queueGameEngineLua(string.format(
    'if beamngEarth_trafficstyles and beamngEarth_trafficstyles.onRouteFold then beamngEarth_trafficstyles.onRouteFold(%d, %.0f, %q) end',
    objectId or obj:getId(), p and math.sqrt((p.x - c.x) ^ 2 + (p.y - c.y) ^ 2) or 0, did))
  return did
end

-- The lane the plan is in, after a lane change (the mod's or the player's app: ai.laneChange). ai.lua moves the plan's
-- nodes over and opens their limits to all the lanes, but leaves each one's rangeBestLane at the old lane. The nodes it
-- then puts in between those and the next path node get the average of the two lanes: the car went half a lane back
-- towards the one it had left, some seconds after the move, and drove on the line (in game 2026-12-28, stock map).
-- rangeBestLane: 0 = the leftmost of the range; a part of a lane while the plan crosses over.
function M.keepLane(plan)
  local did = 0
  for k = 2, plan.planCount or #plan do
    local nd = plan[k]
    local hw, rl, rr, n = nd and nd.halfWidth, nd and nd.rangeLeft, nd and nd.rangeRight, nd and nd.rangeLaneCount
    if nd and nd.lanesOpen and nd.lateralXnorm and nd.rangeBestLane and hw and hw > 0 and rl and rr and n and n > 1 and rr > rl then
      local w = 2 * hw * (rr - rl) / n
      local lane = math.max(0, math.min(n - 1, (nd.lateralXnorm - (2 * rl - 1) * hw) / w - 0.5))
      local whole = math.floor(lane + 0.5)
      if math.abs(lane - whole) < 0.3 then lane = whole end
      if math.abs(lane - nd.rangeBestLane) > 0.05 then nd.rangeBestLane, did = lane, did + 1 end
    end
  end
  return did
end

-- After each AI frame: the plan nodes ahead (MIN_M off the car at least, or MIN_S at its speed, so no swerve) put in
-- the lane for the turn ahead. The AI picks each new node's lane from the last one's (getBestLane: the lane nearest),
-- so the next nodes keep to it. Only plain road nodes, the same lanes in and out (on a junction the AI works the lanes
-- out from both roads), and the nodes the AI puts in between them. A node is looked at once (its key: path node and
-- place); one whose lane is taken by another car near it (laneBusy) is looked at again on the next frame.
M.MIN_M = 15
M.MIN_S = 2.5
function M.apply()
  if ai.mode ~= 'traffic' then return end
  local r = route()
  if r then
    local okF, errF = pcall(M.unfold, r)
    if not okF then M.foldErr = errF end
    local okK, errK = pcall(M.keepLane, r.plan or {})
    if not okK then M.keepErr = errK end
    local okG, errG = pcall(M.guardLaneChange, r)
    if not okG then M.guardErr = errG end
    local okU, errU = pcall(M.avoidUturn, r)
    if not okU then M.uturnErr = errU end
  end
  local plan, path = r and r.plan, r and r.path
  local md = mapmgr.mapData
  if not (plan and path and md and md.positions and md.graph) then return end
  local c = obj:getPosition()
  local v = obj:getVelocity()
  local minM = math.max(M.MIN_M, M.MIN_S * math.sqrt(v.x * v.x + v.y * v.y))
  local objs
  for k = 2, plan.planCount or #plan do
    local nd = plan[k]
    local idx = nd and nd.pathidx
    local id = idx and path[idx]
    if id and nd.posOrig and nd.normal and nd.halfWidth and nd.pos then
      local key = tostring(id) .. string.format('%.1f', nd.posOrig.x)
      if nd.tdsKey ~= key and (nd.posOrig.x - c.x) ^ 2 + (nd.posOrig.y - c.y) ^ 2 >= minM * minM then
        nd.tdsKey = key
        -- a path node (nextNodeInPath set): a plain road one, the same lanes in and out; one the AI put in between
        -- (its pathidx the next path node): on the road into that one
        if idx > 1 and nd.nextNodeInPath and degree(md.graph, id) > 2 then
          local jt = M.junctionLane(nd, path, idx, md.positions, md.graph, md.radius)
          if jt then
            M.junctions = (M.junctions or 0) + 1
            M.last = string.format('%s junction %s, %.1f -> %.1f m', tostring(id), jt > 0 and 'right' or 'left',
              nd.tdsFrom or 0, nd.lateralXnorm)
          end
        end
        local lanes = idx > 1 and lanesInto(md.graph, path[idx - 1], id)
        if lanes and nd.nextNodeInPath and (degree(md.graph, id) > 2 or not path[idx + 1]
            or lanes ~= lanesInto(md.graph, id, path[idx + 1])) then lanes = nil end
        local turn = lanes and M.turnAhead(path, idx, md.positions, md.graph, M.LOOK_M)
        local want = turn and M.pickLane(lanes, turn)
        if want then
          local n, hw = #lanes, nd.halfWidth
          local w = 2 * hw / n
          local l = -hw + (want - 1) * w
          local x = l + 0.5 * w
          objs = objs or mapmgr.getObjects() or {}
          if math.abs((nd.lateralXnorm or 0) - x) > 0.25 * w and laneBusy(nd, x, w, objs) then
            nd.tdsKey = nil
            M.busy = (M.busy or 0) + 1
          elseif math.abs((nd.lateralXnorm or 0) - x) > 0.25 * w then
            nd.tdsFrom = nd.lateralXnorm or 0
            nd.laneLimLeft, nd.laneLimRight, nd.lateralXnorm = l, l + w, x
            -- (the lane within the range of its way, 0 = leftmost: what the AI averages for the nodes it puts in between)
            if nd.rangeLeft and nd.rangeRight and nd.rangeLaneCount and nd.rangeLaneCount >= 1 then
              local lw = 2 * hw * (nd.rangeRight - nd.rangeLeft) / nd.rangeLaneCount
              if lw > 0 then
                nd.rangeBestLane = math.max(0, math.min(nd.rangeLaneCount - 1,
                  math.floor((l - (2 * nd.rangeLeft - 1) * hw) / lw + 0.5)))
              end
            end
            nd.pos:setAddScaled(nd.posOrig, nd.normal, x)
            M.changed = (M.changed or 0) + 1
            M.last = string.format('%s %s lane %d of %s, %.1f -> %.1f m, %.0f m off', tostring(id),
              turn > 0 and 'right' or 'left', want, lanes, nd.tdsFrom or 0, x, math.sqrt((nd.posOrig.x - c.x) ^ 2 + (nd.posOrig.y - c.y) ^ 2))
          end
        end
      end
    end
  end
end

return M
