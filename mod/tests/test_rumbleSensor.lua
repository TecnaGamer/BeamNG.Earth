-- Tests stable per-wheel sample identity and the disabled fast path for rumbleSensor.lua.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local Sensor = dofile(dir .. '/../beamng_earth/lua/vehicle/extensions/beamngEarth/rumbleSensor.lua')

local wheels = {
  A = { node1 = 'front-left', radius = 0.5 },
  B = { node1 = 'unavailable', radius = 0.5 },
  C = { node1 = 'rear-left', radius = 0.5 },
}
local positions = {
  ['front-left'] = { x = 1, y = 2, z = 0.5 },
  ['rear-left'] = { x = 3, y = 4, z = 0.5 },
}
local samples = Sensor.collectWheelContacts(wheels, function(id) return positions[id] end,
  { x = 0, y = 0, z = 1 }, 16)
T.check(#samples == 2, 'unavailable wheel node is skipped')
T.check(samples[1] and samples[1].index == 1 and samples[2] and samples[2].index == 3,
  'missing sample preserves each later tyre index')
if samples[1] then T.near(samples[1].z, 0, 1e-9, 'front tyre contact uses radius') end
if samples[2] then T.near(samples[2].z, 0, 1e-9, 'rear tyre contact uses radius') end

local previousObj = obj
obj = setmetatable({}, { __index = function() error('disabled sensor touched vehicle API') end })
local ok = pcall(Sensor.updateGFX, 1 / 60)
T.check(ok, 'disabled sensor frame returns without querying the vehicle')
obj = previousObj

T.done('test_rumbleSensor')
