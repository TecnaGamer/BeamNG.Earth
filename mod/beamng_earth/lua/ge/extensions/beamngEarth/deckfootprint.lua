-- Deck hold geometry in the collider's frame. Hulls are flat CCW xy pairs.
local M = {}

local function worldFootprint(veh)
  local ob = veh:getSpawnWorldOOBB()
  local c, half, dir = ob:getCenter(), ob:getHalfExtents(), veh:getDirectionVector()
  local length = math.sqrt(dir.x * dir.x + dir.y * dir.y)
  if length < 1e-6 or half.x <= 0 or half.y <= 0 then return false end
  local dx, dy = dir.x / length, dir.y / length
  return {c, {x = c.x + dx * half.y, y = c.y + dy * half.y, z = c.z},
             {x = c.x - dy * half.x, y = c.y + dx * half.x, z = c.z}}
end

local function rectangle(veh, tile, what, transform, cache)
  if cache.world == nil then
    local ok, fp = pcall(worldFootprint, veh)
    cache.world = ok and fp or false
  end
  if not cache.world then return nil end
  -- All pieces in the tile have the deck's pivot. Transform the centre and
  -- its two half-axis endpoints once per tile during a held-queue pass.
  if not cache[tile] then
    local fp = cache.world
    local c = transform(fp[1], tile, what)
    local u = transform(fp[2], tile, what)
    local v = transform(fp[3], tile, what)
    cache[tile] = {x=c.x, y=c.y, ux=u.x-c.x, uy=u.y-c.y, vx=v.x-c.x, vy=v.y-c.y}
  end
  return cache[tile]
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

-- Test both sides of a rectangle axis. Project relative to its centre.
local function separated(r, h, nx, ny, margin)
  local reach = math.abs(nx*r.ux + ny*r.uy) + math.abs(nx*r.vx + ny*r.vy)
              + margin * math.sqrt(nx*nx + ny*ny)
  local lo, hi = math.huge, -math.huge
  for i = 1, #h, 2 do
    local d = nx*(h[i]-r.x) + ny*(h[i+1]-r.y)
    lo, hi = math.min(lo, d), math.max(hi, d)
  end
  return lo > reach or hi < -reach
end

function M.overlaps(veh, p, tile, what, transform, box, cache, margin, radius)
  local h = box[7]
  local r = rectangle(veh, tile, what, transform, cache or {})
  if not r then
    return p.x >= box[1]-radius and p.x <= box[4]+radius and p.y >= box[2]-radius and p.y <= box[5]+radius
      and discOver(p, h, radius)
  end
  local rx, ry = math.abs(r.ux) + math.abs(r.vx) + margin, math.abs(r.uy) + math.abs(r.vy) + margin
  if r.x + rx < box[1] or r.x - rx > box[4] or r.y + ry < box[2] or r.y - ry > box[5] then return false end
  if separated(r, h, -r.uy, r.ux, margin) or separated(r, h, -r.vy, r.vx, margin) then return false end
  -- SAT on the hull's outward normals. Along each, the edge is the extreme
  -- hull support, so only the rectangle's nearest point needs projecting.
  local x, y = h[#h-1], h[#h]
  for i = 1, #h, 2 do
    local nx, ny = h[i+1]-y, x-h[i]
    local reach = math.abs(nx*r.ux + ny*r.uy) + math.abs(nx*r.vx + ny*r.vy)
                + margin * math.sqrt(nx*nx + ny*ny)
    if nx*(r.x-x) + ny*(r.y-y) > reach then return false end
    x, y = h[i], h[i+1]
  end
  return true
end

return M
