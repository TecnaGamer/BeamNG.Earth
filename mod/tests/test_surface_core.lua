-- luajit mod/tests/test_surface_core.lua
-- The bush floor's state through core.lua's loadBlock (a generation swap installs a block with it; swapcore_harness.lua):
-- a block without layers drops it once INSTALLED, a failed import keeps it (Codex r2 P2-1 on #1574).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local H = dofile(dir .. '/swapcore_harness.lua')(dir, T, S)
local gc = require('beamngEarth/groundcover')

-- the stock definitions' items files, as test_surface_layers.lua stubs them: the GroundCover objects really get made
_G.jsonNull = _G.jsonNull or setmetatable({}, { __tostring = function() return 'null' end })
do
  local lines, byLine = {}, {}
  for _, d in ipairs(gc.DEFS) do
    local line = '{"class":"GroundCover","name":"' .. d.src .. '"}'
    lines[#lines + 1] = line
    byLine[line] = { name = d.src, class = 'GroundCover', material = 'm_' .. d.src, maxElements = 1000,
      useNewPlacement = true, useNewPlacementGpu = true, Types = { { layer = 'Grass', billboardUVs = { 0, 0, 1, 1 } } } }
  end
  local realDecode = _G.jsonDecode
  _G.jsonDecode = function(line, ...) return byLine[line] or realDecode(line, ...) end
  local realRead = _G.readFile
  _G.readFile = function(p)
    for _, src in pairs(gc.SOURCES) do if p == src.items then return table.concat(lines, '\n') end end
    return realRead and realRead(p)
  end
  _G.loadJsonMaterialsFile = function() end
end

local function swap(gen, m)
  H.serverSend({ type = 'swap_begin', anchorId = 1, gen = gen })
  m.type, m.anchorId, m.swap = 'terrain_refresh', 1, gen
  H.serverSend(m)
  H.serverSend({ type = 'swap_end', anchorId = 1, gen = gen, skins = 0 })
end
local function answered(gen)
  local function f() for _, m in ipairs(H.received('swap_done')) do if m.gen == gen then return m end end end
  H.pumpUntil(function() return f() ~= nil end, 800)
  return f()
end
local function blockWith(name, mats)
  local m = H.block(name)
  if mats then
    m.layers, m.materials = {}, mats
    for i = 1, #mats do m.layers[i] = '/temp/beamngEarth/s1/' .. name .. '_m' .. i .. '.png' end
  end
  return m
end
local GRASS, BUSHM = { 'bngEarthGroundGrass', 'GRASS' }, { gc.BUSH, 'GRASS' }
local function objs() return gc.status().objects end

swap(1, blockWith('hm_1_0_0_bush', { GRASS, BUSHM }))
local d1 = answered(1)
T.check(d1 and d1.ok == true, 'the bush block installed')
T.check(gc.layerState() == true, 'its bush layer is noted')
gc.rebuild()
local withBush = objs()
T.check(withBush > 0, 'ground cover objects exist (' .. withBush .. ')')

-- a layerless block whose import fails (generation 2 really attempted: its answer is awaited): block and floor stay
local n0 = #H.loads
H.failing['/temp/beamngEarth/s1/hm_1_0_0_bad.png'] = true
swap(2, blockWith('hm_1_0_0_bad'))
local d2 = answered(2)
T.check(d2 and d2.ok == false, 'generation 2 failed its import')
T.check(#H.loads == n0, 'no terrain installed by it')
T.check(gc.layerState() == true, 'a failed layerless import keeps the bush state')
gc.rebuild()
T.check(objs() == withBush, 'and its objects (' .. objs() .. ' of ' .. withBush .. ')')

-- a grass-layer block whose import fails: ensure() had moved the state, restoreLayers puts it back
H.failing['/temp/beamngEarth/s1/hm_1_0_0_bad2.png'] = true
swap(3, blockWith('hm_1_0_0_bad2', { GRASS }))
local d3 = answered(3)
T.check(d3 and d3.ok == false, 'generation 3 failed its import')
T.check(gc.layerState() == true, 'a failed grass-layer import keeps the bush state')
gc.rebuild()
T.check(objs() == withBush, 'and its objects')

-- one that installs: the floor goes
swap(4, blockWith('hm_1_0_0_ok'))
local d4 = answered(4)
T.check(d4 and d4.ok == true, 'the layerless block installed')
T.check(gc.layerState() == false, 'a layerless block that is installed drops the bush state (core.lua loadBlock)')
gc.rebuild()
T.check(objs() < withBush, 'and the bush objects (' .. objs() .. ')')
T.done('test_surface_core')
