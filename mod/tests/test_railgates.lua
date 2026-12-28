-- luajit mod/tests/test_railgates.lua
-- roads.lua with railparts.lua: a geotile's switch rails and crossing panels are made solid or not as the routes are set, a
-- vehicle on the track turns them on and off on the objects themselves (with a collision rebuild), and the key for the
-- next switch reaches the player's train.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
for _, m in ipairs({ 'trees', 'nightlights', 'parking', 'gasstations', 'pumpjacks', 'windturbines', 'ambience' }) do
  package.loaded['beamngEarth/' .. m] = setmetatable({ MATERIAL_FILES = {} }, { __index = function() return function() end end })
end
readFile = function() return nil end
local frameMs = 0
hptimer = function()
  local last = frameMs
  return { stopAndReset = function() local e = frameMs - last; last = frameMs; return e end }
end

local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local roads = require('beamngEarth/roads')
local railparts = require('beamngEarth/railparts')
roads.setGeo(true)
roads.setSession('s1')
local LAT, LON = 39.2834, -76.5934
local gx, gy = geotile.tileOf(LAT, LON)
local key = geotile.key(gx, gy)
local clat, clon = geotile.centre(17, gx, gy)
local A = geodesy.newAnchor(clat, clon)

-- the player's vehicle, on the branch, pointing at the switch (the tile's box starts at -118, -118)
local train = { x = 60, y = 60 * 0.12, z = 11, dx = -1, dy = -0.12 }
local veh = { getID = function() return 7 end, getActive = function() return true end,
  getPosition = function() return vec3(train.x, train.y, train.z) end,
  getDirectionVector = function() return vec3(train.dx, train.dy, 0) end,
  getVelocity = function() return vec3(train.dx * 10, train.dy * 10, 0) end,
  getSpawnWorldOOBB = function() return { getHalfExtents = function() return vec3(1.5, 6, 2) end,
    getCenter = function() return vec3(train.x, train.y, train.z) end } end }
local rebuilds = 0
be.getObjectCount = function() return 1 end
be.getObject = function() return veh end
be.getPlayerVehicle = function() return veh end
local reload = be.reloadCollision
be.reloadCollision = function(...) rebuilds = rebuilds + 1; if reload then return reload(...) end end
getPlayerVehicle = function() return veh end

