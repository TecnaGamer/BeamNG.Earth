-- Lake ice near the car: one flat sheet over each water block of a frozen lake (server seaice.py, message 'sea_ice').
-- sea.lua owns the blocks and says when; it loads this module with the first sea_ice that names a frozen tile. A sheet is
-- a TSStatic of a unit square (tools/make_weather_assets.py), the block's size, 5 cm above its surface, its colour the
-- instance colour. No collision: a car goes through it into the water as before. The block under a sheet is not drawn
-- (its waves came through in stripes, and it costs a water pass); its physics stays (setRenderEnabled, as the physics
-- block of sea.lua).
-- What this keeps on sea.lua's record of a block ({ id, t }):
--   sheet     the sheet's object id        sheetRgb  the colour it has
--   covered   the block is not drawn       iceTries  attempts to make it that failed since the last message
-- The order is always: the sheet made, a frame later its water hidden; the water drawn again, then the sheet deleted.
-- A sheet is only looks, the water under it is physics: nothing here throws into sea.lua (guarded, at the end), and
-- nothing here says whether water work is done. A sheet that would not go, or water that would not be drawn again, is
-- owed: tried again with a growing wait until it is done (M.cleanup), also when its block is long gone. So are a reload's
-- searches for the sheets left behind that failed.
local M = {}

