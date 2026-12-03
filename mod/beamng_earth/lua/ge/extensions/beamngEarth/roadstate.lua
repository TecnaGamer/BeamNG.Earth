-- BeamNG.Earth: the local road state, phase L1 (~/bnge-tests/localweather/LOCAL_ROAD_STATE_DESIGN.md; the server's
-- roadstate.py, the Experimental "Local road state", BNE_ROAD_STATE=local): the road state per 256 m road geotile, never
-- the whole map at once (the user, 2026-11-28).
--   snow     the server builds each tile's skin with fixed LEVEL materials by the tile's own state (winterroad.lua
--            loadLevels makes them once a level, with their values: no material write afterwards); a tile whose state
--            changes is skinned again, at most 2 a second, rolling through the area
--   wet      each tile's road and sidewalk objects are darkened by their instance colour (instanceDiffuse on their
--            materials, set once: L0 probe M2), each tile easing toward its own wetness (the server's 'roadpatch': per
--            tile its 1/16 step, gated by the Wet look setting), at most WRITES_PER_FRAME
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


local active = false
local steps = M.STEPS
local target = {}         -- gkey -> wetness 0..1 (the server's)
local shown = {}          -- gkey -> wetness 0..1 (eased)
local written = {}        -- gkey -> the step its objects have
local due, head, tail, pending = {}, 1, 0, {}  -- object ids in FIFO order, latest requested step per id
local timer, rescan = 0, 0
local originalFlags = {}  -- fields actually changed on this particular material instance
local flagQ = nil         -- material names still to flag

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
  return name:find('^bne_rs_') ~= nil and not name:find('^bne_rs_bank_')
end

-- Clone only materials referenced by local road/walk meshes. Content meshes,
-- including a garage made with bridge concrete, keep their original material.
function M.loadSkinMaterials(names)
  for _, name in ipairs(names) do
    local alias = 'bne_rs_local_' .. name
    if not scenetree.findObject(alias) then
      local source = scenetree.findObject(name)
      if source then
        local m = createObject('Material')
        m:assignFieldsFromObject(source)
        m:setFilename(source:getFilename())
        wetlook().copyDryFields(name, source, m)
        m:setField('name', 0, alias)
        m:setField('mapTo', 0, alias)
        m:setField('instanceDiffuse', 0, '1')
        m.canSave = false
        m:registerObject(alias)
      end
    end
  end
end

local function queueFlags()
  if flagQ then return end
  local list = (scenetree and scenetree.findClassObjects and scenetree.findClassObjects('Material')) or {}
  local q = {}
  for _, nm in ipairs(list) do
    if M.needsFlag(nm) then q[#q + 1] = nm end
  end
  flagQ = #q > 0 and q or nil
end

local function flagOne(name)
  local m = scenetree.findObject(name)
  if not m then originalFlags[name] = nil; return end
  local value = tostring(m:getField('instanceDiffuse', 0) or '')
  local id = m:getID()
  if not active then
    local original = originalFlags[name]
    originalFlags[name] = nil
    if not original or original.id ~= id or value ~= '1' then return end
    m:setField('instanceDiffuse', 0, original.value)
  else
    if value == '1' or value == 'true' then return end
    m:setField('instanceDiffuse', 0, '1')
    originalFlags[name] = { id = id, value = value }
  end
  m:flush()
  m:reload()
  if tostring(m:getField('instanceDiffuse', 0)) == '1' then M.flagWrites = M.flagWrites + 1 end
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

local function queue(id, step)
  if pending[id] == nil then tail = tail + 1; due[tail] = id end
  pending[id] = step
end

local function orderedKeys(values)
  local keys = {}
  for k in pairs(values) do keys[#keys + 1] = k end
  table.sort(keys)
  return keys
end

local function setStep(k, step)
  local r = roads()
  for _, id in ipairs(r and r.skinObjects(k, M.PARTS) or {}) do queue(id, step) end
  written[k] = step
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
  for _, k in ipairs(orderedKeys(target)) do
    if not seen[k] then
      if (written[k] or 0) > 0 then setStep(k, 0) end
      target[k], shown[k], written[k] = nil, nil, nil
    end
  end
  if not active then
    active = true
    local wr = require('beamngEarth/winterroad')
    wr.localMode = true
    pcall(wr.loadLevels)
    wetlook().setInstanceClasses(M.needsFlag)
    local r = roads()
    if r then r.onSkinPart = M.onSkinPart; r.refreshPartHook() end
    flagQ = nil
    queueFlags()
    timer = M.CHECK_S
  end
  return true
end

-- Queue newly created parts alongside ordinary changes. Only update spends the frame budget.
function M.onSkinPart(t, what, id)
  if not active or not t or not t.gkey or (what ~= 'road' and what ~= 'walk') then return end
  local s = written[tostring(t.gkey)]
  if s and s > 0 then queue(id, s) end
end

-- A teleport: the tiles' wetness is the destination's at once (the next patch), not eased from the origin's.
function M.onTeleport()
  shown = {}
  timer = M.CHECK_S
end

local function check(dt)
  local wl = wetlook()
  local weather = rawget(_G, 'beamngEarth_weather')
  local enabled = weather and weather.wetLookEnabled and weather.wetLookEnabled()
  for _, k in ipairs(orderedKeys(target)) do
    local want = target[k]
    local w = shown[k]
    if not enabled then w = 0
    elseif w == nil then w = want
    else w = wl.roadStep(w, want, dt) end
    shown[k] = w
    local s = M.stepOf(w)
    if s ~= (written[k] or 0) then setStep(k, s) end
  end
end

-- Every frame while loaded (core.lua).
function M.update(dt)
  if not active and head > tail and not flagQ then return false end
  dt = tonumber(dt) or 0
  timer, rescan = timer + dt, rescan + dt
  if active and timer >= M.CHECK_S then
    local d = timer
    timer = 0
    check(d)
  end
  if active and rescan >= M.RESCAN_S then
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
  for _ = 1, math.min(tail - head + 1, M.WRITES_PER_FRAME) do
    local id = due[head]
    due[head] = nil
    head = head + 1
    pcall(paint, id, pending[id])
    pending[id] = nil
  end
  if head > tail then head, tail = 1, 0 end
  return active or head <= tail or flagQ ~= nil
end

-- A disconnect can leave the current level and its instances alive. Restore
-- those through the very same frame budget. A level reset discards dead ids.
function M.reset(keepObjects)
  if keepObjects then
    for _, k in ipairs(orderedKeys(written)) do if written[k] > 0 then setStep(k, 0) end end
    for id in pairs(pending) do pending[id] = 0 end
  else
    due, head, tail, pending = {}, 1, 0, {}
  end
  target, shown, written = {}, {}, {}
  flagQ, timer, rescan = nil, 0, 0
  if keepObjects and next(originalFlags) then
    flagQ = {}
    for name in pairs(originalFlags) do flagQ[#flagQ + 1] = name end
  else
    originalFlags = {}
  end
  if active then
    local wl = package.loaded['beamngEarth/wetlook']
    if wl then wl.setInstanceClasses(nil) end
    local wr = package.loaded['beamngEarth/winterroad']
    if wr then wr.localMode = false end
    local r = roads()
    if r and r.onSkinPart == M.onSkinPart then r.onSkinPart = nil; r.refreshPartHook() end
  end
  active = false
  return head <= tail or flagQ ~= nil
end

function M.debugLine()
  local n, wet = 0, 0
  for k in pairs(target) do n = n + 1; if (written[k] or 0) > 0 then wet = wet + 1 end end
  return string.format('roadstate tiles=%d wet=%d due=%d writes=%d flags=%d/%s patches=%d field=%s', n, wet, tail - head + 1,
    M.writes, M.flagWrites, flagQ and tostring(#flagQ) or '0', M.patches, M.field)
end

M._written = function() return written end      -- (tests)

return M
