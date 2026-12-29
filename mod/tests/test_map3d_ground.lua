-- luajit mod/tests/test_map3d_ground.lua  (the 3D map's near labels put on the ground: asked again until the ground
-- there is known, at most GROUND_PER_FRAME a frame, less and less often, and the labels sent only when one moved)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/stubs.lua')
local clock = 100
os.clock = function() return clock end
local m3 = require('beamngEarth/map3d')
m3.LABELS_IMGUI = false             -- (the rows handed to the screen show what was placed)

local function setUp(fn, name, value)
  for i = 1, 80 do
    local n = debug.getupvalue(fn, i)
    if not n then break end
    if n == name then debug.setupvalue(fn, i, value) return true end
  end
  return false
end
T.check(setUp(m3.onPreRender, 'active', true), 'the map open (test setup)')
core_camera = { getGlobalCameras = function() return { [m3.CAMERA] = { dist = 1000, heading = 0, pitch = 1, lat = 0, lon = 0, fov = 55 } } end,
  getPosition = function() return nil end, getQuat = function() return nil end }
local function newAnchor() return { geodeticToEnu = function(_, lat, lon, h) return lon * 111320, lat * 111320, h end } end
local anchor = newAnchor()
beamngEarth_core = { _state = function() return { anchor = anchor } end }

-- the ground: known(x) -> its height, or what the engine says where there is none (ground.lua: 0 from above its flat
-- surface, -1e20 below it)
local miss, known, asked = 0, function() return nil end, {}
be = { getSurfaceHeightBelow = function(_, p)
  local i = math.floor(p.x + 0.5)
  asked[#asked + 1] = i
  return known(i) or miss
end }
local sent, items = 0, nil
guihooks = { trigger = function(name, d) if name == 'BngEarthMap3dLabels' then sent, items = sent + 1, d.items end end }

local function rows(n, kind)
  local r = {}
  for i = 1, n do r[i] = { kind or 'street', 'S' .. i, 0, i / 111320, 13, 99, 50, '', nil } end
  return r
end
local function frame(dt)
  clock = clock + (dt or 0.016)
  asked = {}
  m3.onPreRender()
  return #asked
end
local function zOf(i) return items and items[i] and items[i].z end

-- the ground not there yet: the label waits at sea level and is put on the ground once it is known
for _, m in ipairs({ 0, -1e20, 0 / 0 }) do
  miss, known = m, function() return nil end
  m3.onMapLabels({ id = 0, rows = rows(1) })
  T.check(frame() == 1 and zOf(1) == 0, 'asked at once; not known (' .. tostring(m) .. '): at sea level: ' .. tostring(zOf(1)))
  known = function() return 1600 end
  local n = 0
  for _ = 1, 60 do n = n + frame() end            -- (~1 s)
  T.check(zOf(1) == 1602, 'the ground known a moment later: the label stands on it: ' .. tostring(zOf(1)))
  T.check(n == 1, 'then never asked again: ' .. n)
end
miss = 0

-- many: every one placed, at most GROUND_PER_FRAME a frame, and one never found holds none up
local N = 400
known = function(i) return i > 200 and i or nil end        -- (the first 200: over the sea)
m3.onMapLabels({ id = 0, rows = rows(N) })
local most, sent0 = 0, sent
for _ = 1, 10 do most = math.max(most, frame()) end
T.check(most == 60, 'at most 60 a frame: ' .. most)
local ok = true
for i = 201, N do ok = ok and zOf(i) == i + 2 end
T.check(ok, 'the ones behind 200 without ground are placed within 10 frames')
T.check(sent - sent0 <= 7, 'sent only in the frames one moved: ' .. (sent - sent0))

-- the 200 left: asked again now and then only, nothing sent while none moves, and not forgotten
sent0 = sent
local total, busy = 0, 0
for _ = 1, 3600 do                                         -- (~58 s)
  local n = frame()
  most = math.max(most, n)
  total = total + n
  if n > 0 then busy = busy + 1 end
end
T.check(most <= 60 and busy <= 90 and total <= 200 * 20, 'a minute without ground: ' .. total .. ' asked in ' .. busy .. ' of 3600 frames')
T.check(sent == sent0, 'nothing sent while none moved: ' .. (sent - sent0))
known = function(i) return i end
for _ = 1, 300 do frame() end                              -- (~5 s)
ok = true
for i = 1, 200 do ok = ok and zOf(i) == i + 2 end
T.check(ok, 'their ground there a minute later: placed')
sent0 = sent
total = 0
for _ = 1, 600 do total = total + frame() end
T.check(total == 0 and sent == sent0, 'all found: nothing asked or sent any more')

-- a new origin or new rows: asked afresh at once, however long the wait had become
known = function() return nil end
m3.onMapLabels({ id = 0, rows = rows(3) })
for _ = 1, 1200 do frame() end
anchor, known = newAnchor(), function() return 50 end
T.check(frame() == 3 and zOf(3) == 52, 'a new origin: placed at once')
known = function() return nil end
m3.onMapLabels({ id = 0, rows = rows(3) })
for _ = 1, 1200 do frame() end
known = function() return 70 end
m3.onMapLabels({ id = 0, rows = rows(3) })
T.check(frame() == 3 and zOf(1) == 72, 'new rows: placed at once')

-- far kinds stay at sea level, never asked
m3.onMapLabels({ id = 0, rows = rows(5, 'country') })
T.check(frame() == 0 and zOf(1) == 0, 'countries are not put on the ground')
be = nil
m3.onMapLabels({ id = 0, rows = rows(5) })
T.check(pcall(frame), 'no engine: no error')

T.done('test_map3d_ground')
