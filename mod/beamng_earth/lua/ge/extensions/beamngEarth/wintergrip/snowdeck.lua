-- Winter road details (wintergrip.lua): Earth's snowy road decks without the stock texture's streaks.
-- Earth (winterroad.lua) lays a packed snow layer (its deck materials' second layer) over the road skins' asphalt:
-- the stock snow road texture (m_snow_road), made for a one lane DecalRoad, with wheel streaks baked in. On Earth's
-- road meshes those streaks repeat across the road wherever the mesh's UVs put them, not along the lanes. Here that
-- layer's colour, normal and roughness maps become an even packed snow (ours, art/beamngEarth/wintergrip/deck_snow_*.png; the
-- normals the game's baked snow), and this add-on's ruts (decals.lua) run along the lanes on top.
-- Earth sets only the layer's opacity (the snow's cover) and remakes its materials with a level: the maps are checked
-- every few seconds and set again when Earth made them anew; off, the originals are put back.
local M = {}

M.LAYER = 1                                   -- (the second layer, 0 based)
M.MAPS = {
  baseColorMap = '/art/beamngEarth/wintergrip/deck_snow_b.png',
  normalMap = '/assets/materials/baked_props/snow/snow_n.dds',
  roughnessMap = '/art/beamngEarth/wintergrip/deck_snow_r.png',
}
M.ORDER = { 'baseColorMap', 'normalMap', 'roughnessMap' }

-- Pure: Earth's deck materials' names (per plow class, and the local road state's levels).
function M.names()
  local out = {}
  for c = 0, 4 do out[#out + 1] = string.format('bne_snow_deck_p%d', c) end
  for k = 1, 3 do out[#out + 1] = string.format('bne_rs_deck_k%d', k) end
  return out
end

local saved = {}       -- name -> { field = original value } (the maps before ours)
M.changed = 0

local function find(name)
  local st = rawget(_G, 'scenetree')
  return st and st.findObject and st.findObject(name) or nil
end

local function write(mat, values)
  for _, f in ipairs(M.ORDER) do
    if values[f] then pcall(function() mat:setField(f, M.LAYER, values[f]) end) end
  end
  pcall(function() mat:flush(); mat:reload() end)
  M.changed = M.changed + 1
end

-- Ours on every deck material there is (a material Earth made anew gets them again).
function M.apply()
  for _, name in ipairs(M.names()) do
    local mat = find(name)
    if mat then
      local ok, cur = pcall(function() return mat:getField('baseColorMap', M.LAYER) end)
      if ok and cur ~= M.MAPS.baseColorMap then
        local orig = {}
        for _, f in ipairs(M.ORDER) do
          local ok2, v = pcall(function() return mat:getField(f, M.LAYER) end)
          orig[f] = ok2 and v or nil
        end
        saved[name] = orig
        write(mat, M.MAPS)
      end
    end
  end
end

-- Earth's maps back (the materials still there).
function M.restore()
  for name, orig in pairs(saved) do
    local mat = find(name)
    if mat then
      local ok, cur = pcall(function() return mat:getField('baseColorMap', M.LAYER) end)
      if ok and cur == M.MAPS.baseColorMap then write(mat, orig) end
    end
  end
  saved = {}
end

-- The level went: nothing to restore.
function M.forget() saved = {} end

function M.active()
  return next(saved) ~= nil
end

return M
