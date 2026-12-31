-- Traffic Driver Styles: parked cars standing in a driving lane (the pure part).
--
-- BeamNG.Earth's road tiles bring parking spots along the kerbs (its parking.lua hands them to the game's own parking).
-- Now and then such a row runs on over a road beside its own: at Kosinskoye Shosse in Moscow a pickup stood 1.5 m off the
-- middle of a one-lane slip road 3.4 m wide, and the traffic queued behind it for good (in game 2026-12-25; 2 of the 863
-- spots within 700 m had their middle on a road). So the spots are measured against the road graph, and one that shuts a
-- lane is given the game's own "banned" tag: its parking puts no car there. A car already on one is put on another spot
-- (the main file: when the player does not see it, or once somebody has waited behind it for WAIT_S).
local P = {}

P.CHECK_S = 1
P.SPOTS_PER_LOOK = 150     -- spots measured in one look at most
P.CELL_M = 50              -- the graph's edges by squares this size
P.HALF_WIDTH_M = 1.0       -- a parked car, across ...
P.HALF_LENGTH_M = 2.3      -- ... and along (a stall at right angles to the road)
P.PASS_M = 3.0             -- a car gets by where this much of the road is left beside it (the second car there, a van 2.2 m
                           -- off the middle, left 2.9)
P.IN_LANE_M = 0.5          -- a road of more lanes: the car's middle this far inside the road's edge stands in a lane
P.MIN_DRIVABILITY = 0.25   -- (the roads the game's traffic uses)
P.DZ_M = 3                 -- a road this far over or under the spot is another level
P.WAIT_S = 6
P.TRIES = 25               -- spots tried for a car in one look
P.NEW_MIN_M = 120          -- the new spot: this far from the player at least (BeamNG.Earth's UNHIDE_MIN_M) ...
P.NEW_MAX_M = 400          -- ... and at most (its START_M)

-- Pure: does a car parked at (x, y), its nose along (dx, dy), shut the road or a lane of it? e: { ax, ay, bx, by, r (half
-- width), n (lanes) } -> bool, its distance from the road's middle, the road left beside it (m)
function P.shuts(x, y, dx, dy, e)
  local ex, ey = e.bx - e.ax, e.by - e.ay
  local l = math.sqrt(ex * ex + ey * ey)
  if l < 0.5 or (e.r or 0) <= 0 then return false end
  ex, ey = ex / l, ey / l
  local rx, ry = x - e.ax, y - e.ay
  local along = rx * ex + ry * ey
  if along < 0 or along > l then return false end
  local lat = math.abs(rx * ey - ry * ex)
  local dl = math.sqrt(dx * dx + dy * dy)
  local cos = dl > 0 and math.abs(dx * ex + dy * ey) / dl or 1
  local half = P.HALF_WIDTH_M * cos + P.HALF_LENGTH_M * math.sqrt(math.max(0, 1 - cos * cos))
  if lat - half >= e.r then return false, lat end                   -- (all of it off the road)
  local left = e.r + lat - half
  return left < P.PASS_M or ((e.n or 1) >= 2 and e.r - lat > P.IN_LANE_M), lat, left
end

-- Pure: which way a spot's cars face (its rot * vec3(0, 1, 0), the game's quaternion order; checked against the cars
-- standing on 8 of them in game 2026-12-25)
function P.forward(q)
  return 2 * (q.x * q.y + q.w * q.z), 1 - 2 * (q.x * q.x + q.z * q.z)
end

-- Pure: the graph's edges by squares: nodes [id] = { pos, radius, links = { [id2] = { drivability, lanes } } }
function P.index(nodes)
  local grid, n = {}, 0
  for a, na in pairs(nodes or {}) do
    for b, link in pairs(na.links or {}) do
      local nb = nodes[b]
      if nb and na.pos and nb.pos and (link.drivability or 1) >= P.MIN_DRIVABILITY then
        local e = { ax = na.pos.x, ay = na.pos.y, az = na.pos.z or 0, bx = nb.pos.x, by = nb.pos.y, bz = nb.pos.z or 0,
          r = ((na.radius or 0) + (nb.radius or 0)) * 0.5, n = type(link.lanes) == 'string' and #link.lanes or 1 }
        n = n + 1
        local pad = e.r + P.HALF_LENGTH_M
        for cx = math.floor((math.min(e.ax, e.bx) - pad) / P.CELL_M), math.floor((math.max(e.ax, e.bx) + pad) / P.CELL_M) do
          for cy = math.floor((math.min(e.ay, e.by) - pad) / P.CELL_M), math.floor((math.max(e.ay, e.by) + pad) / P.CELL_M) do
            local k = cx .. ',' .. cy
            local c = grid[k]
            if not c then c = {} grid[k] = c end
            c[#c + 1] = e
          end
        end
      end
    end
  end
  return grid, n
end

-- Pure: the first edge of the index that a car parked at (x, y, z) shuts -> edge, its distance from the middle, the road
-- left | nil
function P.shutEdge(grid, x, y, z, dx, dy)
  for _, e in ipairs(grid[math.floor(x / P.CELL_M) .. ',' .. math.floor(y / P.CELL_M)] or {}) do
    local shut, lat, left = P.shuts(x, y, dx, dy, e)
    if shut then
      local ex, ey = e.bx - e.ax, e.by - e.ay
      local t = ((x - e.ax) * ex + (y - e.ay) * ey) / (ex * ex + ey * ey)
      if math.abs(e.az + (e.bz - e.az) * t - (z or 0)) <= P.DZ_M then return e, lat, left end
    end
  end
  return nil
end

return P
