-- Lake ice near the car: one flat sheet over each water block of a frozen lake (server seaice.py, message 'sea_ice').
-- sea.lua owns the blocks and says when; it loads this module with the first sea_ice that names a frozen tile. A sheet is
-- a TSStatic of a unit square (tools/make_weather_assets.py), the block's size, 5 cm above its surface, its colour the
-- instance colour. No collision: a car goes through it into the water as before. The block under a sheet is not drawn
-- (its waves came through in stripes, and it costs a water pass); its physics stays (setRenderEnabled, as the physics
-- block of sea.lua).
-- What this keeps on sea.lua's record of a block ({ id, t }):
--   sheet     the sheet's object id        sheetRgb  the colour it has
--   covered   the block is not drawn       iceTries  attempts that failed since the last message
-- The order is always: the sheet made, a frame later its water hidden; the water drawn again, then the sheet deleted.
local M = {}

M.PREFIX = 'bngEarthIce_'            -- .. the block's key (never the material's own name: it would shadow it)
M.MATERIAL = 'bngEarthIce'
M.SHAPE = '/levels/beamng_earth/art/weather/bne_ice_sheet.cdae'
M.MATERIALS = '/levels/beamng_earth/art/weather/weather.materials.json'
M.LIFT_M = 0.05
M.OVERLAP_M = 0.1       -- a sheet this much larger than its square: each is flat and tilted by itself (a 512 m one's edge is
                        -- 5 mm off the Earth's curve), and no water is drawn under them that would fill a hairline gap
M.PER_FRAME = 8         -- sheets made, coloured or taken away a frame
M.MAX_TRIES = 3         -- a sheet that failed so often waits for the next message (no error every frame)
M.made, M.errors, M.lastError = 0, 0, nil
local said = {}
local missing = false   -- the shape or the material was not there: not asked for again before the next message

local function complain(what)
  M.lastError = tostring(what)
  if not said[M.lastError] and log then
    said[M.lastError] = true
    log('W', 'beamngEarth.icesheet', 'lake ice near the car: ' .. M.lastError)
  end
end

-- sRGB bytes -> the instance colour, linear light: the shader multiplies the base colour by it as it is
local function linear(b)
  local v = b / 255
  return v <= .04045 and v / 12.92 or ((v + .055) / 1.055) ^ 2.4
end
function M.colour(rgb)
  return string.format('%.5f %.5f %.5f 1', linear(rgb[1]), linear(rgb[2]), linear(rgb[3]))
end

-- The shape and the material are there (a sheet without them would hide the water behind nothing, or orange).
function M.ready()
  if missing or not scenetree.MissionGroup then return false end
  missing = true
  if FS and not FS:fileExists(M.SHAPE) then complain('no shape ' .. M.SHAPE); return false end
  if not scenetree.findObject(M.MATERIAL) then
    if loadJsonMaterialsFile then pcall(loadJsonMaterialsFile, M.MATERIALS) end
    if not scenetree.findObject(M.MATERIAL) then complain('no material ' .. M.MATERIAL); return false end
  end
  missing = false
  return true
end

local function place(o, t, tilt)
  tilt(o, t)
  o:setPosition(vec3(t.x, t.y, t.z + M.LIFT_M))
end

local function make(key, m, rgb, tilt)
  local o = createObject('TSStatic')
  if not o then error('no TSStatic') end
  o:setField('shapeName', 0, M.SHAPE)
  o:setField('collisionType', 0, 'None')
  o:setField('decalType', 0, 'None')
  o:setField('castShadows', 0, 'false')
  o:setField('dynamic', 0, 'true')      -- (a static add redraws the cached sun shadow map: airtraffic.lua)
  o.useInstanceRenderData, o.canSave = true, false
  o:setField('instanceColor', 0, M.colour(rgb))
  place(o, m.t, tilt)
  -- the same scale on all three axes, though the square is flat: the shader turns the normal by the scaled matrix, so
  -- (S, S, 1) leaned a large sheet's light by up to ~19 degrees
  local s = m.t.size + M.OVERLAP_M
  o:setScale(vec3(s, s, s))
  o:registerObject(M.PREFIX .. key)
  scenetree.MissionGroup:addObject(o)
  if o.updateInstanceRenderData then o:updateInstanceRenderData() end
  m.sheet, m.sheetRgb = o:getID(), rgb
  M.made = M.made + 1
end

local function sameColour(a, b) return a[1] == b[1] and a[2] == b[2] and a[3] == b[3] end

-- The block drawn again, then its sheet gone. Also before sea.lua deletes a block. May throw (a delete): the record
-- still says what is left, so a second call finishes it.
function M.uncover(m)
  if m.covered then
    local w = m.id and scenetree.findObjectById(m.id)
    if w then w:setRenderEnabled(true) end
    m.covered = nil
  end
  if m.sheet then
    local o = scenetree.findObjectById(m.sheet)
    if o then o:delete() end
    m.sheet, m.sheetRgb = nil, nil
  end
end

-- After an origin rebase moved the block (m.t is mapped).
function M.move(m, tilt)
  local o = m.sheet and scenetree.findObjectById(m.sheet)
  if o then place(o, m.t, tilt) end
end

-- A new message: what failed is tried again.
function M.retry(made)
  missing = false
  for _, m in pairs(made) do m.iceTries = nil end
end

-- One block brought a step nearer to rgb (nil: no ice). Returns whether another step is needed.
local function advance(key, m, rgb, tilt)
  if not rgb then M.uncover(m); return false end
  local o = m.sheet and scenetree.findObjectById(m.sheet)
  if not o then
    M.uncover(m)                        -- (a sheet somebody else deleted: its water shows until the new one is there)
    make(key, m, rgb, tilt)
    return true
  end
  if not sameColour(m.sheetRgb, rgb) then
    o:setField('instanceColor', 0, M.colour(rgb))
    if o.updateInstanceRenderData then o:updateInstanceRenderData() end
    m.sheetRgb = rgb
  end
  if not m.covered then
    local w = scenetree.findObjectById(m.id)
    if w and w.setRenderEnabled then
      m.covered = true                  -- (first: an error in the call must still draw the block again)
      w:setRenderEnabled(false)
    end
  end
  return false
end

-- Some of the work: made: sea.lua's blocks (key -> record), colourOf(key) -> { r, g, b } or nil.
-- Returns whether something is left for the next frame, and whether a block was covered or uncovered.
function M.step(made, colourOf, tilt)
  local budget, again, changed, ready = M.PER_FRAME, false, false, nil
  for key, m in pairs(made) do
    if m.id and (m.iceTries or 0) < M.MAX_TRIES then
      local rgb = colourOf(key)
      local todo                        -- 'free': only the hiding of a block, at most the last frame's sheets
      if rgb then
        local there = m.sheet and scenetree.findObjectById(m.sheet)
        if not there then
          if ready == nil then ready = M.ready() end
          -- (no shape: the water stays; one whose sheet is gone is drawn again)
          if ready then todo = 'work' elseif m.sheet or m.covered then todo, rgb = 'work', nil end
        elseif not sameColour(m.sheetRgb, rgb) then todo = 'work'
        elseif not m.covered then todo = 'free' end
      elseif m.sheet or m.covered then todo = 'work' end
      if todo == 'work' and budget <= 0 then
        again = true
      elseif todo then
        if todo == 'work' then budget = budget - 1 end
        local was = m.covered
        local ok, more = pcall(advance, key, m, rgb, tilt)
        if not ok then
          complain(more)
          M.errors, m.iceTries, more = M.errors + 1, (m.iceTries or 0) + 1, true
          pcall(M.uncover, m)           -- (open water, whole, rather than half of each)
          local half = scenetree.findObject(M.PREFIX .. key)
          if half and not m.sheet then pcall(function() half:delete() end) end
        end
        again = again or more
        if was ~= m.covered then changed = true end
      end
    end
  end
  return again, changed
end

function M.status(made)
  local sheets, covered = 0, 0
  for _, m in pairs(made) do
    if m.sheet then sheets = sheets + 1 end
    if m.covered then covered = covered + 1 end
  end
  return { sheets = sheets, covered = covered, made = M.made, errors = M.errors, lastError = M.lastError }
end

return M
