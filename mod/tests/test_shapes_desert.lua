-- luajit mod/tests/test_shapes_desert.lua  (the low desert plants, dying junipers and small stones)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local trees = require('beamngEarth/trees')

-- each new shape is in its group once, can be picked at its own height, and is drawn there at its own size
local NEW = {
  rock = { 'GC_rock_01_a_small_a',
    'GC_rock_boulder_01',
    'GC_rock_boulder_02' },
  juniper = { 'Juniper_bush_large_dry_01',
    'Juniper_bush_small_dry_03',
    'Juniper_bush_large_dry_02' },
  desert_shrub = { 's_gc_dead_bush_01',
    's_gc_white_flower_02',
    's_gc_dead_bush_02',
    's_gc_utah_grey_bush_02',
    's_gc_jv_dry_bush_02',
    's_gc_dry_grass_01',
    's_gc_white_flower_01',
    's_gc_dry_plant_03',
    's_gc_jv_dry_bush_04',
    's_gc_utah_grey_bush_04',
    's_gc_dry_grass_02',
    'grassclump_large',
    'Juniper_bush_small_02',
    'Juniper_bush_small_dry_02',
    'deserttree_bush_medium_dead' },
}
for g, names in pairs(NEW) do
  for _, name in ipairs(names) do
    local n, h, path = 0, nil, nil
    for _, v in ipairs(trees.CATALOG[g]) do
      if v[1]:match('([^/]+)$') == name then n, path, h = n + 1, v[1], v[2] end
    end
    T.check(n == 1, g .. ': ' .. name .. ' once')
    local seen, scale = false, nil
    for i = 0, 499 do
      local s, sc = trees.pick(g, h, i / 500)
      if s == path then seen, scale = true, sc end
    end
    T.check(seen and math.abs(scale - 1) < 1e-9, g .. ': ' .. name .. ' drawn at its own size')
  end
end

-- a stone or tuft under half a metre is not a big one shrunk
for _, c in ipairs({ { 'rock', 0.25 }, { 'desert_shrub', 0.5 } }) do
  local _, sc = trees.pick(c[1], c[2], 0.4)
  T.check(sc > 0.6 and sc < 1.7, c[1] .. ' at ' .. c[2] .. ' m')
end
T.done('test_shapes_desert')
