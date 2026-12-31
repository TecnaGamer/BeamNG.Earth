-- Winter road details (wintergrip.lua): spots on a winter road whose grip is not the road's (pure: no game calls).
--
-- A winter road is not one surface from end to end: snow blows across it from the shoulder (drifts), meltwater
-- freezes in sags and under bridges (ice), wheel tracks are worn down to wet asphalt on a snowy street (bare tracks),
-- a gritting truck leaves sand on an icy one. Earth's grip is one ground model for every road at once, so these are
-- per tyre instead (the vehicle extension), and each is drawn on the road (decals.lua) where it is.
--
-- Where: seeds in a fixed geographic grid of CELL metres (the same on every machine and after every origin move:
-- metric coordinates from lat / lon, not the game's, which change with BeamNG.Earth's rebases), a seed in a cell by a
-- hash of the cell and the time bucket (a few hours: the road is not the same tomorrow). A seed is a circle; where a
-- road of the game's road graph passes through it the road gets a spot: the circle's chord along the road, across a
-- share of its width (a drift from one side, ice across, bare tracks in the middle). The graph's segmentation does
-- not matter (the same circle cuts the road the same way however it is split into edges).
local M = {}

M.CELL = 25                  -- m: the seed grid
M.MAX_SPOTS = 160            -- spots kept round the player (nearest first)
M.MIN_LEN = 2.5              -- m: a chord shorter than this is no spot

-- The spot kinds by the road's condition (category) and their share; the mean length of road between two spots (m)
M.KINDS = {
  clear = { { 'drift', 0.55 }, { 'ice', 0.30 }, { 'slush', 0.15 } },
  frost = { { 'ice', 0.60 }, { 'drift', 0.40 } },
  slush = { { 'ice', 0.35 }, { 'drift', 0.30 }, { 'bare', 0.35 } },
  snow = { { 'ice', 0.45 }, { 'bare', 0.40 }, { 'drift', 0.15 } },
  ice = { { 'sand', 0.55 }, { 'drift', 0.45 } },
}
M.SPACING = { clear = 230, frost = 170, slush = 150, snow = 140, ice = 160 }
-- per kind: the seed's radius (m, min..max), the share of the road's width covered (min..max), placed at one side
-- (true) or round the middle
M.SHAPE = {
  drift = { r = { 4, 12 }, w = { 0.35, 1.0 }, side = true },
  ice = { r = { 3, 10 }, w = { 0.6, 1.0 }, side = false },
  slush = { r = { 4, 10 }, w = { 0.5, 1.0 }, side = true },
  bare = { r = { 8, 18 }, w = { 0.5, 0.8 }, side = false },
  sand = { r = { 10, 22 }, w = { 1.0, 1.0 }, side = false },
}

-- Pure: the road category of a condition: 'clear' (a dry or wet road in winter), 'frost', 'slush', 'snow', 'ice',
-- or nil (no spots). winterish: the season says winter (pavement cold, or snow on the ground).
function M.category(cond, winterish)
  if cond == 'frost' then return 'frost' end
  if cond == 'slush' then return 'slush' end
  if cond == 'dusting' or cond == 'loose' or cond == 'packed' then return 'snow' end
  if cond == 'ice' or cond == 'black_ice' or cond == 'wet_ice' or cond == 'packed_icy' then return 'ice' end
  if (cond == 'dry' or cond == 'damp' or cond == 'wet' or cond == 'salt_wet' or cond == nil) and winterish then
    return 'clear'
  end
  return nil
end

------------------------------------------------------------------------------------------------------------------------
-- the hash: integers only, the same on LuaJIT and Lua 5.3 (no floating sin, no bit library)

local P = 2147483647
local floor, sqrt, max, min, abs = math.floor, math.sqrt, math.max, math.min, math.abs

-- (a Lehmer step, then the product of its high and low halves folded in: the nonlinear part; every value under 2^53)
local function step(h)
  h = (h * 48271) % P
  return (h * 16807 + floor(h / 65536) * (h % 65536)) % P
end

