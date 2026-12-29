-- luajit mod/tests/test_minimapview.lua  (the minimap's zoom and the names of the streets on it; GitHub #1186, #1464)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local V = require('beamngEarth/minimapview')

-- ---- zoom
T.check(V.step('normal', 1) == 'farther' and V.step('normal', -1) == 'closer', 'a step each way')
T.check(V.step('farthest', 1) == 'farthest' and V.step('closest', -1) == 'closest', 'the ends hold')
T.check(V.step(nil, 1) == 'farther', 'nothing set: from normal')
T.check(not V.hook(), 'no minimap: nothing hooked')
local scale = 0.5
local calls = 0
local function stock(dt, sim) calls = calls + 1; T.check(dt == 0.1 and sim == 0.2, 'its arguments') return scale end
ui_apps_minimap_vehicles = { drawPlayer = stock }
T.check(V.hook(), 'hooked')
local wrapped = ui_apps_minimap_vehicles.drawPlayer
T.check(V.hook() and ui_apps_minimap_vehicles.drawPlayer == wrapped, 'hooked once')
T.check(wrapped(0.1, 0.2) == 0.5, 'normal: the stock scale')
V.zoom = 'farther'
T.check(wrapped(0.1, 0.2) == 0.75 and wrapped(0.1, 0.2) == 0.75, 'farther: more metres a pixel, the same each frame')
V.zoom = 'closest'
T.check(wrapped(0.1, 0.2) == 0.25 and calls == 4, 'closest')
scale = nil
T.check(wrapped(0.1, 0.2) == nil, 'no car: nothing, as stock')
scale = 0.5
ui_apps_minimap_vehicles = { drawPlayer = stock }
T.check(V.hook() and ui_apps_minimap_vehicles.drawPlayer ~= stock and ui_apps_minimap_vehicles.drawPlayer(0.1, 0.2) == 0.25,
  'the module loaded anew: hooked again, once')
V.unhook()
T.check(ui_apps_minimap_vehicles.drawPlayer == stock, 'unhooked: the original back')
V.hook()
local ours = ui_apps_minimap_vehicles.drawPlayer
ui_apps_minimap_vehicles.drawPlayer = function(...) return ours(...) end
V.hook()
T.check(ui_apps_minimap_vehicles.drawPlayer(0.1, 0.2) == 0.25, "another mod's wrapper between: zoomed once")
ui_apps_minimap_vehicles.drawPlayer = function(...) return ours(...) end
V.unhook()
T.check(ui_apps_minimap_vehicles.drawPlayer(0.1, 0.2) == 0.5, 'unhooked under it: the stock scale')
V.zoom = 'normal'

-- ---- when to ask
local a = { t = 10, lat = 48, lon = 11, done = true }
T.check(V.due(nil, 48, 11, 0), 'the first time')
T.check(not V.due(a, 48, 11, 100), 'standing still: not again')
T.check(V.due(a, 48.003, 11, 100) and not V.due(a, 48.001, 11, 100), 'after a few hundred metres')
T.check(not V.due(a, 49, 11, 11), 'not twice in a moment')
T.check(V.due({ t = 10, lat = 48, lon = 11, done = true, partial = true }, 48, 11, 16)
  and not V.due({ t = 10, lat = 48, lon = 11, done = true, partial = true }, 48, 11, 13), 'part of it: again, not at once')
T.check(not V.due({ t = 10, lat = 48, lon = 11 }, 49, 11, 20) and V.due({ t = 10, lat = 48, lon = 11 }, 48, 11, 31), 'on its way, then lost')

-- ---- which names, and where
local function near(x, y) return math.abs(x - y) < 1e-6 end
T.check(near(V.readable(math.rad(150)), math.rad(-30)) and near(V.readable(math.rad(-100)), math.rad(80)), 'never upside down')
T.check(near(V.readable(math.rad(92), math.rad(89)), math.rad(92)), 'straight up: kept as it read')
T.check(V.meet({ 0, 0, 10, 0, 10, 10, 0, 10 }, { 5, 5, 15, 5, 15, 15, 5, 15 }), 'boxes meet')
T.check(not V.meet({ 0, 0, 10, 0, 10, 10, 0, 10 }, { 11, 0, 20, 0, 20, 10, 11, 10 }), 'boxes apart')
T.check(not V.meet({ 0, 0, 10, 0, 10, 10, 0, 10 }, { 18, 9, 27, 18, 18, 27, 9, 18 }), 'a turned one beside a corner')
-- the game's test of the visible part: the picture has buffers round it (left bl, top bt)
local function clampOf(mode, w, h, bl, bt)
  return function(pos, inset)
    local cx, cy, x, y, out = w / 2 + bl, h / 2 + bt, pos.x, pos.y, false
    if mode == 'circle' then
      local d, r = math.sqrt((x - cx) ^ 2 + (y - cy) ^ 2), w / 2 - inset
      if d > r then out = true; x, y = cx + (x - cx) / d * r, cy + (y - cy) / d * r end
    else
      local x1, y1 = math.max(bl + inset, math.min(bl + w - inset, x)), math.max(bt + inset, math.min(bt + h - inset, y))
      out = x1 ~= x or y1 ~= y
      x, y = x1, y1
    end
    pos:set(x, y, 0)
    return pos, out
  end
end
for _, m in ipairs({ { 'circle', 300, 300, 50, 50 }, { 'circle', 300, 300, 50, 0 }, { 'rect', 400, 200, 50, 50 }, { 'rect', 400, 200, 0, 20 } }) do
  local v = V.area(clampOf(unpack(m)), {})
  T.check(math.abs(v.cx - m[2] / 2 - m[4]) < 0.1 and math.abs(v.cy - m[3] / 2 - m[5]) < 0.1 and math.abs(v.w - m[2]) < 0.1
    and math.abs(v.h - m[3]) < 0.1, m[1] .. ': its middle and size without the buffers: ' .. v.cx .. ', ' .. v.cy .. ', ' .. v.w .. ', ' .. v.h)
end
local view, clamp
local function setView(...) clamp = clampOf(...); view = V.area(clamp, { clamp = clamp }); view.edge = 12 * view.scale end
setView('circle', 400, 400, 50, 50)
local function size(p) p.w, p.h = 8 * #p.t, 14 end
local function row(t, r, x, y, ang, was) return { t = t, r = r, sx = x + 50, sy = y + 50, ang = ang or 0, was = was } end
local function names(list) local o = {}; for _, n in ipairs(V.pick(list, view, size, {})) do o[#o + 1] = n.t end return table.concat(o, ',') end
T.check(names({ row('SMALL', 56, 200, 200), row('BIG', 50, 205, 204) }) == 'BIG', 'the bigger road first, none over another')
T.check(names({ row('OLD', 56, 200, 200, 0, true), row('NEW', 55, 205, 204) }) == 'OLD', 'the one already there stays')
T.check(names({ row('MAIN', 50, 200, 200), row('MAIN', 50, 200, 260), row('MAIN', 50, 200, 40) }) == 'MAIN', 'one name once nearby')
T.check(names({ row('CORNER', 50, 40, 40), row('SIDE', 50, 380, 200), row('OUT', 50, 420, 200) }) == '', 'none over the edge of the round minimap')
T.check(names({ row('SIDE', 50, 370, 200, math.rad(90)) }) == 'SIDE', 'along the edge')
local many = {}
for i = 0, 11 do many[#many + 1] = row('N' .. i, 56, 200 + 130 * math.cos(i * math.pi / 6), 200 + 130 * math.sin(i * math.pi / 6)) end
T.check(#V.pick(many, view, size, {}) == V.NAMES_MAX, 'a bounded number')
setView('rect', 400, 200, 50, 50)
T.check(names({ row('LOW', 50, 200, 195), row('HIGH', 50, 200, -5) }) == '' and names({ row('IN', 50, 40, 30) }) == 'IN', 'the rectangular one: its corners, not past its sides')

-- ---- the whole way: asked, answered, drawn
local put, fonts, sizes = {}, 0, 0
package.loaded['beamngEarth/maplabels3d'] = {
  itemCorner = function() return 1000, 500 end,
  streetFont = function() fonts = fonts + 1 end, endFont = function() fonts = fonts - 1 end,
  streetSize = function(t) sizes = sizes + 1 return 8 * #t, 14 end,
  streetTexts = function(l, x0, y0) for _, p in ipairs(l) do put[#put + 1] = { t = p.t, x = x0 + p.sx, y = y0 + p.sy, ang = p.ang } end end }
local setClampToBounds = clampOf('circle', 400, 400, 0, 0)
ui_apps_minimap_utils = { setClampToBounds = setClampToBounds, getWorldToMapTransform = function() return 1, 0, 0, -1, 200, 200 end }     -- (1 m a px, north up)
local anchor = { geodeticToEnu = function(_, lat, lon) return (lon - 11) * 111320 * math.cos(math.rad(48)), (lat - 48) * 111320, 0 end }
local st = { inOurLevel = true, anchor = anchor, player = { lat = 48, lon = 11 } }
local sent, answer = {}, nil
local core = {
  requestMapExtras = function(id, what, lat, lon, zoom, r) sent[#sent + 1] = { id = id, what = what, r = r } return true end,
  takeMapExtras = function(id) if answer and id == sent[#sent].id then local r = answer; answer = nil; return r end end }
V.draw(core, st, 1)
T.check(#sent == 1 and sent[1].what == 'streets' and #put == 0, 'asked')
V.draw(core, st, 1.1)
T.check(#sent == 1, 'once')
answer = { partial = true, rows = {} }
V.draw(core, st, 1.5)
V.draw(core, st, 7)
T.check(#sent == 2 and sent[2].id ~= sent[1].id, 'nothing there yet: again')
answer = { partial = false, rows = { { 'E PRATT ST', 48, 11, 52, 90 }, { 'S BOND ST', 48 + 60 / 111320, 11, 56, 0 }, { 'bad' }, 'x' } }
V.draw(core, st, 8)
T.check(#put == 2 and #sent == 2, 'both streets: ' .. #put)
T.check(put[1].t == 'E PRATT ST' and near(put[1].x, 1200) and near(put[1].y, 700) and math.abs(put[1].ang) < 1e-3, 'in its place, level')
T.check(put[2].t == 'S BOND ST' and math.abs(put[2].y - 640) < 1e-3 and math.abs(math.abs(put[2].ang) - math.pi / 2) < 1e-3, 'along its road')
put = {}
ui_apps_minimap_utils = { setClampToBounds = setClampToBounds, getWorldToMapTransform = function() return 0, 1, -1, 0, 200, 200 end }     -- (turned)
V.draw(core, st, 8.1)
T.check(near(put[1].x, 1200) and #put == 2 and math.abs(put[2].x - 1260) < 1e-3 and math.abs(put[2].y - 700) < 1e-3,
  'the transform as the compass reads it: x from xx, xy')
ui_apps_minimap_utils = { setClampToBounds = setClampToBounds, getWorldToMapTransform = function() return 1, 0, 0, -1, 200, 200 end }
put = {}
answer = { partial = true, rows = {} }
st.player = { lat = 48.004, lon = 11 }
V.draw(core, st, 10)
V.draw(core, st, 10.1)
T.check(#sent == 3 and #put == 4, 'a partial answer takes no names away')
st.player = { lat = 48.007, lon = 11 }
V.draw(core, st, 12.5)
answer = { partial = true, rows = { { 'A', 48.007, 11, 52, 90 }, { 'B', 48.008, 11, 52, 90 }, { 'C', 48.009, 11, 52, 90 } } }
V.draw(core, st, 12.6)
T.check(#sent == 4 and V.status().names == 3, 'one with more names is shown')
st.player = { lat = 50, lon = 11 }
V.draw(core, st, 14.6)
answer = { partial = true, rows = { { 'ELSEWHERE', 50, 11, 52, 90 } } }
V.draw(core, st, 14.7)
T.check(#sent == 5 and V.status().names == 1, 'after a teleport it does')
put = {}
V.names = false
V.draw(core, st, 14.8)
V.names = true
st.viewFrame = true
V.draw(core, st, 14.9)
st.viewFrame = nil
T.check(#put == 0, 'switched off, or under the 3D map: none')
local logs, log0 = 0, log
log = function() logs = logs + 1 end
do                                  -- the text is measured once, the tables are used again: hardly any garbage a frame
  -- (the map round the car's new place, 50 north)
  ui_apps_minimap_utils = { setClampToBounds = setClampToBounds,
    getWorldToMapTransform = function() return 1, 0, 0, -1, 200, 200 + 2 * 111320 end }
  put, sizes = {}, 0
  V.draw(core, st, 15.5)
  local n0 = sizes
  T.check(#put == 1 and n0 == 1, 'the name there: drawn, measured once')
  local real = package.loaded['beamngEarth/maplabels3d'].streetTexts
  package.loaded['beamngEarth/maplabels3d'].streetTexts = function() end
  -- (a zoom step between two choices: chosen again at once)
  local xf, picks, pick = ui_apps_minimap_utils.getWorldToMapTransform, 0, V.pick
  V.pick = function(...) picks = picks + 1 return pick(...) end
  V.draw(core, st, 15.5)
  T.check(picks == 0, 'the same zoom: not chosen again')
  ui_apps_minimap_utils.getWorldToMapTransform = function() return 0.7, 0, 0, -0.7, 200, 200 + 0.7 * 2 * 111320 end
  V.draw(core, st, 15.5)
  T.check(picks == 1, 'another zoom: chosen again')
  ui_apps_minimap_utils.getWorldToMapTransform = xf
  V.draw(core, st, 15.5)
  V.pick = pick
  collectgarbage(); collectgarbage('stop')
  local kb = collectgarbage('count')
  for i = 1, 200 do V.draw(core, st, 15.5 + i * 1e-5) end
  kb = (collectgarbage('count') - kb) / 200
  collectgarbage('restart')
  T.check(sizes == n0 and kb < 0.5, 'a frame between two choices: nothing measured, ' .. kb .. ' KB')
  package.loaded['beamngEarth/maplabels3d'].streetTexts = real
end
local utils0 = ui_apps_minimap_utils
ui_apps_minimap_utils = { getWorldToMapTransform = utils0.getWorldToMapTransform }
put = {}
V.draw(core, st, 15.6)
T.check(#put == 0 and not V.status().broken, "without the game's test of its edge: no names, no failure")
ui_apps_minimap_utils = utils0
package.loaded['beamngEarth/maplabels3d'].streetSize = function() error('no ImGui') end
V.FONT_PX = 14
V.draw(core, st, 15.7)
V.draw(core, st, 15.8)
log = log0
T.check(logs == 1 and V.status().broken, 'a failure: said once, no more names, and no error out')
T.check(fonts == 0, 'the font put back every time')
V.unhook()
T.check(not V.status().broken and V.status().names == 0, 'the next level begins afresh')
ui_apps_minimap_utils, ui_apps_minimap_vehicles = nil, nil
T.done('minimapview')
