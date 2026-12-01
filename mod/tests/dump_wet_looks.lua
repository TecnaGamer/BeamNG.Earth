-- luajit mod/tests/dump_wet_looks.lua MATERIALS.lua  (server/tests/test_terrainprefill.py: the texture fields terrain.lua's
-- applyWet really puts on each paved layer, at each ground photo size and wet step). MATERIALS.lua returns
-- { { name = ..., fields = { field = value, ... } }, ... } (the level's materials and the paved fallback looks over them).
-- One "px<TAB>step<TAB>name<TAB>field<TAB>value" line per texture field.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local terrain = require('beamngEarth/terrain')
local mats = dofile(arg[1])
local rows = {}
for _, px in ipairs({ 1024, 2048, 4096 }) do
  for step = 1, 2 do
    for i, m in ipairs(mats) do
      if terrain.isWetLayer(m.name) then
        terrain.onLevelChanged()
        for _, o in pairs(S.objects) do if o.name == m.name then o:delete() end end
        local o = S.newObject('TerrainMaterial')
        -- (the layer as the game has it at this photo size: its base slot's maps at that size, terrain.setPhotoSize)
        for k, v in pairs(m.fields) do o:setField(k, 0, k:find('BaseTex$') and terrain.baseMapFor(v, px) or v) end
        o:registerObject(m.name)
        terrain.BASE_TEX_SIZE = px
        terrain.setWetReady(nil)
        terrain.setWet(step)
        terrain.applyWet({ m.name })
        for k, v in pairs(o.fields) do
          if k:sub(-3) == 'Tex' then rows[#rows + 1] = string.format('%d\t%d\t%d\t%s\t%s', px, step, i, k, tostring(v)) end
        end
        o:delete()
      end
    end
  end
end
table.sort(rows)
for _, r in ipairs(rows) do print(r) end
