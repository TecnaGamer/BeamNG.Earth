-- The in-game check of Spain's buildings (beamngEarth_esselftest) without the game: its pure checks against stubs.
-- luajit mod/tests/test_esselftest.lua (server/tests/test_spain_check.py runs it).
local dir = (arg and arg[0] and arg[0]:match('^(.*)[/\\]')) or TEST_DIR or '.'
package.path = dir .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
log = nil
local M = require('beamngEarth/esselftest')
local fails = 0
local function check(ok, what)
  if not ok then fails = fails + 1; io.stderr:write('FAIL ' .. what .. '\n') end
end

-- materials: one missing from the scene, one texture not made
local files = { a = { bne_es_house_lime = { Stages = { { baseColorMap = '/t/lime.color.dds', normalMap = '/t/lime.normal.dds' } } },
                     bne_es_house_forja = { Stages = { { baseColorMap = '/t/forja.color.dds' } } } } }
local r = M.materialReport({ 'a', 'b' }, function(p) return files[p] end,
  function(n) return n ~= 'bne_es_house_forja' end, function(p) return p ~= '/t/lime.normal.dds' end)
check(r.materials == 2 and r.textures == 3, 'materials counted')
check(#r.missing == 2 and r.missing[1] == 'bne_es_house_forja' and r.missing[2] == 'b (unreadable)', 'missing named')
check(#r.noTexture == 1 and r.noTexture[1] == '/t/lime.normal.dds', 'texture missing named')

-- shapes: the material names inside the (binary) shapes
local shapes = { s1 = 'xx\0bne_es_house_lime\0yy bne_es_house_forja', s2 = 'bne_bld_facade', s3 = nil }
local sh = M.shapeReport({ 's1', 's2', 's3' }, function(p) return shapes[p] end)
check(sh.shapes == 3 and sh.read == 2 and sh.spanish == 1, 'shapes read: ' .. sh.read .. ' ' .. sh.spanish)
check(sh.names.bne_es_house_lime == 1 and sh.names.bne_es_house_forja == 1, 'names counted')
local erroring = M.shapeReport({ 's1' }, function() error('locked') end)
check(erroring.read == 0, 'an unreadable shape is skipped')

-- frame times
local f = M.frameStats({ 0.016, 0.016, 0.017, 0.050 })
check(f.frames == 4 and math.abs(f.fps - 4 / 0.099) < 1e-6 and math.abs(f.worst - 50) < 1e-9, 'frame stats')
check(M.frameStats({}).frames == 0, 'no frames')

-- the log
local lines = M.logProblems('ok line\nMaterial bne_es_house_lime not found\nbne_es_house_toldo loaded\n'
  .. 'W earthd.buildings es-houses: casco: ValueError drawn plain\nsomething else failed\n')
check(#lines == 2, 'log problems: ' .. #lines)

-- the verdict
local good = { materials = r and { missing = {}, noTexture = {} }, shapes = { read = 5, spanish = 4 },
  status = { on = true, data = { ['es_styles.json'] = true, ['traditional_es.npz'] = 'not built' }, problems = {} } }
check(M.verdict('raval', good).pass, 'a good point passes')
local off = { materials = good.materials, shapes = { read = 5, spanish = 0 }, status = { on = false, data = {} } }
local v = M.verdict('raval', off)
check(not v.pass and #v.fails == 1 and v.fails[1]:find('BNE_ES_HOUSES off', 1, true), 'off: one reason, the setting')
local stock = { materials = good.materials, shapes = { read = 5, spanish = 0 }, status = good.status }
check(not M.verdict('raval', stock).pass, 'no Spanish mesh round the car fails')
check(M.verdict(nil, stock).pass, 'run() anywhere: the meshes are not required')
check(not M.verdict('raval', { materials = good.materials, statusError = 'timeout' }).pass, 'no answer fails')
local probs = { materials = good.materials, shapes = good.shapes,
  status = { on = true, data = {}, problems = { 'city nil, expected barcelona' } } }
check(#M.verdict('raval', probs).fails == 1, 'server problems listed')
local hurt = { materials = good.materials, shapes = good.shapes,
               status = { on = true, data = {}, failed_total = { ['casco: ValueError'] = 2, ['plan: KeyError'] = 1 } } }
local hv = M.verdict('raval', hurt)
check(not hv.pass and hv.fails[1]:find('^3 Spanish buildings failed') ~= nil, 'faults in the real tiles fail the point')
check(hv.fails[1]:find('casco: ValueError x2, plan: KeyError x1', 1, true) ~= nil, 'and are named')

-- the points: names unique, all in Spain's box
local seen = {}
for _, p in ipairs(M.POINTS) do
  local spain = (p[2] > 35 and p[2] < 44 and p[3] > -10 and p[3] < 5)          -- (the mainland, the Balearics,
    or (p[2] > 27.4 and p[2] < 29.6 and p[3] > -18.4 and p[3] < -13.2)         -- Ceuta, Melilla; the Canaries)
  check(not seen[p[1]] and spain, 'point ' .. p[1])
  seen[p[1]] = true
end

if fails > 0 then os.exit(1) end
print('test_esselftest: OK')
