-- Grass and low shrubs near the car (docs/ROADMAP.md v1.5; server --surface on). GroundCover renders on
-- the render-disabled physics block and honours its layer map (docs/research/2026-10-11-engine-probes.md
-- §4), so binding stock GroundCover definitions to the surface layers (server/surface.py: grassland /
-- forest floor -> bngEarthGroundGrass, shrubland -> bngEarthGroundDusty) puts grass where the land
-- cover says grass, nothing on asphalt, bare ground, rock, snow or mud. Golf greens, fairways,
-- rough and bunkers are their own terrain materials (server/surface.py) and are not listed here,
-- so the 3D grass stays off them.
--
-- No flicker at block moves (in-game and binary analysis 2026-10-11, docs/ARCHITECTURE.md "Ground
-- surfaces"): every import / move of the block makes the engine drop every GroundCover cell on it
-- (no way around that from Lua), and the cells come back under a per-frame generation budget.
-- core calls M.afterBlockChange() in the same tick as each block change: flushGroundCoverGrids()
-- lifts the budget for that frame, so all the cells are regenerated before the frame is drawn. That
-- needs CPU placement (useNewPlacementGpu 0): GPU-placed cells only draw one frame later (a blank
-- frame), and GPU placement reads a layer copy the hidden block never refreshes. The price is one
-- slower frame per block move, which grows with the element count (the shares below). With the
-- optional tools/gcpatch preload library (this exact game build) the engine keeps the grass across
-- block moves and that frame goes away; where the world really moves (teleport, rebase) core calls
-- M.rebuild(), which works with or without it.
--
-- The definitions are stock ones, read at runtime from official levels' own files (nothing is copied
-- into the mod; Polish Roads is not used, CREDITS.md): their materials are loaded first (a shape whose
-- material is missing when it is first drawn stays "no material"), then each GroundCover is recreated
-- with its plant types' layer pointed at ours and its element count scaled by `share`. Green Hirochi
-- Raceway grass with a little of West Coast USA's dry grass on grassland, West Coast scrub with sparse
-- green grass between on dusty ground. As the grass goes dormant the green blades thin and more
-- dry blades show on grassland. Console: beamngEarth_groundcover.setEnabled(bool), .status()

local M = {}

-- tools/gcpatch acts only while this file exists (its thread looks every 250 ms): created when our level starts,
-- removed when it ends, so other levels keep the stock engine (the user, 2026-10-20: the mod effectively off there).
M.PATCH_FLAG = '/temp/beamngearth_gcpatch_on'   -- lower case: the game's file system writes new names so
function M.enginePatch(on)
  local ok, err = pcall(function()
    if on then
      writeFile(M.PATCH_FLAG, '1')
    elseif FS and FS:fileExists(M.PATCH_FLAG) then
      FS:removeFile(M.PATCH_FLAG)
    end
  end)
  if not ok then log('W', 'beamngEarth', 'grass patch flag: ' .. tostring(err)) end
end

