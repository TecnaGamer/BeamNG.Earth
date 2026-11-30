-- Deck hold geometry in the collider's frame. Hulls are flat CCW xy pairs.
local M = {}

local function worldFootprint(veh)
  local ob = veh:getSpawnWorldOOBB()
  local c, half = ob:getCenter(), ob:getHalfExtents()
  if half.x <= 0 or half.y <= 0 or half.z < 0 then return false end
  local fp = {c}
  local ok = pcall(function()
    for i, extent in ipairs({half.x, half.y, half.z}) do
      local axis = ob:getAxis(i-1)
      local norm = math.sqrt(axis.x^2 + axis.y^2 + axis.z^2)
      if not (norm > 0) then error('invalid OOBB axis') end
      local scale = extent / norm
      fp[i+1] = {x=c.x + axis.x*scale, y=c.y + axis.y*scale, z=c.z + axis.z*scale}
    end
  end)
  if not ok then
    -- Some vehicles expose extents only. This sphere encloses every tilted corner.
    return {c, radius=math.sqrt(half.x^2 + half.y^2 + half.z^2)}
  end
  return fp
end

local function footprint(veh, tile, what, transform, cache)
  if cache.world == nil then
    local ok, fp = pcall(worldFootprint, veh)
    cache.world = ok and fp or false
  end
  local fp = cache.world
  if not fp then return nil end
  local frames = cache[tile]
  if not frames then frames = {}; cache[tile] = frames end
  local pivot = tile.parts and tile.parts[what] and tile.parts[what].pivot or 0
  if not frames[pivot] then
    local c = transform(fp[1], tile, what)
    local r = {x=c.x, y=c.y, radius=fp.radius}
    for i = 2, #fp do
      local v = transform(fp[i], tile, what)
      r[#r+1] = {x=v.x-c.x, y=v.y-c.y}
    end
    frames[pivot] = r
  end
  return frames[pivot]
end

local function discOver(p, h, radius)
  local x, y = h[#h-1], h[#h]
  local inside = #h >= 6
  for i = 1, #h, 2 do
    local dx, dy = h[i] - x, h[i+1] - y
    local px, py = p.x - x, p.y - y
    if dx * py - dy * px < 0 then inside = false end
    local l2 = dx * dx + dy * dy
    local s = l2 > 0 and math.max(0, math.min(1, (px * dx + py * dy) / l2)) or 0
    local ex, ey = px - s * dx, py - s * dy
    if ex * ex + ey * ey <= radius * radius then return true end
    x, y = h[i], h[i+1]
  end
  return inside
end

-- The XY projection is the sum of three projected half axes. On a banked
-- vehicle the up axis contributes to the footprint too.
local function support(r, nx, ny, margin)
  return math.abs(nx*r[1].x + ny*r[1].y) + math.abs(nx*r[2].x + ny*r[2].y)
       + math.abs(nx*r[3].x + ny*r[3].y) + margin * math.sqrt(nx*nx + ny*ny)
end

local function separated(r, h, nx, ny, margin)
  local reach = support(r, nx, ny, margin)
  local lo, hi = math.huge, -math.huge
  for i = 1, #h, 2 do
    local d = nx*(h[i]-r.x) + ny*(h[i+1]-r.y)
    lo, hi = math.min(lo, d), math.max(hi, d)
  end
  return lo > reach or hi < -reach
end

function M.overlaps(veh, p, tile, what, transform, box, cache, margin, radius)
  local h = box[7]
  local r = footprint(veh, tile, what, transform, cache or {})
  if not r or r.radius then
    if r then p, radius = r, r.radius + margin end
    return p.x >= box[1]-radius and p.x <= box[4]+radius and p.y >= box[2]-radius and p.y <= box[5]+radius
      and discOver(p, h, radius)
  end
  local rx, ry = support(r, 1, 0, margin), support(r, 0, 1, margin)
  if r.x + rx < box[1] or r.x - rx > box[4] or r.y + ry < box[2] or r.y - ry > box[5] then return false end
  for _, axis in ipairs(r) do
    if separated(r, h, -axis.y, axis.x, margin) then return false end
  end
  -- SAT on the hull's outward normals. Along each, the edge is the extreme
  -- hull support, so only the footprint's nearest point needs projecting.
  local x, y = h[#h-1], h[#h]
  for i = 1, #h, 2 do
    local nx, ny = h[i+1]-y, x-h[i]
    local reach = support(r, nx, ny, margin)
    if nx*(r.x-x) + ny*(r.y-y) > reach then return false end
    x, y = h[i], h[i+1]
  end
  return true
end

return M
