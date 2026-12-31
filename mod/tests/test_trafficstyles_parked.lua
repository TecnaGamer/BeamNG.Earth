-- Parked cars standing in a driving lane (trafficstyles/parked.lua, the pure part).
-- luajit mod/tests/test_trafficstyles_parked.lua
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local P = require('beamngEarth/trafficstyles/parked')
local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end
local function road(r, n) return { ax = 0, ay = 0, bx = 100, by = 0, r = r, n = n } end

-- Kosinskoye Shosse: a one-lane slip road, half width 1.7
local shut, lat, left = P.shuts(50, -1.5, 1, 0, road(1.7, 1))
check('one lane, 1.5 m off its middle: shut', shut and math.abs(lat - 1.5) < 1e-9 and math.abs(left - 2.2) < 1e-9)
check('one lane, 2.2 m off (the van in front of it): shut', P.shuts(50, -2.2, 1, 0, road(1.7, 1)))
check('one lane, 2.5 m off: room to get by', not P.shuts(50, -2.5, 1, 0, road(1.7, 1)))
check('one lane, at the kerb: no', not P.shuts(50, 2.8, 1, 0, road(1.7, 1)))
check('one lane, right in the middle: shut', P.shuts(50, 0, 1, 0, road(1.7, 1)))
check('one lane, wide (half width 3): a car at its edge, room beside it', not P.shuts(50, 2, 1, 0, road(3, 1)))
check('two lanes, in the right one: shut', P.shuts(50, -2.7, 1, 0, road(3.3, 2)))
check('two lanes, half over the edge: no', not P.shuts(50, -3.1, 1, 0, road(3.3, 2)))
check('two lanes, at the kerb: no', not P.shuts(50, -4.4, -1, 0, road(3.3, 2)))
check('a stall at right angles beside a lane, its nose over it: shut', P.shuts(50, 2.9, 0, 1, road(1.7, 1)))
check('a stall at right angles off the road: no', not P.shuts(50, 4.1, 0, 1, road(1.7, 1)))
check('past the end of the road: no', not P.shuts(104, 0, 1, 0, road(1.7, 1)))
check('no width known: no', not P.shuts(50, 0, 1, 0, road(0, 1)))
local s = math.sqrt(0.5)
local fx, fy = P.forward({ x = 0, y = 0, z = 0, w = 1 })
check('forward: no turn, north', fx == 0 and fy == 1)
fx, fy = P.forward({ x = 0, y = 0, z = -s, w = s })
check('forward: turned to the west (as the game does)', math.abs(fx + 1) < 1e-9 and math.abs(fy) < 1e-9)

local function N(x, y, z, r) return { pos = { x = x, y = y, z = z }, radius = r, links = {} } end
local nodes = { a = N(-20, 0, 10, 1.7), b = N(130, 0, 10, 1.7), c = N(300, 0, 10, 1.7), d = N(300, 100, 10, 1.7) }
nodes.a.links.b = { drivability = 1, lanes = '+' }
nodes.c.links.d = { drivability = 0.1, lanes = '+' }
nodes.c.links.gone = { drivability = 1, lanes = '+' }
local grid, n = P.index(nodes)
check('index: the roads the traffic uses, a missing node passed over', n == 1)
check('index: found in every square the road crosses', P.shutEdge(grid, -15, 1, 10, 1, 0) and P.shutEdge(grid, 60, 1, 10, 1, 0)
  and P.shutEdge(grid, 125, -1, 10, 1, 0))
check('index: a road on another level, no', P.shutEdge(grid, 60, 1, 17, 1, 0) == nil)
check('index: a track the traffic does not use, no', P.shutEdge(grid, 300, 50, 10, 0, 1) == nil)
check('index: nothing there, no', P.shutEdge(grid, 900, 900, 10, 1, 0) == nil)
print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
