-- luajit mod/tests/test_rumble.lua (rumble.lua: only actual carriageway edges/undivided centerlines are candidates)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local R = require('beamngEarth/rumble')

local twoWayMiddle = R.hitZones(0.4, 3.4, false)
T.check(twoWayMiddle.centre and not twoWayMiddle.edge, 'undivided centerline: near center stripe')
local twoWayLane = R.hitZones(1.7, 3.4, false)
T.check(not twoWayLane.centre and not twoWayLane.edge, 'normal lane position: no sound zone')
local twoWayEdge = R.hitZones(2.7, 3.4, false)
T.check(not twoWayEdge.centre and twoWayEdge.edge, 'outer edge line: candidate')
local dividedMiddle = R.hitZones(0.4, 6.0, true)
T.check(not dividedMiddle.centre and not dividedMiddle.edge, 'divided carriageway: no median/centerline sound')
local innerLaneDivider = R.hitZones(3.0, 6.0, true)
T.check(not innerLaneDivider.centre and not innerLaneDivider.edge, 'same-direction lane divider: ignored')
local freewayOuterEdge = R.hitZones(5.4, 6.0, true)
T.check(freewayOuterEdge.edge, 'outer freeway line: candidate')

-- Exercise the per-sample decision used by update(): both endpoints are off-strip, but the tyre crosses the
-- center line between samples. The returned cue is tagged swept and positioned at the interpolated crossing.
local beforePos, afterPos = { x = 0, y = 0, z = 0 }, { x = 10, y = 0, z = 0 }
local beforeRoad = { lateral = -0.8, halfWidth = 3.4, oneWay = false }
local afterRoad = { lateral = 0.9, halfWidth = 3.4, oneWay = false }
T.check(R.wheelLineAt(beforeRoad.lateral, beforeRoad.halfWidth, beforeRoad.oneWay) == nil
  and R.wheelLineAt(afterRoad.lateral, afterRoad.halfWidth, afterRoad.oneWay) == nil,
  'fast crossing fixture has off-strip endpoints')
local swept = R.contactForSample(beforePos, beforeRoad, afterPos, afterRoad, nil)
T.check(swept and swept.swept and swept.line == 'centre', 'update sample detects a swept center-line crossing')
if swept then T.near(swept.pos.x, 4.705882, 0.001, 'swept cue is placed at crossing point') end

local dividedSweep = R.contactForSample(beforePos,
  { lateral = -0.8, halfWidth = 6, oneWay = true }, afterPos,
  { lateral = 0.9, halfWidth = 6, oneWay = true }, nil)
T.check(dividedSweep == nil, 'divided carriageway center is not treated as a rumble strip')

-- The inferred OSM half-width approximates pavement, not the painted edge stripe. Keep edge activation just
-- outside it and ensure neither direct contact nor a swept sample triggers a metre inboard.
local edgeTarget = 3.8 + R.EDGE_LINE_OUTSET_M
T.check(R.wheelLineAt(edgeTarget, 3.8, false) == 'edge',
  'outer edge trigger follows painted line just outside inferred width')
T.check(R.wheelLineAt(2.8, 3.8, false) == nil, 'outer edge does not activate a metre inboard')
local edgeSweep = R.contactForSample({ x = 0, y = 0, z = 0 },
  { lateral = 3.7, halfWidth = 3.8, oneWay = false },
  { x = 10, y = 0, z = 0 },
  { lateral = 4.5, halfWidth = 3.8, oneWay = false }, nil)
T.check(edgeSweep and edgeSweep.swept and edgeSweep.line == 'edge',
  'outer edge crossing between off-strip samples is detected')
if edgeSweep then T.near(edgeSweep.pos.x, 3.75, 1e-6, 'edge cue interpolates at the outside trigger') end
T.check(R.contactForSample({ x = 0, y = 0, z = 0 },
  { lateral = 2.8, halfWidth = 3.8, oneWay = false },
  { x = 10, y = 0, z = 0 },
  { lateral = 3.0, halfWidth = 3.8, oneWay = false }, nil) == nil,
  'ordinary inboard travel does not create an outer-edge swept contact')

-- The next segment runs the opposite way: the offset's sign turns with it, the tyre has not moved sideways.
local function road(lateral, dx, dy) return { lateral = lateral, halfWidth = 3.8, oneWay = false, dx = dx, dy = dy } end
T.check(R.contactForSample(beforePos, road(-1.8, 1, 0), afterPos, road(1.8, -1, 0)) == nil,
  'no crossing when only the segment direction turned')
local turned = R.contactForSample(beforePos, road(-0.8, 1, 0), afterPos, road(-0.9, -1, 0))
T.check(turned and turned.line == 'centre', 'a real crossing onto an opposite segment is found')
if turned then T.near(turned.pos.x, 4.705882, 0.001, '... at the crossing point') end
T.check(R.contactForSample(beforePos, road(-1.8, 1, 0), afterPos, road(1.8, 0, 1)) == nil,
  'no crossing onto a road at a right angle')
