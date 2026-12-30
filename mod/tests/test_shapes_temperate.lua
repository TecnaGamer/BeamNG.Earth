-- luajit mod/tests/test_shapes_temperate.lua  (the young temperate trees and low bushes)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local trees = require('beamngEarth/trees')

-- each new shape is in its group once, can be picked at its own height, and is drawn there at its own size
local NEW = {
  deciduous = { 'tree_aspen_small_low',
    'tree_beech_bush_e',
    'tree_beech_bush_d',
    'tree_aspen_small_b',
    'tree_aspen_small_d',
    'tree_beech_small_b',
    'tree_beech_small_d',
    'tree_beech_forest_b' },
  conifer = { 'tree_douglasfir_small_d',
    'tree_douglasfir_small_c' },
  shrub = { 'tree_beech_bush_a',
    'tree_oak_bush_a',
    'generibush_small',
    'tree_aspen_bush_b',
    'tree_aspen_bush_c' },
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

-- young trees near their own size (the smallest were 8.3 m broadleaves and an 11.2 m fir)
for _, g in ipairs({ 'deciduous', 'conifer' }) do
  for h = 5, 12 do
    for i = 0, 19 do
      local _, sc = trees.pick(g, h, i / 20)
      T.check(sc > 0.79 and sc < 1.26, g .. ': a ' .. h .. ' m tree at ' .. sc)
    end
  end
end
T.done('test_shapes_temperate')
