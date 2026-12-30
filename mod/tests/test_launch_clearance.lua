-- The push of a respawned traffic car (navgraph.lua M.LAUNCH): the look along its road, the vehicle's answer, retries.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local N = require('beamngEarth/navgraph')

local V = {}
V.__index = V
V.__sub = function(a, b) return setmetatable({ x = a.x - b.x, y = a.y - b.y, z = a.z - b.z }, V) end
function V:length() return math.sqrt(self.x ^ 2 + self.y ^ 2 + self.z ^ 2) end
function V:normalized() local l = self:length(); return setmetatable({ x = self.x / l, y = self.y / l, z = self.z / l }, V) end
function V:dot(o) return self.x * o.x + self.y * o.y + self.z * o.z end
local function v(x, y, z) return setmetatable({ x = x, y = y, z = z or 0 }, V) end

vec3 = v
log = function(_, _, m) print('log: ' .. tostring(m)) end

local function road(points, edges)
  local nodes = {}
  for name, p in pairs(points) do nodes[name] = { pos = v(p[1], p[2], p[3]), radius = 3.5, links = {} } end
  for _, e in ipairs(edges) do
    local edge = { inNode = e[1], outNode = e[2], oneWay = e[3] or false, speedLimit = 25 }
    nodes[e[1]].links[e[2]], nodes[e[2]].links[e[1]] = edge, edge
  end
  return nodes
end
local function clear(nodes, others, reach, a, b, x, y)
  return N.routeClear(nodes, a or 'a', b or 'b', x or 0, y or -1.75, reach or 100, others or {})
end

-- a: (0, 0) -> b: (40, 0) -> round a right-angle bend to c: (40, -200)
local bend = road({ a = { 0, 0 }, b = { 40, 0 }, c = { 40, -200 } }, { { 'a', 'b' }, { 'b', 'c' } })
T.check(clear(bend), 'bend: an empty road')
local ok, why = clear(bend, { { 38.25, -30, 0, 2.5 } })
T.check(not ok and why == 'traffic-ahead', 'bend: a car standing in our lane round the bend')
T.check(clear(bend, { { 41.75, -30, 0, 2.5 } }), 'bend: a car in the oncoming lane round the bend')
T.check(clear(bend, { { 38.25, -120, 0, 2.5 } }), 'bend: a car past the stopping distance')
T.check(not clear(bend, { { 38.25, -67, 0, 8 } }) and clear(bend, { { 38.25, -67, 0, 2.5 } }),
  'bend: the back of a long truck counts, not its middle')
T.check(clear(bend, { { 38.25, -30, 6, 2.5 } }), 'bend: a car on a bridge above')
T.check(clear(bend, { { -8, -1.75, 0, 2.5 } }), 'a car behind')

-- the game's own map: each link on one of its two nodes only, the joints both ways beside it (map.getGraphpath)
do
  local one = road({ a = { 0, 0 }, b = { 40, 0 }, c = { 40, -200 }, d = { 40, -400 } }, { { 'a', 'b' }, { 'b', 'c' }, { 'c', 'd' } })
  local ways = {}
  for n, q in pairs(one) do ways[n] = {}; for k in pairs(q.links) do ways[n][k] = 1 end end
  one.b.links.a, one.b.links.c, one.c.links.d = nil, nil, nil       -- (kept: a-b on a, b-c on c, c-d on d)
  local function look(others, reach) return N.routeClear(one, 'a', 'b', 0, -1.75, reach or 100, others or {}, ways) end
  T.check(look(), 'links on one node only: the road goes on')
  T.check(look(nil, 300), 'links on one node only: ... past the next node too')
  local ok1, why1 = look({ { 38.25, -30, 0, 2.5 } })
  T.check(not ok1 and why1 == 'traffic-ahead', 'links on one node only: a car round the bend')
  local ok2, why2 = look(nil, 600)
  T.check(not ok2 and why2 == 'road-ends', 'links on one node only: the real end of the road')
  one.c.links.b.oneWay, one.c.links.b.inNode, one.c.links.b.outNode = true, 'c', 'b'
  T.check(not look(), 'links on one node only: a one-way road against us is no way on')
end
T.check(not clear(bend, { { 20, -1.75, 0, 2.5 } }), 'a car straight ahead')
ok, why = clear(bend, nil, 300)
T.check(not ok and why == 'road-ends', 'the loaded road ends within the stopping distance')
T.check(clear(bend, nil, 100, 'c', 'b', 41.75, -150), 'the other way round')

-- a fork: both ways are looked at; a one-way road that comes in is no way on
local fork = road({ a = { 0, 0 }, b = { 40, 0 }, c = { 300, 0 }, d = { 280, 140 }, e = { 40, 100 } },
  { { 'a', 'b' }, { 'b', 'c' }, { 'b', 'd', true }, { 'e', 'b', true } })
