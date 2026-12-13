-- luajit mod/tests/test_surface_core.lua
-- The bush floor's state through core.lua's loadBlock (a generation swap installs a block with it; swapcore_harness.lua):
-- a block without layers drops it once INSTALLED, a failed import keeps it (Codex r2 P2-1 on #1574).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local H = dofile(dir .. '/swapcore_harness.lua')(dir, T, S)
local gc = require('beamngEarth/groundcover')

local function swap(gen, m)
  H.serverSend({ type = 'swap_begin', anchorId = 1, gen = gen })
  m.type, m.anchorId, m.swap = 'terrain_refresh', 1, gen
  H.serverSend(m)
  H.serverSend({ type = 'swap_end', anchorId = 1, gen = gen, skins = 0 })
end
local function installed(gen)
  return H.pumpUntil(function() return H.st().swap ~= nil and H.st().swap.phase == 'settle' end, 60)
end
local function settle(gen)
  return H.pumpUntil(function() return H.st().swap == nil end, 600)
end

local layered = H.block('hm_1_0_0_bush')
layered.layers, layered.materials = { 'a.png' }, { { 'bngEarthGroundGrass', 'GRASS' }, { gc.BUSH, 'GRASS' } }
swap(1, layered)
T.check(installed(1), 'the bush block installed')
T.check(gc.layerState() == true, 'its bush layer is noted')
settle(1)

-- a layerless block whose import fails: the block in use stays, so does its bush floor
H.failing['/temp/beamngEarth/s1/hm_1_0_0_bad.png'] = true
swap(2, H.block('hm_1_0_0_bad'))
H.pumpUntil(function() return H.st().swap == nil end, 600)
T.check(not H.loads[#H.loads]:find('_bad', 1, true), 'the failing block was not installed')
T.check(gc.layerState() == true, 'a failed layerless import keeps the bush floor')

-- one that installs: the floor goes
swap(3, H.block('hm_1_0_0_ok'))
T.check(installed(3), 'the layerless block installed')
T.check(gc.layerState() == false, 'a layerless block that is installed drops the bush floor (core.lua loadBlock)')
T.done('test_surface_core')
