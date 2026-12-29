-- The railway pieces that are solid only some of the time (server railways.GATES, earthfast railmesh/drive.rs; with
-- "Solid railway rails" on):
--  * 'railcolS1'..: where two tracks meet, each one's rail stands inside the other's gauge. The pieces of the route that is
--    set are solid, the other route's are not. The next train to reach the place decides: coming from one of the two
--    tracks it gets its own route; where it may take either, the player's choice (M.throw, a key) or the track that goes
--    on. One that stands or drives away has no say, and nothing moves under a train. A switch that lies over the edge of
--    two tiles is told of in both: the two are set as one.
--  * 'railcolX': the panels between the rails at a tile's road crossings: a car drives over them, a train's flanges hang
--    under the rails' tops there, so they are not solid while something runs on the track towards them, or stands there.
-- A tile's 'railRoutes' = { pieces = { { { junction, side }, ... }, ... }, junctions = { { a, b = line, set, c, r }, ... },
-- x = { line, ... }, xc = { { x, y, z, r }, ... } }: a line is the rails' top x, y, z ... in the tile's frame, xc the
-- middle of each x's crossings and how far they reach from it, a junction's side 0 is a, 1 is b.
-- Nothing runs without such a tile. Not yet tried in the game.
local M = {}

M.PANEL = 'railcolX'
M.PIECES = 160       -- (server railways.GATE_PARTS_MAX; the throat of a large station has 131)
M.LIST, M.SET = { M.PANEL }, { [M.PANEL] = true }
for i = 1, M.PIECES do
  local what = 'railcolS' .. i
  M.LIST[i + 1], M.SET[what] = what, true
