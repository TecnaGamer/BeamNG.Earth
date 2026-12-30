-- The rumble strips' cost: map lookups, tables made, messages between the game's Lua states and engine calls per second
-- of driving, with rumble.lua and rumbleSensor.lua both running (60 fps, 30 m/s, four wheels). Every table constructor
-- in the two files, and in the messages they send, is counted.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local n = { lookups = 0, tables = 0, messages = 0, engine = 0 }
function __t(t) n.tables = n.tables + 1; return t end
local function counted(path)
  local f = assert(io.open(dir .. '/../beamng_earth/lua/' .. path))
  local src = f:read('*a'):gsub('{', ' __t{')
  f:close()
  return assert(loadstring(src, '@' .. path))()
end
local clock, car, obj_ = 100, nil, nil
os.clockhp = function() return clock end
function simObjectExists(o) return o ~= nil end
Sim = { upcast = function(o) return o end }
local newObject = createObject
local emitters = {}
function createObject(class)
  local o = newObject(class)
  function o:setPosition() end
  function o:setVolumePitchCT(v) self.volume = v end
  function o:play() emitters[self] = true end
  function o:stop() emitters[self] = nil end
  return o
end
local function playing() local k = 0; for _ in pairs(emitters) do k = k + 1 end; return k end

local R = counted('ge/extensions/beamngEarth/rumble.lua')
beamngEarth_core = { rumbleSensorData = R.receiveWheelPositions }

-- A road along y = 0 in 20 m segments, every second one drawn the other way; strips tells whether it has any.
local nav, strips, away = require('beamngEarth/navgraph'), true, 0
nav.rumbleLineAt = function(x, y, z, margin)
  n.lookups = n.lookups + 1
  if not strips or math.abs(y) > math.max(3, 3.8 + (margin or 1.5)) then return nil end
  local k = math.floor(x / 20)
  local s = k % 2 == 0 and 1 or -1
  return { lateral = s * y, halfWidth = 3.8, oneWay = false, edgeKey = tostring(k), dist = math.abs(y),
    dx = s, dy = 0, x0 = 20 * (s > 0 and k or k + 1), y0 = 0, len = 20, r0 = 3.8, r1 = 3.8 }
end

