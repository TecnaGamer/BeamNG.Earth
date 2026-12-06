-- luajit mod/tests/test_map3d_idle.lua  (tq263: the 3D map closed, the default in every level and the menus, costs no
-- engine lookup a frame: holdShadows(false) only with a saved castShadows to restore, setPreview(false) once)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/stubs.lua')
package.path = (arg[0]:match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local previews = {}
local failNext = false
package.loaded['beamngEarth/farfield'] = { setPreview = function(on)
  previews[#previews + 1] = on
  if failNext then failNext = false; error('injected setPreview failure') end
end }
local m3 = require('beamngEarth/map3d')
local finds = 0
local sky = { fields = { castShadows = '1' } }
function sky:getField(k) return self.fields[k] end
function sky:setField(k, _, v) self.fields[k] = v end
scenetree = scenetree or {}
local realFind = scenetree.findObject
scenetree.findObject = function(name) if name == 'sunsky' then finds = finds + 1; return sky end return realFind and realFind(name) end

for _ = 1, 100 do m3.onUpdate(0.016) end
T.check(finds == 0, 'closed: no sunsky lookup a frame: ' .. finds)
T.check(#previews == 1 and previews[1] == false, 'closed: the preview turned off once (a reload may have left it on)')

-- the map held the shadows off and turned the preview on, then closed: both restored once, then nothing
local function setUp(fn, name, value)
  for i = 1, 80 do
    local n = debug.getupvalue(fn, i)
    if not n then break end
    if n == name then debug.setupvalue(fn, i, value) return true end
  end
  return false
end
sky.fields.castShadows = '0'
T.check(setUp(m3.onUpdate, 'shadowSaved', '1') and setUp(m3.onUpdate, 'previewSent', true), 'map was open (test setup)')
m3.onUpdate(0.016); m3.onUpdate(0.016); m3.onUpdate(0.016)
T.check(sky.fields.castShadows == '1' and finds == 1, 'closing restores the shadows once: ' .. finds)
T.check(#previews == 2 and previews[2] == false, 'closing turns the preview off once')
-- tq263 r263a: previewSent is cleared only after setPreview(false) succeeded: a failure is retried the next frame
failNext = true
T.check(setUp(m3.onUpdate, 'previewSent', true), 'map was open again (test setup)')
m3.onUpdate(0.016); m3.onUpdate(0.016); m3.onUpdate(0.016)
T.check(#previews == 4 and previews[3] == false and previews[4] == false,
  'a failed preview shutdown is retried once the next frame, then not again: ' .. #previews)

-- (round 17 sweep: shadowSaved is cleared only after the restore's setField; a failing restore (which aborts the closed
-- frame before the preview shutdown) is retried the next frame with the preview shutdown, then nothing more)
do
  sky.fields.castShadows = '0'
  local realSet = sky.setField
  sky.setField = function(self) self.setField = realSet; error('injected setField failure') end
  T.check(setUp(m3.onUpdate, 'shadowSaved', '1') and setUp(m3.onUpdate, 'previewSent', true), 'map open (test setup)')
  local n0, f0 = #previews, finds
  T.check(not pcall(m3.onUpdate, 0.016), 'the restore threw (test setup)')
  m3.onUpdate(0.016); m3.onUpdate(0.016); m3.onUpdate(0.016)
  T.check(sky.fields.castShadows == '1' and finds - f0 == 2, 'a failed shadow restore is retried once: ' .. (finds - f0))
  T.check(#previews == n0 + 1 and previews[#previews] == false, 'and the preview shutdown it held back runs once')
  sky.setField = realSet
end
T.done('test_map3d_idle')
