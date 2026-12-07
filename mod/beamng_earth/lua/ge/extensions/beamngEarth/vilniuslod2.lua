-- Static 500m-chunked Vilnius LoD2 building loader (vilnius_lod2/*.dae + main.materials.json).
-- Places chunks at the anchor's ENU coordinates of (ORIGIN_LAT, ORIGIN_LON, 0) with collisionType = 'None'.
local M = {}

M.ORIGIN_LAT = 54.687157
M.ORIGIN_LON = 25.279652
M.BASE_VFS = '/levels/beamng_earth/art/shapes/vilnius_lod2'

local loadedMats = false
local chunkIds = {}
local spawned = false
local lastAnchorKey = nil

local function getGroup(zoneName)
  local g = scenetree.findObject('BNE_VilniusLoD2')
  if not g then
    g = createObject('SimGroup')
    g.canSave = false
    g:registerObject('BNE_VilniusLoD2')
    if MissionGroup then MissionGroup:addObject(g) end
  end
  if not zoneName or zoneName == '' then return g end
  local zKey = 'BNE_VilniusLoD2_' .. tostring(zoneName):gsub('[^%w_]', '_')
  local zg = scenetree.findObject(zKey)
  if not zg then
    zg = createObject('SimGroup')
    zg.canSave = false
    zg:registerObject(zKey)
    g:addObject(zg)
  end
  return zg
end

local function loadMaterialsOnce()
  if loadedMats then return end
  loadedMats = true
  local matPath = M.BASE_VFS .. '/main.materials.json'
  if FS:fileExists(matPath) then
    local ok, err = pcall(loadJsonMaterialsFile, matPath)
    if not ok then
      log('W', 'beamngEarth', 'vilniuslod2: failed to load main.materials.json: ' .. tostring(err))
    end
  end
end

function M.ensureAnchor(anchorObj)
  if not anchorObj then return end
  if math.abs((anchorObj.lat or 0) - M.ORIGIN_LAT) > 0.15 or math.abs((anchorObj.lon or 0) - M.ORIGIN_LON) > 0.25 then
    return
  end

  local ox, oy, oz = anchorObj:geodeticToEnu(M.ORIGIN_LAT, M.ORIGIN_LON, 0)
  local aKey = string.format('%.6f_%.6f', anchorObj.lat or 0, anchorObj.lon or 0)
  if spawned and lastAnchorKey == aKey then return end

  if spawned then
    for _, id in ipairs(chunkIds) do
      local o = scenetree.findObjectById(id)
      if o then o:setPosition(vec3(ox, oy, oz)) end
    end
    lastAnchorKey = aKey
    return
  end

  loadMaterialsOnce()
  local manPath = M.BASE_VFS .. '/chunks_manifest.json'
  if not FS:fileExists(manPath) then return end
  local ok, man = pcall(jsonDecode, readFile(manPath) or '')
  if not ok or type(man) ~= 'table' or type(man.chunks) ~= 'table' then return end
  if man.stream_mode then
    spawned = true
    lastAnchorKey = aKey
    log('I', 'beamngEarth', 'vilniuslod2: stream_mode active — skipping static chunks (Tier-1 trim materials loaded)')
    return
  end
  for _, ch in ipairs(man.chunks) do
    local shapePath = M.BASE_VFS .. '/' .. tostring(ch.file)
    if FS:fileExists(shapePath) then
      local grp = getGroup(ch.zone)
      local o = createObject('TSStatic')
      o:setField('shapeName', 0, shapePath)
      o:setField('collisionType', 0, 'None')
      o:setField('decalType', 0, 'None')
      o:setField('dynamic', 0, 'true')
      o.canSave = false
      o:setPosition(vec3(ox, oy, oz))
      o:registerObject('')
      grp:addObject(o)
      chunkIds[#chunkIds + 1] = o:getID()
    end
  end
  spawned = true
  lastAnchorKey = aKey
  log('I', 'beamngEarth', string.format('vilniuslod2: spawned %d static chunks at (%.2f, %.2f, %.2f)', #chunkIds, ox, oy, oz))
end

function M.clear()
  for _, id in ipairs(chunkIds) do
    local o = scenetree.findObjectById(id)
    if o then pcall(function() o:delete() end) end
  end
  chunkIds = {}
  spawned = false
  lastAnchorKey = nil
end

return M