local id = 0
local function newCar(y)
  id = id + 1
  local sensor
  car = { id = id, x = 5, y = y, speed = 30, commands = {} }
  function car:getID() return self.id end
  function car:getPosition() n.engine = n.engine + 1; return { x = self.x, y = self.y, z = 0.5 } end
  function car:getVelocity()
    n.engine = n.engine + 1
    return { x = self.speed, y = 0, z = 0, length = function() return self.speed end }
  end
  function car:queueLuaCommand(s) self.commands[#self.commands + 1] = s; return true end
  -- Its own Lua state: the sensor, and what it sees of the car.
  local vobj = {}
  function vobj:getID() return car.id end
  function vobj:queueGameEngineLua(s)
    n.messages = n.messages + 1
    assert(loadstring(s))()
  end
  function vobj:getDirectionVectorUp() n.engine = n.engine + 1; return { x = 0, y = 0, z = 1 } end
  function vobj:getAbsNodePosition(node) n.engine = n.engine + 1; return { x = car.x + node[1], y = car.y + node[2], z = 0.3 } end
  local w = {}
  for i, p in ipairs({ { 1.4, 0.8 }, { 1.4, -0.8 }, { -1.4, 0.8 }, { -1.4, -0.8 } }) do
    w[i - 1] = { node1 = { p[1], p[2] - 0.1 }, node2 = { p[1], p[2] + 0.1 }, radius = 0.3 }
  end
  function car:frame(dt)
    obj, wheels = vobj, { wheels = w }
    extensions = { load = function()
      sensor = counted('vehicle/extensions/beamngEarth/rumbleSensor.lua')
      beamngEarth_rumbleSensor = sensor
    end, unload = function() sensor, beamngEarth_rumbleSensor = nil, nil; car.unloaded = true end }
    beamngEarth_rumbleSensor = sensor
    for _, s in ipairs(self.commands) do assert(loadstring(s))() end
    self.commands = {}
    if sensor then sensor.updateGFX(dt) end
    beamngEarth_rumbleSensor, obj, wheels = nil, nil, nil
  end
  return car
end
function getPlayerVehicle() n.engine = n.engine + 1; return car end
function getObjectByID(i) n.engine = n.engine + 1; if car and car.id == i then return car end end

local FPS, graph = 60, {}
local function drive(seconds, each)
  for _ = 1, seconds * FPS do
    clock = clock + 1 / FPS
    car.x = car.x + car.speed / FPS
    if each then each() end
    car:frame(1 / FPS)
    R.update(1 / FPS, graph, true)
  end
end
local function measure(name, seconds, each)
  for k in pairs(n) do n[k] = 0 end
  drive(seconds, each)
  local r = {}
  for k, v in pairs(n) do r[k] = v / seconds end
  print(string.format('  %-22s lookups %5.1f/s  tables %6.1f/s  messages %4.1f/s  engine calls %5.1f/s  emitters %d',
    name, r.lookups, r.tables, r.messages, r.engine, playing()))
  return r
end

newCar(-1.8)
drive(1)
R.setEnabled(false)
drive(1)
T.check(car.unloaded, 'off: the sensor is unloaded')
local off = measure('off', 10)
R.setEnabled(true)
newCar(-1.8)
strips = false
drive(3)
local far = measure('on, far from strips', 10)
strips = true
drive(2)
local lane = measure('on, in the lane', 10)
newCar(-0.8)              -- the left tyres on the centre line
drive(2)
local strip = measure('on, on the strip', 10)
T.check(playing() == 2, 'the two tyres on the centre line sound: ' .. playing())

for k, v in pairs(off) do T.check(v == 0, 'off: no ' .. k .. ' at all, was ' .. v) end
T.check(far.messages == 0, 'far from strips: the sensor is silent')
T.check(far.lookups <= 1 / R.PROBE_S + 0.1, 'far from strips: one lookup per PROBE_S')
T.check(far.tables == 0, 'far from strips: no tables')
for name, r in pairs({ lane = lane, strip = strip }) do
  T.check(r.lookups > 0 and r.lookups <= 1 / R.LOOKUP_S + 0.1, name .. ': at most one lookup per LOOKUP_S, was ' .. r.lookups)
  T.check(r.tables <= 1.1 * r.messages, name .. ': one table a message (the message itself), was ' .. r.tables)
end

-- The segments kept between lookups follow the road: no tyre in its lane sounds, whichever way the segments run.
newCar(-1.8)
drive(1)
local heard = 0
drive(20, function() heard = math.max(heard, playing()) end)
T.check(heard == 0, 'in the lane over 30 segments: no sound')

-- Leaving: the sensor stops NEAR_HOLD_S after the last strip road, stays loaded, and starts again on the next one.
strips, car.unloaded = false, nil
drive(2)
T.check(measure('after leaving', 2).messages == 0 and not car.unloaded, 'the sensor stops after the road, without an unload')
strips = true
drive(1)
T.check(measure('back', 2).messages > 40, 'the sensor starts again on the next road with strips')
car.speed = 0
drive(2)
T.check(measure('standing', 2).messages == 0, 'a standing car sends nothing')

-- A new road graph (a cell came in, or the world's origin moved): the kept segments are dropped.
car.speed = 30
car.y = -0.8
drive(1)
T.check(playing() == 2, 'on the strip again')
strips, graph = false, {}
drive(1)
T.check(playing() == 0, 'a graph without the strip: silent within a second')
strips = true

-- Off while sounding, and reset (the level ends): every emitter stops at once.
drive(1)
T.check(playing() == 2, 'on the strip')
R.setEnabled(false)
T.check(playing() == 0, 'switched off: silent at once')
R.setEnabled(true)
drive(1)
T.check(playing() == 2, 'switched on again')
R.reset()
T.check(playing() == 0, 'reset: silent at once')

T.done('test_rumble_cost')
