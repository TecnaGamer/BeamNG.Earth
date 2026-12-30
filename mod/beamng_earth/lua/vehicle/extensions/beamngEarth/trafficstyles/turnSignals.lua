-- Traffic Driver Styles, in the car (a traffic car's own Lua): the turn signals, all of them.
-- The stock AI (ai.lua) lights a signal up to 600 m before an exit, in the outer lane too, where there is no lane left on
-- that side, and turns it off only once it has driven past the exit on that same route. BeamNG.Earth rebuilds its road
-- graph every few seconds of driving and the AI then plans a new route: the old one's signal stayed on. In game
-- 2026-12-28 an ETK 800 drove 20 s in the right lane with the right signal on and no turn on its route, a Scenic
-- signalled right from the right lane 460 m before an exit and went on 7 s after the route had dropped it.
-- So while the traffic AI drives, its own signal calls do nothing, and the signal is what the car is about to do, looked
-- up on its route EVERY_S: a lane move of the mod (move), a turn or an exit TURN_S ahead, a lane change the route asks
-- for. No reason, no signal. Hazard lights are left alone, and so is a car a player drives.
local M = {}

M.EVERY_S = 0.15
M.MIN_ON_S = 1.6          -- once lit, on for this long at least (a few blinks, not one)
M.TURN_S = 5              -- a turn or an exit signalled this many seconds ahead ...
M.TURN_MIN_M, M.TURN_MAX_M = 35, 180
M.EXIT_MIN_M = 60         -- (... an exit this far at least)
M.TURN_DEG = 35           -- a turn: the way out this far off the way in; less: a fork or an exit
M.TURN_SURE_DEG = 60      -- signalled even where no road goes straighter on (a T junction)
M.FORK_DEG = 4            -- an exit: this far off the way the road itself goes on
M.UTURN_DEG = 150
M.SPAN_M = 15             -- the ways in and out measured over this much road
M.SEG_MIN_M = 4           -- (another road's way: over this much at least, short seams point any way)
M.NEXT_M = 30             -- with an earlier side road on that side: only from here, past it
M.LOOK_M = 900
M.PAST_M, M.PAST_EXIT_M, M.PAST_MAX_M = 6, 15, 45      -- off this far past the turn, once straight again
M.PAST_MAX_S = 12
M.LC_S = 7                -- a lane change of the route's: signalled this many seconds before the exit ...
M.LC_MIN_M, M.LC_MAX_M = 80, 300
M.LC_LAT_MS = 0.3         -- ... or as soon as the car moves over
M.GRACE_S = 0.7           -- no route (being planned again): the signal kept this long
M.REPORT_S = 1.5

M.err = nil
local clock, nextAt, reportAt = 0, 0, 0
local owned = false       -- (the signals are ours: the traffic AI drives)
local orig                -- (the electrics functions wrapped)
local mv                  -- the mod's move: { side, untilT, shift, lat0 }
local turn                -- the turn signalled for: { side, node, nxt, kind, d, ox, oy, x, y, passed }
local lcOn                -- the exit whose lane change is signalled
local lit, litAt          -- the side we lit (-1 left, 1 right)
local noRouteAt
local lastLat, lastLatAt, latRate = nil, nil, 0
local sent = {}

local function clamp(x, a, b) return math.max(a, math.min(b, x)) end

-- Pure: the angle (degrees, right positive) from way ix iy to way ox oy
function M.angle(ix, iy, ox, oy)
  return math.deg(math.atan2(iy * ox - ix * oy, ix * ox + iy * oy))
end

-- Pure-ish: the way (unit) from path[j] on over m of road, or into it (back)
local function wayAt(path, j, pos, m, back)
  local p, run, k = pos[path[j]], 0, j
  local q = p
  repeat
    k = k + (back and -1 or 1)
    local n = pos[path[k]]
    if not n then break end
    run = run + math.sqrt((n.x - q.x) ^ 2 + (n.y - q.y) ^ 2)
    q = n
  until run >= m
  if not p or run < 1e-3 then return nil end
  local dx, dy = q.x - p.x, q.y - p.y
  if back then dx, dy = -dx, -dy end
  local l = math.sqrt(dx * dx + dy * dy)
  if l < 1e-3 then return nil end
  return dx / l, dy / l
end

-- Pure-ish: may a car drive from node a to its neighbour b?
local function allowed(graph, a, b)
  local e = graph[a] and graph[a][b]
  if type(e) ~= 'table' then return false end
  if type(e.lanes) == 'string' then
    return e.lanes:find(e.inNode == a and '+' or '-', 1, true) ~= nil
  end
  return not (e.oneWay and e.inNode ~= a)
end

-- Pure-ish: the way from node a to its neighbour b (on past a short seam)
local function wayTo(graph, pos, a, b)
  local p, prev, cur = pos[a], a, b
  for _ = 1, 4 do
    local q = pos[cur]
    if not (p and q) then return nil end
    local dx, dy = q.x - p.x, q.y - p.y
    local l = math.sqrt(dx * dx + dy * dy)
    local nxt, n = nil, 0
    for k in pairs(graph[cur] or {}) do if k ~= prev then nxt, n = k, n + 1 end end
    if l >= M.SEG_MIN_M or n ~= 1 then
      if l < 1e-3 then return nil end
      return dx / l, dy / l
    end
    prev, cur = cur, nxt
  end
  return nil
end

-- Pure-ish: what a driver on path does at path[j]: -> side (1 right, -1 left) | nil, 'turn' | 'exit', the sides with
-- another road to turn into { right, left }. natural(a, b): the node the road a -> b itself goes on to.
function M.atNode(path, j, prev, pos, graph, natural, leftHand)
  local id, nxt = path[j], path[j + 1]
  if not (id and nxt and prev and pos[id] and graph[id]) then return nil end
  local n = 0
  for _ in pairs(graph[id]) do n = n + 1 end
  if n < 3 then return nil end
  local ix, iy = wayAt(path, j, pos, M.SPAN_M, true)
  if not ix then
    local p, q = pos[prev], pos[id]
    if not p then return nil end
    local l = math.sqrt((q.x - p.x) ^ 2 + (q.y - p.y) ^ 2)
    if l < 1e-3 then return nil end
    ix, iy = (q.x - p.x) / l, (q.y - p.y) / l
  end
  local ox, oy = wayAt(path, j, pos, M.SPAN_M, false)
  if not ox then return nil end
  local a = M.angle(ix, iy, ox, oy)
  local best, right, left = nil, nil, nil
  for k in pairs(graph[id]) do
    if k ~= prev and k ~= nxt and allowed(graph, id, k) then
      local bx, by = wayTo(graph, pos, id, k)
      local b = bx and M.angle(ix, iy, bx, by)
      if b and math.abs(b) < M.UTURN_DEG then
        if not best or math.abs(b) < math.abs(best) then best = b end
        if b >= M.TURN_DEG then right = true elseif b <= -M.TURN_DEG then left = true end
      end
    end
  end
  if not best then
    -- (no other way on: a bend with a road joining it, or the way back)
    if math.abs(a) >= M.UTURN_DEG then return leftHand and 1 or -1, 'turn', right, left end
    return nil, nil, right, left
  end
  if math.abs(a) >= M.UTURN_DEG then return leftHand and 1 or -1, 'turn', right, left end
  if math.abs(a) >= M.TURN_DEG then
    if math.abs(a) >= M.TURN_SURE_DEG or math.abs(a) >= math.abs(best) + 10 then return a > 0 and 1 or -1, 'turn', right, left end
    return nil, nil, right, left
  end
  local on = natural and natural(prev, id)
  if on and on ~= nxt and on ~= prev and graph[id][on] then
    local bx, by = wayTo(graph, pos, id, on)
    local b = bx and M.angle(ix, iy, bx, by)
    if b and math.abs(b) < M.TURN_DEG and math.abs(a - b) >= M.FORK_DEG then return a > b and 1 or -1, 'exit', right, left end
  end
  return nil, nil, right, left
end

-- Pure-ish: the first turn or exit on path from index i on; d0: metres to path[i]. -> { side, kind, d, node, nxt, ox, oy,
-- x, y, early (a side road on that side before it, metres) } | nil, how far the route was looked at
function M.scan(path, i, prev, d0, pos, graph, natural, leftHand)
  local d = d0
  local lastR, lastL
  for j = i, #path - 1 do
    local p = pos[path[j]]
    if not p then return nil, d end
    if j > i then
      local q = pos[path[j - 1]]
      d = d + math.sqrt((p.x - q.x) ^ 2 + (p.y - q.y) ^ 2)
    end
    if d > M.LOOK_M then return nil, d end
    local side, kind, right, left = M.atNode(path, j, path[j - 1] or prev, pos, graph, natural, leftHand)
    if side then
      local ox, oy = wayAt(path, j, pos, M.SPAN_M, false)
      return { side = side, kind = kind, d = d, node = path[j], nxt = path[j + 1], ox = ox, oy = oy, x = p.x, y = p.y,
        early = side > 0 and lastR or side < 0 and lastL or nil }, d
    end
    if right then lastR = d end
    if left then lastL = d end
  end
  return nil, d
end

-- Pure: how far before a turn it is signalled, at v m/s
function M.leadM(kind, v)
  return clamp((v or 0) * M.TURN_S, kind == 'exit' and M.EXIT_MIN_M or M.TURN_MIN_M, M.TURN_MAX_M)
end

-- Pure: the lanes still to cross (in lane widths, 0: in the outermost one) toward side, the car lat m right of the
-- middle of plan node nd
function M.lanesLeft(nd, lat, side)
  local hw, rl, rr, n = nd.halfWidth, nd.rangeLeft, nd.rangeRight, nd.rangeLaneCount
  if not (hw and rl and rr and n) or n < 1.5 or rr <= rl then return 0, 0 end
  local w = 2 * hw * (rr - rl) / n
  local room = side > 0 and (2 * rr - 1) * hw - lat or lat - (2 * rl - 1) * hw
  return math.max(0, room / w - 0.5), w
end

-- The mod moves the car over (GE: signalOn): side -1 | 1 (0: no more), for forS seconds at most; shift: metres, once it
-- goes (off again as soon as it is there)
function M.move(side, forS, shift)
  side = tonumber(side) or 0
  if side == 0 then mv = nil return end
  shift = tonumber(shift)
  if shift and math.abs(shift) < 0.1 then shift = nil end
  mv = { side = side > 0 and 1 or -1, untilT = clock + (tonumber(forS) or 4), shift = shift, lat0 = shift and lastLat or nil }
  nextAt = 0
end

local function moveSide()
  if not mv then return nil end
  if clock >= mv.untilT then mv = nil return nil end
  if mv.shift and mv.lat0 and lastLat and (lastLat - mv.lat0) * mv.side >= 0.75 * math.abs(mv.shift) and math.abs(latRate) < 0.35 then
    mv = nil                                 -- (in its new lane)
    return nil
  end
  return mv.side
end

-- The turn: from its lead on, through it, until the car is straight on the new road
local function turnSide(cand, x, y, fx, fy, v)
  if turn then
    local same = cand and cand.node == turn.node and cand.nxt == turn.nxt
    if not turn.passed then
      if same then turn.d, turn.side = cand.d, cand.side return turn.side end
      if turn.d <= 12 + v * 0.4 then turn.passed = clock else turn = nil end     -- (else: the route goes another way now)
    end
    if turn then
      local gone = math.sqrt((x - turn.x) ^ 2 + (y - turn.y) ^ 2)
      local straight = not turn.ox or fx * turn.ox + fy * turn.oy > 0.94
      if (straight and gone > (turn.kind == 'exit' and M.PAST_EXIT_M or M.PAST_M)) or gone > M.PAST_MAX_M
          or clock - turn.passed > M.PAST_MAX_S then
        turn = nil
      else
        return turn.side
      end
    end
  end
  if cand and cand.d <= M.leadM(cand.kind, v) and not (cand.early and cand.early > 5 and cand.d > M.NEXT_M) then
    turn = cand
    return cand.side
  end
  return nil
end

-- The route's own lane change for an exit (ai.lua route.laneChanges; tdsSide: held by turnLanes.lua until the lane is
-- free): only with a lane left to cross, near the exit or already moving over. d0: metres to the next path node
local lcSideOn
local function laneSide(r, nd, lat, v, d0)
  local lc = r.laneChanges and r.laneChanges[1]
  local side = lc and (lc.tdsSide or lc.side) or 0
  if side == 0 and lat and lcOn and lcSideOn and latRate * lcSideOn > M.LC_LAT_MS and M.lanesLeft(nd, lat, lcSideOn) >= 0.3 then
    return lcSideOn                          -- (planned again half way over: lit till it is there)
  end
  if side == 0 or not lat then lcOn = nil return nil end
  local left = M.lanesLeft(nd, lat, side)
  local key = r.path[lc.pathIdx]
  local on = lcOn == key or lcOn and lcSideOn == side and latRate * side > M.LC_LAT_MS
  if left < (on and 0.3 or 0.6) then lcOn = nil return nil end
  if on then lcOn = key return side end
  local a, b = r.pathLength and r.pathLength[lc.pathIdx], r.pathLength and r.pathLength[nd.pathidx]
  local d = a and b and a - b + d0
  if (d and d <= clamp(v * M.LC_S, M.LC_MIN_M, M.LC_MAX_M)) or latRate * side > M.LC_LAT_MS then
    lcOn, lcSideOn = key, side
    return side
  end
  return nil
end

-- The AI goes over a lane by itself (round a slower car, into a gap): its plan within DRIFT_S ahead lies DRIFT_ON of a
-- lane or more to one side, on a road of the same width and lanes. -> side | nil, the share of a lane
M.DRIFT_S, M.DRIFT_ON, M.DRIFT_OFF, M.DRIFT_WAIT_S = 2.5, 0.65, 0.25, 0.3
function M.driftOf(plan, x, y, lat, v)
  local nd = plan[2]
  local n, hw = nd.rangeLaneCount, nd.halfWidth
  if not (lat and n and n >= 1.9 and hw and nd.rangeLeft and nd.rangeRight) then return nil, 0 end
  local w = 2 * hw * (nd.rangeRight - nd.rangeLeft) / n
  if w <= 1 then return nil, 0 end
  local far = math.max(20, v * M.DRIFT_S)
  local to
  for k = 2, plan.planCount or #plan do
    local p = plan[k]
    if not (p.posOrig and p.lateralXnorm and p.halfWidth) or p.rangeLaneCount ~= n or math.abs(p.halfWidth - hw) > 0.1 * hw then break end
    if (p.posOrig.x - x) ^ 2 + (p.posOrig.y - y) ^ 2 > far * far then break end
    to = p.lateralXnorm
  end
  if not to then return nil, 0 end
  local share = (to - lat) / w
  return share > 0 and 1 or -1, math.abs(share)
end
local drift, driftAt
local function driftSide(plan, x, y, lat, v)
  if v < 5 then drift, driftAt = nil, nil return nil end
  local side, share = M.driftOf(plan, x, y, lat, v)
  if drift then
    if side == drift and share >= M.DRIFT_OFF then return drift end
    drift, driftAt = nil, nil
    return nil
  end
  if not side or share < M.DRIFT_ON then driftAt = nil return nil end
  driftAt = driftAt or clock
  if clock - driftAt >= M.DRIFT_WAIT_S then drift = side return side end
  return nil
end

local function report(cand, look)
  local side, kind = cand and cand.side or 0, cand and cand.kind or nil
  if clock < reportAt and sent.side == side and sent.node == (cand and cand.node) then return end
  sent.side, sent.node, reportAt = side, cand and cand.node, clock + M.REPORT_S
  obj:queueGameEngineLua(string.format(
    'if beamngEarth_trafficstyles and beamngEarth_trafficstyles.onTurnAhead then beamngEarth_trafficstyles.onTurnAhead(%d, %d, %.0f, %q, %.0f) end',
    obj:getId(), side, cand and cand.d or 0, kind or '', math.min(look or 0, 9999)))
end

local function decide()
  local tl = rawget(_G, 'beamngEarth_trafficstyles_turnLanes')
  local r = tl and tl.route and tl.route()
  local md = mapmgr and mapmgr.mapData
  local plan, path = r and r.plan, r and r.path
  local nd = plan and plan[2]
  if not (nd and nd.pathidx and path and path[nd.pathidx] and md and md.positions and md.graph) then
    lastLat, lastLatAt, latRate = nil, nil, 0
    local side = moveSide()
    noRouteAt = noRouteAt or clock
    if not side and clock - noRouteAt <= M.GRACE_S then return lit end
    if not side then turn, lcOn = nil, nil end
    return side
  end
  noRouteAt = nil
  local c, f, vel = obj:getPosition(), obj:getDirectionVector(), obj:getVelocity()
  local v = math.sqrt(vel.x * vel.x + vel.y * vel.y)
  local lat
  if nd.posOrig and nd.normal then
    lat = (c.x - nd.posOrig.x) * nd.normal.x + (c.y - nd.posOrig.y) * nd.normal.y
    latRate = vel.x * nd.normal.x + vel.y * nd.normal.y
  end
  if mv and mv.shift and not mv.lat0 then mv.lat0 = lat end
  lastLat, lastLatAt = lat, clock
  local pi = nd.pathidx
  local p = md.positions[path[pi]]
  if not p then return moveSide() end
  local natural = ai.roadNaturalContinuation and function(a, b)
    local ok, k = pcall(ai.roadNaturalContinuation, a, b)
    return ok and k or nil
  end
  local rules = mapmgr.rules
  local d0 = math.sqrt((p.x - c.x) ^ 2 + (p.y - c.y) ^ 2)
  local cand, look = M.scan(path, pi, plan[1] and plan[1].wp, d0, md.positions, md.graph, natural, rules and rules.rightHandDrive)
  report(cand, look)
  local byTurn = turnSide(cand, c.x, c.y, f.x, f.y, v)
  local byLane = laneSide(r, nd, lat, v, d0)
  return moveSide() or byTurn or byLane or driftSide(plan, c.x, c.y, lat, v)
end

local function yes(x) return x == true or (type(x) == 'number' and x ~= 0) end

-- (off first, then on: after the game's own electrics.set_warn_signal(0) both states hold a 0, which Lua takes for
-- true, and set_X_signal(true) alone does nothing)
local function light(side)
  local e = electrics
  if side then
    local f = side > 0 and e.set_right_signal or e.set_left_signal
    f(false) f(true)
    if lit ~= side then litAt = clock end
  else
    e.set_left_signal(false) e.set_right_signal(false)
  end
  lit = side
end

local function wrap()
  if orig or not electrics then return end
  orig = {}
  for _, k in ipairs({ 'toggle_left_signal', 'toggle_right_signal', 'stop_turn_signal' }) do
    local f = electrics[k]
    if type(f) == 'function' then
      orig[k] = f
      electrics[k] = function(...) if owned then return end return f(...) end
    end
  end
end

function M.updateGFX(dt)
  clock = clock + (tonumber(dt) or 0)
  if clock < nextAt then return end
  nextAt = clock + M.EVERY_S
  wrap()
  local mine = _tdsSignals ~= false and ai and ai.mode == 'traffic' and not (playerInfo and playerInfo.anyPlayerSeated)
  if not mine then
    if owned then
      if lit then light(nil) end
      owned, mv, turn, lcOn, noRouteAt = false, nil, nil, nil, nil
    end
    return
  end
  owned = true
  local vals = electrics.values
  if yes(vals.hazard_enabled) then lit, turn, lcOn, mv = nil, nil, nil, nil return end
  local ok, want = pcall(decide)
  if not ok then M.err, want = want, nil end
  local now = yes(vals.signal_right_input) and 1 or yes(vals.signal_left_input) and -1 or nil
  if not want and lit and now == lit and clock - (litAt or 0) < M.MIN_ON_S then return end
  if want ~= now then light(want) else lit = want end
end

M.state = function() return { owned = owned, lit = lit, mv = mv, turn = turn, lcOn = lcOn, drift = drift, clock = clock, err = M.err } end

function M.onReset()
  mv, turn, lcOn, lit, litAt, noRouteAt, lastLat, latRate = nil, nil, nil, nil, nil, nil, nil, 0
  sent, nextAt, reportAt = {}, 0, 0
end

function M.onExtensionUnloaded()
  if owned and lit then pcall(light, nil) end
  owned = false
  for k, f in pairs(orig or {}) do electrics[k] = f end
  orig = nil
end

return M
