-- Explicit isolated-profile replay of a recorded forest. Never run alongside the world extension.
local M = {}
local trees = require('beamngEarth/trees')
local base = vec3(4096,4096,0)
local rows, proxy, record, timer, samples, savedSettings
function M.start(variant)
  assert(not beamngEarth_core, 'Use an isolated profile without a running Earth world')
  assert(variant == 'stock' or variant == 'east', 'stock or east')
  if not savedSettings then
    savedSettings={}
    for _, key in ipairs({'fpsLimitEnabled','fpsLimitBackgroundEnabled','vsync'}) do
      savedSettings[key]=settings.getValue(key)
      settings.setValue(key,false)
    end
  end
  trees.clear()
  rows = rows or jsonReadFile('/tree-forest-replay.json')
  assert(rows and #rows > 0, 'Install replay fixture')
  local tiles = {}
  for _, r in ipairs(rows) do
    local x,y = base.x+r[1],base.y+r[2]
    local key = math.floor(x/256)..'_'..math.floor(y/256)
    tiles[key] = tiles[key] or {}
    table.insert(tiles[key], {0,x,y,r[3],r[6],1,r[4],r[5]})
  end
  for key, tile in pairs(tiles) do trees.onRows(990,key,tile,{variant == 'east' and 'east_deciduous' or 'deciduous'}) end
  if not proxy then
    local sink = {}
    function sink:onPreRender()
      if record then samples[#samples+1] = timer:stopAndReset() end
      trees.update(990,{x=base.x,y=base.y,speed=0},nil,4,true)
    end
    proxy = newExtensionProxy(nil,'easternForestBench')
    proxy:submitEventSinks({sink},{})
  end
  local p = base+vec3(0,-225,13)
  core_camera.setByName(0,'free')
  core_camera.globalCameraFunction('free','setPosition',p)
  core_camera.globalCameraFunction('free','setRotation',quatFromDir(base+vec3(0,80,14)-p,vec3(0,0,1)))
  core_camera.globalCameraFunction('free','setFOV',65)
  ui_visibility.set(false)
  M.variant = variant
  return {expected=#rows,status=trees.status()}
end
function M.status() return trees.status() end
function M.validate()
  local count,eastern=0,0
  local shapes={}
  for _,tile in pairs(trees.debugTiles()) do
    for _,shape in pairs(tile.madeShape) do
      count=count+1;shapes[shape]=true
      if shape:find('/trees_europe/',1,true) then eastern=eastern+1 end
    end
  end
  assert(count == #rows, 'Not all replay rows were made')
  assert(eastern == (M.variant == 'east' and count or 0), 'Wrong shape set; reject A/B')
  return {items=count,eastern=eastern,shapes=shapes}
end
function M.record()
  samples={};timer=hptimer();timer:stopAndReset();record=true
  return true
end
function M.finish(path)
  record=false
  local result={variant=M.variant,frame_ms=samples,status=trees.status()}
  jsonWriteFile(path,result,true)
  return {frames=#samples,status=result.status}
end
function M.stop()
  record=false
  if proxy then proxy:destroy();proxy=nil end
  trees.clear();be:reloadCollision()
  if savedSettings then
    for key,value in pairs(savedSettings) do settings.setValue(key,value) end
    savedSettings=nil
  end
  core_camera.setByName(0,'orbit');ui_visibility.set(true)
end
return M
