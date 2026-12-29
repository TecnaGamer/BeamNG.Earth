-- Load only the enabled material families. The authored maps live in the mod;
-- optional stock-derived ground detail lives in the player's private cache.
local M = {}
local SOURCE = '/levels/beamng_earth/art/shapes/beamngEarth/cliff_materials.src.json'
local ROOT = '/temp/beamngEarth/shapes/'
local GROUND = ROOT..'cliff_ground_v1/'
local DETAIL = {
  detailMap = 'detailBaseColorMapStrength', detailNormalMap = 'detailNormalMapStrength',
  ambientOcclusionDetailMap = 'detailAoMapStrength', roughnessDetailMap = 'detailRoughnessMapStrength',
}

local function enabled(name, flags)
  if name:find('roadcut_arid', 1, true) then return flags.natural or flags.roadCuts end
  if name:find('roadcut', 1, true) then return flags.roadCuts end
  return flags.natural
end

local function loadSession(selected)
  local path = ROOT..'cliff_session.materials.json'
  local encoded = jsonEncode(selected)
  FS:directoryCreate(ROOT, true)
  if readFile(path) ~= encoded then writeFile(path, encoded) end
  loadJsonMaterialsFile(path)
end

function M.configure(flags)
  if flags and flags.projected then
    local dir = '/levels/beamng_earth/art/shapes/beamngEarth/cliff/'
    local base, normal = dir..'natural_base.color.dds', dir..'natural_near.normal.dds'
    local fade = '/levels/beamng_earth/art/shapes/beamngEarth/dirt_fade_o.data.dds'
    -- Far triangles are the ground itself. Keep an opaque vertex-colour
    -- base even if the installed maps are missing after a preset change.
    local far = 'bne_sheer_ground'
    local ground = {name=far, mapTo=far, class='Material', version=1.5, translucent=false,
      activeLayers=1, Stages={{vertColor=true, baseColorFactor={1,1,1,1}, metallicFactor=0, roughnessFactor=1}}}
    if not (FS:fileExists(base) and FS:fileExists(normal) and FS:fileExists(fade)) then
      loadSession({[far]=ground})
      log('W', 'beamngEarth.cliffmaterials', 'Rock maps unavailable. Relaunch with High or above to install them.')
      return false
    end
    local name = 'bne_sheer_rock'
    -- As on the dirt roads, UV1 reads a shared opacity ramp. Keep depth
    -- writes so a face on the far side cannot bleed through a nearer wall.
    ground.activeLayers = 2
    ground.Stages[2] = {baseColorMap=base, baseColorFactor={1.6,1.6,1.6,1}, vertColor=true,
      opacityMap=fade, opacityMapUseUV=1, opacityFactor=1, metallicFactor=0, roughnessFactor=1, useAnisotropic=true}
    loadSession({[far]=ground,[name]={name=name, mapTo=name, class='Material', version=1.5,
      translucent=true, translucentZWrite=true, Stages={{
      opacityMap=fade, opacityMapUseUV=1, opacityFactor=1,
      baseColorMap=base, normalMap=normal, metallicFactor=0, roughnessFactor=0.94,
      useAnisotropic=true, vertColor=true, baseColorFactor={1,1,1,1}
    }}}})
    return true
  end
  if not flags or not (flags.natural or flags.roadCuts) then return end
  local text = readFile(SOURCE)
  local ok, materials = pcall(jsonDecode, text or '')
  if not ok or type(materials) ~= 'table' then
    log('E', 'beamngEarth.cliffmaterials', 'Cliff materials are unavailable; reinstall the mod with the cliff flags enabled.')
    return
  end
  local ground = true
  for _, file in ipairs({'sources.json', 'detail.data.dds', 'normal.dds', 'ao.data.dds', 'roughness.data.dds'}) do
    if not FS:fileExists(GROUND..file) then ground = false; break end
  end
  local selected = {}
  for name, material in pairs(materials) do
    if enabled(name, flags) then
      if not ground then
        for _, stage in ipairs(material.Stages or {}) do
          for map, strength in pairs(DETAIL) do
            if type(stage[map]) == 'string' and stage[map]:sub(1, #GROUND) == GROUND then
              stage[map], stage[strength] = '', 0
            end
          end
        end
      end
      selected[name] = material
    end
  end
  if not ground then
    log('W', 'beamngEarth.cliffmaterials', 'Private ground detail is unavailable; using authored cliff maps without that decoration.')
  end
  loadSession(selected)
end

return M