-- Pure: a number in [0, 1) from cell (i, j), salt s and stream k.
function M.rnd(i, j, s, k)
  local h = step((i % P) + 1)
  h = step((h + (j % P) * 69069) % P)
  h = step((h + (s % P) * 1103) % P)
  h = step((h + (k or 0) * 977 + 12345) % P)
  return step(h) / P
end

------------------------------------------------------------------------------------------------------------------------

-- Pure: the edges of the road graph within reach (m) of (px, py): { ax, ay, az, bx, by, bz, len, ux, uy, hw,
-- drivability, posted speed (m/s: the edge's posted, else its speed limit), lanes (the edge's lane string's count:
-- '++' 2, '-+' 2; nil without one) }.
-- nodes: the game's map nodes (map.getMap().nodes: pos, radius, links = { other id = edge }); a link kept on either
-- node or both is taken once.
function M.edgesNear(nodes, px, py, reach)
  local out, seen = {}, {}
  if type(nodes) ~= 'table' then return out end
  local same = {}              -- node -> the one it lies on (an edge of no length between them)
  local function root(id) while same[id] do id = same[id] end return id end
  local r2 = reach * reach
  for ida, a in pairs(nodes) do
    local pa = type(a) == 'table' and a.pos
    if pa and type(a.links) == 'table' then
      for idb, e in pairs(a.links) do
        local b = nodes[idb]
        local pb = type(b) == 'table' and b.pos
        if pb then
          local sa, sb = tostring(ida), tostring(idb)
          local key = sa < sb and (sa .. '|' .. sb) or (sb .. '|' .. sa)
          if not seen[key] then
            seen[key] = true
            local dx, dy = pb.x - pa.x, pb.y - pa.y
            local len = sqrt(dx * dx + dy * dy)
            if len <= 0.5 then
              local a1, b1 = root(sa), root(sb)
              if a1 ~= b1 then same[a1] = b1 end
            else
              local ux, uy = dx / len, dy / len
              -- the segment's nearest point to the player
              local t = max(0, min(len, (px - pa.x) * ux + (py - pa.y) * uy))
              local cx, cy = pa.x + ux * t - px, pa.y + uy * t - py
              if cx * cx + cy * cy <= r2 then
                local ra = type(e) == 'table' and tonumber(e.inRadius) or tonumber(a.radius) or 3
                local rb = type(e) == 'table' and tonumber(e.outRadius) or tonumber(b.radius) or ra
                local hw = max(1.5, min(12, min(ra, rb)))
                local drive = type(e) == 'table' and tonumber(e.drivability) or 1
                if drive > 0 then          -- (a path for cars only)
                  local posted = type(e) == 'table' and (tonumber(e.posted) or tonumber(e.speedLimit)) or nil
                  local lanes = type(e) == 'table' and M.laneCount(e.lanes) or nil
                  local rough = type(e) == 'table' and e.rough == true
                  out[#out + 1] = { pa.x, pa.y, pa.z or 0, pb.x, pb.y, pb.z or 0, len, ux, uy, hw, drive, posted, lanes,
                    rough, sa, sb }
                end
              end
            end
          end
        end
      end
    end
  end
  for _, e in ipairs(out) do e[15], e[16] = root(e[15]), root(e[16]) end
  return out
end