local edgeTurned = R.contactForSample(beforePos, road(3.7, 1, 0), afterPos, road(-4.5, -1, 0))
T.check(edgeTurned and edgeTurned.line == 'edge', 'an edge crossing onto an opposite segment is found')

-- navgraph gives the direction the offset is signed by.
do
  local was = map
  local nodes = { a = { pos = vec3(0, 0, 0), links = {} }, b = { pos = vec3(100, 0, 0), links = {} },
    c = { pos = vec3(200, 0, 0), links = {} } }
  nodes.a.links.b = { inNode = 'a', outNode = 'b', inRadius = 3.8, outRadius = 3.8, rumble = true }
  nodes.b.links.c = { inNode = 'c', outNode = 'b', inRadius = 3.8, outRadius = 3.8, rumble = true }
  map = { getMap = function() return { nodes = nodes } end,
    findClosestRoad = function(p) if p.x < 100 then return 'a', 'b' end return 'b', 'c' end }
  local N = require('beamngEarth/navgraph')
  local r1, r2 = N.rumbleLineAt(99, -1.8, 0), N.rumbleLineAt(101, -1.8, 0)
  T.check(r1 and r2 and r1.lateral * r2.lateral < 0, 'fixture: the second segment runs the opposite way')
  T.check(R.contactForSample({ x = 99, y = -1.8, z = 0 }, r1, { x = 101, y = -1.8, z = 0 }, r2) == nil,
    'keeping the lane over a node where the segments turn round: no crossing')
  -- A tyre placed on the kept segment gets what a lookup there gives, also where the road widens.
  nodes.a.links.b.outRadius = 5
  for _, p in ipairs({ { 30, 2.5 }, { 80, -4 }, { 150, 3.9 }, { 199, -0.2 } }) do
    local x, y = p[1], p[2]
    local seg = N.rumbleLineAt(x < 100 and 10 or 110, 0, 0)
    local kept = {}
    local on, past = R.roadOnSegment(seg, x, y, kept)
    local asked = N.rumbleLineAt(x, y, 0)
    T.check(on and past == 0, 'the kept segment covers the tyre at ' .. x)
    T.near(kept.lateral, asked.lateral, 1e-9, 'kept segment: lateral at ' .. x)
    T.near(kept.halfWidth, asked.halfWidth, 1e-9, 'kept segment: half-width at ' .. x)
  end
  local _, past = R.roadOnSegment(N.rumbleLineAt(10, 0, 0), 103, 0, {})
  T.near(past, 3, 1e-9, 'past the end of the segment')
  T.check(not N.rumbleLineAt(50, 12, 0) and N.rumbleLineAt(50, 12, 0, R.PROBE_MARGIN_M), 'the car probe reaches further')
  map = was
end

local state = { started = false, inFlight = false, attempts = 0, retryAt = 0, deadline = 0 }
local attempts = 0
local failedQueue = R.advanceSensorStart(state, 0, function() attempts = attempts + 1; return false end)
T.check(not failedQueue and attempts == 1 and state.retryAt == R.SENSOR_RETRY_DELAY_S,
  'failed sensor command is retried after bounded delay')
R.advanceSensorStart(state, R.SENSOR_RETRY_DELAY_S - 0.01, function() attempts = attempts + 1; return true end)
T.check(attempts == 1, 'sensor retry is not busy-looped before delay')
R.advanceSensorStart(state, R.SENSOR_RETRY_DELAY_S, function() attempts = attempts + 1; return true end)
T.check(state.inFlight and attempts == 2, 'sensor startup command is retried')
R.advanceSensorStart(state, state.deadline, function() attempts = attempts + 1; return true end)
T.check(attempts == 2 and state.retryAt == state.deadline + R.SENSOR_RETRY_DELAY_S,
  'missing first report schedules a bounded retry')
R.advanceSensorStart(state, state.retryAt, function() attempts = attempts + 1; return true end)
R.confirmSensorStart(state)
T.check(state.started and not state.inFlight and state.attempts == 0,
  'first valid sensor report confirms startup and resets retries')
T.check(not R.advanceSensorStart(state, state.retryAt + 1, function() attempts = attempts + 1; return true end),
  'confirmed sensor is not started repeatedly')

-- M.update on a fake car and road. drive(fps, seconds, each): each(t) runs before every frame.
local clock, car, volume, graph = 100, nil, nil, {}
os.clockhp = function() return clock end
function simObjectExists(o) return o ~= nil end
Sim = { upcast = function(o) return o end }
local newObject = createObject
function createObject(class)
  local o = newObject(class)
  function o:setPosition(p) self.pos = p end
  function o:setVolumePitchCT(v) volume = v end
  function o:play() self.playing = true end
  function o:stop() self.playing = false end
  return o
