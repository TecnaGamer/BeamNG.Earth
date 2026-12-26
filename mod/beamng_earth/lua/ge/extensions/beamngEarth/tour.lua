-- The junction tour: GE extension 'beamngEarth_tour'. Every junction of the eval set (server/evals/junctions.json, sent
-- by the server when the tour starts) driven by the AI, one after the other, for one recording. A script, no UI:
--   beamngEarth_tour.start()          the whole set, the light junctions first (size, fromSet)
--   beamngEarth_tour.start('name')    from that junction on
--   beamngEarth_tour.stop()
--   beamngEarth_tour.status()
--
-- For each junction: Earth's teleport to it; the roads round it built (roads.readyAround) and the navgraph in; a
-- drive through it picked on the navgraph (pick: from a node DRIVE_M before the junction's nearest node to one DRIVE_M
-- past it, the straightest way through, one-way roads only their way; a graph with no way through it: the next junction
-- at once); the car put at the start facing the way, in a legal
-- lane of its road (Earth's own lane rule: the autodrive's recovery puts a stuck car back that way), on the road's surface as
-- the game has it (waited for: a viaduct's deck comes in later), then checked: the game sets a car it cannot put where it was
-- asked down elsewhere (a median, a barrier under it), and the AI may not get going from there: the drive then starts again
-- at the next node along it (START_TRIES at most), Earth's
-- GPS set to the end and its autodrive on (the route and arrows on screen, the car's AI in its lane at the legal
-- speed); when the GPS says it arrived (or after DRIVE_MAX_S) the next. A junction with a road over another (an overpass, an underpass) is driven on each level: a
-- second pass from the nearest node standing LEVEL_M above or below the first's.
-- The log tells each wait's seconds (fork issue #241: "why there's such a lag between road showing up and car getting
-- the path to drive on?"): the roads after the teleport and what they waited for, the navgraph after the roads, the car
-- put after the drive was picked, the car going after its route was asked.
--
-- Moved here from the BeamNG.Dakar rally mod (fork issue #224: the rally mod turned off in the game's mod list left
-- its tour() with no junctions). The tour's steps are pure but for what ctx gives them (gameCtx below: the game's), so
-- the picking and the steps run in the tests (server/tests/test_tour.py: a fake ctx through M.begin):
--   ctx.anchor()                  the current geodesy anchor (geodeticToWorld / worldToGeodetic) or nil
--   ctx.ready()                   Earth can take a teleport now
--   ctx.teleport(lat, lon, name)  Earth's teleport; true when taken
--   ctx.roadsReady(x, y, r)       the roads within r of x, y are in (true when there is nothing to wait for); when not,
--                                 also what the wait is for (roads.unreadyAround's stage; the log tells the seconds of each)
--   ctx.nodes(x, y, r)            the navgraph's nodes (map.getMap().nodes) once it is the current anchor's and covers r
--                                 round x, y (a teleport leaves the old anchor's graph in the map, in the old frame), or nil
--   ctx.car()                     { pos = {x, y, z}, speed = m/s } of the player's car or nil
--   ctx.surfaces(x, y, top, bottom) the heights of the surfaces the game has (the roads as built, decks, the ground)
--                                 along a ray down from top to bottom, highest first (none: nothing there yet)
--   ctx.laneOffset(nodes, a, b)   m to the right of the graph's edge a -> b the car's body is centred in a legal lane going
--                                 that way (nil: the edge is not in the graph any more, or too narrow for the body)
--   ctx.place(pos, dir)           put the car at pos ({x, y, z}) facing dir ({x, y}), repaired
--   ctx.drive(names, dest, label) Earth's GPS to dest ({lat, lon}) and Earth's autodrive on (no driving of ours);
--                                 ctx.arrived(): the GPS has let go (it clears itself on arrival)
--   ctx.stopAi()                  Earth's autodrive off
--   ctx.gpsClear()
--   ctx.say(msg, seconds), ctx.log(level, msg)
local M = {}

M.DRIVE_M = 160            -- m before and past the junction's node the drive starts and ends (a path this long either way)
M.DRIVE_MIN_M = 90         -- ... at least this far (a shorter road network: the farthest node it reaches)
M.LEVEL_M = 4.0            -- m above or below the first drive's node another road counts as another level
M.NEAR_M = 40              -- m round the junction the nodes of a drive may start from (its radius when it has one)
M.CUTOFF = 0.5             -- a link less drivable than this costs PENALTY times its length (guide.PLANNER's)
M.PENALTY = 10
M.ROADS_MAX_S = 300        -- s waited at most for the roads round it while Earth is still loading them (a cold cache:
                           -- a first visit's road plans, a busy server)
M.LOAD_MAX_S = 60          -- s waited at most, once they are in, for the navgraph (and for the road's surface at a
                           -- drive's start)
M.SURFACE_REACH_M = 60     -- m over and under the drive's first node the surfaces are looked for; the car goes on the
                           -- one nearest the node: its road as built (graded, a deck), not a road over or under it
M.SURFACE_BELOW_M = 10     -- ... but none further under the node than this: the ground far under a viaduct whose deck is not in
                           -- yet is not a road the drive is on (the car waited for the deck instead of being set down 52 m under it)
M.PLACE_UP_M = 0.5         -- m over that surface the car is put
M.PLACE_TOL_M = 2.5        -- m the game may have set the car from where it was put (a spot it could not take: setSafePosition's
                           -- search) before the start is not the one asked for
M.START_TRIES = 3          -- points along a drive the car is started from at most: the first node, then the next ones
M.START_S = 8              -- s the AI is given to get the car going from where it was put
M.START_MOVE_M = 3         -- ... at least this far
M.SETTLE_S = 3             -- s after the roads are in before the drive (the car settles, the GPS route is made)
M.DRIVE_MAX_S = 90         -- s a drive may take
M.ARRIVE_M = 30            -- m from the end: arrived (Earth's GPS's ROUTE_ARRIVE_M)
M.STUCK_S = 12             -- s under 1 m/s (after the first 10 s) ends a drive
M.PAUSE_S = 2              -- s at the end of a drive before the next

local function d2(a, b) return math.sqrt((a.x - b.x) ^ 2 + (a.y - b.y) ^ 2) end

-- Can the link from node a to node b be driven that way? (a one-way link only from its inNode)
local function canGo(nodes, a, b)
  local l = nodes[a] and nodes[a].links and nodes[a].links[b]
  if not l then
    l = nodes[b] and nodes[b].links and nodes[b].links[a]
    if not l then return false end
  end
  if l.oneWay and l.inNode and l.inNode ~= a then return false end
  return true, l
end

-- Links are kept on one of their two nodes (BeamNG's map keeps them on both); every node's other side, once.
local function adjacency(nodes)
  local adj = {}
  for a, n in pairs(nodes) do
    adj[a] = adj[a] or {}
    for b in pairs(n.links or {}) do
      if nodes[b] then
        adj[a][b] = true
        adj[b] = adj[b] or {}
        adj[b][a] = true
      end
    end
  end
  return adj
end

-- Shortest ways from root out to reach (forward: driving away from it; backward: driving toward it), costs as the
-- planner's: {node = {dist (m driven), cost, prev}}.
local function spread(nodes, adj, root, reach, forward)
  local best = { [root] = { dist = 0, cost = 0 } }
  local open = { root }
  while #open > 0 do
    local bi, bc = 1, best[open[1]].cost
    for i = 2, #open do if best[open[i]].cost < bc then bi, bc = i, best[open[i]].cost end end
    local a = table.remove(open, bi)
    local ba = best[a]
    if not ba.done then
      ba.done = true
      for b in pairs(adj[a] or {}) do
        local ok, l
        if forward then ok, l = canGo(nodes, a, b) else ok, l = canGo(nodes, b, a) end
        if ok then
          local len = d2(nodes[a].pos, nodes[b].pos)
          local dist = ba.dist + len
          local cost = ba.cost + len * (((l.drivability or 1) < M.CUTOFF) and M.PENALTY or 1)
          if dist <= reach and (not best[b] or cost < best[b].cost) then
            best[b] = { dist = dist, cost = cost, prev = a }
            open[#open + 1] = b
          end
        end
      end
    end
  end
  return best
end

local function chain(best, n)
  local out = {}
  while n do out[#out + 1] = n; n = best[n].prev end
  return out            -- (from n back to the root)
end

-- The drive through node root: { names (start .. root .. end), from, to } or nil. Start a node about DRIVE_M before it
-- (driving toward it), end one about DRIVE_M past it, leaving it another way than it came in (no U turn), the pair
-- farthest apart (the straightest way through).
function M.pick(nodes, root, adj)
  adj = adj or adjacency(nodes)
  if not nodes[root] then return nil end
  local reach = M.DRIVE_M * 1.5
  local back = spread(nodes, adj, root, reach, false)
  local fwd = spread(nodes, adj, root, reach, true)
  local function ends(best)
    local far, list = 0, {}
    for n, b in pairs(best) do if b.dist > far then far = b.dist end end
    local want = math.max(math.min(M.DRIVE_M, far), math.min(M.DRIVE_MIN_M, far))
    for n, b in pairs(best) do
      if n ~= root and b.dist >= want * 0.75 and b.dist <= want * 1.25 + 1e-6 then list[#list + 1] = n end
    end
    if #list == 0 then
      for n, b in pairs(best) do if n ~= root and b.dist >= far - 1e-6 then list[#list + 1] = n end end
    end
    return list
  end
  local starts, stops = ends(back), ends(fwd)
  local bestPair, bestD
  for _, s in ipairs(starts) do
    local inBy = chain(back, s)            -- s .. root
    local lastIn = inBy[#inBy - 1]         -- (the node before root)
    for _, e in ipairs(stops) do
      local out = chain(fwd, e)            -- e .. root
      local firstOut = out[#out - 1]
      if firstOut ~= lastIn then
        local d = d2(nodes[s].pos, nodes[e].pos)
        local key = string.format('%s>%s', s, e)
        if not bestD or d > bestD + 1e-9 or (math.abs(d - bestD) <= 1e-9 and key < bestPair.key) then
          bestD, bestPair = d, { s = s, e = e, inBy = inBy, out = out, key = key }
        end
      end
    end
  end
  if not bestPair then return nil end
  local names = {}
  for _, n in ipairs(bestPair.inBy) do names[#names + 1] = n end          -- s .. root
  for i = #bestPair.out - 1, 1, -1 do names[#names + 1] = bestPair.out[i] end  -- past root .. e
  -- (the points kept with the drive: the navgraph is made again as roads load, and its nodes may be gone by its end)
  local at = {}
  for i, n in ipairs(names) do local p = nodes[n].pos; at[i] = { x = p.x, y = p.y, z = p.z } end
  return { names = names, at = at, from = bestPair.s, to = bestPair.e }
end

-- The junction's drives: through its nearest node, and through the nearest one on another level (LEVEL_M) if any.
-- p: the junction's world point {x, y, z}; near: m round it.
function M.drives(nodes, p, near)
  local adj = adjacency(nodes)
  local cand = {}
  for n, nd in pairs(nodes) do
    local d = d2(nd.pos, p)
    if d <= near and adj[n] and next(adj[n]) then cand[#cand + 1] = { n = n, d = d } end
  end
  table.sort(cand, function(a, b) if a.d ~= b.d then return a.d < b.d end return a.n < b.n end)
  local out = {}
  for _, c in ipairs(cand) do
    local first = out[1]
    if not first or math.abs(nodes[c.n].pos.z - nodes[first.root].pos.z) >= M.LEVEL_M then
      local dv = M.pick(nodes, c.n, adj)
      if dv then
        dv.root = c.n
        out[#out + 1] = dv
        if #out == 2 then break end
      end
    end
  end
  return out
end

-- The road's surface at the start for a node the graph puts at height z: of the surfaces the game has there (highest
-- first) the one nearest z within SURFACE_BELOW_M under it and SURFACE_REACH_M over it -- its road as built (graded, a
-- deck: the graph's heights are the raw ground for ground roads, a deck's for bridges), not a road over or under it, nor
-- the ground far under a deck not in yet. nil: nothing there yet (the car waits).
function M.roadSurface(surfaces, z)
  local best, bd
  for _, h in ipairs(surfaces or {}) do
    local d = math.abs(h - z)
    if h >= z - M.SURFACE_BELOW_M and h <= z + M.SURFACE_REACH_M and (not bd or d < bd) then best, bd = h, d end
  end
  return best
end

-- The tour --------------------------------------------------------------------------------------------------------
local T = nil       -- { list, i, phase, t, drives, k, start, tries, placed, ... } while one runs

local function pos3(v) return { x = v.x or v[1], y = v.y or v[2], z = v.z or v[3] or 0 } end

function M.running() return T ~= nil end
function M.status()
  if not T then return nil end
  local j = T.list[T.i]
  return string.format('%d of %d: %s (%s)', T.i, #T.list, j and j.name or '-', T.phase)
end

-- list: [{ name, lat, lon, radius, what }]
function M.begin(ctx, list)
  T = { list = list, i = 1, phase = 'go', t = 0, ctx = ctx }
  ctx.log('I', string.format('junction tour: %d junctions', #list))
end

function M.stop(why)
  if not T then return end
  local ctx = T.ctx
  pcall(ctx.stopAi)
  pcall(ctx.gpsClear)
  ctx.log('I', 'junction tour stopped: ' .. tostring(why or 'stopped'))
  T = nil
end

-- What the wait for the roads was spent on (waits: seconds by stage, roads.unreadyAround's), for the log: '' when no
-- stage was told, else ' (40 s for tiles the server had not sent, ...)' in the stages' order.
M.WAITS = {
  { 'anchor', 'the last place\'s roads to go' },
  { 'tile', 'road tiles the server had not sent' },
  { 'load', 'colliders the game was importing' },
  { 'make', 'colliders not made yet' },
  { 'solid', 'colliders made but not solid before the next collision rebuild' },
}
function M.waitsText(waits)
  local out = {}
  for _, w in ipairs(M.WAITS) do
    local s = waits and waits[w[1]]
    if s and s >= 0.5 then out[#out + 1] = string.format('%.0f s for %s', s, w[2]) end
  end
  return #out > 0 and (' (' .. table.concat(out, ', ') .. ')') or ''
end

-- A teleport landed (onBeamNGEarthTeleported)
function M.onAnchor()
  if T and T.phase == 'teleporting' then T.phase, T.t = 'loading', 0 end
end

local function nextJunction(why)
  T.ctx.log('I', string.format('junction tour: %s done (%s)', T.list[T.i].name, why))
  T.i = T.i + 1
  T.phase, T.t = 'go', 0
  if T.i > #T.list then
    T.ctx.say('Junction tour: done', 8)
    M.stop('all junctions driven')
  end
end

-- The drive from its T.start-th point: the car on the road's surface there once the game has it (the road graded, a deck
-- built): not at the navgraph's height, which the car fell from (52 m over the ground where a viaduct was not in yet) or
-- was put into a road under.
local function beginDrive()
  T.phase, T.t, T.checked = 'placing', 0, false
end

local function placeCar()
  local ctx, dv = T.ctx, T.drives[T.k]
  local k = T.start or 1
  local a, b = dv.at[k], dv.at[k + 1]
  if not b then return false end
  local dx, dy = b.x - a.x, b.y - a.y
  local hl = math.sqrt(dx * dx + dy * dy)
  if T.laneFor ~= k or T.laneNodes ~= T.nodes then      -- (asked once a start: the frames waiting for the road's surface)
    T.laneFor, T.laneNodes = k, T.nodes
    T.lane = hl > 1e-6 and ctx.laneOffset and ctx.laneOffset(T.nodes, dv.names[k], dv.names[k + 1]) or nil
  end
  local off = T.lane
  local x, y = a.x, a.y
  if off then x, y = a.x + dy / hl * off, a.y - dx / hl * off end     -- (to the right of the way: gps.lua's recovery's)
  local z = M.roadSurface(ctx.surfaces(x, y, a.z + M.SURFACE_REACH_M, a.z - M.SURFACE_REACH_M), a.z)
  if not z then return false end
  ctx.place({ x = x, y = y, z = z + M.PLACE_UP_M }, { x = dx, y = dy })
  T.placed = { x = x, y = y, z = z, off = off }
  ctx.log('I', string.format('junction tour: %s, drive %d: the car put at (%.0f, %.0f), %.1f m %s of the graph\'s line, on the '
    .. 'surface at %.1f m (the graph: %.1f m), %.0f s after the drive was picked', T.list[T.i].name, T.k, x, y, off or 0,
    off and (off >= 0 and 'right' or 'left') or 'either side', z, a.z, T.t))
  local e = dv.at[#dv.at]
  local anchor = ctx.anchor()
  local j = T.list[T.i]
  local label = string.format('%s%s', j.name, #T.drives > 1 and string.format(' (level %d of %d)', T.k, #T.drives) or '')
  T.dest, T.label = nil, label
  if anchor then
    local lat, lon = anchor:worldToGeodetic(e.x, e.y, e.z)
    T.dest = { lat = lat, lon = lon }
  end
  ctx.say(string.format('Junction %d of %d: %s', T.i, #T.list, label), 6)
  T.phase, T.t, T.slow = 'settle', 0, 0
  return true
end

-- the next drive of this junction, or the next junction
local function nextDrive(why)
  if T.k < #T.drives then
    T.k, T.start, T.tries = T.k + 1, 1, 0
    beginDrive()
  else
    nextJunction(why)
  end
end

-- A start that did not do (the car set down elsewhere than it was asked, the AI not getting it going from there): the drive
-- started again from the next point along it (START_TRIES starts at most); goOn(): the drive goes on from where the car is.
local function restart(why, goOn)
  local ctx, dv = T.ctx, T.drives[T.k]
  local j = T.list[T.i].name
  T.tries = (T.tries or 0) + 1
  if T.tries < M.START_TRIES and (T.start or 1) < #dv.at - 2 then
    ctx.log('W', string.format('junction tour: %s, drive %d: %s: started again from the next point along it', j, T.k, why))
    pcall(ctx.stopAi)
    T.start = (T.start or 1) + 1
    beginDrive()
  else
    ctx.log('W', string.format('junction tour: %s, drive %d: %s: gone on from where the car is', j, T.k, why))
    goOn()
  end
end

-- every frame (dt: s)
function M.update(dt)
  if not T then return end
  local ctx = T.ctx
  T.t = T.t + dt
  local j = T.list[T.i]
  if T.phase == 'go' then
    if ctx.ready() then
      local took, why = ctx.teleport(j.lat, j.lon, 'Junction: ' .. j.name)
      if took then
        T.phase, T.t, T.roadsIn, T.waits = 'teleporting', 0, false, {}
      elseif T.t > 30 then
        nextJunction('teleport refused: ' .. tostring(why))
      end
    end
  elseif T.phase == 'teleporting' then
    if T.t > 30 then T.phase, T.t = 'loading', 0 end        -- (no teleport landing seen: the place may be the same anchor's)
  elseif T.phase == 'loading' then
    local anchor = ctx.anchor()
    if not anchor then return end
    local x, y, z = anchor:geodeticToWorld(j.lat, j.lon, 0)
    T.p = { x = x, y = y, z = z }
    if not T.roadsIn then
      local ready, why = ctx.roadsReady(x, y, M.DRIVE_M + 40)
      if not ready then
        if why then T.waits[why] = (T.waits[why] or 0) + dt end
        if T.t < M.ROADS_MAX_S then return end
        return nextJunction(string.format('the roads round it not in after %d s%s', M.ROADS_MAX_S, M.waitsText(T.waits)))
      end
      ctx.log('I', string.format('junction tour: %s: the roads round it in %.0f s after the teleport%s', j.name, T.t,
        M.waitsText(T.waits)))
      T.roadsIn, T.t = true, 0          -- (the navgraph's wait from here)
    end
    local nodes = ctx.nodes(x, y, M.DRIVE_M + 40)
    if not nodes or not next(nodes) then
      if T.t < M.LOAD_MAX_S then return end
      return nextJunction('no navgraph')
    end
    ctx.log('I', string.format('junction tour: %s: the navgraph in %.0f s after the roads', j.name, T.t))
    -- (the graph the map has is whole: Earth applies one built in one piece, and ctx.nodes gives it only once it covers
    -- the drive's reach. One with no way through has none later either: the next junction at once, not after LOAD_MAX_S,
    -- which the tour stood through at each such junction: Mount Fuji's car park and its snow shed, 60 s each, 2026-12-02)
    T.drives = M.drives(nodes, T.p, math.max(M.NEAR_M, j.radius or 0))
    if #T.drives == 0 then return nextJunction('no drive through it on the navgraph') end
    T.k, T.start, T.tries = 1, 1, 0
    T.nodes = nodes
    beginDrive()
  elseif T.phase == 'placing' then
    if not placeCar() and T.t > M.LOAD_MAX_S then
      T.ctx.log('W', string.format('junction tour: %s, drive %d: no road surface at its start', j.name, T.k))
      nextDrive('no road surface at its start')
    end
  elseif T.phase == 'settle' then
    -- the game may have set the car down elsewhere than it was asked (a spot it could not take): seen a few frames later,
    -- the teleport applied, before the free car has rolled on a slope
    if not T.checked and T.t >= 0.25 then
      T.checked = true
      local car = ctx.car()
      local moved = car and T.placed and d2(pos3(car.pos), T.placed) or 0
      if moved > M.PLACE_TOL_M then
        return restart(string.format('the game set it %.0f m from where it was put', moved), function()
          ctx.drive(T.drives[T.k].names, T.dest, 'Junction: ' .. T.label)
          T.phase, T.t, T.moved = 'driving', 0, true
        end)
      end
    end
    if T.t >= M.SETTLE_S then
      ctx.drive(T.drives[T.k].names, T.dest, 'Junction: ' .. T.label)
      T.phase, T.t, T.moved = 'driving', 0, false
    end
  elseif T.phase == 'driving' then
    local car = ctx.car()
    local at = T.drives[T.k].at
    local e = at[#at]
    local done
    if car and d2(pos3(car.pos), e) <= M.ARRIVE_M then done = 'arrived' end
    if T.t > 5 and ctx.arrived and ctx.arrived() then done = 'arrived (the GPS)' end
    if car then
      if not T.moved and d2(pos3(car.pos), T.placed) >= M.START_MOVE_M then
        T.moved = true
        ctx.log('I', string.format('junction tour: %s, drive %d: the car going %.1f s after its route was asked', j.name,
          T.k, T.t))
      end
      if not T.moved and T.t > M.START_S and (car.speed or 0) < 1 then
        T.moved = true
        return restart('the AI did not get it going from there', function() end)
      end
    end
    if car and T.t > 10 then
      T.slow = (car.speed or 0) < 1 and (T.slow + dt) or 0
      if T.slow > M.STUCK_S then done = 'stopped short' end
    end
    if T.t > M.DRIVE_MAX_S then done = 'took too long' end
    if done then
      ctx.stopAi()
      T.why, T.phase, T.t = done, 'pause', 0
    end
  elseif T.phase == 'pause' then
    if T.t >= M.PAUSE_S then nextDrive(T.why) end
  end
end

-- A junction's weight in the tour's order: its size (the Earth build's seconds there, as server/evals/earth_eval.py
-- measured them: the heavy interchanges last, where the tour waits longest for the roads), else its radius (m round it:
-- among the light ones), else 0.
function M.size(j) return j.size or j.radius or 0 end

-- The junctions set (server/evals/junctions.json) as the tour's list, the light ones first (size ascending; those of
-- one size in the file's order): each one's lat, lon (an entry given by xy in its anchor's frame: through that anchor).
-- geodesy: Earth's (newAnchor).
function M.fromSet(set, geodesy)
  local out = {}
  for _, j in ipairs(set and set.junctions or {}) do
    local lat, lon
    if j.at then
      lat, lon = j.at[1], j.at[2]
    elseif j.xy and j.anchor and geodesy then
      lat, lon = geodesy.newAnchor(j.anchor[1], j.anchor[2]):worldToGeodetic(j.xy[1], j.xy[2], 0)
    end
    if lat and lon then
      out[#out + 1] = { name = j.name, lat = lat, lon = lon, radius = j.radius, what = j.what, size = j.size }
    end
  end
  for i = 2, #out do               -- (an insertion sort: stable, and the list is short)
    local v, k = out[i], i - 1
    while k >= 1 and M.size(out[k]) > M.size(v) do out[k + 1] = out[k]; k = k - 1 end
    out[k + 1] = v
  end
  return out
end

-- The junctions named from on (nil: all of them), or nil when none has that name.
function M.from(list, from)
  if not from then return list end
  for i, j in ipairs(list) do
    if j.name == from then
      local rest = {}
      for k = i, #list do rest[#rest + 1] = list[k] end
      return rest
    end
  end
  return nil
end

-- The game's side ---------------------------------------------------------------------------------------------------
-- (Earth's own modules and the game's globals, read while the tour runs: never in the tests)

local function earthState()
  local c = rawget(_G, 'beamngEarth_core')
  local ok, st = pcall(function() return c and c._state and c._state() end)
  return ok and type(st) == 'table' and st or nil
end

local function earthModule(name)
  local ok, m = pcall(require, 'beamngEarth/' .. name)
  return ok and type(m) == 'table' and m or nil
end

local function api() return rawget(_G, 'beamngEarth_api') end

local function ownLog(level, msg) if log then log(level, 'beamngEarth.tour', msg) end end

local function gameCtx()
  local function veh() return getPlayerVehicle and getPlayerVehicle(0) or nil end
  return {
    anchor = function() local es = earthState(); return es and es.inOurLevel and es.anchor or nil end,
    ready = function() local a = api(); return a ~= nil and a.ready() end,
    teleport = function(lat, lon, name)
      local a = api()
      if not a then return false, 'BeamNG.Earth is not loaded' end
      return a.teleport(lat, lon, name)
    end,
    roadsReady = function(x, y, r)
      local es, roads = earthState(), earthModule('roads')
      if not (es and es.anchorId and roads) then return true end
      local why = roads.unreadyAround(es.anchorId, x, y, r)
      return why == nil, why
    end,
    nodes = function(x, y, r)
      local ng, es = earthModule('navgraph'), earthState()
      if not (ng and es and es.anchorId and ng.appliedCovers(es.anchorId, x, y, r)) then return nil end
      local ok, m = pcall(function() return map and map.getMap and map.getMap() end)
      return ok and m and m.nodes or nil
    end,
    car = function()
      local v = veh()
      if not v then return nil end
      local p = v:getPosition()
      local speed = 0
      if v.getVelocity then
        local ok, vel = pcall(v.getVelocity, v)
        if ok and vel and vel.x then speed = math.sqrt(vel.x * vel.x + vel.y * vel.y) end
      end
      return { pos = { x = p.x, y = p.y, z = p.z }, speed = speed }
    end,
    -- every static surface (the roads as built, decks, the terrain) a ray down from top meets before bottom
    surfaces = function(x, y, top, bottom)
      local out = {}
      if not (castRayStatic and vec3) then return out end
      local z = top
      while z > bottom and #out < 16 do
        local reach = z - bottom
        local hit = castRayStatic(vec3(x, y, z), vec3(0, 0, -1), reach)
        if not (hit and hit < reach) then break end
        out[#out + 1] = z - hit
        z = z - hit - 0.05              -- (on through it: a deck's underside, the road under it)
      end
      return out
    end,
    -- m to the right of the graph's edge a -> b that centres the player's body in a legal lane going that way: Earth's own
    -- rule (gps.recoveryOffset, the autodrive's recovery: the graph's lines are roads' centres, a car on one straddles the
    -- lanes, or a median built there). nil: no car, the edge gone from the graph (it is made again as roads load), too narrow.
    laneOffset = function(nodes, a, b)
      local g, v = earthModule('gps'), veh()
      if not (nodes and g and v) then return nil end
      local na, nb = nodes[a], nodes[b]
      if not (na and nb and na.pos and nb.pos) then return nil end
      local dx, dy = nb.pos.x - na.pos.x, nb.pos.y - na.pos.y
      local hl = math.sqrt(dx * dx + dy * dy)
      if hl < 1e-6 then return nil end
      local half = vec3(1, 1, 1)
      if v.getSpawnWorldOOBB then
        local ok, e = pcall(function() return v:getSpawnWorldOOBB():getHalfExtents() end)
        if ok and e then half = e end
      end
      local ng = earthModule('navgraph')
      local point = { segment = { a = a, b = b }, t = 0, dx = dx / hl, dy = dy / hl }
      local ok, off = pcall(g.recoveryOffset, nodes, point, math.min(math.abs(half.x), math.abs(half.y)),
        ng and ng.rules and ng.rules.rightHandDrive or false)
      return ok and tonumber(off) or nil
    end,
    place = function(pos, dir)
      local v = veh()
      if not v then return end
      local rot = quatFromDir(vec3(dir.x, dir.y, 0):normalized(), vec3(0, 0, 1))
      spawn.safeTeleport(v, vec3(pos.x, pos.y, pos.z), rot, nil, nil, false, nil, true)     -- (as Earth's own)
      v:queueLuaCommand('recovery.clear()')
      v:queueLuaCommand('obj:requestReset(RESET_PHYSICS)')     -- (repaired where it stands: a drive's crash not carried on)
    end,
    -- Earth's GPS to the drive's end and Earth's autodrive on (its route on the map, the arrows, the car's AI in its lane
    -- at the legal speed, unstuck when it stalls): no driving of ours
    drive = function(_names, dest, label)
      local g = earthModule('gps')
      if not (dest and g) then return end
      g.setDestination(dest.lat, dest.lon, label)
      g.setAutodrive(true)
    end,
    arrived = function()
      local g, a = earthModule('gps'), api()
      return g ~= nil and a ~= nil and not g.autodrive() and a.gps() == nil
    end,
    stopAi = function()
      local g = earthModule('gps')
      if g then g.setAutodrive(false) end
    end,
    gpsClear = function() local a = api(); if a then a.gpsClear() end end,
    say = function(msg, seconds) local a = api(); if a then a.notify(msg, seconds) end end,
    log = ownLog,
  }
end

local asked = nil       -- { from } while the server's junctions are awaited

-- The console's: the tour from the junction named from on (nil: all of them). The set comes from the server
-- (junctions_result: _onJunctions).
function M.start(from)
  if M.running() then return 'a tour is running: beamngEarth_tour.stop() first' end
  local net = earthModule('net')
  if not (net and net.send({ type = 'junctions' })) then return 'the BeamNG.Earth server is not connected' end
  asked = { from = from }
  return 'junction tour: the junctions asked of the server'
end

-- The server's answer to start (core.lua's junctions_result): { set = the junctions file's contents } or { error }.
function M._onJunctions(msg)
  if not asked then return end
  local from = asked.from
  asked = nil
  if type(msg) ~= 'table' or type(msg.set) ~= 'table' then
    ownLog('E', 'junction tour: no junctions from the server: ' .. tostring(type(msg) == 'table' and msg.error or msg))
    return
  end
  local list = M.from(M.fromSet(msg.set, earthModule('geodesy')), from)
  if not list then ownLog('E', 'junction tour: no junction named ' .. tostring(from)); return end
  if #list == 0 then ownLog('E', 'junction tour: the server\'s set has no junctions'); return end
  M.begin(gameCtx(), list)
end

-- Extension hooks (each returns at its first line while no tour runs)
function M.onUpdate(dtReal)
  if not T then return end
  local ok, err = pcall(M.update, dtReal)
  if not ok then
    ownLog('E', 'junction tour failed: ' .. tostring(err))
    M.stop('error')
  end
end

function M.onBeamNGEarthTeleported() M.onAnchor() end

return M
