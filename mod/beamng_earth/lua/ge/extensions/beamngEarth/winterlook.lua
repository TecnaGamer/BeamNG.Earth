-- Winter's snow on the ground, the mod's part (winter plan W2; server BNE_WINTER, server/snowcover.py). The server
-- whitens the ground photos (the block's and the far tiles') and moves the samples under deep snow to the snow
-- terrain layer (surface.snow_layers); here, from hello.snow and the 'snow' message (seasonlook.setSnow):
--   - the snow layer (bngEarthGroundSnow) takes stock snow textures (Automation Test Track's t_snow / t_macro_snow,
--     read from the player's install, nothing copied) instead of the sand it borrows the rest of the year: its grain,
--     normals and roughness over the white photo; the engine takes them with the next block swap. The look needs
--     the server's word that its packed copies of those textures are there (M.dress);
--   - the 3D grass thins under a light cover (groundcover.setSnow): deep snow has none (its samples are the snow
--     layer's, where no GroundCover grows).
-- Off (no hello.snow) this module is never loaded. Nothing per frame: a state change is one call.
local M = {}

M.MATERIAL = 'bngEarthGroundSnow'
-- The stock snow's textures. The server reads this table too (server/terrainprefill.py lua_snow: their packed copies,
-- made while Winter is on): one 'field = path' a line.
M.SNOW_TEX = {
  baseColorDetailTex = '/levels/automation_test_track/art/terrains/t_snow_b.png',
  normalDetailTex = '/levels/automation_test_track/art/terrains/t_snow_nm.png',
  roughnessDetailTex = '/levels/automation_test_track/art/terrains/t_snow_r.png',
  aoDetailTex = '/levels/automation_test_track/art/terrains/t_snow_ao.png',
  baseColorMacroTex = '/levels/automation_test_track/art/terrains/t_macro_snow_b.png',
  normalMacroTex = '/levels/automation_test_track/art/terrains/t_macro_snow_nm.png',
  roughnessMacroTex = '/levels/automation_test_track/art/terrains/t_macro_snow_r.png',
  aoMacroTex = '/levels/automation_test_track/art/terrains/t_macro_snow_ao.png',
}
-- grass element factor by the snow's depth bin (D0..D6, snowcover.py): a dusting lets most blades show
M.GRASS = { [0] = 1.0, 0.6, 0.3, 0.12, 0.12, 0.12, 0.12 }

-- Pure: the snow layer's look (terrain.lua's look() fields; sizes in metres: 4 m grain as Automation Test Track's own,
-- a 32 m macro, both dividing the 128 m block step), or nil when the stock textures are not there (exists(path)).
function M.snowLook(exists)
  local l = { detailDistances = '0 0 50 80', macroDistances = '0 0 100 200', macroDistAtten = '0 1' }
  for k, v in pairs(M.SNOW_TEX) do
    if exists and not exists(v) then return nil end
    l[k], l[k .. 'Size'] = v, k:find('DetailTex$') and 4 or 32
  end
  -- (the colour is the photo's: the grain only, mean 0.42 so a hint darker; the normals and roughness carry the look)
  l.baseColorDetailStrength, l.baseColorMacroStrength = '0.15 0.05', '0.1 0.05'
  l.normalDetailStrength, l.roughnessDetailStrength, l.aoDetailStrength = '1 0.3', '1 0.4', '0.6 0.2'
  l.normalMacroStrength, l.roughnessMacroStrength = '0.5 0.3', '0 0.8'
  return l
end

-- Pure: the grass factor for a snow state {mode, cover 0..8, depth 0..6} (nil or no cover: 1).
function M.grassFactor(s)
  if type(s) ~= 'table' then return 1 end
  local c, d = tonumber(s.cover) or 0, tonumber(s.depth) or 0
  if c <= 0 then return 1 end
  d = math.max(0, math.min(6, math.floor(d + 0.5)))
  return M.GRASS[d] or 1
end

M.state = nil           -- the server's last snow state (hello.snow / 'snow')
M.looked = false        -- the snow layer wears the stock snow textures

-- Pure: a state with snow on the ground (cover over 0 eighths). A place with none ('real' at cover 0: the server's
-- 'snow' message when its table goes, or a first table without snow) is no snow, whatever the last place had.
function M.snowy(s)
  return type(s) == 'table' and (tonumber(s.cover) or 0) > 0
end

-- The stock snow on the snow layer while there is snow and the server says that the packed copies are verified on disk
-- (terrain.snowReady), else the layer's own look: without them the game packs the four itself on its main thread when a
-- block binds them (8.5 to 12.5 s of standstill, 11 runs, 2026-12). Asked at a snow state and, while there is snow,
-- before every block swap binds (terrain.beforeBind: one comparison).
function M.dress()
  local terrain = require('beamngEarth/terrain')
  local want = M.snowy(M.state) and terrain.snowReady
  if want == M.looked then return end
  local look = nil
  if want then
    look = M.snowLook(function(p) return FS and FS:fileExists(p) end)
    if not look then return end
  end
  M.looked = terrain.setLookOverride(M.MATERIAL, look) and want or false
end

-- The server's snow state (nil: winter off or gone; or no snow at the place: everything back). A snowy place's look
-- was kept through the next place's 'snow' at cover 0 (Stelvio, then Baltimore, 2026-11-28: its snow layer still in
-- the stock snow's grain and normals).
function M.set(s)
  M.state = type(s) == 'table' and s or nil
  if M.snowy(M.state) then
    M.dress()
    require('beamngEarth/terrain').beforeBind = M.dress
    require('beamngEarth/groundcover').setSnow(M.grassFactor(M.state))
  else
    M.restore()
  end
end

-- The level ended or winter went off: the snow layer's own look and the full grass again.
function M.restore()
  require('beamngEarth/terrain').beforeBind = nil
  if M.looked then
    pcall(function() require('beamngEarth/terrain').setLookOverride(M.MATERIAL, nil) end)
    M.looked = false
  end
  pcall(function() require('beamngEarth/groundcover').setSnow(1) end)
end

-- Another snow state live (dev / tests: the console or MCP, beamngEarth_winterlook is not an extension, so
-- require('beamngEarth/winterlook').request('heavy')): the server textures what is shown again with it and answers with
-- 'snow'. mode: a preset (dusting light heavy deep alpine spring), 'none' or 'real'; only while the server has winter on.
function M.request(mode)
  require('beamngEarth/net').send({ type = 'snow_mode', mode = tostring(mode) })
end

function M.status()
  return { state = M.state, looked = M.looked }
end

return M
