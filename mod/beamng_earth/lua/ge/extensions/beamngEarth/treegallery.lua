-- Explicit offline-asset review helper; never runs automatically or replaces the streamed forest.
-- Console: require('beamngEarth/treegallery').spawn(getPlayerVehicle(0):getPosition() + vec3(0, 20, 0))
-- Remove: require('beamngEarth/treegallery').clear()
local M = {}
local made = {}
local path = '/levels/beamng_earth/art/shapes/beamngEarth/trees_europe/'
local species = { 'oak', 'maple', 'birch', 'beech', 'apple', 'pear', 'cherry', 'plum',
                  'oak_tall', 'maple_tall', 'birch_tall', 'beech_tall' }

function M.clear(noRebuild)
  local had = #made > 0
  for _, ob in ipairs(made) do if ob and ob.delete then ob:delete() end end
  made = {}
  if had and not noRebuild then be:reloadCollision() end
end

function M.spawn(origin)
  assert(origin, 'an explicit gallery origin is required')
  -- Verify the complete package before creating objects, so missing textures do not make an orange gallery.
  for _, file in ipairs({ 'main.materials.json', 'foliage.color.dds', 'foliage_opacity.data.dds',
                         'bark.color.dds', 'bark.normal.dds', 'bark.data.dds' }) do
    assert(FS:fileExists(path .. file), 'install/build the tree model package first: ' .. file)
  end
  for _, s in ipairs(species) do
    for _, v in ipairs({ 'a', 'b' }) do
      assert(FS:fileExists(path .. 'bne_tree_' .. s .. '_' .. v .. '_bark_v3.dae'), 'missing tree mesh: ' .. s .. v)
    end
  end
  for _, s in ipairs({ 'oak', 'maple', 'birch', 'beech' }) do
    for _, suffix in ipairs({ '.color.dds', '.normal.dds', '.data.dds' }) do
      assert(FS:fileExists(path .. s .. '_bark' .. suffix), 'missing bark map: ' .. s .. suffix)
    end
  end
  M.clear(true)
  loadJsonMaterialsFile(path .. 'main.materials.json')
  for i, s in ipairs(species) do
    for j, v in ipairs({ 'a', 'b' }) do
      local ob = createObject('TSStatic')
      ob:setField('shapeName', 0, path .. 'bne_tree_' .. s .. '_' .. v .. '_bark_v3.dae')
      ob:setField('collisionType', 0, 'Collision Mesh')
      ob:setField('decalType', 0, 'None')
      ob:setPosition(origin + vec3(((i - 1) % 4) * 26, math.floor((i - 1) / 4) * 48 + (j - 1) * 22, 0))
      ob:registerObject('bne_tree_gallery_' .. s .. '_' .. v)
      made[#made + 1] = ob
      if scenetree.MissionGroup then scenetree.MissionGroup:addObject(ob) end
    end
  end
  be:reloadCollision()
  return #made
end

return M
