-- Baked Vilnius I3S building facade & roof Materials (server facadebake.py; BNE_FACADE_I3S_DIR).
-- Modeled on dirsigns.lua: registers Materials before the tile's bld .cdae spawns so mapTo matches.
local M = {}

M.FIELDS = {
  { 'diffuseColor', '0.88 0.88 0.88 1' },
  { 'specular', '0.06 0.06 0.06 1' },
  { 'specularPower', '4' },
  { 'pixelSpecular', '1' },
  { 'useAnisotropic', '1' },
}
M.FALLBACK_COLOR = '0.78 0.76 0.72 1'
M.VILNIUS_TRIM_MATS = '/levels/beamng_earth/art/shapes/vilnius_lod2/main.materials.json'

local mats = {}
local loadedTrimMats = false
M.count = 0

local function ensureTrimMaterials()
  if loadedTrimMats then return end
  loadedTrimMats = true
  if FS and FS:fileExists(M.VILNIUS_TRIM_MATS) then
    pcall(loadJsonMaterialsFile, M.VILNIUS_TRIM_MATS)
  end
end

local function texOf(v)
  return type(v) == 'string' and v or (type(v) == 'table' and type(v.texture) == 'string' and v.texture or nil)
end

function M.valid(faces)
  if type(faces) ~= 'table' then return false end
  for k, v in pairs(faces) do
    if type(k) ~= 'string' or not texOf(v) then return false end
  end
  return true
end

local function make(name, texture)
  local ok = FS and FS:fileExists(texture)
  if not ok then log('W', 'beamngEarth', 'baked facade atlas missing: ' .. tostring(texture)) end
  local m = scenetree.findObject(name)
  if m then
    if ok then
      m:setField('colorMap', 0, texture)
      m:setField('diffuseColor', 0, M.FIELDS[1][2])
      pcall(function() m:flush() end)
      pcall(function() m:reload() end)
    end
    return
  end
  m = createObject('Material')
  m:setField('mapTo', 0, name)
  for _, f in ipairs(M.FIELDS) do m:setField(f[1], 0, f[2]) end
  if ok then m:setField('colorMap', 0, texture) else m:setField('diffuseColor', 0, M.FALLBACK_COLOR) end
  m.canSave = false
  m:registerObject(name)
  M.count = M.count + 1
end

function M.register(faces)
  ensureTrimMaterials()
  if not M.valid(faces) then return 0 end
  local n = 0
  for name, entry in pairs(faces) do
    local texture = texOf(entry)
    local got = mats[name]
    if not got then
      mats[name] = { texture = texture }
      make(name, texture)
      n = n + 1
    elseif got.texture ~= texture then
      got.texture = texture
      make(name, texture)
    end
  end
  return n
end

function M.reset()
  mats = {}
end

return M
