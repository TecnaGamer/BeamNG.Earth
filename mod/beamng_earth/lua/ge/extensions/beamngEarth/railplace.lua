-- "Put on the rails": the player's vehicle and what is coupled to it set on the nearest free, straight piece of track,
-- each one's wheels over the rails and a little above them ("Solid railway rails" on; server railmesh/drive.rs sends every
-- tile's tracks: 'railRoutes'.tracks = { { g = gauge, l = the middle x, y, z ... at the rails' tops }, ... }).
--  * Again: the next track. A vehicle put there after another goes right behind (or before) that one, on the same track.
--  * Never in a switch, on a level crossing, in a street, at a track's end, or where another vehicle stands.
-- Nothing runs but at the key. Not yet tried in the game.
local railparts = require('beamngEarth/railparts')
local M = {}

M.SEARCH_M = 200          -- m from the vehicle a track is looked for
M.STEP_M = 1              -- m between two places tried along a track
M.GAP_M = 0.7             -- m to the vehicle before it on the same track
M.END_M = 4               -- m of track left at its end (a buffer stop)
M.ZONE_M = 2              -- m left before a switch or a crossing
M.DROP_M = 0.03           -- m the lowest part of a vehicle starts over the rails (its flanges then drop between them)
M.FIT_M = 0.02            -- m a wheel may start beside its rail (a bend under a long car: more than that)
M.SIDE_M = 1.5            -- m from a track's middle a train on it reaches
M.JOIN_M, M.JOIN_SIDE_M, M.JOIN_COS = 1.2, 0.2, 0.985      -- where one line goes on in another (a tile's edge, a joint)
M.SAME_M = 1              -- m from a track's middle: on it
M.RUN_M = 450             -- m a track is followed either way to know it again (SEARCH_M there and back)
M.AWAY_M = 40             -- m from where a vehicle was put: driven on, the next press starts anew

local tiles = {}          -- key -> { t, tracks, junctions, xc }
-- { id, from = { x, y, z }, here = { x, y, z }, runs = { flat line, .. } }: where this vehicle was at the first press, was put
-- at the last, and the tracks it has had
local tried = nil
local lastId = nil        -- the vehicle put on the rails last

function M.add(key, t, routes)
  tiles[key] = nil
  if type(routes) ~= 'table' or type(routes.tracks) ~= 'table' or #routes.tracks == 0 then return end
  t.railPos = type(routes.pos) == 'table' and routes.pos or nil
  tiles[key] = { t = t, tracks = routes.tracks, junctions = routes.junctions or {}, xc = routes.xc or {},
    street = routes.street or {} }
end
function M.drop(key) tiles[key] = nil end
function M.clear() tiles, tried, lastId = {}, nil, nil end
function M.any() return next(tiles) ~= nil end

local function hyp(x, y) return math.sqrt(x * x + y * y) end

-- The tracks within reach of (x, y), in the world, the places on them no train is put at ({ x, y, z, r }), and m to the
-- nearest track that is not solid yet (place's third: false), or nil.
local function around(x, y, reach, place)
  local lines, zones, waiting = {}, {}, nil
  local keys = {}
  for key in pairs(tiles) do keys[#keys + 1] = key end
  table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
  for _, key in ipairs(keys) do
    local e = tiles[key]
    local apply, _, ready = place(e.t)
    if apply then
      for _, tr in ipairs(e.tracks) do
        local l = tr.l
        if type(l) == 'table' and #l >= 6 then
          local out = { gauge = tonumber(tr.g) or 1.435 }
          local near = false
          local px, py
          for i = 1, #l - 2, 3 do
            local qx, qy, qz = apply(l[i], l[i + 1], l[i + 2])
            out[#out + 1], out[#out + 2], out[#out + 3] = qx, qy, qz
            if hyp(qx - x, qy - y) < reach + (px and hyp(qx - px, qy - py) or 0) then near = true end
            px, py = qx, qy
          end
          if near and ready == false then
            waiting = math.min(waiting or math.huge, (railparts.foot(out, x, y, out[3])))
          elseif near then
            lines[#lines + 1] = out
          end
        end
      end
      local function zone(c, r)
        if type(c) ~= 'table' or not c[3] then return end
        local qx, qy, qz = apply(c[1], c[2], c[3])
        if hyp(qx - x, qy - y) < reach + 200 then zones[#zones + 1] = { qx, qy, qz, r or 0 } end
      end
      for _, q in ipairs(e.junctions) do zone(q.c, q.r) end
      for _, c in ipairs(e.xc) do zone(c, c[4]) end
      for _, c in ipairs(e.street) do zone(c, c[4]) end
    end
  end
  return lines, zones, waiting
end

-- The way line `own` is part of: its points and their arc s (0 at the line's start), gone on into the tracks it joins
-- for `need` m either way.
local function through(lines, own, need)
  local used = { [own] = true }        -- (each once: a loop does not run over itself)
  local function extend(from, back)
    local out, got = {}, 0
    local line = from
    local n = #line / 3
    local function pt(l, k) return l[3 * k - 2], l[3 * k - 1], l[3 * k] end
    local ex, ey, ez = pt(line, back and 1 or n)
    local bx, by = pt(line, back and 2 or n - 1)
    local l = math.max(hyp(ex - bx, ey - by), 1e-9)
    local tx, ty = (ex - bx) / l, (ey - by) / l
    for _ = 1, 40 do
      if got >= need then break end
      local best, bi, bs, bw
      for _, o in ipairs(lines) do
        if not used[o] then
          local d, up, dx, dy, along = railparts.foot(o, ex, ey, ez)
          local cos = tx * dx + ty * dy
          if d < M.JOIN_M and math.abs(up) < 0.5 and math.abs(cos) > M.JOIN_COS then
            -- (beside the way on, not before or behind it)
            local fx, fy = railparts.point(o, along)
            local aside = math.abs(tx * (fy - ey) - ty * (fx - ex))
            local s = cos > 0 and 1 or -1
            local lx, ly = pt(o, s > 0 and #o / 3 or 1)
            local on = (lx - ex) * tx + (ly - ey) * ty
            if aside < M.JOIN_SIDE_M and on > 0.5 then
              local w = aside + (1 - math.abs(cos)) * 10
              if not bw or w < bw then best, bi, bs, bw = o, along, s, w end
            end
          end
        end
      end
      if not best then break end
      used[best] = true
      local m, k0 = 0, nil
      local count = #best / 3
      local arcs = { 0 }
      for k = 2, count do
        local ax, ay = pt(best, k - 1)
        local qx, qy = pt(best, k)
        m = m + hyp(qx - ax, qy - ay)
        arcs[k] = m
      end
      for k = bs > 0 and 1 or count, bs > 0 and count or 1, bs do
        if (arcs[k] - bi) * bs > 0.05 then
          local qx, qy, qz = pt(best, k)
          local step = hyp(qx - ex, qy - ey)
          if (qx - ex) * tx + (qy - ey) * ty > 0 or k0 then
            k0 = true
            out[#out + 1] = { qx, qy, qz }
            got = got + step
            if step > 1e-6 then tx, ty = (qx - ex) / step, (qy - ey) / step end
            ex, ey, ez = qx, qy, qz
            if got >= need then break end
          end
        end
      end
      if not k0 then break end
      line = best
    end
    return out
  end
  local pts = {}
  local before = extend(own, true)
  for i = #before, 1, -1 do pts[#pts + 1] = before[i] end
  for i = 1, #own - 2, 3 do pts[#pts + 1] = { own[i], own[i + 1], own[i + 2] } end
  for _, p in ipairs(extend(own, false)) do pts[#pts + 1] = p end
  local way = { own = own, gauge = own.gauge, x = {}, y = {}, z = {}, s = {}, flat = {} }     -- (from .. to: the line's own part)
  local s = 0
  for i, p in ipairs(pts) do
    local n = #way.x
    local d = n > 0 and hyp(p[1] - way.x[n], p[2] - way.y[n]) or 0
    if n == 0 or d > 1e-4 then
      s = s + d
      way.x[n + 1], way.y[n + 1], way.z[n + 1], way.s[n + 1] = p[1], p[2], p[3], s
      way.flat[#way.flat + 1], way.flat[#way.flat + 2], way.flat[#way.flat + 3] = p[1], p[2], p[3]
    end
    if i == #before + 1 then way.from = s end
    if i == #before + #own / 3 then way.to = s end
  end
  way.len = s
  return way
end

-- The place at arc a of a way, and its direction there (level).
local function at(way, a)
  local lo, hi = 1, #way.s
  while hi - lo > 1 do
    local mid = math.floor((lo + hi) / 2)
    if way.s[mid] <= a then lo = mid else hi = mid end
  end
  local w = way.s[hi] - way.s[lo]
  local f = math.max(0, math.min(1, (a - way.s[lo]) / w))
  local dx, dy = way.x[hi] - way.x[lo], way.y[hi] - way.y[lo]
  return way.x[lo] + f * dx, way.y[lo] + f * dy, way.z[lo] + f * (way.z[hi] - way.z[lo]), dx / w, dy / w
end

-- Pure: a train of the cars ({ id, body = { back, front }, mid (m to the right), low (m up), wheels = { { along, right } },
-- hitch }, all from its position in its own axes); joints = { { a, b (indices), sa, sb (m along each to the coupling) } }.
-- Returns { { car, o (m along the train to its position), d (1 / -1: turned round) } ... }, back, front; the first car at 0.
function M.train(cars, joints)
  local out, seen = { { car = cars[1], o = 0, d = 1 } }, { true }
  local i = 1
  local index = { 1 }
  while out[i] do
    for _, j in ipairs(joints or {}) do
      local me, other, sm, so
      if j.a == index[i] then me, other, sm, so = j.a, j.b, j.sa, j.sb
      elseif j.b == index[i] then me, other, sm, so = j.b, j.a, j.sb, j.sa end
      if me and not seen[other] and cars[other] then
        local p, q = out[i], cars[other]
        local m = (p.car.body[1] + p.car.body[2]) / 2
        local side = p.d * (sm - m) >= 0 and 1 or -1            -- (the end of the train's way it hangs at)
        local d = side * ((q.body[1] + q.body[2]) / 2 - so) >= 0 and 1 or -1
        out[#out + 1] = { car = q, o = p.o + p.d * sm - d * so, d = d }
        seen[other] = true
        index[#index + 1] = other
      end
    end
    i = i + 1
  end
  local lo, hi = math.huge, -math.huge
  for _, p in ipairs(out) do
    for _, b in ipairs(p.car.body) do lo, hi = math.min(lo, p.o + p.d * b), math.max(hi, p.o + p.d * b) end
  end
  return out, lo, hi
end

-- Where a car's wheels stand: its two ends' middles along it, how far right the middle of its track lies.
local function stand(car)
  local w = car.wheels or {}
  local lo, hi, left, right = math.huge, -math.huge, math.huge, -math.huge
  for _, q in ipairs(w) do
    lo, hi, left, right = math.min(lo, q[1]), math.max(hi, q[1]), math.min(left, q[2]), math.max(right, q[2])
  end
  if hi - lo > 1 and right - left > 0.4 then
    local m, a, b, na, nb = (lo + hi) / 2, 0, 0, 0, 0
    for _, q in ipairs(w) do
      if q[1] > m then a, na = a + q[1], na + 1 else b, nb = b + q[1], nb + 1 end
    end
    return a / na, b / nb, (left + right) / 2
  end
  local m, l = (car.body[1] + car.body[2]) / 2, car.body[2] - car.body[1]
  return m + 0.35 * l, m - 0.35 * l, car.mid or 0
end

-- The train at arc a of the way, sign: which way it points. { { car, pos, f, r, u } ... }, the farthest a wheel is off.
local function fit(train, way, a, sign)
  local out, off = {}, 0
  for _, p in ipairs(train) do
    local car = p.car
    local front, rear, mid = stand(car)
    local function arc(s) return a + sign * (p.o + p.d * s) end
    local fx, fy, fz = at(way, arc(front))
    local bx, by, bz = at(way, arc(rear))
    local dx, dy, dz = fx - bx, fy - by, fz - bz
    local l = math.max(math.sqrt(dx * dx + dy * dy + dz * dz), 1e-6)
    dx, dy, dz = dx / l, dy / l, dz / l
    local h = math.max(hyp(dx, dy), 1e-6)
    local rx, ry = dy / h, -dx / h
    local ux, uy, uz = ry * dz, -rx * dz, rx * dy - ry * dx
    local px = fx - dx * front - rx * mid - ux * car.low
    local py = fy - dy * front - ry * mid - uy * car.low
    local pz = fz - dz * front - uz * car.low + M.DROP_M
    for _, q in ipairs(car.wheels or {}) do
      local wx, wy = px + dx * q[1] + rx * mid, py + dy * q[1] + ry * mid
      local tx, ty, _, cx, cy = at(way, arc(q[1]))
      off = math.max(off, math.abs(cx * (wy - ty) - cy * (wx - tx)))
    end
    out[#out + 1] = { car = car, pos = { px, py, pz }, f = { dx, dy, dz }, r = { rx, ry, 0 }, u = { ux, uy, uz } }
  end
  return out, off
end

-- The stretches of the way that are taken: { { from, to } ... } (switches, crossings, other vehicles).
local function taken(way, zones, others)
  local out = {}
  for _, c in ipairs(zones) do
    local d, up, _, _, along = railparts.foot(way.flat, c[1], c[2], c[3])
    if d < 1.6 and math.abs(up) < 3 then out[#out + 1] = { along - c[4] - M.ZONE_M, along + c[4] + M.ZONE_M } end
  end
  for _, v in ipairs(others) do
    local lo, hi = math.huge, -math.huge
    local n = math.max(1, math.ceil(v.long))
    local across = 0
    for k = -n, n do
      local x, y = v.x + v.dx * v.long * k / n, v.y + v.dy * v.long * k / n
      local d, up, tx, ty, along = railparts.foot(way.flat, x, y, v.z)
      if d < v.wide + M.SIDE_M and up > -5 and up < 6 then
        lo, hi = math.min(lo, along), math.max(hi, along)
        across = math.max(across, math.abs(tx * v.dy - ty * v.dx))      -- (its width lies along the track too)
      end
    end
    local m = M.GAP_M + v.wide * across
    if lo <= hi then out[#out + 1] = { lo - m, hi + m } end
  end
  return out
end

-- Pure: where the train goes: { cars = fit's, gauge, at = { x, y, z } } or nil. from: the place it is near to; head: the
-- way the first car points; only: the track (a flat line) it goes on; not_: tracks (flat lines) it does not.
function M.find(lines, zones, others, train, lo, hi, from, head, only, not_)
  local need = hi - lo + M.END_M + 2 * M.STEP_M
  -- (the nearest tracks first, the others only once theirs could be nearer: a station has hundreds)
  local order, ways = {}, {}
  for i, line in ipairs(lines) do order[i] = { line = line, d = (railparts.foot(line, from[1], from[2], from[3])), i = i } end
  table.sort(order, function(p, q) if p.d ~= q.d then return p.d < q.d end return p.i < q.i end)
  local function open(line)
    local way = through(lines, line, need)
    if way.len < hi - lo + 2 * M.END_M then return end
    local function on(run, x, y, z)
      local d, up = railparts.foot(run, x, y, z)
      return d < M.SAME_M and math.abs(up) < 3
    end
    way.taken = taken(way, zones, others)
    for k = 0, math.floor((way.to - way.from) / M.STEP_M) do
      local a = way.from + k * M.STEP_M
      local x, y, z, dx, dy = at(way, a)
      local d = math.sqrt((x - from[1]) ^ 2 + (y - from[2]) ^ 2 + (z - from[3]) ^ 2)
      local ok = d < M.SEARCH_M and (not only or on(only, x, y, z))
      for _, run in ipairs(ok and not_ or {}) do
        if on(run, x, y, z) then ok = false break end
      end
      if ok then way[#way + 1] = { a = a, d = d, sign = dx * head[1] + dy * head[2] >= 0 and 1 or -1 } end
    end
    table.sort(way, function(p, q) if p.d ~= q.d then return p.d < q.d end return p.a < q.a end)
    way.k = 1
    if #way > 0 then ways[#ways + 1] = way end
  end
  local least, best, nextLine = nil, nil, 1
  while true do
    local way
    for _, w in ipairs(ways) do
      if w[w.k] and (not way or w[w.k].d < way[way.k].d) then way = w end
    end
    local o = order[nextLine]
    if o and o.d < M.SEARCH_M and (not way or o.d <= way[way.k].d) then
      open(o.line)
      nextLine = nextLine + 1
    elseif not way then
      return least
    else
      local p = way[way.k]
      way.k = way.k + 1
      local a, b = p.a + p.sign * lo, p.a + p.sign * hi
      if a > b then a, b = b, a end
      local free = a >= M.END_M and b <= way.len - M.END_M
      for _, t in ipairs(free and way.taken or {}) do
        if t[1] < b and t[2] > a then free = false break end
      end
      if free then
        local cars, off = fit(train, way, p.a, p.sign)
        if not best or off < best then
          local x, y, z = at(way, p.a)
          least, best = { cars = cars, gauge = way.gauge, at = { x, y, z }, off = off, d = p.d, line = way.own }, off
          if off <= M.FIT_M then return least end
        end
      end
    end
  end
end

-- Where a press puts the train (cars, joints as M.train takes them; the first is the player's, at `now`, pointing along
-- `head`). others: { { id, x, y, z, dx, dy, long, wide } } (half its length and width); place(tile) as railparts.update's.
-- Returns M.find's; or nil, and is there one that is not solid yet.
function M.press(cars, joints, now, head, others, place)
  local train, lo, hi = M.train(cars, joints)
  local id = cars[1].id
  local t = tried
  if not (t and t.id == id and hyp(now[1] - t.here[1], now[2] - t.here[2]) < M.AWAY_M and math.abs(now[3] - t.here[3]) < 10) then
    t = { id = id, from = now, runs = {} }
  end
  local reach = M.SEARCH_M + hi - lo + 20
  local got, lines, zones, waiting
  local spare, spareLines           -- (a place in a bend, its wheels beside the rails: only if nothing better is near)
  -- (first behind the one put there last)
  if #t.runs == 0 and lastId and lastId ~= id then
    for _, v in ipairs(others) do
      if v.id == lastId and hyp(v.x - now[1], v.y - now[2]) < M.SEARCH_M then
        -- (as far as the next press looks from t.from: it is to know this track again)
        lines, zones = around(v.x, v.y, reach + M.SEARCH_M, place)
        -- (its position can lie well over the rails: its track is the nearest under it)
        local best, p, line = M.SAME_M, nil, nil
        for _, l in ipairs(lines) do
          local d, up, _, _, along = railparts.foot(l, v.x, v.y, v.z)
          if d < best and up > -1.5 and up < 5 then
            local x, y = railparts.point(l, along)
            best, p, line = d, { x, y, v.z - up }, l
          end
        end
        if p then got = M.find(lines, zones, others, train, lo, hi, p, head, through(lines, line, M.RUN_M).flat) end
      end
    end
  end
  if got and got.off > M.FIT_M then got, spare, spareLines = nil, got, lines end
  if not got then
    lines, zones, waiting = around(t.from[1], t.from[2], reach, place)
    got = M.find(lines, zones, others, train, lo, hi, t.from, head, nil, t.runs)
    if spare and (not got or got.off > M.FIT_M and got.off >= spare.off) then got, lines = spare, spareLines end
    if waiting and waiting < M.SEARCH_M and (not got or waiting < got.d) then return nil, true end
    if #t.runs > 0 and (not got or got.off > M.FIT_M) then           -- (all good ones had: from the first again)
      local first = M.find(lines, zones, others, train, lo, hi, t.from, head)
      if first and (not got or first.off <= M.FIT_M) then
        t, got = { id = id, from = t.from, runs = {} }, first
      end
    end
  end
  if not got then return nil end
  t.runs[#t.runs + 1] = through(lines, got.line, M.RUN_M).flat
  t.here = got.cars[1].pos
  tried, lastId = t, id
  return got
end

-- The world moved (a rebase): the places kept in it too.
function M.transform(xf)
  if not tried then return end
  tried.from = { xf:apply(tried.from[1], tried.from[2], tried.from[3]) }
  tried.here = { xf:apply(tried.here[1], tried.here[2], tried.here[3]) }
  for _, run in ipairs(tried.runs) do
    for i = 1, #run - 2, 3 do run[i], run[i + 1], run[i + 2] = xf:apply(run[i], run[i + 1], run[i + 2]) end
  end
end

-- ------------------------------------------------------------------------------------------------ the game's vehicles
local function dot(a, b) return a.x * b[1] + a.y * b[2] + a.z * b[3] end

-- A vehicle as M.train takes it, with its axes now (f, r, u: forward, right, up).
function M.describe(veh)
  local p, d = veh:getPosition(), veh:getDirectionVector()
  local l = math.max(math.sqrt(d.x * d.x + d.y * d.y + d.z * d.z), 1e-6)
  local f = { d.x / l, d.y / l, d.z / l }
  local ok, v = pcall(function() return veh:getDirectionVectorUp() end)
  local up = ok and v and { v.x, v.y, v.z } or { 0, 0, 1 }
  local r = { f[2] * up[3] - f[3] * up[2], f[3] * up[1] - f[1] * up[3], f[1] * up[2] - f[2] * up[1] }
  local n = math.sqrt(r[1] * r[1] + r[2] * r[2] + r[3] * r[3])
  if n < 1e-3 then r, n = { 1, 0, 0 }, 1 end
  r = { r[1] / n, r[2] / n, r[3] / n }
  local u = { r[2] * f[3] - r[3] * f[2], r[3] * f[1] - r[1] * f[3], r[1] * f[2] - r[2] * f[1] }
  local box = veh:getSpawnWorldOOBB()
  local c, h = box:getCenter(), box:getHalfExtents()
  local o = { x = c.x - p.x, y = c.y - p.y, z = c.z - p.z }
  -- (the box in the vehicle's axes: x its width, y its length)
  local car = { id = veh:getID(), f = f, r = r, u = u, pos = { p.x, p.y, p.z }, wheels = {}, mid = dot(o, r),
    body = { dot(o, f) - h.y, dot(o, f) + h.y }, low = dot(o, u) - h.z, long = h.y, wide = h.x }
  pcall(function()
    for i = 0, veh:getWheelCount() - 1 do
      local nodes = veh:getWheelAxisNodes(i)
      local x, y, z, k = 0, 0, 0, 0
      for _, node in pairs(nodes) do
        local q = veh:getNodePosition(node)
        x, y, z, k = x + q.x, y + q.y, z + q.z, k + 1
      end
      if k > 0 then
        local q = { x = x / k, y = y / k, z = z / k }
        car.wheels[#car.wheels + 1] = { dot(q, f), dot(q, r) }
      end
    end
  end)
  return car
end
-- m along a described vehicle to one of its nodes.
function M.along(veh, car, node)
  local ok, q = pcall(function() return veh:getNodePosition(node) end)
  return ok and q and dot(q, car.f) or nil
end

-- Pure: the turn (rows of a rotation) from a car's axes now to those of M.find's.
function M.turn(car, to)
  local R = {}
  for i = 1, 3 do
    for j = 1, 3 do
      R[(i - 1) * 3 + j] = to.f[i] * car.f[j] + to.r[i] * car.r[j] + to.u[i] * car.u[j]
    end
  end
  return R
end

M._tiles = function() return tiles end      -- (tests)
return M
