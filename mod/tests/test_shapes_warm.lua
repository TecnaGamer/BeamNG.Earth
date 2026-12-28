-- luajit mod/tests/test_shapes_warm.lua  (the young tropical and Mediterranean trees)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local trees = require('beamngEarth/trees')

-- each new shape is in its group once, can be picked at its own height, and is drawn there at its own size
local NEW = {
  palm = { 'palm_tiny',
    'palm_bend_sml',
    'palm_bend' },
  tropical = { 'tro_bush_2_tiny',
    'tro_tree_2_tiny',
    'tro_bush_2_tiny_b',
    'tro_tree_2_tall_02' },
  mediterranean = { 'maritime_pine_bush',
    'scraggly_2',
    'scraggly' },
  poplar = { 's_poplar_large_03' },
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

for _, c in ipairs({ { 'palm', 2.5 }, { 'mediterranean', 5 }, { 'tropical', 27 } }) do
  local _, sc = trees.pick(c[1], c[2], 0.4)
  T.check(sc > 0.79 and sc < 1.26, c[1] .. ' at ' .. c[2] .. ' m')
end
T.done('test_shapes_warm')