end
local function newCar(id)
  local c = { id = id, x = 0, y = 0, z = 0, vx = 30, vy = 0, queued = {}, sensor = false }
  function c:getID() return self.id end
  function c:getPosition() return vec3(self.x, self.y, self.z) end
  function c:getVelocity() return vec3(self.vx, self.vy, 0) end
  function c:queueLuaCommand(s)
    self.queued[#self.queued + 1] = s
    self.sensor = s:find('setEnabled(true)', 1, true) ~= nil
    return true
  end
  return c
end
function getPlayerVehicle() return car end
local gone = {}           -- ids of removed cars
function getObjectByID(id) if not gone[id] and car and car.id == id then return car end end
local nav = require('beamngEarth/navgraph')
-- what a wheel at (x, y) reports: rumbleSensor.lua's format
local function wheelAt(x, y) return { 1, x, y, 0 } end
local function drive(fps, seconds, each)
  for i = 1, math.floor(fps * seconds + 0.5) do
    clock = clock + 1 / fps
    if each then each(i / fps) end
    R.update(1 / fps, graph, true)
  end
end

-- The fades take their real time at any frame rate.
for _, fps in ipairs({ 30, 60, 144, 240 }) do
  car, volume = newCar(fps), nil
  R.reset()
  local lookup = nav.rumbleLineAt
  local wheelY = 0          -- on the centre line, then in the lane
  nav.rumbleLineAt = function(x, y) return { lateral = y, halfWidth = 3.8, oneWay = false, edgeKey = 'a:b', dist = math.abs(y),
    dx = 1, dy = 0, x0 = -1000, y0 = 0, len = 1e5, r0 = 3.8, r1 = 3.8 } end
  local full, silent, from
  drive(fps, 1, function()
    if car.sensor then R.receiveWheelPositions(car.id, wheelAt(0, wheelY)) end
    if volume and not from then from = clock end
    if volume and volume >= R.VOLUME - 1e-6 then full = full or clock end
  end)
  T.check(full and math.abs(full - from - R.FADE_IN_S) < 0.05, 'fade in takes its real time at ' .. fps .. ' fps: '
    .. tostring(full and full - from))
  wheelY, from = 1.8, clock
  drive(fps, 1.5, function()
    R.receiveWheelPositions(car.id, wheelAt(0, wheelY))
    if volume <= 0 then silent = silent or clock end
  end)
  T.check(silent and math.abs(silent - from - R.CONTACT_HOLD_S - R.FADE_OUT_S) < 0.08,
    'fade out takes its real time at ' .. fps .. ' fps: ' .. tostring(silent and silent - from))
  nav.rumbleLineAt = lookup
end

-- A car removed from the world is never touched again: no call on its old object, no warning.
do
  local lookup, wasLog, wasById = nav.rumbleLineAt, log, getObjectByID
  nav.rumbleLineAt = function() return { lateral = 0, halfWidth = 3.8, oneWay = false, edgeKey = 'a:b', dist = 0,
    dx = 1, dy = 0, x0 = -1000, y0 = 0, len = 1e5, r0 = 3.8, r1 = 3.8 } end
  local warnings, touched, cars = 0, 0, {}
  log = function(level) if level == 'W' then warnings = warnings + 1 end end
  getObjectByID = function(id) return cars[id] end
  local function add(id)
    local c = newCar(id)
    cars[id] = c
    return c
  end
  local function remove(c)
    cars[c.id] = nil
    c.queueLuaCommand = function() touched = touched + 1; error('the object is gone') end
  end
  local function report()
    if car and car.sensor then R.receiveWheelPositions(car.id, wheelAt(0, 0)) end
  end

  R.reset()
  local old = add(501)
  car, volume = old, nil
  drive(60, 1, report)
  T.check(old.sensor and volume and volume > 0, 'the sound runs in the first car')
  remove(old)
  car = add(502)            -- the player switched; the old car is gone
  drive(60, 1, report)
  T.check(touched == 0 and warnings == 0, 'switched from a removed car: nothing sent to it, no warning ('
    .. touched .. ', ' .. warnings .. ')')
  T.check(car.sensor and volume > 0, '... and the new car has the sound')

  local last, state = car, nil
  local make = createObject
  createObject = function(class) state = make(class); return state end
  R.reset()
  last.queued = {}
  drive(60, 1, report)
  T.check(state and state.playing, 'the loop plays')
  remove(last)
  car = nil                 -- removed while the sound runs, no other car
  local ok = pcall(drive, 60, 1)
  T.check(ok and state and not state.playing and touched == 0 and warnings == 0,
    'the car removed while the sound runs: the loop stops, no error, no warning (' .. touched .. ', ' .. warnings .. ')')
  ok = pcall(R.reset)
  T.check(ok and touched == 0 and warnings == 0, '... and nothing on reset either')
  createObject, nav.rumbleLineAt, log, getObjectByID = make, lookup, wasLog, wasById
end

T.done('test_rumble')
