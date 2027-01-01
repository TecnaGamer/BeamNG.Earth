-- Traffic Driver Styles: which of the removed, still colliding trees hurry a collision rebuild.
--
-- A removed Forest item goes on colliding until the next be:reloadCollision (obstacles.lua, STALE_*). staleScan asked for
-- a rebuild, one a second at most, whenever any solid item within STALE_M was gone. While driving that is nearly always:
-- trees.lua takes the collision off every tree the car has passed (BEHIND_M: removed and made again as an item that does
-- not collide), so the rebuilds ran at their fastest pace for most of a drive.
--
-- Now a removed item counts only when all of this is so:
--  * nothing is drawn in its place (a tree made again without collision is still there to see: nobody hits "nothing");
--  * a vehicle drives toward it and is there within AHEAD_S: the player, or any other active vehicle (every one in the
--    game, not only the traffic's own list). A player that stands counts within AHEAD_MAX_M;
--  * for a vehicle other than the player's: it stands on or beside a road (ROAD_PAD_M). The player may be off the road.
-- The others are remembered and looked at again at every scan, until a rebuild, whoever asked for it, has taken them away.
-- The roll wait is not touched: under STALE_ROLL_MS a hurried rebuild is put off as any other (roads.deferWhileRolling).
--
-- Unknown counts as "in the way": an item without a position, no road graph, too many to look at. An error:
-- the caller goes back to the old rule. After a jump (another origin, a teleport) the known places stay right: an item
-- says where it was made, and its collision stays there (trees.lua M.transform).
local A = {}

A.AHEAD_S = 6              -- (a look every 0.5 s and a rebuild a second at most: 4 s and more are left to the car)
A.AHEAD_MIN_M = 60         -- a slow car, or one just set off or put back on the road
A.AHEAD_MAX_M = 400        -- and every way round the player while it stands
A.RING_M = 15              -- this near in any direction
A.SIDE_M = 10              -- to the side of its way, and SIDE_TAN m more for each m ahead (a bend, a turn)
A.SIDE_TAN = 0.6
A.ROLL_MS = 0.5            -- slower: it stands (only the player's own counts then)
A.ROAD_PAD_M = 8           -- beside the road's edge
A.DRAWN_M = 1              -- an item this near the removed one's place is the same tree
A.MAX = 1000               -- waiting: more are not looked at one by one (one rebuild for all), ...
A.MAX_ROADS = 40           -- ... and this many looked up in the road graph a scan
A.ROAD_AGAIN = 10          -- "not by a road" is looked up again after this many scans (the road graph grows)

-- Pure: does the vehicle c { x, y, vx, vy, player } meet (x, y) soon?
function A.meets(c, x, y)
  local dx, dy = x - c.x, y - c.y
  local d2 = dx * dx + dy * dy
  local v = math.sqrt(c.vx * c.vx + c.vy * c.vy)
  if v < A.ROLL_MS and not c.player then return false end
  if d2 <= A.RING_M * A.RING_M then return true end
  if v < A.ROLL_MS then return d2 <= A.AHEAD_MAX_M * A.AHEAD_MAX_M end   -- (the player: it may set off any way, and then the
                                            -- rebuild can wait half a minute; standing, none of them is a stutter)
  local reach = math.min(A.AHEAD_MAX_M, math.max(A.AHEAD_MIN_M, v * A.AHEAD_S))
  if d2 > reach * reach then return false end
  local along = (dx * c.vx + dy * c.vy) / v
  return along > 0 and math.abs(dx * c.vy - dy * c.vx) / v <= A.SIDE_M + A.SIDE_TAN * along
end

-- Is (x, y) on or beside a road? The nearest edge of the game's road graph; true when that cannot be told.
function A.byRoad(x, y, z)
  if not (map and map.findClosestRoad and map.getMap) then return true end
  local n1, n2 = map.findClosestRoad(vec3(x, y, z or 0))
  if not n1 then return true end            -- (an empty graph, or nothing found: not known)
  local nodes = (map.getMap() or {}).nodes
  local a, b = nodes and nodes[n1], nodes and nodes[n2]
  if not (a and b and a.pos and b.pos) then return true end
  local dx, dy = b.pos.x - a.pos.x, b.pos.y - a.pos.y
  local l2 = dx * dx + dy * dy
  local t = l2 > 0 and math.max(0, math.min(1, ((x - a.pos.x) * dx + (y - a.pos.y) * dy) / l2)) or 0
  local qx, qy = a.pos.x + dx * t - x, a.pos.y + dy * t - y
  return math.sqrt(qx * qx + qy * qy) <= math.max(a.radius or 0, b.radius or 0) + A.ROAD_PAD_M
end

-- Every active vehicle of the game.
function A.vehicles()
  local out, player = {}, be:getPlayerVehicleID(0)
  for i = 0, be:getObjectCount() - 1 do
    local o = be:getObject(i)
    if o and o:getActive() then
      local p, v = o:getPosition(), o:getVelocity()
      out[#out + 1] = { x = p.x, y = p.y, z = p.z, vx = v.x, vy = v.y, player = o:getId() == player }
    end
  end
  return out
end

-- Is a tree drawn where the removed item w { x, y, k = its tile's key, i = its row } stood?
local function drawn(w, tiles, places)
  local t = w.k and tiles[w.k]
  if not t or t.moved or t.ghost or t.drop or t.flush then return false end
  local it = t.made and t.made[w.i]
  if not it then return false end
  local p = places[it]
  if not p then
    local ok, pp = pcall(function() return it:getPosition() end)
    if not (ok and pp) then return false end
    p = { x = pp.x, y = pp.y }
    places[it] = p
  end
  return math.abs(p.x - w.x) <= A.DRAWN_M and math.abs(p.y - w.y) <= A.DRAWN_M
end

-- One scan. stale: staleScan's record (prev: the solid items of the last scan -> their places; wrapper: a new one each
-- time the scan starts); cur: the solid items now; tiles: trees.debugTiles(); places: item -> { x, y }; rl: rebuilds so
-- far; n, nearest: the old rule's count; p: the player's position.
-- -> how many count, the nearest's distance from the player
function A.count(stale, cur, tiles, places, rl, n, nearest, p)
  local m = stale.ahead
  if not m or m.of ~= stale.wrapper then
    m = { of = stale.wrapper, list = {}, scans = 0 }
    stale.ahead = m
  end
  m.scans = m.scans + 1
  -- what a rebuild since the last scan took away
  if rl ~= m.rl then m.rl, m.list = rl, {} end
  local list = m.list
  for it, q in pairs(stale.prev) do
    if not cur[it] then
      if type(q) ~= 'table' then list[#list + 1] = {}
      elseif (q.x - p.x) ^ 2 + (q.y - p.y) ^ 2 <= 4 * A.AHEAD_MAX_M * A.AHEAD_MAX_M then
        list[#list + 1] = { x = q.x, y = q.y, k = q.k, i = q.i }
      end
    end
  end
  -- (each solid item's tile and row, for drawn(): with its place, known from the scan after its first)
  for k, t in pairs(tiles) do
    if t.made and t.solid then
      for i in pairs(t.solid) do
        local q = stale.prev[t.made[i]]
        if type(q) == 'table' and not q.k then q.k, q.i = k, i end
      end
    end
  end
  if #list > A.MAX then return math.max(n, 1), nearest end
  local count, near, cars, looked = 0, nil, nil, 0
  for _, w in ipairs(list) do
    local hit, d = w.x == nil, 0
    if not hit then
      cars = cars or A.vehicles()
      for _, c in ipairs(cars) do
        if A.meets(c, w.x, w.y) then
          if not c.player and (w.road == nil or (w.road == false and m.scans - w.roadAt >= A.ROAD_AGAIN)) then
            looked = looked + 1
            if looked <= A.MAX_ROADS then w.road, w.roadAt = A.byRoad(w.x, w.y, c.z), m.scans end
          end
          if c.player or w.road ~= false then hit = true break end
        end
      end
      hit = hit and not drawn(w, tiles, places)
      d = math.sqrt((w.x - p.x) ^ 2 + (w.y - p.y) ^ 2)
    end
    if hit then
      count = count + 1
      if not near or d < near then near = d end
    end
  end
  return count, near
end

return A
