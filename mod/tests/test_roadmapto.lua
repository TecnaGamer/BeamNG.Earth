-- luajit mod/tests/test_roadmapto.lua
-- roads.fixMapTo: a stock material whose mapTo is not its name (repair1_west_coast_usa, "unmapped_mat") never matched
-- the town sidewalk's patch mark (red NO MATERIAL, report 3 of 2026-11-28); its mapTo is set to its name, once.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local roads = require('beamngEarth/roads')
local function mat(mapTo)
  local m = { f = { mapTo = mapTo }, flushed = 0 }
  function m:getField(k) return self.f[k] end
  function m:setField(k, _, v) self.f[k] = v end
  function m:flush() self.flushed = self.flushed + 1 end
  function m:reload() end
  return m
end
local all = {}
for _, n in ipairs(roads.MAPTO_FIX) do all[n] = mat('unmapped_mat') end
T.check(all.repair1_west_coast_usa ~= nil, 'repair1 is in the fix list')
T.check(roads.fixMapTo(function(n) return all[n] end) == #roads.MAPTO_FIX, 'all fixed')
T.check(all.repair1_west_coast_usa.f.mapTo == 'repair1_west_coast_usa', 'mapTo is the name')
T.check(roads.fixMapTo(function(n) return all[n] end) == 0, 'second call changes nothing')
T.check(roads.fixMapTo(function() return nil end) == 0, 'missing material: nothing')
T.done('roadmapto')