-- Pure: the kind at u in [0, 1) from a weighted list { { kind, share }, ... }.
function M.pickKind(list, u)
  local total = 0
  for _, k in ipairs(list) do total = total + k[2] end
  local acc = 0
  for _, k in ipairs(list) do
    acc = acc + k[2] / total
    if u < acc then return k[1] end
  end
  return list[#list][1]
end

-- Pure: the chance a cell has a seed, for a mean road length between spots of spacing (m) and a mean seed radius:
-- a road crossing a cell meets its seed when within the radius of it, 2 r of the cell's CELL width.
function M.seedChance(spacing, density, rMean)
  local p = (tonumber(density) or 1) * M.CELL * M.CELL / (spacing * 2 * rMean)
  return max(0, min(0.95, p))
end

-- The seed grid's chance is set for the densest category (SPACING_REF, R_REF: the mean seed radius); a seed that
-- meets an edge of a sparser category is kept there with SPACING_REF / its spacing.
M.SPACING_REF = 140
M.R_REF = 9
M.R_MAX = 22

-- Pure: the spots round the player.
--   o.edges          M.edgesNear's list (game coordinates)
--   o.px, o.py       the player (game)
--   o.radius         m round the player
--   o.toMetric       function (x, y) -> X, Y (stable metres) ; o.fromMetric the inverse (nil: game coordinates are)
--   o.category       a category (M.category's) for every edge, or function (edge) -> category (nil: no spots there)
--   o.density        multiplier of the spots' count (1 = M.SPACING)
--   o.bucket         the time bucket (an integer)
-- Returns a list of spots { key, kind, cat, x, y, z (the middle), ux, uy (along), hl, hw (half length, half width),
-- d2 (squared distance to the player), tex (0..1), edge (index in o.edges) }, nearest first.
function M.build(o)
  local list = {}
  if not o.edges or #o.edges == 0 or not o.category then return list end
  local catOf = type(o.category) == 'function' and o.category or function() return o.category end
  local cats = {}
  local any = false
  for ei, e in ipairs(o.edges) do
    local c = catOf(e)
    cats[ei] = M.KINDS[c or ''] and c or nil
    if cats[ei] then any = true end
  end
  if not any then return list end
  local toM = o.toMetric or function(x, y) return x, y end
  local fromM = o.fromMetric or function(x, y) return x, y end
  local R = o.radius or 250
  local Xp, Yp = toM(o.px, o.py)
  local chance = M.seedChance(M.SPACING_REF, o.density, M.R_REF)
  local bucket = floor(tonumber(o.bucket) or 0)
  local C = M.CELL
  local i0, i1 = floor((Xp - R) / C), floor((Xp + R) / C)
  local j0, j1 = floor((Yp - R) / C), floor((Yp + R) / C)
  for i = i0, i1 do
    for j = j0, j1 do
      if M.rnd(i, j, bucket, 1) < chance then
        local X, Y = (i + M.rnd(i, j, bucket, 2)) * C, (j + M.rnd(i, j, bucket, 3)) * C
        local uKind, uR, uW = M.rnd(i, j, bucket, 4), M.rnd(i, j, bucket, 5), M.rnd(i, j, bucket, 6)
        local sideU, tex, keep = M.rnd(i, j, bucket, 7), M.rnd(i, j, bucket, 8), M.rnd(i, j, bucket, 9)
        local sx, sy = fromM(X, Y)
        local dpx, dpy = sx - o.px, sy - o.py
        if dpx * dpx + dpy * dpy <= (R + M.R_MAX) * (R + M.R_MAX) then
          for ei, e in ipairs(o.edges) do
            local cat = cats[ei]
            if cat and keep < M.SPACING_REF / M.SPACING[cat] then
              local kind = M.pickKind(M.KINDS[cat], uKind)
              local sh = M.SHAPE[kind]
              local r = sh.r[1] + (sh.r[2] - sh.r[1]) * uR
              local ax, ay, len, ux, uy, hw = e[1], e[2], e[7], e[8], e[9], e[10]
              local qx, qy = sx - ax, sy - ay
              local tc = qx * ux + qy * uy                -- (along the edge's line)
              local dperp = qx * uy - qy * ux             -- (across it)
              if abs(dperp) < r and tc > -r and tc < len + r then
                local hc = sqrt(r * r - dperp * dperp)
                local t0, t1 = max(0, tc - hc), min(len, tc + hc)
                if t1 - t0 >= M.MIN_LEN then
                  local share = sh.w[1] + (sh.w[2] - sh.w[1]) * uW
                  local w = share * hw                     -- (half width of the spot)
                  local off
                  if sh.side then
                    off = (sideU < 0.5 and -1 or 1) * (hw - w)
                  else
                    off = (sideU - 0.5) * 2 * (hw - w)     -- (somewhere across, inside the road)
                  end
                  local tm = (t0 + t1) / 2
                  local nx, ny = -uy, ux                    -- (left of the travel)
                  local x = ax + ux * tm + nx * off
                  local y = ay + uy * tm + ny * off
                  local z = e[3] + (e[6] - e[3]) * tm / len
                  local dx, dy = x - o.px, y - o.py
                  list[#list + 1] = {
                    key = string.format('%d:%d:%d:%s:%d:%d', i, j, bucket, kind, floor(x * 2 + 0.5), floor(y * 2 + 0.5)),
                    kind = kind, cat = cat, x = x, y = y, z = z, ux = ux, uy = uy, hl = (t1 - t0) / 2, hw = w,
                    d2 = dx * dx + dy * dy, tex = tex, edge = ei,
                  }
                end
              end
            end
          end
        end
      end
    end
  end
  table.sort(list, function(a, b) return a.d2 < b.d2 end)
  for k = #list, M.MAX_SPOTS + 1, -1 do list[k] = nil end
  return list
end

-- Wheel ruts on snowy streets: the categories that have them, the lane width they are counted by.
M.RUT_CATS = { snow = true, slush = true, clear = true }
M.LANE_M = 3.4
M.MAX_RUTS = 800

-- Pure: the lanes of a lane string ('++', '--+', ...: one character a lane), a number, or nil.
function M.laneCount(s)
  if type(s) == 'number' then return s >= 1 and floor(s) or nil end
  if type(s) ~= 'string' then return nil end
  local n = 0
  for _ in s:gmatch('[%+%-]') do n = n + 1 end
  return n > 0 and n or nil
end

-- Pure: the lanes (1..4) of a road hw m half wide.
function M.lanesOf(hw)
  return max(1, min(4, floor(2 * hw / M.LANE_M + 0.5)))
end

M.LANE_MAX_M = 4.6           -- m: a lane wider than this is more than one

-- Pure: the lanes (1..8) the ruts of a road hw m half wide are laid in: its graph's n (nil: by the width), unless those
-- are too wide to be lanes: Earth's graph has 6.5 m one-way carriageways with one lane, whose one pair of tracks
-- would be 3 m apart. A road with more keeps a multiple of them (a two-way road the same both ways).
function M.rutLanes(n, hw)
  local w = 2 * hw
  if not n then return M.lanesOf(hw) end
  n = max(1, min(8, n))
  if w / n <= M.LANE_MAX_M then return n end
  if n == 1 then return max(2, min(8, floor(w / M.LANE_M + 0.5))) end
  local k = max(1, floor(w / n / M.LANE_M + 0.5))
  return min(8, n * k)
end

-- Pure: a line moved d m to the side (+ along (uy, -ux)).
function M.beside(pts, d)
  local out = {}
  for k, p in ipairs(pts) do
    local a, b = pts[max(1, k - 1)], pts[min(#pts, k + 1)]
    local l = max(1e-6, sqrt((b[1] - a[1]) ^ 2 + (b[2] - a[2]) ^ 2))
    out[k] = { p[1] + (b[2] - a[2]) / l * d, p[2] - (b[1] - a[1]) / l * d, p[3] }
  end
  return out
end

-- Where the ruts stop before a junction (cars turning smear them):
M.JUNCTION_M = 8             -- m before the junction's node, or more at a wide road:
M.JUNCTION_PAST_M = 4        -- ... this far past the half width of its widest road
M.STUB_M = 8                 -- m: what a junction leaves of an edge, shorter than this, goes too
M.MINOR_DRIVE = 0.5          -- drivability under which a road (a driveway, a yard) does not break a street's ruts
M.NARROW_M = 5.2             -- m: a road up to this wide (Earth's streets: 5) has one pair of tracks, in its middle ...
M.NARROW_HW = 1.75           -- ... as wide as a car's (m: half the lane they are laid in)

-- Pure: the metres without ruts at either end of each edge (edgesNear's): { [i] = { at a, at b } }. A junction: 3 or
-- more roads at a node; for a street, not counting driveways; a driveway stops at any. What an edge shorter than that
-- leaves goes on along the next.
function M.junctionGaps(edges)
  local deg, wide = {}, {}                       -- [1] every road, [2] streets only
  for k = 1, 2 do deg[k], wide[k] = {}, {} end
  for _, e in ipairs(edges) do
    for k = 1, (e[11] or 1) >= M.MINOR_DRIVE and 2 or 1 do
      for _, id in ipairs({ e[15], e[16] }) do
        deg[k][id] = (deg[k][id] or 0) + 1
        wide[k][id] = max(wide[k][id] or 0, e[10])
      end
    end
  end
  local gap = { {}, {} }
  for k = 1, 2 do
    for id, n in pairs(deg[k]) do
      if n >= 3 then gap[k][id] = max(M.JUNCTION_M, wide[k][id] + M.JUNCTION_PAST_M) end
    end
    for _ = 1, 4 do
      local changed = false
      for _, e in ipairs(edges) do
        if ((e[11] or 1) >= M.MINOR_DRIVE) == (k == 2) and e[15] and e[16] then
          local a, b = gap[k][e[15]] or 0, gap[k][e[16]] or 0
          local na = b > 0 and e[7] - b < M.STUB_M and max(b - e[7], 0.01) or 0
          local nb = a > 0 and e[7] - a < M.STUB_M and max(a - e[7], 0.01) or 0
          if nb > b then gap[k][e[16]], changed = nb, true
          elseif na > a then gap[k][e[15]], changed = na, true end
        end
      end
      if not changed then break end
    end
  end
  local out = {}
  for i, e in ipairs(edges) do
    local g = gap[(e[11] or 1) >= M.MINOR_DRIVE and 2 or 1]
    out[i] = { e[15] and g[e[15]] or 0, e[16] and g[e[16]] or 0 }
  end
  return out
end

-- The graph's bends rounded: its edges are straight, and ruts laid along them had a kink at every node.
M.ROUND_M = 15               -- m before and after a node the curve takes at most (and half of either edge)
M.ROUND_CUT = 1.2            -- m: the curve passes the node this far inside at most
M.ROUND_MIN = math.rad(2)    -- a turn under this is left
M.ROUND_STEP = math.rad(4)   -- the curve in pieces of this much turn

-- Pure: the curves at either end of each edge: { [i] = { at a, at b } }, each nil or { c, n, cx, cy, ox, oy }: it
-- leaves the edge c m before the end, is n pieces up to its middle (the other edge has the other half), round the
-- corner (cx, cy) toward (ox, oy) on the other edge. Two roads at a node are joined; at a junction the pairs going
-- straightest on, streets with streets and driveways with driveways. gaps (junctionGaps', or nil): an edge's curve keeps
-- to what they leave of it.
function M.joints(edges, gaps)
  local ends, out = {}, {}
  for i, e in ipairs(edges) do
    out[i] = {}
    if e[15] and e[16] then
      local minor = (e[11] or 1) < M.MINOR_DRIVE
      for side = 1, 2 do
        local id, s, o = e[14 + side], side == 1 and 1 or -1, side == 1 and 0 or 3
        ends[id] = ends[id] or {}
        table.insert(ends[id], { i = i, side = side, x = e[1 + o], y = e[2 + o], ux = e[8] * s, uy = e[9] * s,
          len = max(0.5, e[7] - (gaps and gaps[i][3 - side] or 0)), minor = minor })
      end
    end
  end
  for _, l in pairs(ends) do
    local pairs_ = {}
    for p = 1, #l do
      for q = p + 1, #l do
        local a, b = l[p], l[q]
        local cos = -(a.ux * b.ux + a.uy * b.uy)         -- (of the turn: 1 straight on)
        if a.i ~= b.i and ((#l == 2 and cos > -0.7) or (a.minor == b.minor and cos > 0.5)) then
          pairs_[#pairs_ + 1] = { a = a, b = b, cos = cos }
        end
      end
    end
    table.sort(pairs_, function(a, b)
      if a.cos ~= b.cos then return a.cos > b.cos end
      return a.a.i * 1e5 + a.b.i < b.a.i * 1e5 + b.b.i
    end)
    local used = {}
    for _, j in ipairs(pairs_) do
      local a, b = j.a, j.b
      if not used[a] and not used[b] then
        used[a], used[b] = true, true
        local turn = math.acos(max(-1, min(1, j.cos)))
        if turn >= M.ROUND_MIN then
          local c = min(a.len / 2, b.len / 2, M.ROUND_M, 2 * M.ROUND_CUT / math.sin(turn / 2))
          local n = max(1, min(8, math.ceil(turn / 2 / M.ROUND_STEP - 1e-6)))
          local cx, cy = (a.x + b.x) / 2, (a.y + b.y) / 2
          out[a.i][a.side] = { c = c, n = n, cx = cx, cy = cy, ox = b.x + b.ux * c, oy = b.y + b.uy * c }
          out[b.i][b.side] = { c = c, n = n, cx = cx, cy = cy, ox = a.x + a.ux * c, oy = a.y + a.uy * c }
        end
      end
    end
  end
  return out
end

-- Pure: the line { {x, y, z}, ... } along edge e from ga m after its start to gb m before its end, with the curves j
-- (joints' of the edge) where it is not cut short.
function M.lineOf(e, j, ga, gb)
  local len, ux, uy = e[7], e[8], e[9]
  local ja, jb = ga <= 0 and j and j[1] or nil, gb <= 0 and j and j[2] or nil
  if ja and ja.c + gb > len - 0.5 and gb > 0 then ja = nil end
  if jb and jb.c + ga > len - 0.5 and ga > 0 then jb = nil end
  local function z(x, y)
    local t = max(0, min(len, (x - e[1]) * ux + (y - e[2]) * uy))
    return e[3] + (e[6] - e[3]) * t / len
  end
  local out = {}
  local function add(x, y)
    local p = out[#out]
    if not p or (x - p[1]) ^ 2 + (y - p[2]) ^ 2 > 1e-4 then out[#out + 1] = { x, y, z(x, y) } end
  end
  -- a curve's half: from (px, py) on the edge (t 0) to its middle (t 0.5)
  local function at(q, px, py, t)
    local u = 1 - t
    add(u * u * px + 2 * u * t * q.cx + t * t * q.ox, u * u * py + 2 * u * t * q.cy + t * t * q.oy)
  end
  local s0, s1 = ja and ja.c or ga, len - (jb and jb.c or gb)
  local ax, ay, bx, by = e[1] + ux * s0, e[2] + uy * s0, e[1] + ux * s1, e[2] + uy * s1
  if ja then for k = ja.n, 1, -1 do at(ja, ax, ay, 0.5 * k / ja.n) end end
  add(ax, ay)
  add(bx, by)
  if jb then for k = 1, jb.n do at(jb, bx, by, 0.5 * k / jb.n) end end
  return out
end

-- Pure: the straight pieces of a rut (ruts'): { ax, ay, az, bx, by, bz, len, s0, s1 }; s0, s1: m from the piece's start
-- and end to the rut's, where that stops before a junction (else far).
M.FAR = 99
function M.pieces(r)
  local out, at = {}, 0
  for k = 1, #r.pts - 1 do
    local a, b = r.pts[k], r.pts[k + 1]
    local l = sqrt((b[1] - a[1]) ^ 2 + (b[2] - a[2]) ^ 2)
    out[k] = { ax = a[1], ay = a[2], az = a[3], bx = b[1], by = b[2], bz = b[3], len = l, s0 = at }
    at = at + l
  end
  for _, p in ipairs(out) do
    p.s1 = r.fade >= 2 and min(M.FAR, at - p.s0 - p.len) or M.FAR
    p.s0 = r.fade % 2 == 1 and min(M.FAR, p.s0) or M.FAR
  end
  return out
end

-- Pure: the ruts of the edges within radius (m) of (px, py) whose category (o.category as in build) has them: one per
-- edge, its whole width, { key, kind = 'rut', cat, lanes, edge (index in o.edges), ax, ay, az, bx, by, bz, hw, len, pts, d2 },
-- pts: their line, the graph's bends rounded,
-- nearest first. o.strength(e, cat) (nil: the same ruts on every road): how strong an edge's are, its k; with it they
-- stop before junctions (fade: 1 at a, 2 at b, 3 both) and a narrow road has one pair in its middle. Those with k 0 are
-- left out (until 2026-12-26 still drawn: a dry motorway looked rutted). o.drawn (the decals): the 'clear' ones do not
-- stop at junctions (they cover Earth's photo of the road).
function M.ruts(o)
  local list = {}
  if not o.edges or not o.category then return list end
  local catOf = type(o.category) == 'function' and o.category or function() return o.category end
  local R = o.radius or 200
  local gaps = o.strength and M.junctionGaps(o.edges) or nil
  local joints = M.joints(o.edges, gaps)
  for ei, e in ipairs(o.edges) do
    local cat = catOf(e)
    local k = M.RUT_CATS[cat or ''] and (o.strength and o.strength(e, cat) or 1) or 0
    local ga, gb = 0, 0
    if gaps and not (o.drawn and cat == 'clear') then ga, gb = gaps[ei][1], gaps[ei][2] end
    if M.RUT_CATS[cat or ''] and k > 0 and ga + gb <= e[7] - (ga + gb > 0 and M.STUB_M or 0) then
      local len, ux, uy = e[7], e[8], e[9]
      local t = max(0, min(len, (o.px - e[1]) * ux + (o.py - e[2]) * uy))
      local dx, dy = e[1] + ux * t - o.px, e[2] + uy * t - o.py
      local d2 = dx * dx + dy * dy
      if d2 <= R * R then
        local lanes = M.rutLanes(e[13], e[10])
        local hw, narrow = e[10], ''
        if o.strength and 2 * hw <= M.NARROW_M then lanes, hw, narrow = 1, min(hw, M.NARROW_HW), ':n' end
        local pts = M.lineOf(e, joints[ei], ga, gb)
        -- (over 4 lanes, the widest texture: two ruts side by side)
        local halves = lanes > 4 and { -1, 1 } or { 0 }
        if lanes > 4 then lanes, hw = floor((lanes + 1) / 2), hw / 2 end
        for _, side in ipairs(halves) do
          local line = side == 0 and pts or M.beside(pts, side * hw)
          local ax, ay, az = line[1][1], line[1][2], line[1][3]
          local bx, by, bz = line[#line][1], line[#line][2], line[#line][3]
          list[#list + 1] = {
            key = string.format('rut:%s:%d:%d:%d:%d:%d', cat, floor(ax * 2 + 0.5), floor(ay * 2 + 0.5),
              floor(bx * 2 + 0.5), floor(by * 2 + 0.5), lanes) .. narrow,
            kind = 'rut', cat = cat, lanes = lanes, edge = ei, ax = ax, ay = ay, az = az, bx = bx, by = by, bz = bz,
            hw = hw, pts = line, len = len - ga - gb, d2 = d2, k = k, fade = (ga > 0 and 1 or 0) + (gb > 0 and 2 or 0),
          }
        end
      end
    end
  end
  table.sort(list, function(a, b) return a.d2 < b.d2 end)
  for k = #list, M.MAX_RUTS + 1, -1 do list[k] = nil end
  return list
end

-- Pure: is (x, y, z) on spot s (within ztol of its height)?
function M.inside(s, x, y, z, ztol)
  if z and abs(z - s.z) > (ztol or 1.5) then return false end
  local dx, dy = x - s.x, y - s.y
  local al = dx * s.ux + dy * s.uy
  if abs(al) > s.hl then return false end
  local ac = dx * s.uy - dy * s.ux
  return abs(ac) <= s.hw
end

-- Pure: the nearest spot ahead of a car at (x, y) moving along unit (dx, dy), within reach m and lane m across its
-- path: spot, distance (m); nil when none.
function M.ahead(list, x, y, dx, dy, reach, lane)
  local best, bestD = nil, nil
  for _, s in ipairs(list or {}) do
    local qx, qy = s.x - x, s.y - y
    local along = qx * dx + qy * dy
    local across = abs(qx * dy - qy * dx)
    -- (the spot's near end: its half length along the road, at most)
    local d = along - s.hl
    if along > -s.hl and d < reach and across < lane + s.hw then
      d = max(0, d)
      if not bestD or d < bestD then best, bestD = s, d end
    end
  end
  return best, bestD
end

return M
