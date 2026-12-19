-- luajit mod/tests/test_tour.lua  (the junction tour, tour.lua: beamngEarth_tour; fork issue #224)
-- The drive picked through a junction on a navgraph and its levels; the tour's steps against a fake game (the car on the
-- road as the game has it, in a legal lane, started again from the next point when the game sets it down elsewhere or
-- the AI does not get going, the waits for the roads, the navgraph and the road's surface); the eval set read (both kinds
-- of entry, the light junctions first); the console's start: the set asked of the server, the tour from the answer.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
local geodesy = require('beamngEarth/geodesy')
local tour = require('beamngEarth/tour')

-- a navgraph builder: road(prefix, points, oneWay, z): nodes prefix1..n along points, linked in order
local nodes
local function road(prefix, pts, oneWay, z)
  local prev
  for i, p in ipairs(pts) do
    local n = p.name or (prefix .. i)
    nodes[n] = nodes[n] or { pos = { x = p[1], y = p[2], z = z or 0 }, links = {} }
    if prev then nodes[prev].links[n] = { drivability = 1, oneWay = oneWay or false, inNode = prev } end
    prev = n
  end
end
-- points every step from (x0, y0) to (x1, y1); join names the one at the origin
local function line(x0, y0, x1, y1, step, join)
  local out, L = {}, math.sqrt((x1 - x0) ^ 2 + (y1 - y0) ^ 2)
  local n = math.floor(L / step + 0.5)
  for i = 0, n do
    local x, y = x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n
    local p = { x, y }
    if join and math.abs(x) < 1e-6 and math.abs(y) < 1e-6 then p.name = join end
    out[#out + 1] = p
  end
  return out
end
local function pos(n) local p = nodes[n].pos; return p.x, p.y, p.z end

-- the fake game
local calls, car, layers, moves, roadsIn, graphIn, lane, shove, roadsWhy
local anchor = {
  geodeticToWorld = function(self, lat, lon, h) return 0, 0, 0 end,
  worldToGeodetic = function(self, x, y, z) return 42 + y / 111320, 13 + x / 82000, 0 end,
}
local ctx = {
  anchor = function() return anchor end,
  ready = function() return true end,
  teleport = function(lat, lon, name) calls[#calls + 1] = 'teleport ' .. name; return true end,
  roadsReady = function() return roadsIn, not roadsIn and roadsWhy or nil end,
  nodes = function(x, y, r) if graphIn then return nodes end end,
  car = function() return car end,
  surfaces = function(x, y, top, bottom)
    local out = {}
    for _, h in ipairs(layers) do if h <= top and h >= bottom then out[#out + 1] = h end end
    table.sort(out, function(p, q) return p > q end)
    return out
  end,
  laneOffset = function(ns, a, b) calls[#calls + 1] = 'lane ' .. a .. '>' .. b; return lane end,
  place = function(p, d)
    calls[#calls + 1] = string.format('place %.0f %.1f %.1f', p.x, p.y, p.z)
    car.pos = { x = p.x + shove, y = p.y, z = p.z }
  end,
  drive = function(names, dest, label)
    calls[#calls + 1] = 'gps ' .. label
    calls[#calls + 1] = 'drive ' .. #names
    if moves then
      local e = nodes[names[#names]].pos
      car.pos = { x = e.x, y = e.y, z = e.z }         -- (it gets there)
    end
  end,
  stopAi = function() calls[#calls + 1] = 'stop' end,
  gpsClear = function() calls[#calls + 1] = 'gps clear' end,
  say = function() end,
  log = function(level, msg) calls[#calls + 1] = 'log ' .. msg end,
}

local function fresh()
  if tour.running() then tour.stop('test') end
  nodes = {}
  calls, car, layers, moves, roadsIn, graphIn, lane, shove, roadsWhy = {}, { pos = { x = 0, y = 0, z = 0 }, speed = 10 },
    { 0 }, true, true, true, nil, 0, nil
end
local function straight()
  fresh()
  road('w', line(-300, 0, 0, 0, 20, 'J'))
  road('e', line(0, 0, 300, 0, 20, 'J'))
end
local function run(list, steps, each)
  tour.begin(ctx, list)
  calls = {}
  for i = 1, steps do
    if not tour.running() then break end
    if i == 2 or i == 40 then tour.onAnchor() end
    if each then each(i) end
    tour.update(0.25)
  end
end
local function count(prefix)
  local n = 0
  for _, c in ipairs(calls) do if c:sub(1, #prefix) == prefix then n = n + 1 end end
  return n
end
local function only(prefix)
  local out = {}
  for _, c in ipairs(calls) do if c:sub(1, #prefix) == prefix then out[#out + 1] = c end end
  return out
end
local function notLogs()
  local out = {}
  for _, c in ipairs(calls) do if c:sub(1, 4) ~= 'log ' then out[#out + 1] = c end end
  return out
end
local function logged(text)
  local n = 0
  for _, c in ipairs(calls) do if c:sub(1, 4) == 'log ' and c:find(text, 1, true) then n = n + 1 end end
  return n
end
local function places()
  local out = {}
  for _, c in ipairs(only('place')) do
    local x, y, z = c:match('^place (%S+) (%S+) (%S+)$')
    out[#out + 1] = { tonumber(x), tonumber(y), tonumber(z) }
  end
  return out
end
local function one() return { { name = 'one', lat = 42, lon = 13 } } end
local function two() return { { name = 'one', lat = 42, lon = 13 }, { name = 'two', lat = 42, lon = 13 } } end

-- the drive through a T junction: straight on, from well before it to well past it, one way along
do
  fresh()
  road('w', line(-300, 0, 0, 0, 20, 'J'))
  road('e', line(0, 0, 300, 0, 20, 'J'))
  road('s', line(0, 0, 0, 300, 20, 'J'))      -- (the side road north)
  local dv = tour.pick(nodes, 'J')
  local ax, ay = pos(dv.names[1])
  local bx, by = pos(dv.names[#dv.names])
  local hasJ, xs = false, {}
  for _, n in ipairs(dv.names) do hasJ = hasJ or n == 'J'; xs[#xs + 1] = (pos(n)) end
  T.check(hasJ, 'the drive goes through the junction')
  T.check(math.abs(ay) < 1e-6 and math.abs(by) < 1e-6, 'on the through road, not the side road')
  T.check(math.abs(ax) > 100 and math.abs(bx) > 100 and ax * bx < 0, 'from well before it to well past it')
  local up, down = true, true
  for i = 2, #xs do up = up and xs[i] >= xs[i - 1]; down = down and xs[i] <= xs[i - 1] end
  T.check(up or down, 'one way along, no U turn')
end

-- a one-way road is driven its way
do
  fresh()
  road('a', line(300, 0, 0, 0, 20, 'J'), true)     -- one way, east to west
  road('b', line(0, 0, -300, 0, 20, 'J'), true)
  local dv = tour.pick(nodes, 'J')
  T.check((pos(dv.names[1])) > 100 and (pos(dv.names[#dv.names])) < -100, 'a one-way road: east to west')
end

-- an overpass is driven on both levels
do
  fresh()
  road('w', line(-300, 0, 0, 0, 20, 'J'))
  road('e', line(0, 0, 300, 0, 20, 'J'))
  road('n', line(0, -300, 0, 300, 20), false, 7)   -- (over it, 7 m up, not linked)
  local drives = tour.drives(nodes, { x = 0, y = 0, z = 0 }, 40)
  T.check(#drives == 2, 'an overpass: two drives')
  local _, _, z1 = pos(drives[1].root)
  local _, _, z2 = pos(drives[2].root)
  T.check(math.min(z1, z2) == 0 and math.max(z1, z2) == 7, 'one on each level')
end

-- the tour drives each junction and ends: the GPS set before the AI drives, the AI off and the GPS cleared at the end
do
  straight()
  run(two(), 400)
  local c = notLogs()
  T.check(not tour.running(), 'the tour ended')
  T.check(c[1] == 'teleport Junction: one', 'teleported to the first')
  local tps = only('teleport')
  T.check(#tps == 2 and tps[2] == 'teleport Junction: two', 'then to the second')
  T.check(count('drive') == 2, 'one drive a junction')
  local gpsAt, driveAt
  for i, x in ipairs(c) do
    if x == 'gps Junction: one' and not gpsAt then gpsAt = i end
    if x:sub(1, 5) == 'drive' and not driveAt then driveAt = i end
  end
  T.check(gpsAt and driveAt and gpsAt < driveAt, 'the GPS set before the AI drives')
  T.check(c[#c - 1] == 'stop' and c[#c] == 'gps clear', 'the AI off and the GPS cleared at the end')
end

-- the car is put on the road as the game has it: graded 2 m over the graph, a deck 9 m up, the ground under
do
  straight()
  layers = { -6, 2, 9 }
  run(one(), 400)
  local ps = places()
  T.check(#ps == 1 and math.abs(ps[1][3] - (2 + tour.PLACE_UP_M)) < 0.051, 'on the graded road, not in it, not on the deck')
end

-- the car goes on the road nearest its start: the road 12 m over the graph's node, the ground 40 m under
do
  straight()
  layers = { -40, 12 }
  run(one(), 400)
  local ps = places()
  T.check(#ps == 1 and math.abs(ps[1][3] - (12 + tour.PLACE_UP_M)) < 0.051, 'on the road, wherever it is')
end

-- nothing built there yet: no drop, the car waits for it
do
  straight()
  layers = {}
  run(one(), 400, function(i) if i == 120 then layers = { 0 } end end)
  local ps = places()
  T.check(#ps == 1 and ps[1][2] == 0 and math.abs(ps[1][3] - tour.PLACE_UP_M) < 0.051, 'put once the road is there')
  T.check(count('drive') == 1, 'and driven')
end

-- after a teleport the map holds the old anchor's graph until the new one is applied: no drive picked from it
do
  straight()
  graphIn = false
  run(one(), 400, function(i) if i == 160 then graphIn = true; calls[#calls + 1] = 'graph in' end end)
  local graphAt, placeAt
  for i, c in ipairs(calls) do
    if c == 'graph in' then graphAt = i end
    if c:sub(1, 5) == 'place' and not placeAt then placeAt = i end
  end
  T.check(count('drive') == 1 and graphAt and placeAt and graphAt < placeAt,
    'the drive picked once the graph is the current anchor\'s')
end

-- a drive with no road at its start is left out: each junction tried, then the next
do
  straight()
  layers = {}
  run(two(), 2000)
  T.check(not tour.running(), 'the tour ended')
  T.check(count('place') == 0 and count('drive') == 0, 'nothing placed, nothing driven')
  T.check(logged('drive 1: no road surface at its start') == 2, 'each junction tried, then the next')
end

-- the roads reload while the car drives: the navgraph's nodes are new ones, the drive's own end goes on
do
  straight()
  moves = false
  run(two(), 2000, function(i) if i == 60 then nodes = {} end end)
  T.check(not tour.running(), 'the tour ended')
  T.check(#only('teleport') == 2, 'both junctions')
  T.check(logged('junction tour stopped: all junctions driven') == 1, 'all junctions driven')
end

-- a first visit's roads, a busy server: 150 s before Earth has them, waited for
do
  straight()
  roadsIn = false
  run(one(), 2000, function(i) if i == 600 then roadsIn = true end end)
  T.check(count('drive') == 1 and not tour.running(), 'driven once the roads are in')
end

-- roads that never come are left after ROADS_MAX_S
do
  straight()
  roadsIn = false
  run(two(), 4000)
  T.check(not tour.running() and count('drive') == 0, 'nothing driven')
  T.check(logged('the roads round it not in after 300 s') == 2, 'each junction left')
end

-- a graph with no way through the junction (a dead end: Mount Fuji's car park, its snow shed cut out of the graph): the
-- next junction at once, not after LOAD_MAX_S (fork issue #241: the tour stood 60 s at each)
do
  fresh()
  road('w', line(-300, 0, 0, 0, 20, 'J'))
  local last
  run(two(), 2000, function(i) last = i end)
  T.check(not tour.running() and count('drive') == 0 and count('place') == 0, 'a dead end: nothing driven, the tour ended')
  T.check(logged('done (no drive through it on the navgraph)') == 2, 'each junction said to have no drive')
  -- (step 2: the first teleport lands, step 40: the second; 0.25 s a step: LOAD_MAX_S would be 240 steps a junction)
  T.check(last == 40, 'no wait at either: the tour ended at the second landing: step ' .. tostring(last))
end

-- the graph not in yet is still waited for (LOAD_MAX_S), a dead end or not
do
  fresh()
  road('w', line(-300, 0, 0, 0, 20, 'J'))
  graphIn = false
  run(one(), 400, function(i) if i == 160 then graphIn = true end end)
  T.check(logged('one done (no drive through it on the navgraph)') == 1 and logged('no navgraph') == 0,
    'the graph waited for, then no drive on it')
end

-- the log tells the waits: the roads after the teleport and what for, the navgraph after the roads, the car going
do
  straight()
  roadsIn, roadsWhy, graphIn = false, 'tile', false
  run(one(), 2000, function(i)
    if i == 162 then roadsWhy = 'solid' end           -- (40 s for tiles, then 20 s for a collision rebuild)
    if i == 242 then roadsIn = true end
    if i == 282 then graphIn = true end               -- (the graph 10 s after the roads)
  end)
  T.check(logged('one: the roads round it in 60 s after the teleport (40 s for road tiles the server had not sent, 20 s '
    .. 'for colliders made but not solid before the next collision rebuild)') == 1, 'the roads\' wait and what it was for')
  T.check(logged('one: the navgraph in 10 s after the roads') == 1, 'the navgraph\'s wait')
  T.check(logged('s after the drive was picked') == 1, 'the wait for the road\'s surface at the start')
  T.check(logged('one, drive 1: the car going ') == 1, 'when the car got going')
  T.check(tour.waitsText({}) == '' and tour.waitsText(nil) == '' and tour.waitsText({ make = 0.2 }) == '',
    'no stage told, or under half a second: nothing said')
  T.check(tour.waitsText({ solid = 3, anchor = 1 }) == ' (1 s for the last place\'s roads to go, 3 s for colliders made '
    .. 'but not solid before the next collision rebuild)', 'in the stages\' order')
end

-- roads that never come: the log says what they waited for
do
  straight()
  roadsIn, roadsWhy = false, 'make'
  run(one(), 4000)
  T.check(logged('one done (the roads round it not in after 300 s (300 s for colliders not made yet))') == 1,
    'what the roads that never came waited for')
end

-- the eval set (server/evals/junctions.json) read: every junction, those given by xy too
do
  local fh = io.open(dir .. '/../../server/evals/junctions.json', 'rb')
  local set = J.decode(fh:read('*a'))
  fh:close()
  local out = tour.fromSet(set, geodesy)
  local got = {}
  for _, j in ipairs(out) do got[j.name] = j end
  T.check(#out == #set.junctions, 'every junction, those given by xy too')
  for _, j in ipairs(set.junctions) do
    local g = got[j.name]
    if j.at then
      T.check(g and g.lat == j.at[1] and g.lon == j.at[2], j.name .. ': at')
    else
      T.check(g and math.abs(g.lat - j.anchor[1]) < 0.02 and math.abs(g.lon - j.anchor[2]) < 0.02, j.name .. ': xy')
    end
  end
end

-- the light junctions first: by size, one without a size by its radius, those of one size in the file's order
do
  local set = { junctions = {
    { name = 'yokohama', at = { 35.46, 139.68 }, radius = 60, size = 1624 },
    { name = 'shanghai', at = { 31.23, 121.46 }, radius = 120, size = 1800 },
    { name = 'boston', at = { 42.35, -71.09 }, radius = 60, size = 288 },
    { name = 'fuji_lot', at = { 35.39, 138.73 }, radius = 60, size = 12 },
    { name = 'new_one', at = { 48.2, 16.37 }, radius = 80 },
    { name = 'perth', at = { -31.89, 115.92 }, radius = 80, size = 67 },
    { name = 'a25', at = { 49.35, 8.63 }, radius = 60, size = 45 },
    { name = 'aldo_moro', at = { 42.17, 13.83 }, radius = 60, size = 45 } } }
  local names = {}
  for _, j in ipairs(tour.fromSet(set)) do names[#names + 1] = j.name end
  T.check(table.concat(names, ' ') == 'fuji_lot a25 aldo_moro perth new_one boston yokohama shanghai',
    'the light ones first: ' .. table.concat(names, ' '))
  T.check(tour.size({ radius = 80 }) == 80 and tour.size({}) == 0, 'size: the radius, else 0')
end

-- the tour from a junction named on (the console's start('name')); an unknown name: none
do
  local list = { { name = 'a' }, { name = 'b' }, { name = 'c' } }
  local rest = tour.from(list, 'b')
  T.check(#rest == 2 and rest[1].name == 'b' and rest[2].name == 'c', 'from b on')
  T.check(tour.from(list, nil) == list, 'no name: all of them')
  T.check(tour.from(list, 'x') == nil, 'an unknown name: none')
end

-- the car is put in a legal lane: the graph's line is the road's centre, the body to the right of it (Earth's own rule)
do
  straight()
  lane = 1.75
  run(one(), 400)
  local ps = places()
  local x, y = ps[1][1], ps[1][2]
  T.check(x > 100 and math.abs(y - 1.75) < 0.06, 'westbound (the pick\'s way): to the right is north, y > 0')
  T.check(logged(string.format('the car put at (%d, 2), 1.8 m right of the graph\'s line, on the surface at 0.0 m '
    .. '(the graph: 0.0 m)', x)) == 1, 'where it was put, how far into the lane, on what: in the log')
  local lanes = only('lane')
  T.check(#lanes == 1 and lanes[1] == 'lane e11>e10', 'asked of the drive\'s first edge')
  T.check(nodes['w1'].pos.y == 0, 'the graph is not moved')
end

-- the game could not put the car where it was asked (a median there) and set it 4 m off: the drive starts again from the
-- next node along it, where it takes
do
  straight()
  shove = 4
  run(one(), 400, function()
    for _, c in ipairs(calls) do if c:match('started again') then shove = 0 end end
  end)
  local ps = places()
  T.check(#ps == 2 and ps[1][1] - ps[2][1] == 20, 'the next point along the drive (westbound)')
  T.check(logged('junction tour: one, drive 1: the game set it 4 m from where it was put: started again from the next '
    .. 'point along it') == 1, 'said in the log')
  T.check(count('drive') == 1, 'driven once')
  local c = notLogs()
  T.check(c[#c - 1] == 'stop' and c[#c] == 'gps clear', 'and ended')
  T.check(logged('one done (arrived)') == 1, 'arrived')
end

-- a start the AI does not get going from is tried once more from the next points, then left to the drive's own verdict
do
  straight()
  moves = false
  car.speed = 0
  run(one(), 2000)
  local ps = places()
  T.check(not tour.running(), 'the tour ended')
  T.check(#ps == tour.START_TRIES and ps[1][1] > ps[2][1] and ps[2][1] > ps[3][1], 'each start further along the drive')
  T.check(logged('the AI did not get it going from there: started again') == tour.START_TRIES - 1, 'started again')
  T.check(logged('junction tour: one, drive 1: the AI did not get it going from there: gone on from where the car is') == 1,
    'then gone on')
  T.check(logged('one done (stopped short)') == 1, 'the last start left to the drive\'s own stuck verdict')
end

-- the graph has the deck at 0, the game has only the ground 52 m under it: waited for (the deck comes in later); a road
-- in a cutting 8 m under the graph's height is its road
do
  straight()
  layers = { -52 }
  run(one(), 400, function(i) if i == 120 then layers = { -52, 0 } end end)
  local ps = places()
  T.check(#ps == 1 and ps[1][2] == 0 and math.abs(ps[1][3] - tour.PLACE_UP_M) < 0.051, 'put on the deck once it is in')
  T.check(count('drive') == 1, 'and driven')
  straight()
  layers = { -8 }
  run(one(), 400)
  ps = places()
  T.check(math.abs(ps[1][3] - (-8 + tour.PLACE_UP_M)) < 0.051, 'a road in a cutting: driven')
end

-- the road surface: the one nearest the graph within reach
do
  local rs, below, reach = tour.roadSurface, tour.SURFACE_BELOW_M, tour.SURFACE_REACH_M
  T.check(rs({ 2, -6, 9 }, 0) == 2, 'graded 2 m over the graph, a deck over it, the ground under: the road')
  T.check(rs({ -5, 0.5 }, 0) == 0.5, 'nearest wins')
  T.check(rs({ -52 }, 0) == nil and rs({ 12 }, 0) == 12 and rs({ 70, -52 }, 0) == nil, 'out of reach: none')
  T.check(rs({ -below }, 0) == -below and rs({ reach }, 0) == reach, 'the bounds are in reach')
  T.check(rs({}, 0) == nil and rs(nil, 0) == nil, 'nothing there: none')
end

-- the car rolls 3 m on a slope while it settles (no AI yet): not taken for set down elsewhere (checked in the first
-- frames, after the teleport applied)
do
  straight()
  local update = tour.update
  tour.update = function(dt)
    if tour.status() and tour.status():match('settle') then car.pos.x = car.pos.x + 0.3 end
    update(dt)
  end
  run(one(), 400)
  tour.update = update
  T.check(#places() == 1 and count('drive') == 1, 'put once, driven')
  T.check(logged('set it') == 0, 'not set down elsewhere')
end

-- the console's start: the set asked of the server; the tour from its answer, from the junction named on; a second
-- start while one runs refused; an answer with no set: no tour
do
  fresh()
  local sent = {}
  package.loaded['beamngEarth/net'] = { send = function(m) sent[#sent + 1] = m; return true end }
  T.check(tour._onJunctions({ set = { junctions = { { name = 'x', at = { 1, 2 } } } } }) == nil and not tour.running(),
    'an answer nobody asked for: no tour')
  local said = tour.start('b')
  T.check(#sent == 1 and sent[1].type == 'junctions', 'the set asked of the server: ' .. tostring(said))
  tour._onJunctions({ set = { junctions = { { name = 'a', at = { 1, 2 }, size = 1 }, { name = 'b', at = { 3, 4 }, size = 2 },
    { name = 'c', at = { 5, 6 }, size = 3 } } } })
  T.check(tour.running() and tour.status() == '1 of 2: b (go)', 'the tour from b on: ' .. tostring(tour.status()))
  T.check(tour.start() == 'a tour is running: beamngEarth_tour.stop() first' and #sent == 1, 'one at a time')
  tour.stop()
  T.check(not tour.running(), 'stopped')
  tour.start()
  tour._onJunctions({ error = 'server/evals/junctions.json: FileNotFoundError' })
  T.check(not tour.running(), 'no set: no tour')
  package.loaded['beamngEarth/net'] = { send = function() return false end }
  T.check(tour.start() == 'the BeamNG.Earth server is not connected', 'not connected: said')
  package.loaded['beamngEarth/net'] = nil
end

T.done('test_tour')
