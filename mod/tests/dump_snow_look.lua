-- luajit mod/tests/dump_snow_look.lua  (server/tests/test_terrainprefill.py: the snow layer's look winterlook.lua puts on
-- in winter, evaluated). "material<TAB>name", "field<TAB>field<TAB>value" per texture field.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local W = require('beamngEarth/winterlook')
print('material\t' .. W.MATERIAL)
for k, v in pairs(W.snowLook()) do
  if k:sub(-3) == 'Tex' then print('field\t' .. k .. '\t' .. v) end
end
