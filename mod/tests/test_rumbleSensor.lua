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
local function nodeAt(id)
  local p = positions[id]
  if p then return p.x, p.y, p.z end
end
local out = {}
T.check(Sensor.collectWheelContacts(wheels, nodeAt, 0, 0, 1, out, 16) == 8, 'unavailable wheel node is skipped')
T.check(out[1] == 1 and out[5] == 3, 'missing sample preserves each later tyre index')
T.near(out[4], 0, 1e-9, 'front tyre contact uses radius')
T.near(out[8], 0, 1e-9, 'rear tyre contact uses radius')
-- node1 and node2 are the hub's two ends: the tyre is between them, not at one of them.
positions.inner, positions.outer = { x = 0, y = 0.7, z = 0.3 }, { x = 0, y = 0.9, z = 0.3 }
Sensor.collectWheelContacts({ { node1 = 'inner', node2 = 'outer', radius = 0.3 } }, nodeAt, 0, 0, 1, out, 16)
T.near(out[3], 0.8, 1e-9, 'the contact is under the middle of the hub')

local previousObj = obj
obj = setmetatable({}, { __index = function() error('disabled sensor touched vehicle API') end })
local ok = pcall(Sensor.updateGFX, 1 / 60)
T.check(ok, 'disabled sensor frame returns without querying the vehicle')
obj = previousObj

T.done('test_rumbleSensor')
