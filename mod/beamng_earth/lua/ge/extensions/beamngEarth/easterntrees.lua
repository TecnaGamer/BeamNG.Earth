-- Generated height inventory from tools/tree_assets/models.json; no shape/material loads on require.
local M = { catalog = {} }
local base = '/levels/beamng_earth/art/shapes/beamngEarth/trees_europe/'
local species = {}
species.oak = { { base .. 'bne_tree_oak_a_bark_v3', 16.991695478 }, { base .. 'bne_tree_oak_b_bark_v3', 17.145215945 }, { base .. 'bne_tree_oak_tall_a_bark_v3', 33.108134783 }, { base .. 'bne_tree_oak_tall_b_bark_v3', 32.950151839 } }
species.maple = { { base .. 'bne_tree_maple_a_bark_v3', 16.030716246 }, { base .. 'bne_tree_maple_b_bark_v3', 15.744489543 }, { base .. 'bne_tree_maple_tall_a_bark_v3', 29.823136203 }, { base .. 'bne_tree_maple_tall_b_bark_v3', 29.879350422 } }
species.beech = { { base .. 'bne_tree_beech_a_bark_v3', 19.966067113 }, { base .. 'bne_tree_beech_b_bark_v3', 20.205530321 }, { base .. 'bne_tree_beech_tall_a_bark_v3', 36.768048292 }, { base .. 'bne_tree_beech_tall_b_bark_v3', 36.145565042 } }
species.birch = { { base .. 'bne_tree_birch_a_bark_v3', 14.985523503 }, { base .. 'bne_tree_birch_b_bark_v3', 15.182007162 }, { base .. 'bne_tree_birch_tall_a_bark_v3', 27.845770552 }, { base .. 'bne_tree_birch_tall_b_bark_v3', 28.256695136 } }
for _, s in ipairs({'oak','beech','birch'}) do M.catalog['east_' .. s] = species[s] end
M.catalog.east_deciduous = {}
for _, s in ipairs({'oak','maple','beech','birch'}) do
  for _, v in ipairs(species[s]) do table.insert(M.catalog.east_deciduous, v) end
end
local ready = false
function M.ensure()
  if ready then return true end
  if not FS:fileExists(base .. 'main.materials.json') then return false end
  loadJsonMaterialsFile(base .. 'main.materials.json')
  ready = true
  return true
end
return M
