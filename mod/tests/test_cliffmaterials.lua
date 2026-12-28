local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir..'/testlib.lua')
local selected, reads, loads, warnings = {}, 0, 0, 0
local ground = false
local root = '/temp/beamngEarth/shapes/cliff_ground_v1/'
FS = { fileExists=function() return ground end, directoryCreate=function() end }
readFile = function() reads=reads+1; return '{}' end
writeFile = function() end
log = function() warnings=warnings+1 end
loadJsonMaterialsFile = function() loads=loads+1 end
jsonEncode = function(value) selected=value; return '{}' end
jsonDecode = function()
  local result = {}
  for _, name in ipairs({'bne_cliff_strata', 'bne_cliff_roadcut', 'bne_cliff_roadcut_arid'}) do
    result[name] = {Stages={{normalMap='authored.normal.dds', detailMap=root..'detail.data.dds',
      detailBaseColorMapStrength=.2}}}
  end
  return result
end
local materials = require('beamngEarth/cliffmaterials')
materials.configure(nil)
materials.configure({natural=false,roadCuts=false})
T.check(reads==0 and loads==0, 'disabled categories do not prepare materials')
materials.configure({roadCuts=true})
T.check(not selected.bne_cliff_strata and selected.bne_cliff_roadcut and selected.bne_cliff_roadcut_arid,
  'road-cut opt-in selects road-cut and shared arid families')
local stage = selected.bne_cliff_roadcut_arid.Stages[1]
T.check(stage.detailMap=='' and stage.detailBaseColorMapStrength==0 and stage.normalMap=='authored.normal.dds',
  'missing private detail preserves authored maps without missing texture references')
ground = true
materials.configure({natural=true})
T.check(selected.bne_cliff_strata and not selected.bne_cliff_roadcut and selected.bne_cliff_roadcut_arid,
  'natural opt-in excludes limestone road cuts')
T.check(selected.bne_cliff_roadcut_arid.Stages[1].detailMap==root..'detail.data.dds', 'prepared private detail retained')
T.check(warnings==1 and loads==2, 'missing detail reports once for its configuration')
T.check(materials.configure({projected=true}) and selected.bne_sheer_rock and not selected.bne_cliff_strata,
  'projection prepares the streamed rock material')
local far = selected.bne_sheer_ground
T.check(far and not far.translucent and far.activeLayers==2 and far.Stages[1].vertColor,
  'far wall always has an opaque ground layer')
local wall = selected.bne_sheer_rock.Stages[1]
T.check(far.Stages[2].baseColorMap==wall.baseColorMap and far.Stages[2].opacityMap==wall.opacityMap
  and far.Stages[2].opacityMapUseUV==1 and far.Stages[2].vertColor and not far.Stages[2].normalMap,
  'far wall reuses the same colour and fade maps without the near normal map')
T.check(wall.vertColor and wall.normalMap:match('natural_near.normal.dds$') and wall.baseColorMap:match('natural_base.color.dds$'),
  'uses installed DDS pair and baked rock tint')
T.check(selected.bne_sheer_rock.translucent and selected.bne_sheer_rock.translucentZWrite
  and wall.opacityMapUseUV==1 and wall.opacityMap:match('dirt_fade_o%.data%.dds$'),
  'same depth-writing UV1 fade as dirt roads')
FS.fileExists = function(_, path) return not path:match('dirt_fade_o%.data%.dds$') end
T.check(not materials.configure({projected=true}) and loads==4, 'missing opacity map leaves terrain visible')
FS.fileExists = function() return false end
T.check(not materials.configure({projected=true}) and loads==5, 'missing DDS keeps the terrain fallback')
T.check(not selected.bne_sheer_rock and selected.bne_sheer_ground.activeLayers==1
  and selected.bne_sheer_ground.Stages[1].vertColor, 'opaque geometry still draws without textures')
T.done('test_cliffmaterials')