local function line(f)
  local out = {}
  for x = -100, 100, 10 do out[#out + 1] = x + 118; out[#out + 1] = f(x) + 118; out[#out + 1] = 10 end
  return out
end
local main, side = line(function() return 0 end), line(function(x) return x < 0 and 0 or x * 0.12 end)
local function part(name) return { shape = '/s/rg_' .. name .. '.cdae', pos = { -118, -118, 0 }, pivot = 10, relief = 1 } end
local data = { key = key, frame = { clat, clon }, h = 'r1', rail = part('rail'), railcol = part('railcol'),
  railcolS1 = part('one'), railcolS2 = part('two'), railcolX = part('panel'),
  railRoutes = { pos = { -118, -118 }, pieces = { { { 0, 0 } }, { { 0, 1 } } },
    junctions = { { a = main, b = side, set = 0, c = { 133, 118.9, 10 }, r = 10 } }, x = { main } } }

local gov = {}
function gov:try() return true end
function gov:charge() end
function gov:chargeMotion() end
local function run(s, player)
  for _ = 1, math.ceil(s * 20) do
    frameMs = frameMs + 50
    roads.update(gov, 1, player or { x = train.x, y = train.y, z = train.z }, nil, A, 0.05, 0.05)
  end
end
local function solid(name)
  for _, o in pairs(S.objects) do
    if o.class == 'TSStatic' and tostring(o.fields.shapeName):find('rg_' .. name, 1, true) then return o.fields.collisionType end
  end
end

train.y = 400       -- (nowhere near yet)
T.check(roads.onTile({ anchorId = 1, key = key, data = data, frame = { clat, clon }, h = 'r1' }, 1, A), 'the tile taken')
run(2)
T.check(solid('railcol') == 'Collision Mesh' and solid('rail.') == 'None', 'the track collides by its lean mesh')
T.check(solid('one') == 'Collision Mesh' and solid('two') == 'None' and solid('panel') == 'Collision Mesh',
  'made as the routes are set: the through track, the panel')
local before = rebuilds
train.y = 60 * 0.12
run(3)
T.check(solid('one') == 'None' and solid('two') == 'Collision Mesh', 'a train on the branch: the branch\'s rails')
T.check(rebuilds > before, 'with a collision rebuild')
before = rebuilds
run(5)
T.check(rebuilds == before, 'and no more while nothing changes')
train.x, train.y, train.dx, train.dy = -80, 0, 1, 0
run(3)
T.check(solid('one') == 'Collision Mesh' and solid('two') == 'None' and solid('panel') == 'None',
  'on the main track: its own rails, no panel in the flanges\' way')
T.check(roads.throwRailSwitch() == 'left', 'the key: the next switch')
run(3)
T.check(solid('two') == 'Collision Mesh', '... set to the branch')
-- the server sends the tile again under the train: what was set stays set
train.x, train.y = 15, 15 * 0.12
run(1)
local again = {}
for k, v in pairs(data) do again[k] = v end
again.h = 'r2'
roads.onTile({ anchorId = 1, key = key, data = again, frame = { clat, clon }, h = 'r2' }, 1, A)
T.check(railparts.count() == 1 and railparts.solid('g:' .. key, 'railcolS2') and not railparts.solid('g:' .. key, 'railcolS1'),
  'a tile sent again: its switch as it was')
run(3)
T.check(solid('two') == 'Collision Mesh', '... and its objects')
-- a tile of an anchor (no geotile): moved with a rebase, and another, its switch stays as it is under the train
roads.clear()
roads.setGeo(false)
train.x, train.y, train.dx, train.dy = 400, 400, -1, -0.12
data.chunks = {}
roads.onTile({ anchorId = 1, key = '0_0', data = data, frame = { clat, clon }, h = 'r1' }, 1, A)
run(2)
train.x, train.y = 60, 60 * 0.12
run(3)
train.x, train.y = 14, 14 * 0.12
run(1)
T.check(solid('one') == 'None' and solid('two') == 'Collision Mesh', 'an anchor tile: in the points, on the branch')
-- while the vehicles are not where the tracks are yet (the frame of a rebase, the 3D map at another place) nothing is set
train.x, train.y = 7, 7 * 0.12
run(1)
roads.railsHeld = true
local x, y = train.x, train.y
train.x, train.y = x + 9000, y
run(1, { x = x, y = y, z = train.z })
T.check(roads.throwRailSwitch() == nil, 'held: no switch is thrown')
train.x, train.y = x, y
roads.railsHeld = nil
run(1)
T.check(solid('one') == 'None' and solid('two') == 'Collision Mesh', 'held: the switch as it was')
local from = A
for k = 1, 2 do
  local to = geodesy.newAnchor(clat + 0.12 * k, clon + 0.05 * k)
  local xf = from:transformTo(to)
  train.x, train.y, train.z = xf:apply(train.x, train.y, train.z)
  local x1, y1 = xf:apply(0, 0, 0)
  local x2, y2 = xf:apply(-1, -0.12, 0)
  train.dx, train.dy = x2 - x1, y2 - y1
  roads.transform(xf, geodesy)
  A, from = to, to
  run(2)
  T.check(solid('one') == 'None' and solid('two') == 'Collision Mesh', '... after rebase ' .. k)
end
roads.clear()
T.check(railparts.count() == 0, 'gone with the tiles')
T.check(#railparts._choices() == 0, '... and the choices')
T.check(roads.throwRailSwitch() == nil, 'no switch, nothing thrown')
T.done('railgates')