local HIROCHI, WCUSA = '/levels/hirochi_raceway/', '/levels/west_coast_usa/'
local JRI = '/levels/jungle_rock_island/'
M.SOURCES = {
  hirochi = { materials = HIROCHI .. 'art/shapes/groundcover/main.materials.json',
              items = HIROCHI .. 'main/MissionGroup/vegetation/terrain_grass/items.level.json' },
  wcusa = { materials = WCUSA .. 'art/groundcover/main.materials.json',
            items = WCUSA .. 'main/MissionGroup/vegetation/items.level.json' },
  hirochi_floor = { materials = HIROCHI .. 'art/shapes/groundcover/main.materials.json',
            items = HIROCHI .. 'main/MissionGroup/vegetation/terrain_forest_floor/items.level.json' },
  jri = { materials = JRI .. 'art/shapes/groundcover/main.materials.json',
            items = JRI .. 'main/MissionGroup/Level_objects/vegetation/items.level.json' },
}
-- stock GroundCover (source, src name) -> our layer, element share; `name` (default src) names our
-- object, for a stock definition used on two layers; `fields` override stock fields. The shares keep
-- the block-move rebuild near +15 ms (in-game at Serengeti grassland 2026-10-11: stock-ish shares
-- +30 ms; the dense near grass costs most, the long grass is kept close, radius 70 m instead of 120).
local LONG_NEAR = { radius = 70, dissolveRadius = 45 }
M.DEFS = {
  { source = 'hirochi', src = 'small_grass_close', layer = 'bngEarthGroundGrass', share = 0.25, dormant = 0.10 },
  { source = 'hirochi', src = 'long_grass_distant', layer = 'bngEarthGroundGrass', share = 0.17, dormant = 0.04, fields = LONG_NEAR },
  { source = 'wcusa', src = 'grass_dry_1', layer = 'bngEarthGroundGrass', share = 0.05, dormant = 0.18 },
  -- mown town yards: a little short grass, nothing long (server/surface.py LAWN)
  { source = 'hirochi', src = 'small_grass_close', name = 'small_grass_close_lawn', layer = 'bngEarthGroundLawn', share = 0.1 },
  { source = 'wcusa', src = 'shrubs_near', layer = 'bngEarthGroundDusty', share = 0.15 },
  -- sparse grass between the shrubs (user 2026-10-11: a hard line between grassland and shrubland)
  { source = 'hirochi', src = 'small_grass_close', name = 'small_grass_close_scrub', layer = 'bngEarthGroundDusty', share = 0.08 },
  { source = 'hirochi', src = 'long_grass_distant', name = 'long_grass_distant_scrub', layer = 'bngEarthGroundDusty', share = 0.05,
    fields = LONG_NEAR },
  -- (2026-11-16, server/surface.py FOREST / DRYGRASS: tree cover had the grass layer and its full carpet) forest floor:
  -- sparse short grass between the trunks; arid grassland: mostly West Coast USA's dry grass. Crop soil and sand: none.
  { source = 'hirochi', src = 'small_grass_close', name = 'small_grass_close_forest', layer = 'bngEarthGroundForest', share = 0.08 },
  { source = 'wcusa', src = 'grass_dry_1', name = 'grass_dry_1_dry', layer = 'bngEarthGroundDryGrass', share = 0.2 },
  { source = 'hirochi', src = 'small_grass_close', name = 'small_grass_close_dry', layer = 'bngEarthGroundDryGrass', share = 0.06 },
  -- New Zealand's bush floor (server/surface.py BUSH): thick undergrowth and no grass under the trees: Jungle Rock
  -- Island's undergrowth, shrubs and frond plants, Hirochi's ferns; ~63k elements (twice that cost frames)
  { source = 'jri', src = 'forest_plants', layer = 'bngEarthGroundBush', share = 0.04 },
  { source = 'jri', src = 'Forest_bushes', layer = 'bngEarthGroundBush', share = 0.06 },
  { source = 'jri', src = 'Forest_bushes2', layer = 'bngEarthGroundBush', share = 0.12 },
  { source = 'hirochi_floor', src = 'fern1', layer = 'bngEarthGroundBush', share = 0.08 },
}
-- The bush floor's layer: its definitions are read only once a block lists it (New Zealand's tree cover alone), and one
-- that cannot be made leaves the rest of the ground cover as it is.
M.BUSH = 'bngEarthGroundBush'
M.PREFIX = 'bngEarthGC_'
-- set on every object after the stock fields (see the header)
M.PLACEMENT = { { 'useNewPlacement', '1' }, { 'useNewPlacementGpu', '0' } }
M.enabled = true
-- element count factor on top of the shares (the settings page: low / normal / high); the block-move
-- rebuild frame grows with it where tools/gcpatch is not loaded
M.DENSITY = { low = 0.5, normal = 1.0, high = 2.0 }
M.density = 1.0
-- draw distance factor (the settings page's grassDistance, 2026-10-28): every definition's radius and dissolveRadius
-- times it, its element count times its square (the same density on the larger disc: the rebuild frame grows with it)
M.DISTANCE = { near = 0.7, normal = 1.0, far = 1.5 }
M.distance = 1.0
-- element count factor under snow (winterlook.lua: winter's snow depth; 1 without): the grass thins under a light cover
-- (deep snow moves the block's samples to the snow layer, where none grows anyway)
M.snow = 1.0
local dormancy = 0
M.RADIUS_FIELDS = { radius = true, dissolveRadius = true }

local created = {}        -- object names we made
local layered = false     -- a block with surface layers was loaded this level (objects can exist)
local defsCache = {}      -- source -> stock definitions by name (read once per level)
local loadedMaterials = {} -- materials file -> true
local lastError = nil
local bushSeen = false     -- the block last loaded lists the bush layer
local bushMade = false     -- the bush definitions made (or tried) for the objects there are
local unreadable = {}      -- source -> why, a bush definition's file that could not be read (tried once a level)

local SKIP = { name = true, class = true, persistentId = true, __parent = true, position = true, Types = true,
  internalName = true, canSave = true }

local function fieldValue(v)
  if type(v) == 'table' then
    local parts = {}
    for i, x in ipairs(v) do parts[i] = tostring(x) end
    return table.concat(parts, ' ')
  end
  if type(v) == 'boolean' then return v and '1' or '0' end
  return tostring(v)
end

-- The stock definitions of one source by name, from its items file (one JSON object per line).
local function readDefs(source)
  local file = M.SOURCES[source].items
  local text = readFile and readFile(file)
  if type(text) ~= 'string' then return nil, 'cannot read ' .. file end
  local want = {}
  for _, d in ipairs(M.DEFS) do if d.source == source then want[d.src] = true end end
  local out = {}
  for line in text:gmatch('[^\r\n]+') do
    if line:find('"GroundCover"', 1, true) then
      local ok, d = pcall(jsonDecode, line)
      if ok and type(d) == 'table' and want[d.name] then out[d.name] = d end
    end
  end
  return out
end

-- Pure: the setField calls (name, index, value) that recreate a stock definition on `layer`, its
-- element count scaled by `share`, its radii by `dist` (default 1).
function M.fieldsFor(def, layer, share, dist)
  local calls = {}
  dist = dist or 1
  for k, v in pairs(def) do
    if not SKIP[k] and v ~= jsonNull then
      if k == 'maxElements' then v = math.max(1, math.floor((tonumber(v) or 0) * share + 0.5)) end
      if M.RADIUS_FIELDS[k] and dist ~= 1 and tonumber(v) then v = tonumber(v) * dist end
      calls[#calls + 1] = { k, 0, fieldValue(v) }
    end
  end
  if type(def.Types) == 'table' then
    for i, t in ipairs(def.Types) do
      for k, v in pairs(t) do
        if v ~= nil and v ~= jsonNull then
          if k == 'layer' then v = (v ~= '' and layer or '') end
          calls[#calls + 1] = { k, i - 1, fieldValue(v) }
        end
      end
    end
  end
  table.sort(calls, function(a, b) if a[1] ~= b[1] then return a[1] < b[1] end return a[2] < b[2] end)
  return calls
end

local function removeAll()
  for _, name in ipairs(created) do
    local o = scenetree.findObject(name)
    if o then pcall(function() o:delete() end) end
  end
  created = {}
  bushMade = false
end

-- One of M.DEFS as an object (its source's materials loaded and definitions read first). Raises when they cannot be.
local function make(d)
  local defs = defsCache
  if not defs[d.source] then
    local file = M.SOURCES[d.source].materials       -- (two sources may share a materials file)
    if not loadedMaterials[file] then
      loadJsonMaterialsFile(file)
      loadedMaterials[file] = true
    end
    local e
    defs[d.source], e = readDefs(d.source)
    if not defs[d.source] then error(e) end
  end
  local def = defs[d.source][d.src]
  if not def then
    log('W', 'beamngEarth', 'ground cover: no ' .. d.src .. ' in ' .. d.source)
    return
  end
  local name = M.PREFIX .. (d.name or d.src)
  -- one left by an earlier module instance (a GE Lua reload keeps the level's objects) may
  -- have older fields, e.g. GPU placement: made again from the current definition
  local old = scenetree.findObject(name)
  if old then old:delete() end
  local gc = createObject('GroundCover')
  local dist = M.distance
  local share = d.dormant and d.share + (d.dormant - d.share) * dormancy or d.share
  for _, c in ipairs(M.fieldsFor(def, d.layer, share * M.density * M.snow * dist * dist, dist)) do
    gc:setField(c[1], c[2], c[3])
  end
  for k, v in pairs(d.fields or {}) do
    gc:setField(k, 0, tostring(M.RADIUS_FIELDS[k] and tonumber(v) and tonumber(v) * dist or v))
  end
  for _, f in ipairs(M.PLACEMENT) do gc:setField(f[1], 0, f[2]) end
  gc.canSave = false
  gc:registerObject(name)
  scenetree.MissionGroup:addObject(gc)
  pcall(function() gc:postApply() end) -- the first layered GroundCover once showed nothing until this
  created[#created + 1] = name
end

local function warn(err)
  lastError = tostring(err)
  log('W', 'beamngEarth', 'ground cover: ' .. lastError)
end

-- A block without layers (server --surface off) was loaded: it has no bush layer, so the rebuild after a teleport or
-- rebase leaves the bush floor out (Codex r1 P2 on #1574)
function M.leaveLayers() bushSeen = false end
-- The bush state as it is now / put back: loadBlock sets it before the import and restores it if the import fails (the
-- block in use stays, so does its floor; Codex r2 P2-1 on #1574)
function M.layerState() return bushSeen end
function M.restoreLayers(v) bushSeen = v and true or false end

-- Create the GroundCovers (once per level; the surface layers exist), the bush floor's when a block first lists its
-- layer. materials (optional): the block's layers { { name, groundmodel }, ... }. Returns true if there are any.
function M.ensure(materials)
  layered = true
  if materials then bushSeen = false end      -- (the block now loaded decides: a teleport off the bush leaves its floor out)
  for _, m in ipairs(materials or {}) do
    if m[1] == M.BUSH then bushSeen = true end
  end
  if not M.enabled then return #created > 0 end
  if not scenetree.MissionGroup then return #created > 0 end
  if #created == 0 then
    local ok, err = pcall(function()
      for _, d in ipairs(M.DEFS) do
        if d.layer ~= M.BUSH then make(d) end
      end
    end)
    if not ok then
      warn(err)
      removeAll()
      return false
    end
  end
  if bushSeen and not bushMade and #created > 0 then
    bushMade = true
    for _, d in ipairs(M.DEFS) do
      if d.layer == M.BUSH and not unreadable[d.source] then
        local ok, err = pcall(make, d)
        if not ok then
          unreadable[d.source] = err
          warn(err)
        end
      end
    end
  end
  return #created > 0
end

-- The physics block was just imported or moved (core, same tick): regenerate all the grass before
-- this frame is drawn. Returns true if it asked for that.
function M.afterBlockChange()
  if #created == 0 or not flushGroundCoverGrids then return false end
  flushGroundCoverGrids()
  return true
end

-- On / off (the settings page): off removes the objects; on makes them at once when the block has
-- surface layers (else with the next layered import).
function M.setEnabled(on)
  M.enabled = on and true or false
  if not M.enabled then
    removeAll()
  elseif layered and #created == 0 and M.ensure() then
    M.afterBlockChange()
  end
  return M.enabled
end

-- Density (the settings page): 'low' / 'normal' / 'high' or a factor; existing objects are made
-- again with it.
function M.setDensity(v)
  local f = M.DENSITY[v] or tonumber(v)
  if not f or f <= 0 then return false end
  if f == M.density then return true end
  M.density = f
  if #created > 0 then M.rebuild() end
  return true
end

-- Draw distance (the settings page): 'near' / 'normal' / 'far' or a factor; existing objects are made again with it.
function M.setDistance(v)
  local f = M.DISTANCE[v] or tonumber(v)
  if not f or f <= 0 then return false end
  if f == M.distance then return true end
  M.distance = f
  if #created > 0 then M.rebuild() end
  return true
end

-- Four steps so a small change of latitude on a rebase need not rebuild the grass.
function M.setDormancy(amount)
  local step = math.floor(amount * 4 + 0.5) / 4
  if dormancy == step then return end
  dormancy = step
  if #created > 0 then M.rebuild() end
end

-- Under snow (winterlook.lua): the element counts times f (0..1; 1 = none); existing objects are made again with it.
function M.setSnow(f)
  f = tonumber(f)
  if not f or f < 0 then return false end
  f = math.min(f, 1)
  if f == M.snow then return true end
  M.snow = f
  if #created > 0 then M.rebuild() end
  return true
end

-- The level ended (its objects are gone with it, the stock materials loaded for it too: a level started again in
-- the same game session found no m_grass_* / wca_groundcover and drew no grass, 2026-10-19).
function M.reset()
  dormancy = 0
  created = {}
  defsCache = {}
  loadedMaterials = {}
  layered = false
  bushSeen, bushMade, unreadable = false, false, {}
end

-- A teleport or a floating-origin rebase moved the world under the grass: make the objects again
-- (their cells then start from nothing whatever the engine kept) and generate them this frame.
function M.rebuild()
  if #created == 0 then return false end
  removeAll()
  M.ensure()
  return M.afterBlockChange()
end

function M.status()
  return { enabled = M.enabled, density = M.density, distance = M.distance, snow = M.snow, objects = #created, materialsLoaded = next(loadedMaterials) ~= nil, error = lastError }
end

return M
