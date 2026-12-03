-- luajit mod/tests/test_map3d_idle.lua  (tq263: the 3D map closed, the default in every level and the menus, costs no
-- engine lookup a frame: holdShadows(false) only with a saved castShadows to restore, setPreview(false) once)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/stubs.lua')
package.path = (arg[0]:match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local previews = {}
package.loaded['beamngEarth/farfield'] = { setPreview = function(on) previews[#previews + 1] = on end }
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
T.done('test_map3d_idle')
