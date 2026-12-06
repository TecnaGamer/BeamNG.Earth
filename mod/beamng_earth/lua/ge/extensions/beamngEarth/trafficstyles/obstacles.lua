-- Traffic Driver Styles: invisible obstacles on the road (the pure part).
--
-- In BeamNG.Earth's forests traffic kept crashing into nothing ("invisible trees that are gone, but traffic still hits
-- them", the user, 2026-11-30): a log of 2026-11-30 had 14 traffic crashes with no other car within 30 m, 4 of them
-- within 2 s of the car being put back 200-290 m ahead of the player. BeamNG.Earth's trees (trees.lua) are Forest
-- items; an item collides only after a collision rebuild (be:reloadCollision), and a removed one keeps colliding
-- until the next rebuild, which BeamNG.Earth puts off up to 30 s and more (removed items ask for none; 80 s between
-- two rebuilds in that session's game log), and a Forest moved at an origin rebase draws its items in the new place
-- while their collision stays in the old one.
--
-- So every SCAN_S each traffic car near the player (NEAR_M) looks ahead along its way (a static ray, castRayStatic,
-- RAY_UP_M over the ground, rayLen of its speed): something static it would hit there, standing MIN_HEIGHT_M or
-- more over the ground just short of it (not a slope or a kerb), on its road (within the road's half width): the
-- trees there looked at. No tree drawn within ITEM_M of it (or only one of a moved, "ghost" Forest): an invisible
-- obstacle. BeamNG.Earth is asked for a collision rebuild there (roads.requestCollision with a box: its own rule makes
-- it due by the player's distance), and a car about to reach it (within REACT_S) is put elsewhere when the player does
-- not see it, else held still until the player looks away (HOLD_*). Each one is looked at again after the next
-- rebuild (gone or not: the log says which kind it was). Two rays: RAY_UP_M and RAY_LOW_M over the ground.
local O = {}

O.SCAN_S = 0.5
O.NEAR_M = 320
-- (any car rolling: a car moving off from a standstill (or just put back) was looked at only from 6 m/s on, and at 21:35
-- one was 3 m from the obstacle by then and hit it, in game 2026-11-30)
O.MIN_MS = 1
O.RAY_UP_M = 0.75
O.RAY_LOW_M = 0.45         -- a second ray, for low things (a stump, a rock)
-- A car the player sees, about to reach an invisible obstacle: held still (cap HOLD_MS) until the player looks away
-- (then put elsewhere), the obstacle is gone, or HOLD_S (slowed to 3 m/s it still crept into it, in game 21:35).
O.HOLD_MS = 0
O.HOLD_S = 20
O.RAY_FWD_M = 2.4          -- from about the car's front
O.RAY_MIN_M = 15
-- (4 s of driving, 150 m at most: at 195 km/h 60 m was 1.1 s, and BeamNG.Earth's rebuild came 2.6 s after it was
-- asked for; a reckless one hit a removed tree that a rebuild then took away, in game 2026-11-30 21:43. 2.5 s was too
-- short to stop before a visible thing standing in its lane, 2026-12-02)
O.RAY_MAX_M = 150
O.RAY_S = 4
-- Three rays across the car (its middle and SIDE_M either side, about its corners): a box standing in half of a lane
-- was missed by the one ray down the middle, and the taxi and pickup hit it with a corner (in game 2026-12-02).
O.SIDE_M = 0.8
O.RAYS = { { 0, O.RAY_UP_M }, { 0, O.RAY_LOW_M }, { -O.SIDE_M, O.RAY_UP_M }, { O.SIDE_M, O.RAY_UP_M } }  -- { right, up }
O.LOG_ITEM_M = 10          -- (the log: the nearest tree or prop this near, a long one's own position being its end)
O.MIN_HEIGHT_M = 0.35
O.ROAD_PAD_M = 0.3
O.ITEM_M = 3.0
O.REACT_S = 4
O.REQUEST_GAP_S = 3        -- one rebuild request at most this often
O.PROBE_MAX_S = 90
O.SAME_M = 6               -- a hit this near one already watched is the same obstacle

-- Pure: how far ahead a car at v m/s looks.
function O.rayLen(v)
  return math.max(O.RAY_MIN_M, math.min(O.RAY_MAX_M, (tonumber(v) or 0) * O.RAY_S))
end

-- Pure: something standing up out of the ground (hitZ: where the ray hit; groundZ: the ground just short of it)?
function O.standing(hitZ, groundZ)
  if not hitZ then return false end
  if not groundZ then return true end      -- (no ground under it found: over a drop, or inside something)
  return hitZ - groundZ >= O.MIN_HEIGHT_M
end

-- Pure: the distance from (px, py) to the segment (ax, ay) - (bx, by).
function O.segDist(px, py, ax, ay, bx, by)
  local dx, dy = bx - ax, by - ay
  local l2 = dx * dx + dy * dy
  local t = l2 > 0 and math.max(0, math.min(1, ((px - ax) * dx + (py - ay) * dy) / l2)) or 0
  local qx, qy = ax + dx * t - px, ay + dy * t - py
  return math.sqrt(qx * qx + qy * qy)
end

-- Pure: is (px, py) on one of the road segments segs [{ax, ay, bx, by, r}] (within its half width r and ROAD_PAD_M)?
-- -> on, the distance from the nearest segment's centre line
function O.onRoad(px, py, segs)
  local best, on = nil, false
  for _, s in ipairs(segs or {}) do
    local d = O.segDist(px, py, s[1], s[2], s[3], s[4])
    if not best or d < best then best = d end
    if d <= (s[5] or 0) + O.ROAD_PAD_M then on = true end
  end
  return on, best
end

-- Pure: the nearest of items [{x, y, ghost, ...}] to (x, y) within r (ITEM_M) -> item, distance | nil
function O.nearestItem(items, x, y, r)
  local best, bd = nil, r or O.ITEM_M
  for _, it in ipairs(items or {}) do
    local d = math.sqrt((it.x - x) ^ 2 + (it.y - y) ^ 2)
    if d <= bd then best, bd = it, d end
  end
  return best, best and bd or nil
end

-- Pure: what was hit: 'tree' (one drawn there: a real tree on the road, left alone), 'ghostTree' (one of a moved
-- Forest: drawn elsewhere, its collision here) or 'unseen' (none drawn: a removed one, or something else).
-- near: the nearest within LOG_ITEM_M: a long one (a guard rail, a fence: its own position is one end of it) there
-- counts as drawn (an obstacle at a road's edge, 2.9 m off its centre, stayed after a rebuild, in game 21:42).
O.LONG = { 'guardrail', 'fence', 'barrier', 'rail', 'wall', 'gantry' }
function O.long(shape)
  if type(shape) ~= 'string' then return false end
  local s = shape:lower()
  for _, w in ipairs(O.LONG) do if s:find(w, 1, true) then return true end end
  return false
end
function O.kind(item, near, objName)
  if type(objName) == 'string' and objName:find('^TerrainBlock') then return 'ground' end
  if not item and near and O.long(near.shape) then return 'tree' end
  if not item then return 'unseen' end
  if item.ghost or item.moved then return 'ghostTree' end
  return 'tree'
end

-- Visible things standing in a car's lane (2026-12-02: BeamNG.Earth puts some of OpenStreetMap's buildings on the road,
-- a box over two lanes of a toll plaza on the M-12; jersey barriers inside a wide road; the traffic AI steers round
-- cars only, never round static things, so it drove into them: "traffic crashes into them, maybe they could brake in
-- time", the user). Whatever a car's rays hit straight ahead that stands in its own way along the road (inPath: the
-- hit's place across the road within PATH_HALF_M of the car's own, measured from the road's centre line where each one
-- is, so a guard rail at the outer edge of a bend is not in its way) is an obstacle whatever it is.
-- (half a car's width, 0.95, and some: a car turned a little toward the ground over the road hit it 1.5 m off its line,
-- in game 2026-12-02)
O.PATH_HALF_M = 1.8
O.PATH_ALIGN_COS = math.cos(math.rad(35))   -- (the road there runs about the car's way: not a side street's)
-- (and the hit on that road: within its half width and PATH_ROAD_PAD_M of the segment itself, not of its line drawn on:
-- a lamp 95 m off a bending road, straight ahead of a car, was taken for one in its way and held it from 94 m off, while
-- it crept on into the ground standing over the road nearer than that, in game 2026-12-02 on the M-12 at Lugovoy)
O.PATH_ROAD_PAD_M = 2

-- Pure: the signed distance right of the segment's centre line, the segment turned to run along (hx, hy); and how
-- well it runs that way (cos).
local function segLat(px, py, s, hx, hy)
  local dx, dy = s[3] - s[1], s[4] - s[2]
  local l = math.sqrt(dx * dx + dy * dy)
  if l < 0.1 then return nil end
  dx, dy = dx / l, dy / l
  local al = dx * hx + dy * hy
  if al < 0 then dx, dy, al = -dx, -dy, -al end
  return (px - s[1]) * dy - (py - s[2]) * dx, al
end

-- Pure: the segment of segs [{ax, ay, bx, by, r}] nearest (px, py)
local function nearestSeg(px, py, segs)
  local best, bd = nil, nil
  for _, s in ipairs(segs or {}) do
    local d = O.segDist(px, py, s[1], s[2], s[3], s[4])
    if not bd or d < bd then best, bd = s, d end
  end
  return best
end

-- Pure: is the hit (hx, hy) in the way of the car at (cx, cy) heading (dx, dy) along the road segs? -> bool, the
-- difference across the road (m)
function O.inPath(hx, hy, cx, cy, dx, dy, segs)
  local sh, sc = nearestSeg(hx, hy, segs), nearestSeg(cx, cy, segs)
  if not (sh and sc) then return false end
  if O.segDist(hx, hy, sh[1], sh[2], sh[3], sh[4]) > (sh[5] or 0) + O.PATH_ROAD_PAD_M then return false end
  local lh, ah = segLat(hx, hy, sh, dx, dy)
  local lc, ac = segLat(cx, cy, sc, dx, dy)
  if not (lh and lc) or ah < O.PATH_ALIGN_COS or ac < O.PATH_ALIGN_COS then return false end
  local diff = math.abs(lh - lc)
  return diff <= O.PATH_HALF_M, diff
end

-- Pure: what a car does about an obstacle dist m ahead at v m/s: 'away' (put elsewhere: the player does not see it),
-- 'slow' (braked to a stop short of it: stopCap) or nil (not near yet, or not one: a tree or a rail drawn there and not
-- in its way). An invisible one (unseen, ghostTree) anywhere on its road; any kind in its way (inPath).
-- ('unknown': the trees' positions could not be read: nothing done but the rebuild asked for, unless in its way)
-- ('ground': the ray hit the terrain itself standing over the road (Engine.castRay names a TerrainBlock), whatever tree
-- or lamp stands near: a lamp 2.3 m from the ground over the M-12 at Lugovoy made it a "tree drawn there", left alone,
-- and a 200BX drove into the ground, in game 2026-12-02)
local INVISIBLE = { unseen = true, ghostTree = true, ground = true }
function O.act(kind, dist, v, seen, inPath)
  if not inPath and not INVISIBLE[kind] then return nil end
  if not dist or dist > math.max(O.RAY_MIN_M, (tonumber(v) or 0) * O.REACT_S) then return nil end
  return seen and 'slow' or 'away'
end

-- Pure: the speed cap of a car dist m short of an obstacle: stopped STOP_M short of it, braking at STOP_DECEL from
-- there back (a car capped at 0 at once from 90 km/h stopped 60 m short of the thing; one slowed to 3 m/s next to it
-- crept into it, in game 2026-11-30 21:35).
O.STOP_M = 20
O.STOP_DECEL = 3
function O.stopCap(dist)
  local room = (tonumber(dist) or 0) - O.STOP_M
  if room <= 0 then return 0 end
  return math.sqrt(2 * O.STOP_DECEL * room)
end

-- A car the player sees, an obstacle in its lane: into the next lane its way instead of stopping, when that lane is
-- free of cars (LN.laneClear) and of the obstacle (its own ray down that lane) and there is room to move over
-- (MOVE_ROOM of the lane move's length, LN.moveDist). Its keep-to-lane moves wait till it is PASS_S past the thing.
O.MOVE_ROOM = 0.7
O.PASS_S = 4

-- Pure: the lanes beside lane idx its way (mine: its lanes' indices), nearer the centre of the road first.
function O.sideLanes(idx, mine, n)
  local out = {}
  local set = {}
  for _, i in ipairs(mine or {}) do set[i] = true end
  local cands = { idx - 1, idx + 1 }
  table.sort(cands, function(a, b) return math.abs(a - (n + 1) / 2) < math.abs(b - (n + 1) / 2) end)
  for _, i in ipairs(cands) do if set[i] then out[#out + 1] = i end end
  return out
end

-- Trees removed but still colliding, cleared sooner (checked in game 2026-11-30 through the game's MCP server: three
-- solid oaks made, one removed with removeItem as BeamNG.Earth does, one moved under the map with updateItem as the
-- game's own dynamicProps does: both still hit by a ray 3 s on; one be:reloadCollision (2-3 ms here, 1,950 static
-- instances) and both were gone; rebuilds every second jolted no traffic car). BeamNG.Earth asks for no rebuild when it
-- removes solid items, and while the player's car rolls under FAST_MS (90 km/h) it puts rebuilds off for up to 30 s
-- (roads.deferWhileRolling: a rebuild with the wheels rolling on its terrain trapped them at 3-5 m/s, drove out of a
-- hit at 14 m/s). So every STALE_SCAN_S its solid items are compared with the last look's: one gone within STALE_M of
-- the player -> a rebuild asked for (roads.requestCollision) and, until it has run, roads.RELOAD_EVERY_S = STALE_GAP_S
-- and the roll wait only under STALE_ROLL_MS (58 km/h). After the rebuild BeamNG.Earth's own values are back.
O.STALE_SCAN_S = 0.5
O.STALE_M = 400
O.STALE_GAP_S = 1
O.STALE_ROLL_MS = 16

-- Pure: the keys of prev (item -> {x, y}) not in cur (item -> true) within r of (px, py): their count and the nearest's
-- distance. (An entry without a position counts as near.)
function O.goneNear(prev, cur, px, py, r)
  local n, nearest = 0, nil
  for it, p in pairs(prev or {}) do
    if not cur[it] then
      local d = type(p) == 'table' and math.sqrt((p.x - px) ^ 2 + (p.y - py) ^ 2) or 0
      if d <= r then
        n = n + 1
        if not nearest or d < nearest then nearest = d end
      end
    end
  end
  return n, nearest
end

-- Pure: BeamNG.Earth's roll wait (orig(speed, sinceMs)) while removed trees wait for a rebuild (pending): only under
-- STALE_ROLL_MS.
function O.deferStale(orig, pending, speed, sinceMs)
  if pending and speed and speed >= O.STALE_ROLL_MS then return false end
  return orig(speed, sinceMs)
end

-- BeamNG.Earth's far clumps (trees.FAR_ONLY: one stock forest-filler shape for a forest square's 4-8 trees, shown only
-- beyond CLUMP_M) were made solid within SOLID_M like any tree, and CLUMP_M comes down with the tree quality (low: 101
-- m against SOLID_M 200): 412 solid fillers stood round the player in game 2026-11-30 22:15, their collision hulls over
-- the roads the traffic drove (a reckless car at 120 km/h 8.7 m from a forest_group's). They are made non-colliding
-- (trees.NO_COLLIDE[group] = true for each FAR_ONLY group, the tiles refreshed); the single trees near the player stay
-- solid. Pure: the FAR_ONLY groups not yet in no_collide.
function O.clumpGroups(farOnly, noCollide)
  local out = {}
  for g, on in pairs(farOnly or {}) do
    if on and not (noCollide and noCollide[g]) then out[#out + 1] = g end
  end
  table.sort(out)
  return out
end

-- Pits in the road (2026-12-02: BeamNG.Earth's ground sometimes sinks into a crater across a road, its road surface
-- not there; the traffic drove into it one after another, "can you add a check for pits too", the user). Ahead along
-- its way, every PIT_STEP_M to the ray's length (rayLen), the ground is looked for by a ray down from PIT_UP_M over the
-- ground at the sample before, PIT_RAY_M long: none (a drop deeper than that), or PIT_DROP_M lower than the sample
-- before (a 30 % slope: no road is that steep) -> a pit there. Only where the sample is in the car's way along the road
-- (inPath): straight on past a bend is the verge, its ditch no pit. A pit is an obstacle in its way (act, stopCap) but
-- never driven round (it takes the whole road as often as not).
O.PIT_STEP_M = 4
O.PIT_UP_M = 2.5
O.PIT_RAY_M = 8
O.PIT_DROP_M = 1.2

-- Pure: the first pit edge in samples [{ d = m ahead, z = the ground | false }] (samples[1]: the ground under the car)
-- -> the edge's index (the last good sample), its depth (nil: no ground found) | nil
function O.pitEdge(samples)
  for i = 2, #(samples or {}) do
    local a, b = samples[i - 1], samples[i]
    if not a.z then return nil end
    if not b.z then return i - 1, nil end
    if a.z - b.z >= O.PIT_DROP_M then return i - 1, a.z - b.z end
  end
  return nil
end

-- Pure: is (x, y) within SAME_M of one of probes [{x, y}]?
function O.known(probes, x, y)
  for _, p in ipairs(probes or {}) do
    if (p.x - x) ^ 2 + (p.y - y) ^ 2 < O.SAME_M * O.SAME_M then return p end
  end
  return nil
end

return O
