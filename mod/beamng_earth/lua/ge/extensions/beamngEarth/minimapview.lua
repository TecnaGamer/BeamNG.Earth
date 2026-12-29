-- The stock minimap's zoom and the names of the streets on it (GitHub #1186, #1464).
--
-- Zoom: the minimap's scale (metres a pixel) is worked out each frame by the game, from the car's speed or on foot, and
-- comes back from ui_apps_minimap_vehicles.drawPlayer. That function is wrapped and its answer multiplied by the player's
-- choice (settings minimapZoom, the keys beamngEarth_minimapZoomIn / Out), so the game's own zoom with speed stays.
--
-- Names: the streets round the car come from the server (map_extras "streets": the 3D map's own rows, server
-- maplabels.street_labels), asked for again every ASK_MOVE_M; only while the minimap is drawn. The game's minimap has no
-- text of its own: the names are ImGui text over it, turned along their road (maplabels3d.streetTexts), the bigger
-- roads first, none over another, all inside what shows of the minimap (the game's own test: its picture is larger).
local M = {}

M.STEPS = { 'closest', 'closer', 'normal', 'farther', 'farthest' }
M.FACTORS = { closest = 0.5, closer = 0.7, normal = 1, farther = 1.5, farthest = 2.25 }
M.ASK_MOVE_M = 250          -- asked again this far from the last place
M.ASK_RADIUS_KM = 0.9
M.ASK_EVERY_S = 2           -- no closer together
M.ASK_PARTIAL_S = 5         -- again while map data is still on its way
M.ASK_PARTIAL_MAX_S = 60    -- (twice as long each time: no network, no data there)
M.ASK_LOST_S = 20           -- an answer that never came
M.NAMES_MAX = 7
M.SAME_NAME_PX = 170        -- (at 400 px of minimap)
M.FONT_PX = 13
M.EDGE_PX = 12              -- (the round one fades out over its last 10 px)
M.CHOOSE_S = 0.25          -- the names are chosen this often, and moved every frame
M.KEEP_BONUS = 1.5          -- a name shown last frame ranks this much ahead: no flicker
M.UPRIGHT = math.rad(84)

M.zoom = 'normal'
M.names = true

local orig, wrap, holder = nil, nil, nil
local broken = false        -- drawing the names failed: none for the rest of the level
local rows, placedFor = {}, nil
local rowsAt = nil          -- where they were asked for { lat, lon }
local asked = nil           -- { id, t, lat, lon, done, partial }
local askId = 0

function M.factor() return M.FACTORS[M.zoom] or 1 end

-- Pure: the step d places from zoom z (+1 farther), at the ends the end.
function M.step(z, d)
  local at = 3
  for i, s in ipairs(M.STEPS) do if s == z then at = i end end
  return M.STEPS[math.max(1, math.min(#M.STEPS, at + d))]
end

-- Every frame in our level (core): drawPlayer wrapped (again after the minimap's module was loaded anew).
function M.hook()
  local mv = rawget(_G, 'ui_apps_minimap_vehicles')
  if not mv or type(mv.drawPlayer) ~= 'function' then return false end
  if mv.drawPlayer == wrap and holder == mv then return true end
  orig, holder = mv.drawPlayer, mv
  local stock = orig
  local function scaled(scale, ...)
    if type(scale) == 'number' then scale = scale * M.factor() end      -- (nil: no player's car to draw)
    return scale, ...
  end
  local mine
  -- (another mod wrapped it after us: hooked again over that one, and this one, still inside, only passes on)
  mine = function(...)
    if mine ~= wrap then return stock(...) end
    return scaled(stock(...))
  end
  wrap = mine
  mv.drawPlayer = mine
  return true
end

function M.unhook()
  if holder and wrap and holder.drawPlayer == wrap then holder.drawPlayer = orig end
  orig, wrap, holder = nil, nil, nil
  M.clear()
  broken = false
end

function M.clear() rows, rowsAt, placedFor, asked = {}, nil, nil, nil end

-- Pure: metres between two places near each other
local function metres(a, b)
  local dx, dy = (a.lat - b.lat) * 111320, (a.lon - b.lon) * 111320 * math.cos(math.rad(a.lat))
  return math.sqrt(dx * dx + dy * dy)
end

-- Pure: is it time to ask for the streets round (lat, lon)?
function M.due(a, lat, lon, now)
  if not a then return true end
  if now < a.t then return true end                                     -- (the clock began again)
  if now - a.t < M.ASK_EVERY_S then return false end
  if not a.done then return now - a.t > M.ASK_LOST_S end
  if a.partial and now - a.t >= (a.wait or M.ASK_PARTIAL_S) then return true end
  return metres({ lat = lat, lon = lon }, a) > M.ASK_MOVE_M
end

local function ask(core, player, now)
  if asked and not asked.done then
    local r = core.takeMapExtras(asked.id)
    if r then
      asked.done, asked.partial = true, r.partial and true or false
      -- (a partial answer with fewer names does not take away those there for about the same place)
      if not r.error and type(r.rows) == 'table'
          and (not r.partial or #r.rows >= #rows or metres(asked, rowsAt) > M.ASK_RADIUS_KM * 1000) then
        rows, rowsAt, placedFor = {}, asked, nil
        for _, q in ipairs(r.rows) do
          if type(q) == 'table' and type(q[1]) == 'string' and tonumber(q[2]) and tonumber(q[3]) and tonumber(q[5]) then
            rows[#rows + 1] = { t = q[1], lat = q[2], lon = q[3], r = tonumber(q[4]) or 60, b = q[5] }
          end
        end
      end
    end
  end
  if player and player.lat and player.lon and M.due(asked, player.lat, player.lon, now) then
    askId = askId - 1             -- (below 0: the maps' own asks count up, settings.uiMapExtras)
    local id = askId
    local again = asked and asked.partial and metres(player, asked) <= M.ASK_MOVE_M
    if core.requestMapExtras(id, 'streets', player.lat, player.lon, 16, M.ASK_RADIUS_KM) then
      asked = { id = id, t = now, lat = player.lat, lon = player.lon,
        wait = again and math.min(M.ASK_PARTIAL_MAX_S, (asked.wait or M.ASK_PARTIAL_S) * 2) or nil }
    end
  end
end

-- the rows' places in the anchor's world, and a point 20 m on along the road
local function place(a)
  if placedFor == a then return end
  placedFor = a
  for _, p in ipairs(rows) do
    p.x, p.y = a:geodeticToEnu(p.lat, p.lon, 0)
    local br = math.rad(p.b)
    p.x2, p.y2 = a:geodeticToEnu(p.lat + math.cos(br) * 20 / 111320,
      p.lon + math.sin(br) * 20 / (111320 * math.max(0.05, math.cos(math.rad(p.lat)))), 0)
  end
end

-- Pure: a direction on the screen as text reads: never upside down; was: last frame's, kept on a road straight up it.
function M.readable(ang, was)
  if ang > math.pi / 2 then ang = ang - math.pi elseif ang <= -math.pi / 2 then ang = ang + math.pi end
  if was and math.abs(ang) > M.UPRIGHT and was * ang < 0 and math.abs(was) > M.UPRIGHT - 0.1 then
    ang = ang - (ang > 0 and math.pi or -math.pi)
  end
  return ang
end

-- Pure: the corners of a w x h box turned by ang round (x, y), in q (its table used again)
function M.corners(q, x, y, w, h, ang)
  local c, s = math.cos(ang), math.sin(ang)
  local ux, uy, vx, vy = c * w / 2, s * w / 2, -s * h / 2, c * h / 2
  q[1], q[2], q[3], q[4] = x - ux - vx, y - uy - vy, x + ux - vx, y + uy - vy
  q[5], q[6], q[7], q[8] = x + ux + vx, y + uy + vy, x - ux + vx, y - uy + vy
  return q
end

-- Is (x, y) (px in the picture) inside the minimap's visible part, edge px from its side? The game's own test, for the
-- round and the rectangular one: the picture is larger than what shows of it, by up to 50 px on each side. It moves the
-- point it is given: one of our own.
local probe = nil
local function clamped(clamp, x, y, edge)
  probe = probe or vec3(0, 0, 0)
  probe:set(x, y, 0)
  local _, out = clamp(probe, edge)
  return out and true or false
end
function M.within(clamp, q, edge)
  for i = 1, 7, 2 do if clamped(clamp, q[i], q[i + 1], edge) then return false end end
  return true
end

-- The visible part's middle and size, in v: cx, cy, w, h (from where points far outside are moved to).
local FAR = 1e6
function M.area(clamp, v)
  clamped(clamp, -FAR, -FAR, 0)
  local x0, y0 = probe.x, probe.y
  clamped(clamp, FAR, FAR, 0)
  v.cx, v.cy = (x0 + probe.x) / 2, (y0 + probe.y) / 2
  clamped(clamp, -FAR, v.cy, 0)
  x0 = probe.x
  clamped(clamp, FAR, v.cy, 0)
  v.w = probe.x - x0
  clamped(clamp, v.cx, -FAR, 0)
  y0 = probe.y
  clamped(clamp, v.cx, FAR, 0)
  v.h = probe.y - y0
  v.scale = math.min(v.w, v.h) / 400
  return v
end

-- Pure: is there a gap between boxes a and b along one of a's sides?
local function apart(a, b)
  for i = 1, 3, 2 do
    local nx, ny = a[i + 3] - a[i + 1], a[i] - a[i + 2]
    local a0, a1, b0, b1 = math.huge, -math.huge, math.huge, -math.huge
    for j = 1, 7, 2 do
      local pa, pb = a[j] * nx + a[j + 1] * ny, b[j] * nx + b[j + 1] * ny
      a0, a1, b0, b1 = math.min(a0, pa), math.max(a1, pa), math.min(b0, pb), math.max(b1, pb)
    end
    if a1 <= b0 or b1 <= a0 then return true end
  end
  return false
end
-- Pure: do two turned boxes meet?
function M.meet(a, b) return not apart(a, b) and not apart(b, a) end

local function before(a, b)
  if a.prio ~= b.prio then return a.prio < b.prio end
  if a.t ~= b.t then return a.t < b.t end
  return a.d < b.d
end

-- Pure but for size(row) (sets the text's w, h): the rows to draw, in out. list: rows with sx, sy (px in the picture), ang
-- and was (drawn until now); view: area()'s, and edge, clamp.
function M.pick(list, view, size, out)
  for i = 1, #list do
    local p = list[i]
    p.d = math.sqrt((p.sx - view.cx) ^ 2 + (p.sy - view.cy) ^ 2)
    p.prio = (p.r or 60) + p.d / math.max(1, view.w) * 4 - (p.was and M.KEEP_BONUS or 0)
  end
  table.sort(list, before)
  local n, same = 0, (M.SAME_NAME_PX * view.scale) ^ 2
  for i = 1, #list do
    if n >= M.NAMES_MAX then break end
    local p, ok = list[i], true
    for k = 1, n do
      local q = out[k]
      if q.t == p.t and (q.sx - p.sx) ^ 2 + (q.sy - p.sy) ^ 2 < same then ok = false; break end
    end
    if ok then
      size(p)
      p.box = M.corners(p.box or {}, p.sx, p.sy, p.w + 6 * view.scale, p.h, p.ang)
      ok = M.within(view.clamp, p.box, view.edge)
      for k = 1, n do if ok and M.meet(out[k].box, p.box) then ok = false end end
      if ok then n = n + 1; out[n] = p end
    end
  end
  for k = #out, n + 1, -1 do out[k] = nil end
  return out
end

-- the tables of drawNames, used again each frame
local view, near, chosen, put = {}, {}, {}, {}
local chosenAt, chosenOf, chosenZoom, fontPx = nil, nil, nil, nil

-- A row's place in the picture and its road's direction there.
local function toMap(p, xx, xy, yx, yy, ox, oy)
  p.sx, p.sy = xx * p.x + xy * p.y + ox, yx * p.x + yy * p.y + oy
  local dx, dy = p.x2 - p.x, p.y2 - p.y
  p.ang = M.readable(math.atan2(yx * dx + yy * dy, xx * dx + xy * dy), p.was and p.ang or nil)
end

local function size(p)
  if p.px ~= fontPx then p.px, p.w, p.h = fontPx, require('beamngEarth/maplabels3d').streetSize(p.t) end
end

-- Which names: the rows' places in the picture, then pick.
local function choose(xx, xy, yx, yy, ox, oy)
  local n = 0
  for i = 1, #rows do
    local p = rows[i]
    toMap(p, xx, xy, yx, yy, ox, oy)
    -- (cheaply: pick tests the corners of those it wants)
    if math.abs(p.sx - view.cx) < view.w / 2 and math.abs(p.sy - view.cy) < view.h / 2 then n = n + 1; near[n] = p end
  end
  for i = #near, n + 1, -1 do near[i] = nil end
  M.pick(near, view, size, chosen)
  for i = 1, #rows do rows[i].was = false end
  for i = 1, #chosen do chosen[i].was = true end
end

-- (the names' font is set) The names chosen every CHOOSE_S, for new rows and once the zoom changed (they
-- would run into each other); where they are, every frame.
local function drawChosen(text, clamp, now, x0, y0, xx, xy, yx, yy, ox, oy)
  local zoom = math.sqrt(xx * xx + yx * yx)          -- (px a metre)
  if chosenOf ~= rows or not chosenAt or now < chosenAt or now - chosenAt >= M.CHOOSE_S
      or math.abs(zoom - chosenZoom) > 0.05 * chosenZoom then
    choose(xx, xy, yx, yy, ox, oy)
    chosenAt, chosenOf, chosenZoom = now, rows, zoom
  end
  local n = 0
  for i = 1, #chosen do
    local p = chosen[i]
    toMap(p, xx, xy, yx, yy, ox, oy)
    size(p)
    if M.within(clamp, M.corners(p.box, p.sx, p.sy, p.w, p.h, p.ang), view.edge) then n = n + 1; put[n] = p end
  end
  for i = #put, n + 1, -1 do put[i] = nil end
  text.streetTexts(put, x0, y0, view.scale)
end

local function drawNames(core, st, now)
  local utils = rawget(_G, 'ui_apps_minimap_utils')
  local a = st.anchor
  if not utils or not a then return end
  local clamp = utils.setClampToBounds
  if type(utils.getWorldToMapTransform) ~= 'function' or type(clamp) ~= 'function' then return end
  ask(core, st.player, now)
  if #rows == 0 then return end
  M.area(clamp, view)
  if not (view.w > 60 and view.h > 60) then return end
  view.edge, view.clamp = M.EDGE_PX * view.scale, clamp
  place(a)
  local xx, xy, yx, yy, ox, oy = utils.getWorldToMapTransform()
  if not (xx and xy and yx and yy and ox and oy) then return end
  local text = require('beamngEarth/maplabels3d')
  local x0, y0 = text.itemCorner()
  if not x0 then return end
  fontPx = M.FONT_PX * view.scale
  text.streetFont(fontPx)
  local ok, err = pcall(drawChosen, text, clamp, now, x0, y0, xx, xy, yx, yy, ox, oy)
  text.endFont()
  if not ok then error(err, 0) end
end

-- From the game's onDrawOnMinimap (core), inside the minimap's own ImGui window.
function M.draw(core, st, now)
  if broken or not M.names or not st or not st.inOurLevel or st.viewFrame then return end
  local ok, err = pcall(drawNames, core, st, now)
  if not ok then
    broken = true
    log('E', 'beamngEarth', 'minimap names: ' .. tostring(err))
  end
end

function M.status()
  return { zoom = M.zoom, hooked = wrap ~= nil, names = #rows, broken = broken, asked = asked }
end

return M
