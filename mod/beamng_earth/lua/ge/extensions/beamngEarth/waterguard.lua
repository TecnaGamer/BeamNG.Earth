-- Water columns above tunnel roofs and below road surfaces. Pure geometry; no engine or player state.
local M = { MIN_SIZE = 16, MAX_BLOCKS = 256, CLEARANCE = 1 }
local CELL, EDGE = 64, .1   -- spatial index, and allowance for mesh placement and rounded coordinates
local abs, min, max, floor = math.abs, math.min, math.max, math.floor

-- Index the actual top faces, not a road centreline or terrain samples. A record is owned by a tile
-- instance until its last collision mesh goes. Each cell holds offsets into its flat triangle list.
function M.deck(grid, r, add)
  if add then
    local x0, y0, x1, y1, z = math.huge, math.huge, -math.huge, -math.huge, math.huge
    for _, p in ipairs(r.nodes) do
      x0, y0, x1, y1, z = min(x0, p[1]), min(y0, p[2]), max(x1, p[1]), max(y1, p[2]), min(z, p[3])
    end
    r.box = { x0 - EDGE, y0 - EDGE, x1 + EDGE, y1 + EDGE, z - M.CLEARANCE }
    for i = 1, #r.top, 3 do
      local a, b, c = r.nodes[r.top[i]], r.nodes[r.top[i + 1]], r.nodes[r.top[i + 2]]
      for x = floor(min(a[1], b[1], c[1]) / CELL), floor(max(a[1], b[1], c[1]) / CELL) do
        local col = grid[x]
        if not col then col = {}; grid[x] = col end
        for y = floor(min(a[2], b[2], c[2]) / CELL), floor(max(a[2], b[2], c[2]) / CELL) do
          local cell = col[y]
          if not cell then cell = {}; col[y] = cell end
          local list = cell[r]
          if not list then list = {}; cell[r] = list end
          list[#list + 1] = i
        end
      end
    end
  else
    local b = r.box
    for x = floor(b[1] / CELL), floor(b[3] / CELL) do
      local col = grid[x]
      if col then
        for y = floor(b[2] / CELL), floor(b[4] / CELL) do
          local cell = col[y]
          if cell then cell[r] = nil; if not next(cell) then col[y] = nil end end
        end
        if not next(col) then grid[x] = nil end
      end
    end
  end
  return r.box
end

-- Separating axes of the oriented water rectangle and the triangle. A bounding box alone lowers
-- a parallel channel beside a diagonal bridge, even when their edges never meet.
local function outside(ax, ay, bx, by, cx, cy, l, w)
  local nx, ny = ay - by, bx - ax
  local d = nx * ax + ny * ay
  local extent = l * abs(nx) + w * abs(ny)
  return (d > extent and nx * cx + ny * cy >= d) or (d < -extent and nx * cx + ny * cy <= d)
end

local function planeLimit(a, b, c, x, y, ux, uy, l, w, sx, sy)
  local ax, ay, bx, by, cx, cy = a[1] - x, a[2] - y, b[1] - x, b[2] - y, c[1] - x, c[2] - y
  ax, ay = ax * ux + ay * uy, ay * ux - ax * uy
  bx, by = bx * ux + by * uy, by * ux - bx * uy
  cx, cy = cx * ux + cy * uy, cy * ux - cx * uy
  if min(ax, bx, cx) > l or max(ax, bx, cx) < -l or min(ay, by, cy) > w or max(ay, by, cy) < -w
      or outside(ax, ay, bx, by, cx, cy, l, w) or outside(bx, by, cx, cy, ax, ay, l, w)
      or outside(cx, cy, ax, ay, bx, by, l, w) then return math.huge end
  local za = a[3] + sx * (a[1] - x) + sy * (a[2] - y)
  local zb = b[3] + sx * (b[1] - x) + sy * (b[2] - y)
  local zc = c[3] + sx * (c[1] - x) + sy * (c[2] - y)
  if za == zb and zb == zc then return za end
  -- A distant low abutment must not drain a channel crossing the high end of a long face.
  -- Both minima (over the triangle and over the rectangle) bound the common footprint from below.
  local det = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
  if abs(det) < 1e-8 then return min(za, zb, zc) end
  local dx = ((zb - za) * (cy - ay) - (zc - za) * (by - ay)) / det
  local dy = ((zc - za) * (bx - ax) - (zb - za) * (cx - ax)) / det
  return max(min(za, zb, zc), za - dx * ax - dy * ay - abs(dx) * l - abs(dy) * w)
end

-- Ceiling for the centre of a horizontal or tilted water surface. The separation of two planes
-- is linear: its minimum over a deck triangle is at a vertex. sx, sy are the water plane's -dz/dx,y.
local function ceiling(grid, x, y, ux, uy, l, w, sx, sy, level)
  l, w = l + EDGE, w + EDGE
  local hx, hy = abs(ux) * l + abs(uy) * w, abs(uy) * l + abs(ux) * w
  local high = (level or math.huge) + abs(sx) * hx + abs(sy) * hy
  local cap = math.huge
  for i = floor((x - hx) / CELL), floor((x + hx) / CELL) do
    local col = grid[i]
    if col then
      for j = floor((y - hy) / CELL), floor((y + hy) / CELL) do
        local cell = col[j]
        if cell then
          for r, list in pairs(cell) do
            if r.box[5] < high then
              local top, nodes = r.top, r.nodes
              for _, k in ipairs(list) do
                local a, b, c = nodes[top[k]], nodes[top[k + 1]], nodes[top[k + 2]]
                if min(a[3], b[3], c[3]) - M.CLEARANCE < high then
                  cap = min(cap, planeLimit(a, b, c, x, y, ux, uy, l, w, sx, sy))
                end
              end
            end
          end
        end
      end
    end
  end
  return cap - M.CLEARANCE
end

function M.surface(grid, x, y, size)
  if not next(grid) then return math.huge end
  return ceiling(grid, x, y, 1, 0, size / 2, size / 2, 0, 0)
end

local function affected(changes, x0, y0, x1, y1, z)
  for _, b in ipairs(changes) do
    if b[5] < z and b[1] <= x1 and b[3] >= x0 and b[2] <= y1 and b[4] >= y0 then return true end
  end
  return false
end

-- Segment interval inside an expanded axis-aligned box (Liang-Barsky).
local function interval(a, b, x0, y0, x1, y1)
  local lo, hi = 0, 1
  for axis = 1, 2 do
    local p, d = a[axis], b[axis] - a[axis]
    local low, high = axis == 1 and x0 or y0, axis == 1 and x1 or y1
    if math.abs(d) < 1e-12 then
      if p < low or p > high then return end
    else
      local u, v = (low - p) / d, (high - p) / d
      if u > v then u, v = v, u end
      lo, hi = math.max(lo, u), math.min(hi, v)
      if lo > hi then return end
    end
  end
  return lo, hi
end

function M.segments(records)
  local out = {}
  for _, r in pairs(records) do
    for i = 2, #r.nodes do
      local a, b = r.nodes[i - 1], r.nodes[i]
      out[#out + 1] = { a = { a[1], a[2], a[3] + r.h }, b = { b[1], b[2], b[3] + r.h }, r = r.r }
    end
  end
  return out
end

function M.cap(t, segments, depth)
  local nx, ny = t.nx or 0, t.ny or 0
  local nz = math.sqrt(math.max(0, 1 - nx * nx - ny * ny))
  -- Rotation moves a deep block's bottom sideways; include it as well as the surface overlap.
  local half = (t.size / 2 + .5) * (1 + math.abs(nx * ny) / (1 + nz))
    + depth * math.sqrt(nx * nx + ny * ny)
  local result = depth
  for _, s in ipairs(segments) do
    local r = s.r
    local lo, hi = interval(s.a, s.b, t.x - half - r, t.y - half - r, t.x + half + r, t.y + half + r)
    if lo then
      local function roof(u)
        return nx * (s.a[1] + u * (s.b[1] - s.a[1]) - t.x)
          + ny * (s.a[2] + u * (s.b[2] - s.a[2]) - t.y)
          + nz * (s.a[3] + u * (s.b[3] - s.a[3]) - t.z)
      end
      result = math.min(result, -math.max(roof(lo), roof(hi)) - r * (math.abs(nx) + math.abs(ny)) - M.CLEARANCE)
    end
  end
  return math.max(0, result)
end

local function child(t, dx, dy)
  local size = t.size / 2
  local x, y = t.x + dx * size / 2, t.y + dy * size / 2
  local nx, ny = t.nx or 0, t.ny or 0
  local nz = math.sqrt(math.max(1e-12, 1 - nx * nx - ny * ny))
  return { x = x, y = y, z = (t.originalZ or t.z) - (nx * (x - t.x) + ny * (y - t.y)) / nz,
    size = size, nx = nx, ny = ny }
end

local function guardBlock(t, segments, depth, grid)
  if grid and next(grid) then
    local nx, ny = t.nx or 0, t.ny or 0
    local nz = math.sqrt(max(1e-12, 1 - nx * nx - ny * ny))
    local half = (t.size / 2 + .5) * (1 + abs(nx * ny) / (1 + nz))
    local z = ceiling(grid, t.x, t.y, 1, 0, half, half, nx / nz, ny / nz, t.z)
    if z < t.z then t.originalZ, t.z = t.z, z end
  end
  -- Apply tunnel depth to the final, possibly lowered surface, not the original water plane.
  t.depth = M.cap(t, segments, depth)
end

function M.blocks(tiles, segments, depth, grid, changes, previous)
  if changes then
    local hit = false
    for _, t in pairs(tiles) do
      local nx, ny = abs(t.nx or 0), abs(t.ny or 0)
      local nz = math.sqrt(max(1e-12, 1 - nx * nx - ny * ny))
      local h = (t.size / 2 + .5) * (1 + nx * ny / (1 + nz))
      if affected(changes, t.x - h, t.y - h, t.x + h, t.y + h, t.z + (nx + ny) * h / nz) then
        hit = true; break
      end
    end
    if not hit then return previous end
  end
  if #segments == 0 and not (grid and next(grid)) then return tiles end
  local out, count = {}, 0
  for key, t in pairs(tiles) do
    local c = { x = t.x, y = t.y, z = t.z, size = t.size, nx = t.nx, ny = t.ny }
    guardBlock(c, segments, depth, grid)
    out[key], count = c, count + 1
  end
  -- Largest affected cell first, zero-depth cells first. A bounded object count; when full, the coarser
  -- parent is still capped safely, at the cost of shallower water over a wider patch of seabed.
  while count + 3 <= math.max(count, M.MAX_BLOCKS) do
    local best, priority
    for key, t in pairs(out) do
      if (t.depth < depth - .001 and t.size > M.MIN_SIZE) or (t.originalZ and t.size > 4) then
        local p = t.size * ((t.depth <= .01 or t.originalZ) and 1000000 or 1)
        if not priority or p > priority or (p == priority and key < best) then best, priority = key, p end
      end
    end
    if not best then break end
    local t = out[best]
    out[best] = nil
    for i = 0, 3 do
      local c = child(t, i % 2 == 0 and -1 or 1, i < 2 and -1 or 1)
      guardBlock(c, segments, depth, grid)
      out[best .. 'q' .. i] = c
    end
    count = count + 3
  end
  return out
end

-- A Catmull-Rom span p,a,b,q is a convex blend of a,b plus
-- t(1-t)/2 * ((1-t)(a-p) + t(b-q)). Bound that last term for width, position and height.
local function upper(p, a, b, q, k)
  return max(a[k], b[k]) + max(0, a[k] - p[k], b[k] - q[k]) / 8
end

-- Sweep the full width between nodes. At bends, bound the turn of the cross-section with the
-- three controls of the quadratic tangent. A straight river has no extra reach along its length.
local function span(grid, p, a, b, q, level)
  local dx, dy = b[1] - a[1], b[2] - a[2]
  local len = math.sqrt(dx * dx + dy * dy)
  local ux, uy = 1, 0
  if len > 0 then ux, uy = dx / len, dy / len end
  local ax, ay, bx, by = a[1] - p[1], a[2] - p[2], q[1] - b[1], q[2] - b[2]
  local f, g = ax * ux + ay * uy, bx * ux + by * uy
  local l, r = ay * ux - ax * uy, by * ux - bx * uy
  local half = upper(p, a, b, q, 4) / 2
  local forward = min(len + f, len + g, 4 * len - f - g)
  local extra = forward > 0 and half * min(1, max(abs(l), abs(r), abs(l + r)) / forward)
    or half + max(abs(f), abs(g)) / 8
  local z = ceiling(grid, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2, ux, uy,
    len / 2 + extra, half + max(abs(l), abs(r)) / 8, 0, 0, level)
  return z, len
end

local function interpolate(a, b, t)
  local n = {}
  for k = 1, 5 do n[k] = a[k] + (b[k] - a[k]) * t end
  return n
end

local function riverUnderDeck(r, grid)
  local src = r.nodes
  local split, hit
  for i = 2, #src do
    local a, b = src[i - 1], src[i]
    local p, q = src[i - 2] or a, src[i + 1] or b
    local high = upper(p, a, b, q, 3)
    local z, len = span(grid, p, a, b, q, high)
    if high > z then
      hit = true
      if len > 6 then
        split = split or {}
        split[i] = math.ceil(len / 6)
      end
    end
  end
  if not hit then return r end

  -- Keep one flowing River. Extra controls near the crossing leave the rest of a long span at
  -- its old level. Own the nodes: a rebase must not transform a shared raw node a second time.
  local nodes = {}
  for i, n in ipairs(src) do
    if split and split[i] then
      for j = 1, split[i] - 1 do nodes[#nodes + 1] = interpolate(src[i - 1], n, j / split[i]) end
    end
    nodes[#nodes + 1] = { unpack(n) }
  end
  local limits = {}
  for i = 2, #nodes do
    local a, b = nodes[i - 1], nodes[i]
    local z = span(grid, nodes[i - 2] or a, a, b, nodes[i + 1] or b)
    if z < math.huge then
      limits[i - 1], limits[i] = min(limits[i - 1] or z, z), z
      a[3], b[3] = min(a[3], z), min(b[3], z)
    end
  end
  -- If the largest adjacent step is D, lowering the protected controls by at most D/7
  -- leaves a step <= 8D/7, hence at most D/7 spline overshoot. Also safe for linear fluid.
  local step = 0
  for i = 2, #nodes do
    if limits[i] or limits[i - 1] then step = max(step, abs(nodes[i][3] - nodes[i - 1][3])) end
  end
  for i, z in pairs(limits) do nodes[i][3] = min(nodes[i][3], z - step / 7) end
  return { kind = r.kind, flow = r.flow, nodes = nodes }
end

-- A spline can overshoot node depths. Over bores use two-node spans with constant depth;
-- both linear and endpoint-clamped Catmull-Rom stay in the same straight corridor.
local function borePieces(key, r, segments)
  local nodes
  for i = 2, #r.nodes do
    local a, b = r.nodes[i - 1], r.nodes[i]
    local len = math.sqrt((b[1] - a[1]) ^ 2 + (b[2] - a[2]) ^ 2)
    local box = { x = (a[1] + b[1]) / 2, y = (a[2] + b[2]) / 2, z = min(a[3], b[3]),
      size = len + max(a[4], b[4]) }
    local depth = max(a[5], b[5])
    if M.cap(box, segments, depth) < depth then
      if not nodes then
        nodes = {}
        for j = 1, i - 1 do nodes[j] = r.nodes[j] end
      end
      local n = math.ceil(len / M.MIN_SIZE)
      for j = 1, n - 1 do nodes[#nodes + 1] = interpolate(a, b, j / n) end
    end
    if nodes then nodes[#nodes + 1] = b end
  end
  if not nodes then return end
  local out = {}
  for i = 2, #nodes do
    local a, b = nodes[i - 1], nodes[i]
    local box = { x = (a[1] + b[1]) / 2, y = (a[2] + b[2]) / 2, z = min(a[3], b[3]),
      size = max(abs(b[1] - a[1]), abs(b[2] - a[2])) + max(a[4], b[4]) }
    local cap = min(a[5], b[5], M.cap(box, segments, max(a[5], b[5])))
    if cap > .01 then
      local p, q = { unpack(a) }, { unpack(b) }
      p[5], q[5] = cap, cap
      out[key .. 'g' .. i] = { kind = r.kind, flow = r.flow, nodes = { p, q } }
    end
  end
  return out
end

-- Conservative spline bounds, cached per source piece. A streaming deck change visits these
-- boxes, not every river node in the world. The raw controls remain available for the last release.
local function riverBox(nodes)
  local x0, y0, z0, x1, y1, z1, w = math.huge, math.huge, math.huge, -math.huge, -math.huge, -math.huge, 0
  for _, n in ipairs(nodes) do
    x0, y0, z0 = min(x0, n[1]), min(y0, n[2]), min(z0, n[3])
    x1, y1, z1, w = max(x1, n[1]), max(y1, n[2]), max(z1, n[3]), max(w, n[4])
  end
  local dx, dy = (x1 - x0) / 8 + w * 9 / 16, (y1 - y0) / 8 + w * 9 / 16
  return { x0 - dx, y0 - dy, x1 + dx, y1 + dy, z1 + (z1 - z0) / 8 }
end

function M.rivers(rivers, segments, grid, changes, previous)
  local touched, planned = false, false
  for key, r in pairs(rivers) do
    if changes and not r.box then r.box = riverBox(r.nodes) end
    if not changes or affected(changes, unpack(r.box)) then
      local lowered = r
      -- A mapped ford is deliberately a short wet crossing (drivefeat.ford_rivers).
      if grid and next(grid) and key:sub(1, 5) ~= 'ford_' then lowered = riverUnderDeck(r, grid) end
      local pieces = #segments > 0 and borePieces(key, lowered, segments)
      if not pieces and lowered ~= r then pieces = { [key] = lowered } end
      if pieces or r.plan then touched = true end
      r.plan = pieces
    end
    if r.plan then planned = true end
  end
  if changes and not touched then return previous end
  if not planned then return rivers end
  local out = {}
  for key, r in pairs(rivers) do
    if r.plan then
      for k, piece in pairs(r.plan) do out[k] = piece end
    else
      out[key] = r
    end
  end
  return out
end

return M
