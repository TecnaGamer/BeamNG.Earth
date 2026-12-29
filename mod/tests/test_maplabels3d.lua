-- luajit mod/tests/test_maplabels3d.lua  (the 3D map's labels, maplabels3d.lua: a street's name turned along its road by
-- turning the corners ImGui just drew, and the old letter by letter way where Lua cannot reach them; GitHub #1464)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')

-- a stand-in for the game's ImGui: 10 px a letter, 16 px high, four corners a letter; like ImGui, a letter off the screen
-- is left out and the text starts at a whole pixel
local W, H = 1920, 1080
local reachable = true
local texts, dl
local function newList() texts, dl = {}, { n = 0, v = {} }; if reachable then dl.VtxBuffer = setmetatable({}, { __index = function(_, k)
  if k == 'Size' then return dl.n elseif k == 'Data' then return dl.v end end }) end end
local im
im = setmetatable({
  IoFontsGetCount = function() return 0 end, PushFont2 = function() end, PopFont = function() end,
  SetWindowFontScale = function() end, GetFontSize = function() return 16 end,
  ImVec2 = function(x, y) return { x = x, y = y } end, ImVec4 = function(...) return { ... } end,
  GetColorU322 = function(c) return c end,
  CalcTextSize = function(t) return { x = 10 * #t, y = 16 } end,
  GetBackgroundDrawList1 = function() return dl end,
  ImDrawList_AddCircleFilled = function() end,
  ImDrawList_AddText1 = function(_, p, col, t)
    local x, y = math.floor(p.x), math.floor(p.y)
    texts[#texts + 1] = { t = t, x = x, y = y }
    for i = 1, #t do
      local gx = x + (i - 1) * 10
      if gx >= 0 and gx + 10 <= W then
        for _, c in ipairs({ { 0, 0 }, { 10, 0 }, { 10, 16 }, { 0, 16 } }) do
          dl.v[dl.n] = { pos = { x = gx + c[1], y = y + c[2] } }
          dl.n = dl.n + 1
        end
      end
    end
  end,
  GetMainViewport = function() return { Size = { x = W, y = H }, Pos = { x = 0, y = 0 }, ID = 1 } end,
}, { __index = function(_, k) return k:find('^WindowFlags') and 0 or function() return 0 end end })
ui_imgui = im

local labels = require('beamngEarth/maplabels3d')
-- the camera 1000 m over (0, 0), looking down, north up: the ground's metres are px * 1000 / F
local F = (H / 2) / math.tan(math.rad(55) / 2)
local view = { p = vec3(0, 0, 1000), f = vec3(0, 0, -1), u = vec3(0, 1, 0), r = vec3(1, 0, 0), fov = 55, zoom = 17,
  O = vec3(0, 0, -6371000) }
local function street(px, py, deg, text)
  local m = 1000 / F
  return { id = text, k = 'street', t = text, x = px * m, y = py * m, z = 0, mz = 14, xz = 99, r = 56, e = '',
    dx = math.cos(math.rad(deg)) * 30, dy = math.sin(math.rad(deg)) * 30, dz = 0 }
end
local function draw(rows)
  newList()
  labels.draw(view, rows, 1)
end
-- the middle and the direction (deg, up the screen positive) of the corners from i0 on, of one text of n letters
local function pose(i0, n)
  local a, b, c = dl.v[i0].pos, dl.v[i0 + 4 * n - 3].pos, dl.v[i0 + 4 * n - 2].pos
  return (a.x + c.x) / 2, (a.y + c.y) / 2, math.deg(math.atan2(-(b.y - a.y), b.x - a.x))
end

labels.canTurn = nil
for _, deg in ipairs({ 0, 30, -45, 80, 89 }) do
  labels.clear()
  draw({ street(200, 100, deg, 'E FAYETTE ST') })
  local n = #'E FAYETTE ST'
  T.check(#texts == 9 and dl.n == 9 * 4 * n, deg .. ' deg: the whole name, halo and all, in one piece each (' .. #texts .. ')')
  local x, y, a = pose(dl.n - 4 * n, n)
  T.check(math.abs(a - deg) < 0.2, deg .. ' deg: written along the road: ' .. a)
  T.check(math.abs(x - (W / 2 + 200)) < 1.5 and math.abs(y - (H / 2 - 100)) < 1.5, deg .. ' deg: in its place: ' .. x .. ', ' .. y)
end
T.check(labels.canTurn == true, 'found to work')
-- a road the other way round reads left to right too
labels.clear()
draw({ street(0, 0, 150, 'MAIN ST') })
local _, _, a = pose(dl.n - 28, 7)
T.check(math.abs(a + 30) < 0.2, 'never upside down: ' .. a)
-- straight up: the reading direction stays while the view turns a little to and fro
labels.clear()
draw({ street(0, 0, 88, 'MAIN ST') })
draw({ street(0, 0, 92, 'MAIN ST') })
_, _, a = pose(dl.n - 28, 7)
T.check(math.abs(a - 92) < 0.2, 'past straight up: not flipped at once: ' .. a)
draw({ street(0, 0, 100, 'MAIN ST') })
_, _, a = pose(dl.n - 28, 7)
T.check(math.abs(a + 80) < 0.2, 'well past it: flipped: ' .. a)
-- near the screen's side: no letter lost, though level it would run off the screen
labels.clear()
draw({ street(-W / 2 + 40, 0, 90, 'A VERY LONG STREET NAME') })
T.check(dl.n == 9 * 4 * #'A VERY LONG STREET NAME', 'by the side of the screen: every letter: ' .. dl.n / 36)
-- other labels are not touched
labels.clear()
draw({ street(0, 0, 45, 'MAIN ST'), { id = 'b', k = 'city', t = 'Town', x = 200, y = 200, z = 0, mz = 5, xz = 99, r = 36, e = '' } })
local found = false
for i = 0, dl.n - 16 do
  if dl.v[i].pos.y == dl.v[i + 13].pos.y and dl.v[i + 13].pos.x - dl.v[i].pos.x == 40 then found = true end
end
T.check(found, 'a town beside it stays level')

-- a game whose draw list Lua cannot reach: letter by letter, as before, and nothing left in the screen's middle
reachable, labels.canTurn = false, nil
labels.clear()
draw({ street(400, 0, 45, 'MAIN ST') })
T.check(labels.canTurn == false and #texts == 9 * 7 and #texts[1].t == 1, 'letter by letter: ' .. #texts)
for _, t in ipairs(texts) do T.check(t.x > W / 2 + 300, 'at the street, not in the middle') break end

-- a game that hands out copies of the corners: writing them moves nothing, so letter by letter there too
labels.canTurn = nil
labels.clear()
reachable = true
newList()
local real = dl.v
dl.VtxBuffer = setmetatable({}, { __index = function(_, k)
  if k == 'Size' then return dl.n end
  return setmetatable({}, { __index = function(_, i) local p = real[i].pos return { pos = { x = p.x, y = p.y } } end })
end })
labels.draw(view, { street(400, 0, 45, 'MAIN ST') }, 1)
T.check(labels.canTurn == false, 'copies of the corners: found out')

-- the stations' own limits: more of them, closer together, than the other places
reachable, labels.canTurn = true, nil
labels.clear()
local rows = {}
for i = 1, 10 do rows[i] = { id = 's' .. i, k = 'poi', e = 'fuel', station = true, t = 'S', x = i * 80 * 1000 / F, y = 0, z = 0, mz = 12, xz = 99, r = 69 } end
for i = 1, 10 do rows[10 + i] = { id = 'p' .. i, k = 'poi', e = 'food', t = 'P', x = i * 80 * 1000 / F, y = 100, z = 0, mz = 12, xz = 99, r = 72 } end
draw(rows)
local s, p = 0, 0
for _, t in ipairs(texts) do if t.t == 'S' then s = s + 1 elseif t.t == 'P' then p = p + 1 end end
T.check(s == 90, 'every station 80 px apart: ' .. s / 9)
T.check(p < 90 and p > 0, 'other places keep their distance: ' .. p / 9)
-- the minimap's names (minimapview.lua): on the foreground list, turned round their middle, in whole pixels
reachable, labels.canTurn = true, nil
newList()
im.GetForegroundDrawList1 = function() return dl end
im.GetCursorScreenPos = function() return { x = 25, y = 705 } end
im.GetContentRegionAvail = function() return { x = 300.6, y = 300.2 } end
local box = labels.itemBox()
T.check(box.x == 25 and box.y == 705 and box.w == 300 and box.h == 300, 'where the minimap is')
labels.streetText(13, function(size, put)
  local w, h = size('MAIN ST')
  T.check(w == 70 and h == 16, 'its size')
  put('MAIN ST', 100, 800, math.rad(-60), 1)
end)
local mx, my, ma = pose(dl.n - 28, 7)
T.check(math.abs(mx - 100) < 1 and math.abs(my - 800) < 1 and math.abs(ma - 60) < 0.2, 'a name on the minimap: ' .. mx .. ', ' .. my .. ', ' .. ma)
T.check(not pcall(labels.streetText, 13, function() error('x') end), 'an error is handed on, the font put back')
T.done('test_maplabels3d')