T.check(clear(fork), 'fork: clear both ways')
local l = math.sqrt(240 ^ 2 + 140 ^ 2)
local ux, uy = 240 / l, 140 / l
T.check(not clear(fork, { { 40 + 40 * ux + 1.75 * uy, 40 * uy - 1.75 * ux, 0, 2.5 } }), 'fork: a car on the ramp')
T.check(clear(fork, { { 40 - 1.75, 60, 0, 2.5 } }), 'fork: a car on the one-way road that joins here')
-- a ring road without an end, and a net bigger than the look ahead
local ring = road({ a = { 0, 0 }, b = { 20, 0 }, c = { 20, 20 }, d = { 0, 20 } },
  { { 'a', 'b' }, { 'b', 'c' }, { 'c', 'd' }, { 'd', 'a' } })
T.check(clear(ring, nil, 5000) ~= nil, 'a ring road: the look ahead comes to an end')
local limit = N.LAUNCH_WALK_NODES
N.LAUNCH_WALK_NODES = 1
ok, why = clear(bend)
T.check(not ok and why == 'road-unknown', 'more road than the look ahead covers: unknown, no push')
N.LAUNCH_WALK_NODES = limit
T.check(select(2, clear(bend, nil, 100, 'a', 'x')) == 'road-unknown', 'an edge the map does not have')
T.check(N.launchReach(25) > 25 ^ 2 / 8 + 25, 'the reach: reacting, braking and a gap')

-- through M.update: sent, answered by the vehicle, asked again, given up
local now = 1000
os.clock = function() return now end
local world = { nodes = road({ a = { 0, 0 }, b = { 400, 0 }, c = { 800, 0 } }, { { 'a', 'b' }, { 'b', 'c' } }) }
readFile, writeFile, jsonEncode = function() return '{}' end, function() end, function() return '{}' end
jsonDecode = function() return { nodes = { a = { 0, 0, 0, 3.5 }, b = { 400, 0, 0, 3.5 }, c = { 800, 0, 0, 3.5 } },
  edges = { { 'a', 'b', 0, 1, 1, 25, 0.8, 4 }, { 'b', 'c', 0, 1, 1, 25, 0.8, 4 } } } end
path = { getPathLevelInfo = function() return '' end }
map = { reset = function() end, getMap = function() return world end, findClosestRoad = function() return 'a', 'b' end }
local cars, sent, ids = {}, {}, { 101, 102 }
local function object(id)
  local c = cars[id]
  return c and { getId = function() return id end, getActive = function() return true end, getPosition = function() return c.pos end,
    getVelocity = function() return v(0, 0) end, getDirectionVector = function() return v(1, 0) end,
    queueLuaCommand = function(_, cmd) if cmd:find('canLaunch', 1, true) then sent[id] = cmd end end }
end
getObjectByID = object
be = { getPlayerVehicleID = function() return -1 end, queueAllObjectLua = function() end, sendToMailbox = function() end,
  getObjectCount = function() return #ids end, getObject = function(_, i) return object(ids[i + 1]) end }
gameplay_traffic = { getState = function() return 'on' end, forceTeleport = function() end,
  getTrafficData = function() return { [101] = { isAi = true, state = 'active', respawnCount = cars[101].rc } } end,
  getTrafficList = function() return { 101 } end }
local box = { -2000, -2000, 2000, 2000 }
N.GUARD_S = 1e9
cars[101], cars[102] = { pos = v(10, -1.75), rc = 0 }, { pos = v(60, -1.75) }
T.check(N.onMessage({ anchorId = 1, path = 'x', serial = 1 }, 1), 'the graph')
N.update(1, box)
now = now + 1; N.update(1, box)
local function respawn() cars[101].rc = cars[101].rc + 1; sent = {}; now = now + 0.2; N.update(1, box); now = now + 0.5; N.update(1, box) end
local function request() return sent[101] and tonumber(sent[101]:match('onSpawnLaunch%(%%d,(%d+)')) end
local st = function() return N.status() end
respawn()
T.check(not sent[101] and (st().launchSkipReasons or {})['traffic-ahead'] == 1, 'a car standing ahead: no push sent')
now = now + 0.2; N.update(1, box)
T.check(st().launchSkipped == 1, 'not asked again before LAUNCH_RETRY_S')
cars[102].pos = v(60, 1.75)
now = now + 0.4; N.update(1, box)
local first = request()
T.check(first ~= nil, 'the lane clear: sent')
N.onSpawnLaunch(101, first, false, 'ai-not-driving')
sent = {}; now = now + 0.2; N.update(1, box)
T.check(not sent[101], 'refused by the vehicle: not asked again at once')
now = now + 0.4; N.update(1, box)
local second = request()
T.check(second and second ~= first, 'then asked again')
N.onSpawnLaunch(101, first, true, 'launched')
T.check((st().launches or 0) == 0, 'a late answer to an earlier request counts for nothing')
N.onSpawnLaunch(101, second, true, 'launched')
sent = {}; now = now + 1; N.update(1, box)
T.check(st().launches == 1 and not sent[101], 'launched once, and done')
respawn()
N.onSpawnLaunch(101, request(), false, 'impact-detector')
sent = {}; now = now + 1; N.update(1, box)
T.check(not sent[101], 'a car that must not be pushed is not asked again')
respawn()
now = now + N.LAUNCH_TIMEOUT_S; sent = {}; N.update(1, box)
now = now + 1; N.update(1, box)
T.check(not sent[101] and st().launchExpired == 1, 'no answer at all: given up after LAUNCH_TIMEOUT_S')
T.done('test_launch_clearance')
