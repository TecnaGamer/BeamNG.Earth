-- The stock minimap's zoom and the names of the streets on it (GitHub #1186, #1464).
--
-- Zoom: the minimap's scale (metres a pixel) is worked out each frame by the game, from the car's speed or on foot, and
-- comes back from ui_apps_minimap_vehicles.drawPlayer. That function is wrapped and its answer multiplied by the player's
-- choice (settings minimapZoom, the keys beamngEarth_minimapZoomIn / Out), so the game's own zoom with speed stays.
--
-- Names: the streets round the car come from the server (map_extras "streets": the 3D map's own rows, server
-- maplabels.street_labels), asked for again every ASK_MOVE_M; only while the minimap is drawn. The game's minimap has no
-- text of its own: the names are ImGui text over it, turned along their road (maplabels3d.streetText), the bigger
-- roads first, none over another, all inside a circle of half its smaller side: right for the round minimap (a mask in
-- its picture, half its width) and inside the rectangular one.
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
local shown = {}            -- row -> its angle last frame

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

function M.clear() rows, rowsAt, placedFor, asked, shown = {}, nil, nil, nil, {} end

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
        rows, rowsAt, placedFor, shown = {}, asked, nil, {}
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

-- Pure: the corners of a w x h box turned by ang round (x, y)
local function corners(x, y, w, h, ang)
  local c, s = math.cos(ang), math.sin(ang)
  local ux, uy, vx, vy = c * w / 2, s * w / 2, -s * h / 2, c * h / 2
  return { x - ux - vx, y - uy - vy, x + ux - vx, y + uy - vy, x + ux + vx, y + uy + vy, x - ux + vx, y - uy + vy }
end

-- Pure: do all corners lie in the circle in the middle of the minimap (w x h px)?
function M.within(q, w, h, edge)
  local rr = (math.min(w, h) / 2 - edge) ^ 2
  for i = 1, 7, 2 do
    if (q[i] - w / 2) ^ 2 + (q[i + 1] - h / 2) ^ 2 > rr then return false end
  end
  return true
end

-- Pure: do two turned boxes meet? (the separating axes of both)
function M.meet(a, b)
  for _, q in ipairs({ a, b }) do
    for i = 1, 3, 2 do
      local nx, ny = q[i + 3] - q[i + 1], q[i] - q[i + 2]
      local a0, a1, b0, b1 = math.huge, -math.huge, math.huge, -math.huge
      for j = 1, 7, 2 do
        local pa, pb = a[j] * nx + a[j + 1] * ny, b[j] * nx + b[j + 1] * ny
        a0, a1, b0, b1 = math.min(a0, pa), math.max(a1, pa), math.min(b0, pb), math.max(b1, pb)
      end
      if a1 <= b0 or b1 <= a0 then return false end
    end
  end
  return true
end

-- Pure but for size(text) -> w, h: the names to draw, [{t, x, y, ang, w, h, row}]. list: rows with sx, sy (px in the
-- minimap) and ang; view: {w, h, scale (1 at 400 px)}.
function M.pick(list, view, size)
  local cx, cy = view.w / 2, view.h / 2
  for _, p in ipairs(list) do
    p.d = math.sqrt((p.sx - cx) ^ 2 + (p.sy - cy) ^ 2)
    p.prio = (p.r or 60) + p.d / math.max(1, view.w) * 4 - (p.was and M.KEEP_BONUS or 0)
  end
  table.sort(list, function(a, b)
    if a.prio ~= b.prio then return a.prio < b.prio end
    if a.t ~= b.t then return a.t < b.t end
    return a.d < b.d
  end)
  local out, boxes = {}, {}
  for _, p in ipairs(list) do
    if #out >= M.NAMES_MAX then break end
    local ok = true
    for _, q in ipairs(out) do
      if q.t == p.t and (q.x - p.sx) ^ 2 + (q.y - p.sy) ^ 2 < (M.SAME_NAME_PX * view.scale) ^ 2 then ok = false; break end
    end
    if ok then
      local w, h = size(p.t)
      local box = corners(p.sx, p.sy, w + 6 * view.scale, h, p.ang)
      ok = M.within(box, view.w, view.h, M.EDGE_PX * view.scale)
      for _, b in ipairs(boxes) do if ok and M.meet(b, box) then ok = false end end
      if ok then
        boxes[#boxes + 1] = box
        out[#out + 1] = { t = p.t, x = p.sx, y = p.sy, ang = p.ang, w = w, h = h, row = p.row }
      end
    end
  end
  return out
end

local function drawNames(core, st, now)
  local utils = rawget(_G, 'ui_apps_minimap_utils')
  local a = st.anchor
  if not utils or type(utils.getWorldToMapTransform) ~= 'function' or not a then return end
  ask(core, st.player, now)
  if #rows == 0 then return end
  local text = require('beamngEarth/maplabels3d')
  local win = text.itemBox()
  if not win or win.w < 60 or win.h < 60 then return end
  place(a)
  local xx, xy, yx, yy, ox, oy = utils.getWorldToMapTransform()
  if not (xx and xy and yx and yy and ox and oy) then return end
  local view = { w = win.w, h = win.h, scale = math.min(win.w, win.h) / 400 }
  local list = {}
  for _, p in ipairs(rows) do
    local sx, sy = xx * p.x + xy * p.y + ox, yx * p.x + yy * p.y + oy
    if sx > 0 and sy > 0 and sx < win.w and sy < win.h then
      local dx, dy = xx * (p.x2 - p.x) + xy * (p.y2 - p.y), yx * (p.x2 - p.x) + yy * (p.y2 - p.y)
      list[#list + 1] = { t = p.t, r = p.r, sx = sx, sy = sy, ang = M.readable(math.atan2(dy, dx), shown[p]),
        was = shown[p] ~= nil, row = p }
    end
  end
  shown = {}
  if #list == 0 then return end
  text.streetText(M.FONT_PX * view.scale, function(size, put)
    for _, n in ipairs(M.pick(list, view, size)) do
      shown[n.row] = n.ang
      put(n.t, win.x + n.x, win.y + n.y, n.ang, view.scale)
    end
  end)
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