end
function M.with(list)
  for _, what in ipairs(M.LIST) do list[#list + 1] = what end
  return list
end

M.CHECK_S = 0.2           -- s between two looks at who is on the tracks
M.ON_M = 0.9              -- m: a vehicle's middle this near a route's line is on it ...
M.OFF_M = 1.3             -- ... and this far from another's is not on that one
M.ON_COS = 0.94           -- ... pointing along it (20 degrees)
M.DOWN_M, M.UP_M = 1.5, 4.5     -- m under and over the rails' top a train's middle is within
M.ON_S = 0.6              -- s on a track before a vehicle counts as a train (a car thrown across one does not)
M.CLEAR_M = 9             -- m past the place where the rails meet a train still stands in it (more for a long vehicle)
M.LATE_S = 1.4            -- s before a train is there a switch still can be set (this check, then roads.lua's collision rebuild)
M.ZONE_M = 12             -- m between the two halves of a switch in two tiles (drive.rs ZONE_GAP)
M.MOVES = 0.3             -- m/s towards a place: a train is coming to it
M.JUMP_M = 30             -- m between two looks: put there, not driven
M.PANEL_S = 4             -- s after the last train before the panels are solid again
M.PANEL_CLEAR_M = 3       -- ... and no vehicle's middle this near the track
M.GONE_S = 60             -- s a dropped tile's switches are remembered (the server sends a tile again, under a train too)
M.THROW_M = 400           -- m ahead M.throw looks for a switch
M.NEXT_M = 30             -- ... and those this close behind it are chosen with it (a crossover just behind a branch)
M.CHOICE_S = 180          -- s a choice holds (with a train in the switch at least CHOICE_KEEP_S more: a long one)
M.CHOICE_KEEP_S = 30

M.onSet = nil             -- (roads.lua) function(tile, part, solid): make a made part solid or not
M.say = function(text) if ui_message then pcall(ui_message, text, 4, 'beamngEarthRail') end end

local tiles = {}          -- key -> { t, routes, at = its lines in the world, state = { [j] = side }, open = is the panel off,
                          --          last = { [j] = { [vehicle id] = side } }, fresh = not looked at yet }
local gone = {}           -- key -> { routes, state, last, open, idle, left (s) } of a tile dropped a moment ago
local choices = {}        -- { left (s), { x, y, z }, ... }: places along the route the player chose, through its switches
local onTrack = {}        -- vehicle id -> { s it has been on a track, x, y }
local since, count = 0, 0
local look = false          -- (something changed: look at once, not in CHECK_S)
local groups, linked = {}, false      -- { { e, j, q, flip }, .., held = a train is in it }: one switch, its halves in the tiles

function M.count() return count end

function M.add(key, t, routes)
  M.drop(key)
  local old = gone[key]
  gone[key] = nil
  if type(routes) ~= 'table' or type(routes.pieces) ~= 'table' or type(routes.junctions) ~= 'table' then return end
  -- (plain track, no switch and no crossing: nothing to look at)
  if #routes.pieces == 0 and #routes.junctions == 0 and #(type(routes.x) == 'table' and routes.x or {}) == 0 then return end
  t.railPos = type(routes.pos) == 'table' and routes.pos or nil
  local e = { t = t, routes = routes, state = {}, open = false, idle = 0, last = {}, fresh = true }
  for j, q in ipairs(routes.junctions) do e.state[j], e.last[j] = q.set or 0, {} end
  if old then
    -- (the server sent the tile again, maybe under a train: what was set stays set)
    e.open, e.idle = old.open and type(routes.x) == 'table' and #routes.x > 0, old.idle
    local function pos(rt, q) return q.c[1] + (rt.pos and rt.pos[1] or 0), q.c[2] + (rt.pos and rt.pos[2] or 0), q.c[3] end
    for j, q in ipairs(routes.junctions) do
      -- (those without routes are over the server's limit: nothing is set there)
      for i, p in ipairs(q.a and q.c and old.routes.junctions or {}) do
        if p.a and p.c then
          local x, y, z = pos(routes, q)
          local ox, oy, oz = pos(old.routes, p)
          if math.abs(x - ox) < 1 and math.abs(y - oy) < 1 and math.abs(z - oz) < 1 then
            e.state[j], e.last[j] = old.state[i], old.last[i]
          end
        end
      end
    end
  end
  tiles[key] = e
  linked, look = false, true    -- (looked at in the next frame: before its pieces are made, or a ghost under it goes)
  count = count + 1
end

function M.drop(key)
  local e = tiles[key]
  if not e then return end
  gone[key] = { routes = e.routes, state = e.state, last = e.last, open = e.open, idle = e.idle, left = M.GONE_S }
  tiles[key] = nil
  linked = false
  count = count - 1
end

function M.clear()
  tiles, gone, choices, onTrack, count, since = {}, {}, {}, {}, 0, 0
  look = false
  groups, linked = {}, false
end

-- Is tile t's part solid as things are set now?
local function solid(e, what)
  if what == M.PANEL then return not e.open end
  local piece = e.routes.pieces[tonumber(what:sub(9))]
  if not piece then return true end
  for _, p in ipairs(piece) do
    if e.state[p[1] + 1] ~= p[2] then return false end
  end
  return true
end
function M.solid(key, what)
  local e = tiles[key]
  if not e then return true end
  return solid(e, what)
end

-- Pure: how a point lies to the line (flat x, y, z): m from it, m over it, the line's direction there, m along it.
function M.foot(line, x, y, z)
  local best, up, dx, dy, along = math.huge, 0, 1, 0, 0
  local s = 0
  for i = 1, #line - 5, 3 do
    local ax, ay, az = line[i], line[i + 1], line[i + 2]
    local ex, ey = line[i + 3] - ax, line[i + 4] - ay
    local l2 = ex * ex + ey * ey
    if l2 > 1e-9 then
      local f = math.max(0, math.min(1, ((x - ax) * ex + (y - ay) * ey) / l2))
      local ox, oy = x - ax - f * ex, y - ay - f * ey
      local d, l = math.sqrt(ox * ox + oy * oy), math.sqrt(l2)
      if d < best then
        best, up, dx, dy, along = d, z - az - f * (line[i + 5] - az), ex / l, ey / l, s + f * l
      end
      s = s + l
    end
  end
  return best, up, dx, dy, along
end

-- Pure: the point m along a line.
function M.point(line, m)
  for i = 1, #line - 5, 3 do
    local ex, ey = line[i + 3] - line[i], line[i + 4] - line[i + 1]
    local l = math.sqrt(ex * ex + ey * ey)
    if m <= l or i + 6 > #line - 2 then
      local f = l > 0 and math.min(m / l, 1) or 0
      return line[i] + f * ex, line[i + 1] + f * ey
    end
    m = m - l
  end
end

-- A tile's lines and places in the world, made again when the tile is placed anew.
local function placed(e, apply, tag)
  if e.tag == tag and e.at then return e.at end
  local function put(line)
    local out = {}
    for i = 1, #line - 2, 3 do out[i], out[i + 1], out[i + 2] = apply(line[i], line[i + 1], line[i + 2]) end
    local box = { math.huge, math.huge, -math.huge, -math.huge }
    for i = 1, #out, 3 do
      box[1], box[2] = math.min(box[1], out[i]), math.min(box[2], out[i + 1])
      box[3], box[4] = math.max(box[3], out[i]), math.max(box[4], out[i + 1])
    end
    out.box = box
    return out
  end
  linked = false
  local at = { junctions = {}, x = {}, xc = {} }
  for j, q in ipairs(e.routes.junctions) do
    if q.a and q.b and q.c then at.junctions[j] = { a = put(q.a), b = put(q.b), c = put(q.c), r = q.r or 0 } end
  end
  for i, line in ipairs(type(e.routes.x) == 'table' and e.routes.x or {}) do at.x[i] = put(line) end
  for i, c in ipairs(type(e.routes.xc) == 'table' and e.routes.xc or {}) do
    at.xc[i] = put(c)
    at.xc[i].r = c[4]
  end
  e.at, e.tag = at, tag
  return at
end

local function near(line, v, m)
  local b = line.box
  return v.x > b[1] - m and v.y > b[2] - m and v.x < b[3] + m and v.y < b[4] + m
end
-- Is vehicle v on the line, not on it, or between (nil)?
local function on(line, v)
  if not near(line, v, M.OFF_M) then return false end
  local d, up, dx, dy = M.foot(line, v.x, v.y, v.z)
  if up < -M.DOWN_M or up > M.UP_M or d > M.OFF_M then return false end
  if d > M.ON_M then return nil end
  if v.dx and math.abs(v.dx * dx + v.dy * dy) < M.ON_COS then return false end
  return true
end

-- The side of junction q a thing on the tracks calls for: 0 or 1 when it is on one of its two tracks only.
local function side(q, v)
  local a, b = on(q.a, v), on(q.b, v)
  if a and b == false then return 0 end
  if b and a == false then return 1 end
  return nil, a or b
end

local function setTile(e, key)
  if not M.onSet then return end
  for _, what in ipairs(M.LIST) do
    local s = solid(e, what)
    e.told = e.told or {}
    if e.told[what] ~= s then
      e.told[what] = s
      M.onSet(e.t, what, s, key)
    end
  end
end

-- Do two junctions' lines a and b run on one another round c?
local function same(a, b, c)
  local n = 0
  for i = 1, #a - 5, 3 do
    -- (the lines' points can be 100 m apart: every 20 m)
    local ex, ey, ez = a[i + 3] - a[i], a[i + 4] - a[i + 1], a[i + 5] - a[i + 2]
    local k = math.max(1, math.ceil(math.sqrt(ex * ex + ey * ey) / 20))
    for f = 0, k do
      local x, y, z = a[i] + ex * f / k, a[i + 1] + ey * f / k, a[i + 2] + ez * f / k
      local dx, dy = x - c[1], y - c[2]
      if dx * dx + dy * dy < 100 * 100 then
        local d, up = M.foot(b, x, y, z)
        if d > 0.6 or math.abs(up) > 1.5 then return false end
        n = n + 1
      end
    end
  end
  return n > 1
end
-- The tiles' junctions, the halves of one switch in one group (cut by a tile's edge, or where the map cuts a track in it).
local function link()
  groups, linked = {}, true
  local keys = {}
  for key in pairs(tiles) do keys[#keys + 1] = key end
  table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
  for _, key in ipairs(keys) do
    local e = tiles[key]
    for j, q in pairs(e.at and e.at.junctions or {}) do
      local part, into = { e = e, j = j, q = q, flip = false }, nil
      for _, g in ipairs(groups) do
        for _, p in ipairs(g) do
          local dx, dy = p.q.c[1] - q.c[1], p.q.c[2] - q.c[2]
          local m = p.q.r + q.r + M.ZONE_M
          if not into and dx * dx + dy * dy < m * m and math.abs(p.q.c[3] - q.c[3]) < 3 then
            if same(q.a, p.q.a, q.c) and same(q.b, p.q.b, q.c) then
              into, part.flip = g, p.flip
            elseif same(q.a, p.q.b, q.c) and same(q.b, p.q.a, q.c) then
              into, part.flip = g, not p.flip
            end
          end
        end
      end
      if into then into[#into + 1] = part else groups[#groups + 1] = { part } end
    end
  end
end

-- (a group's sides are its first part's)
local function turned(part, s) return s and (part.flip and 1 - s or s) end
local function groupSide(g, v)
  local some = false
  for _, p in ipairs(g) do
    local s, on2 = side(p.q, v)
    if s then return turned(p, s), true end
    some = some or on2
  end
  return nil, some
end
-- m from a thing at x, y to the group's nearest place, the way there (a unit vector), that place's reach
local function groupGap(g, x, y)
  local best, bx, by, br = math.huge, 0, 0, 0
  for _, p in ipairs(g) do
    local dx, dy = p.q.c[1] - x, p.q.c[2] - y
    local d = math.sqrt(dx * dx + dy * dy)
    if d - p.q.r < best then best, bx, by, br = d - p.q.r, dx / math.max(d, 1e-6), dy / math.max(d, 1e-6), p.q.r end
  end
  return best + br, bx, by, br
end
local function clearance(v) return math.max(M.CLEAR_M, (v.half or 0) + 3) end

-- The side of the group a way ({ x, y, z } ..) takes through it: that of the first of its places there that is on one only.
local function wayThrough(g, way)
  for _, p in ipairs(way) do
    local d, _, _, r = groupGap(g, p.x, p.y)
    if d < r + M.CLEAR_M then
      local s = groupSide(g, p)
      if s then return s end
    end
  end
  return nil
end

-- What a switch is to be set to: 0 / 1, or nil (a train is in it, or almost: as it is).
local function wanted(g, trains)
  local held, late, put, mine = false, false, true, nil
  local first, firstD, faces = nil, math.huge, false
  local last, known, fresh = {}, {}, true
  for _, p in ipairs(g) do
    fresh = fresh and p.e.fresh
    for id, s in pairs(p.e.last[p.j]) do last[id] = turned(p, s) end
  end
  for _, v in ipairs(trains) do
    local s, some = groupSide(g, v)
    if s or some then
      local d, ux, uy, r = groupGap(g, v.x, v.y)
      local to = (v.vx or 0) * ux + (v.vy or 0) * uy
      -- (in the points it is on both tracks: from where it came in, until it is through)
      if not s and to > -M.MOVES and not v.new then s = last[v.id] end
      known[v.id] = s
      if d < r + clearance(v) then
        held = true
        put = put and (fresh or v.new)
        mine = mine or s
      elseif to > M.MOVES then
        late = late or d < r + clearance(v) + to * M.LATE_S
        if d < firstD then first, firstD, faces = s, d, s == nil end
      end
    end
  end
  for _, p in ipairs(g) do
    local mineOnly = {}
    for id, s in pairs(known) do mineOnly[id] = turned(p, s) end
    p.e.last[p.j] = mineOnly
  end
  g.held = held
  local chosen
  for _, c in ipairs(choices) do
    local s = wayThrough(g, c)
    if s then
      chosen = s
      if held or faces then c.left = math.max(c.left, M.CHOICE_KEEP_S) end
    end
  end
  -- (never under a train, but for one that was put there, or that a tile came to: its own rails)
  if held then return put and mine or nil end
  if first then return first end
  if late and not fresh then return nil end
  return chosen or turned(g[1], g[1].e.routes.junctions[g[1].j].set or 0)
end

-- Look at the vehicles ({ id, x, y, z, dx, dy (the way it points), vx, vy (m/s), half (its length) }); place(tile) ->
-- (function(x, y, z) -> its world position, a tag that changes when the tile is placed anew), or nil.
function M.update(dt, vehicles, place)
  if count == 0 then return end
  since = since + dt
  if since < M.CHECK_S and not look then return end
  local step = since
  since, look = 0, false
  if type(vehicles) == 'function' then vehicles = vehicles() end
  for _, e in pairs(tiles) do
    local apply, tag = place(e.t)
    if apply then placed(e, apply, tag) elseif e.at then e.at, linked = nil, false end
  end
  if not linked then link() end
  for key, g in pairs(gone) do
    g.left = g.left - step
    if g.left <= 0 then gone[key] = nil end
  end
  -- who is on a track at all, and for how long
  local seen, trains = {}, {}
  for _, v in ipairs(vehicles) do
    local hit = false
    for _, e in pairs(tiles) do
      if hit then break end
      for _, line in ipairs(e.at and e.at.x or {}) do hit = hit or on(line, v) == true end
      for _, q in pairs(e.at and e.at.junctions or {}) do
        if hit then break end
        hit = on(q.a, v) == true or on(q.b, v) == true
      end
    end
    if hit then
      local o = onTrack[v.id]
      local s = (o and o[1] or 0) + step
      seen[v.id] = { s, v.x, v.y, v.z }
      if s >= M.ON_S then
        v.new = s - step < M.ON_S or math.abs(v.x - o[2]) + math.abs(v.y - o[3]) > M.JUMP_M
        trains[#trains + 1] = v
      end
    end
  end
  onTrack = seen
  local keep = {}
  for _, c in ipairs(choices) do
    c.left = c.left - step
    if c.left > 0 then keep[#keep + 1] = c end
  end
  choices = keep
  for _, g in ipairs(groups) do
    local s = wanted(g, trains)
    if s == nil then
      -- (as it is: as the half that has been here longer is)
      local p = g[1]
      for _, o in ipairs(g) do if p.e.fresh and not o.e.fresh then p = o end end
      s = turned(p, p.e.state[p.j])
    end
    for _, p in ipairs(g) do p.e.state[p.j] = turned(p, s) end
  end
  for key, e in pairs(tiles) do
    local at = e.at
    if at then
      e.fresh = false
      if #at.x > 0 then
        local train = false
        for i, line in ipairs(at.x) do
          local c = at.xc[i]
          for _, v in ipairs(trains) do
            if not train and on(line, v) == true then
              local dx, dy = c and c[1] - v.x or 0, c and c[2] - v.y or 0
              train = not c or dx * (v.vx or 0) + dy * (v.vy or 0) > M.MOVES * math.sqrt(dx * dx + dy * dy)
                or math.sqrt(dx * dx + dy * dy) < (c.r or 0) + clearance(v)
            end
          end
        end
        if train then
          e.open, e.idle = true, 0
        elseif e.open then
          e.idle = e.idle + step
          if e.idle >= M.PANEL_S then
            -- (never solid in a vehicle that stands between the rails)
            local clear = true
            for i, line in ipairs(at.x) do
              local c = at.xc[i]
              for _, v in ipairs(vehicles) do
                local m = math.max(M.PANEL_CLEAR_M, (v.half or 0) + 1)
                local dx, dy = c and c[1] - v.x or 0, c and c[2] - v.y or 0
                -- (one that stands at the crossing, not one farther down the track)
                if math.sqrt(dx * dx + dy * dy) < (c and c.r or 0) + (v.half or 0) + M.CLEAR_M and near(line, v, m) then
                  local d, up = M.foot(line, v.x, v.y, v.z)
                  if d < m and up > -M.DOWN_M and up < M.UP_M then clear = false end
                end
              end
            end
            if clear then e.open = false end
          end
        end
      end
    end
    setTile(e, key)
  end
end

-- The world moved (a rebase): the places kept in it too (the tiles' lines are made again when they are placed).
function M.transform(xf)
  for _, c in ipairs(choices) do
    for _, p in ipairs(c) do p.x, p.y, p.z = xf:apply(p.x, p.y, p.z) end
  end
  for _, o in pairs(onTrack) do o[2], o[3], o[4] = xf:apply(o[2], o[3], o[4]) end
end

-- The places every 2 m along a line from vehicle v on, the way it goes (vx, vy), for m at most.
local function wayAlong(line, v, vx, vy, m)
  local _, _, tx, ty, from = M.foot(line, v.x, v.y, v.z)
  local sign = tx * vx + ty * vy > 0 and 1 or -1
  local out, s = {}, 0
  for i = 1, #line - 5, 3 do
    local ex, ey, ez = line[i + 3] - line[i], line[i + 4] - line[i + 1], line[i + 5] - line[i + 2]
    local l = math.sqrt(ex * ex + ey * ey)
    local n = math.max(1, math.ceil(l / 2))
    for k = 0, n - 1 do
      local f = k / n
      local d = (s + f * l - from) * sign
      if d >= 0 and d <= m then
        out[#out + 1] = { x = line[i] + f * ex, y = line[i + 1] + f * ey, z = line[i + 2] + f * ez, d = d }
      end
    end
    s = s + l
  end
  table.sort(out, function(a, b) return a.d < b.d end)
  return out
end

-- Set the next switch ahead of vehicle v (vx, vy: its velocity), one that can lead it either way and is free, for the next
-- of its ways. Returns 'left' / 'right' / nil: where the route now goes against the switch's other one.
function M.throw(v, vx, vy)
  if not v then return nil end
  vx, vy = vx or 0, vy or 0
  local speed = math.sqrt(vx * vx + vy * vy)
  local late = speed < 0.5 and 0 or M.LATE_S
  if speed < 0.5 then vx, vy = v.dx, v.dy end
  if not linked then link() end
  local found, fixed = {}, {}
  for _, g in ipairs(groups) do
    local d, ux, uy, r = groupGap(g, v.x, v.y)
    local to = vx * ux + vy * uy
    if d < M.THROW_M and (to > 0 or d < r + clearance(v)) then
      local both, some = true, false
      for _, p in ipairs(g) do
        local here = on(p.q.a, v) and on(p.q.b, v)
        both, some = both and here, some or here
      end
      if d <= r + clearance(v) or some and (not both or g.held or d <= r + clearance(v) + to * late) then
        fixed[#fixed + 1] = { g = g, from = d - r }
      elseif both then
        local far = 0
        for _, p in ipairs(g) do far = math.max(far, math.sqrt((p.q.c[1] - v.x) ^ 2 + (p.q.c[2] - v.y) ^ 2) + p.q.r) end
        found[#found + 1] = { g = g, from = d - r, to = far }
      end
    end
  end
  table.sort(found, function(a, b) return a.from < b.from end)
  while #found > 1 and found[#found].from > found[1].to + M.NEXT_M do found[#found] = nil end
  -- the ways through these, each once, and which of them is set
  local ways, now = {}, 0
  local last = 0
  for _, f in ipairs(found) do last = math.max(last, f.to) end
  for _, f in ipairs(found) do
    local q = f.g[1].q
    for _, l in ipairs({ { q.a, q.b }, { q.b, q.a } }) do
      local way = wayAlong(l[1], v, vx, vy, last + M.NEXT_M)
      local sides, name, set = {}, '', true
      for i, o in ipairs(found) do
        local s = wayThrough(o.g, way)
        sides[i], name = s, name .. (s or '-')
        set = set and (s == nil or s == turned(o.g[1], o.g[1].e.state[o.g[1].j]))
      end
      -- (a switch before these that stays as it is: no way that needs it the other way)
      local have = false
      for _, o in ipairs(fixed) do
        if o.from < found[1].from then
          local s, p = wayThrough(o.g, way), o.g[1]
          have = have or s ~= nil and s ~= turned(p, p.e.state[p.j])
        end
      end
      for _, w in ipairs(ways) do have = have or w.name == name end
      if not have and #way > 0 then
        ways[#ways + 1] = { way = way, name = name, sides = sides, other = l[2] }
        if set and now == 0 then now = #ways end
      end
    end
  end
  if #ways < 2 then return nil end
  local w = ways[now % #ways + 1]
  -- (what was chosen before for any of these goes)
  local keep = {}
  for _, c in ipairs(choices) do
    local again = false
    for i, f in ipairs(found) do again = again or (w.sides[i] ~= nil and wayThrough(f.g, c) ~= nil) end
    if not again then keep[#keep + 1] = c end
  end
  w.way.left = M.CHOICE_S
  keep[#keep + 1] = w.way
  choices = keep
  look = true
  local p, o = w.way[#w.way], w.way[math.max(#w.way - 3, 1)]
  local d, _, dx, dy, along = M.foot(w.other, p.x, p.y, p.z)
  if d < 0.1 then return 'left' end
  -- (which side of the other track it ends on, seen the way the train goes)
  local ox, oy = M.point(w.other, along)
  if dx * (p.x - o.x) + dy * (p.y - o.y) < 0 then dx, dy = -dx, -dy end
  return dx * (p.y - oy) - dy * (p.x - ox) > 0 and 'left' or 'right'
end

-- (tests)
M._tiles = function() return tiles end
M._choices = function() return choices end
return M