M.PREFIX = 'bngEarthIce_'            -- .. the block's key (never the material's own name: it would shadow it)
M.MATERIAL = 'bngEarthIce'
M.SHAPE = '/levels/beamng_earth/art/weather/bne_ice_sheet.cdae'
M.MATERIALS = '/levels/beamng_earth/art/weather/weather.materials.json'
M.LIFT_M = 0.05
M.OVERLAP_M = 0.1       -- a sheet this much larger than its square: each is flat and tilted by itself (a 512 m one's edge is
                        -- 5 mm off the Earth's curve), and no water is drawn under them that would fill a hairline gap
M.PER_FRAME = 8         -- sheets made, coloured or taken away a frame, what is owed included
M.MAX_TRIES = 3         -- a sheet that failed so often waits for the next message (no error every frame)
M.MAX_WAIT = 240        -- frames: the longest wait between two tries of a cleanup that keeps failing
M.made, M.errors, M.lastError = 0, 0, nil
M.owes = false          -- something is owed: sea.lua calls M.cleanup every frame while it is
-- block key -> { m, wait, at }: m's water to draw again, then m's sheet (by id, or a left behind one by name) to
-- delete; SEARCH: a reload's search for the sheets left behind. due: the earliest at.
local owed, tick, due = {}, 0, math.huge
local SEARCH = '?search'        -- (no block's key)
local isReady                   -- M.ready() of this step, asked once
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
  m.sheet, m.sheetRgb = o:getID(), rgb          -- (first: an error below still finds it)
  scenetree.MissionGroup:addObject(o)
  if o.updateInstanceRenderData then o:updateInstanceRenderData() end
  M.made = M.made + 1
end

local function sameColour(a, b) return a[1] == b[1] and a[2] == b[2] and a[3] == b[3] end

local function failed(err)
  M.errors = M.errors + 1
  complain(err)
end

local function owe(key, m)
  owed[key] = owed[key] or { m = m, wait = 1, at = tick + 1 }
  due, M.owes = math.min(due, tick + 1), true
end

-- A sheet of an unloaded copy of the mod that would not go.
function M.adopt(name)
  owe(tostring(name):sub(#M.PREFIX + 1), { name = name })
end

-- A reload could not ask for the sheets left behind.
function M.search()
  owe(SEARCH, { search = true })
end

-- The block drawn again, then its sheet gone. May throw: the record then says what is left.
local function clean(m)
  if m.search then              -- (every sheet there is was left behind: none is made before this succeeded)
    for _, name in ipairs(scenetree.findClassObjects('TSStatic') or {}) do
      if tostring(name):sub(1, #M.PREFIX) == M.PREFIX then M.adopt(name) end
    end
    m.search = nil
  end
  if m.name then
    local o = scenetree.findObject(m.name)
    if o then o:delete() end
    m.name = nil
  end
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

-- clean, now or (owed) later. Returns whether it is done.
local function release(key, m)
  if not (m.sheet or m.covered) then return true end
  local ok, err = pcall(clean, m)
  if ok then return true end
  failed(err)
  if owed[key] and owed[key].m ~= m then key = key .. '#' .. tostring(m.sheet or m.id) end
  owe(key, m)
  return false
end

-- sea.lua deleted block key: its sheet goes too.
function M.drop(key, m)
  m.covered = nil               -- (no water left to draw)
  release(key, m)
end

-- What is owed and due, a few a frame; while nothing is due, one comparison. Returns whether something was done (then
-- the blocks are to be looked at again) and how much of the frame's PER_FRAME that took.
function M.cleanup()
  tick = tick + 1
  if tick < due then return false, 0 end
  local keys, done = {}, false
  for key, e in pairs(owed) do      -- (collected first: a search owes more, no new keys in a traversal)
    if e.at <= tick and #keys < M.PER_FRAME then keys[#keys + 1] = key end
  end
  for _, key in ipairs(keys) do
    local e = owed[key]
    local was = e.m.covered
    local ok, err = pcall(clean, e.m)
    if ok then
      owed[key] = nil
    else
      failed(err)
      e.wait = math.min(e.wait * 2, M.MAX_WAIT)
      e.at = tick + e.wait
    end
    done = done or ok or was ~= e.m.covered
  end
  due = math.huge
  for _, e in pairs(owed) do due = math.min(due, e.at) end
  M.owes = next(owed) ~= nil
  return done, #keys
end

-- After an origin rebase moved the block (m.t is mapped). One that cannot be moved goes, a new one is made in its place.
function M.move(key, m, tilt)
  local ok, err = pcall(function()
    local o = scenetree.findObjectById(m.sheet)
    if o then place(o, m.t, tilt) end
  end)
  if not ok then failed(err); release(key, m) end
end

-- A new message: what failed is tried again.
function M.retry(made)
  missing = false
  for _, m in pairs(made) do m.iceTries = nil end
  for _, e in pairs(owed) do e.wait, e.at, due = 1, tick + 1, tick + 1 end
end

-- The level's end: its objects go with it.
function M.reset()
  owed, due, M.owes, missing = {}, math.huge, false, false
end

-- One block brought a step nearer to rgb (nil: no ice). Returns the work done (of budget) and whether another step is
-- needed. May throw while it makes, colours or hides.
local function advance(key, m, rgb, tilt, budget)
  local o = rgb and m.sheet and scenetree.findObjectById(m.sheet)
  if not o then
    -- (while the search is owed none is made: it would take ours for one left behind)
    if rgb and isReady == nil then isReady = not owed[SEARCH] and M.ready() end
    local wanted = rgb and isReady      -- (no shape: the water stays; one whose sheet is gone is drawn again)
    if not (wanted or m.sheet or m.covered) then return 0, false end
    if budget <= 0 then return 0, true end
    -- (a sheet somebody else deleted: its water shows until the new one is there)
    if not release(key, m) or not wanted then return 1, false end
    make(key, m, rgb, tilt)
    return 1, true
  end
  local work = 0
  if not sameColour(m.sheetRgb, rgb) then
    if budget <= 0 then return 0, true end
    work = 1
    o:setField('instanceColor', 0, M.colour(rgb))
    if o.updateInstanceRenderData then o:updateInstanceRenderData() end
    m.sheetRgb = rgb
  end
  if not m.covered then                 -- (not counted: at most the last frame's sheets)
    local w = scenetree.findObjectById(m.id)
    if w and w.setRenderEnabled then
      m.covered = true                  -- (first: an error in the call must still draw the block again)
      w:setRenderEnabled(false)
    end
  end
  return work, false
end

-- Some of the work: made: sea.lua's blocks (key -> record), colourOf(key) -> { r, g, b } or nil, spent: what M.cleanup
-- took of this frame's PER_FRAME. A block with something owed waits for it (one sheet a key). Returns whether something
-- is left for the next frame, and whether a block was covered or uncovered.
function M.step(made, colourOf, tilt, spent)
  local budget, again, changed = M.PER_FRAME - (spent or 0), false, false
  isReady = nil
  for key, m in pairs(made) do
    if m.id and not owed[key] then
      local rgb = colourOf(key)
      if not rgb or (m.iceTries or 0) < M.MAX_TRIES then
        local was = m.covered
        local ok, work, more = pcall(advance, key, m, rgb, tilt, budget)
        if not ok then
          failed(work)
          work, more, m.iceTries = 1, true, (m.iceTries or 0) + 1
          if not m.sheet then           -- (registered, then an error)
            pcall(function()
              local half = scenetree.findObject(M.PREFIX .. key)
              m.sheet = half and half:getID()
            end)
          end
          release(key, m)               -- (open water, whole, rather than half of each)
        end
        budget, again = budget - work, again or more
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
  local n = 0
  for _ in pairs(owed) do n = n + 1 end
  return { sheets = sheets, covered = covered, owed = n, made = M.made, errors = M.errors, lastError = M.lastError }
end

-- What sea.lua calls inside its own work never throws, whatever goes wrong here.
local function guarded(f)
  local function result(ok, a, b)
    if ok then return a, b end
    failed(a)
  end
  return function(...) return result(pcall(f, ...)) end
end
for _, name in ipairs({ 'drop', 'adopt', 'search', 'cleanup', 'move', 'retry', 'reset', 'step', 'status' }) do
  M[name] = guarded(M[name])
end

return M
