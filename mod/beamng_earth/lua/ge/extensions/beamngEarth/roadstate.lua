-- BeamNG.Earth: the local road state, phase L1 (~/bnge-tests/localweather/LOCAL_ROAD_STATE_DESIGN.md; the server's
-- roadstate.py, the Experimental "Local road state", BNE_ROAD_STATE=local): the road state per 256 m road geotile, never
-- the whole map at once (the user, 2026-11-28).
--   snow     the server builds each tile's skin with fixed LEVEL materials by the tile's own state (winterroad.lua
--            loadLevels makes them once a level, with their values: no material write afterwards); a tile whose state
--            changes is skinned again, at most 2 a second, rolling through the area
--   wet      each tile's road and sidewalk objects are darkened by their instance colour (instanceDiffuse on their
--            materials, set once: L0 probe M2), each tile easing toward its own wetness (the server's 'roadpatch': per
--            tile its 1/16 step; the wetter of it and the rain shown, wetlook.lua's own model), at most WRITES_PER_FRAME
--            object writes a frame, none while nothing changes; wetlook.lua then writes only the roughness of those
--            materials (the gloss of the car's own place), not their colour
-- Loaded with the first roadpatch (nothing of it exists with the switch off); core.lua calls update every frame while
-- it is loaded: a timer compare when nothing is due.
local M = {}

M.STEPS = 16              -- the server's ROADSTATE_WET_STEPS (the message says its own)
M.DARK = 0.42             -- instance RGB at full wetness: 1 - DARK (L0: 0.05 is black; wet sidewalks ~0.55-0.7)
M.PARTS = { 'road', 'walk' }   -- the skin parts darkened (banks are snow; puddles their own water)
M.WRITES_PER_FRAME = 4    -- object writes a frame while a change rolls (the design's cap; L0 M1: 36 in a frame fine)
M.FLAGS_PER_FRAME = 1     -- material flag writes (instanceDiffuse, flush, reload) a frame
M.CHECK_S = 1             -- the tiles' wetness eased this often
M.RESCAN_S = 30           -- materials loaded since (new tiles' sets) looked for this often
M.FLAG_CLASSES = { asphalt = true, concrete = true, marking = true, soil = true }   -- (wetlook.lua's skin classes)

local active = false
local steps = M.STEPS
local target = {}         -- gkey -> wetness 0..1 (the server's)
local shown = {}          -- gkey -> wetness 0..1 (eased)
local written = {}        -- gkey -> the step its objects have
local due, dueSet = {}, {}
local timer, rescan = 0, 0
local flagQ = nil         -- material names still to flag
local flagged = {}        -- name -> true (flagged, or not ours to flag)
M.writes, M.flagWrites, M.patches, M.field = 0, 0, 0, ''

local function wetlook() return package.loaded['beamngEarth/wetlook'] or require('beamngEarth/wetlook') end
local function roads() return package.loaded['beamngEarth/roads'] end

function M.isActive() return active end

-- Pure: a step's instance colour.
function M.colorOf(step)
  local v = 1 - M.DARK * math.max(0, math.min(M.STEPS, tonumber(step) or 0)) / M.STEPS
  return string.format('%.3f %.3f %.3f 1', v, v, v)
end

-- Pure: the step (0..STEPS) of a wetness.
function M.stepOf(w)
  return math.max(0, math.min(M.STEPS, math.floor((tonumber(w) or 0) * M.STEPS + 0.5)))
end

-- Pure: does a material need instanceDiffuse for the darkening (the level materials, wetlook's skin classes)?
function M.needsFlag(name)
  name = tostring(name or '')
  if name:find('^bne_rs_') then return true end
  return M.FLAG_CLASSES[wetlook().classOf(name) or ''] == true
end

local function queueFlags()
  local list = (scenetree and scenetree.findClassObjects and scenetree.findClassObjects('Material')) or {}
  local q = flagQ or {}
  for _, nm in ipairs(list) do
    if not flagged[nm] then
      flagged[nm] = true
      if M.needsFlag(nm) then q[#q + 1] = nm end
    end
  end
  flagQ = #q > 0 and q or nil
end

local function flagOne(name)
  local m = scenetree.findObject(name)
  if not m then return end
  if tostring(m:getField('instanceDiffuse', 0)) == '1' then return end
  m:setField('instanceDiffuse', 0, '1')
  m:flush()
  m:reload()
  M.flagWrites = M.flagWrites + 1
end

local function paint(id, step)
  local o = scenetree.findObjectById(id)
  if not o then return false end
  o.useInstanceRenderData = true
  o:setField('instanceColor', 0, M.colorOf(step))
  if o.updateInstanceRenderData then o:updateInstanceRenderData() end
  M.writes = M.writes + 1
  return true
end

-- The server's patch: per tile key its wetness step. The first turns the module on: the level materials made, the
-- skins' new parts darkened as they come, wetlook.lua's colour writes left to the tiles, the material flags queued.
function M.onPatch(msg)
  if type(msg) ~= 'table' or type(msg.tiles) ~= 'table' then return false end
  steps = math.max(1, tonumber(msg.steps) or M.STEPS)
  M.field = tostring(msg.field or '')
  M.patches = M.patches + 1
  local seen = {}
  for k, v in pairs(msg.tiles) do
    k = tostring(k)
    target[k] = math.max(0, math.min(1, (tonumber(v) or 0) / steps))
    seen[k] = true
  end
  for k in pairs(target) do if not seen[k] then target[k], shown[k] = nil, nil end end
  if not active then
    active = true
    local wr = require('beamngEarth/winterroad')
    wr.localMode = true
    pcall(wr.loadLevels)
    wetlook().instanceClasses = M.FLAG_CLASSES
    local r = roads()
    if r then r.onSkinPart = M.onSkinPart end
    queueFlags()
    timer = M.CHECK_S
  end
  return true
end

-- roads.lua: a skin's part made (t its tile): darkened at once to its tile's step (a new part never shows dry).
function M.onSkinPart(t, what, id)
  if not active or not t or not t.gkey or (what ~= 'road' and what ~= 'walk') then return end
  local s = written[tostring(t.gkey)]
  if s and s > 0 then pcall(paint, id, s) end
end

-- A teleport: the tiles' wetness is the destination's at once (the next patch), not eased from the origin's.
function M.onTeleport()
  shown = {}
  timer = M.CHECK_S
end

local function check(dt)
  local wl = wetlook()
  local own = wl.wetness and wl.wetness() or 0      -- (the rain shown: the whole scene until the weather field, L3)
  for k, tw in pairs(target) do
    local want = math.max(tw, own)
    local w = shown[k]
    if w == nil then w = want else w = wl.roadStep(w, want, dt) end
    shown[k] = w
    local s = M.stepOf(w)
    if s ~= (written[k] or 0) and not dueSet[k] then
      dueSet[k] = true
      due[#due + 1] = k
    end
  end
end

-- Every frame while loaded (core.lua).
function M.update(dt)
  if not active then return false end
  dt = tonumber(dt) or 0
  timer, rescan = timer + dt, rescan + dt
  if timer >= M.CHECK_S then
    local d = timer
    timer = 0
    check(d)
  end
  if rescan >= M.RESCAN_S then
    rescan = 0
    queueFlags()
  end
  if flagQ then
    for _ = 1, M.FLAGS_PER_FRAME do
      local nm = table.remove(flagQ)
      if not nm then break end
      pcall(flagOne, nm)
    end
    if #flagQ == 0 then flagQ = nil end
  end
  if #due > 0 then
    local r = roads()
    local n = 0
    while n < M.WRITES_PER_FRAME and #due > 0 do
      local k = due[1]
      local s = M.stepOf(shown[k] or 0)
      local ids = r and r.skinObjects and r.skinObjects(k, M.PARTS) or {}
      -- (a tile's objects in one frame; one that would pass the cap waits for the next frame, unless it is the first)
      if n > 0 and n + #ids > M.WRITES_PER_FRAME then break end
      table.remove(due, 1)
      dueSet[k] = nil
      for _, id in ipairs(ids) do
        local ok, did = pcall(paint, id, s)
        if ok and did then n = n + 1 end
      end
      written[k] = s
    end
  end
  return true
end

-- The level goes: the next level's objects and materials are new.
function M.reset()
  target, shown, written, due, dueSet, flagged = {}, {}, {}, {}, {}, {}
  flagQ, timer, rescan = nil, 0, 0
  if active then
    local wl = package.loaded['beamngEarth/wetlook']
    if wl then wl.instanceClasses = nil end
    local wr = package.loaded['beamngEarth/winterroad']
    if wr then wr.localMode = false end
    local r = roads()
    if r and r.onSkinPart == M.onSkinPart then r.onSkinPart = nil end
  end
  active = false
end

function M.debugLine()
  local n, wet = 0, 0
  for k in pairs(target) do n = n + 1; if (written[k] or 0) > 0 then wet = wet + 1 end end
  return string.format('roadstate tiles=%d wet=%d due=%d writes=%d flags=%d/%s patches=%d field=%s', n, wet, #due,
    M.writes, M.flagWrites, flagQ and tostring(#flagQ) or '0', M.patches, M.field)
end

M._written = function() return written end      -- (tests)

return M
