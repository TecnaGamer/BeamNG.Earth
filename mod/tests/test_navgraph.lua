-- luajit mod/tests/test_navgraph.lua  (the server's road graph as the stock map's custom node table)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
function vec3(x, y, z) return { x = x, y = y, z = z } end
local N = require('beamngEarth/navgraph')

do      -- the graph in the game's map: its anchor's, and over the place asked about
  local a = { anchor = 3, serial = 1, box = { -500, -500, 500, 500 } }
  T.check(N.covers(a, 3, 0, 0, 200), 'the current anchor graph round the place')
  T.check(not N.covers(a, 2, 0, 0, 200), 'another anchor graph (the map keeps the old one after a teleport)')
  T.check(not N.covers(a, 3, 400, 0, 200), 'the place not inside its clip')
  T.check(not N.covers(nil, 3, 0, 0, 200), 'no graph applied yet')
  T.check(N.covers({ anchor = 3, box = {} }, 3, 9000, 0, 200), 'an unclipped graph covers all')
  T.check(not N.appliedCovers(3, 0, 0, 10), 'nothing applied in the tests')
end
T.check(N.lanes(2, 1, false) == '-++' and N.lanes(2, 1, true) == '++-' and N.lanes(1, 0, false) == '+',
  'lanes: against first for right-hand traffic')
-- A sub-metre seam on the same carriageway must not force a separate lane adjustment.
do
  local function seam()
    return { nodes = { a = { 0, 0, 0, 10 }, b = { 50, 0, 0, 10 }, c = { 50.34, 0, 0, 10 },
      d = { 100, 0, 0, 10 } }, edges = { { 'a', 'b', 1, 5, 0, 20.62, 1, 10, 10, 30.6 },
      { 'b', 'c', 1, 5, 0, 19.44, 1, 10, 10 }, { 'c', 'd', 1, 5, 0, 19.44, 1, 10, 10 } } }
  end
  local g = seam()
  local ns, count, edges = N.toNodes(g, nil, 0, false)
  T.check(count == 3 and edges == 2 and not ns.b and ns.a.links.c == ns.c.links.a,
    'an isolated short same-lane seam is contracted without disconnecting the road')
  local e = ns.a.links.c
  T.check(e and e.inNode == 'a' and e.outNode == 'c' and e.outPos == ns.c.pos
    and e.outRadius == 10 and e.posted == 30.6 and e.speedLimit == 20.62,
    'the joined incoming edge retains its direction, widths and speed metadata')
  T.check(g.nodes.b ~= nil and g.edges[1][2] == 'b', 'compaction leaves the cached raw graph unchanged')
  local variants = {
    { 'a real junction', function(g) g.nodes.x = { 50, 50, 0, 4 }; g.edges[4] = { 'b', 'x', 1, 1, 0, 10, 1, 4 } end },
    { 'a clipped junction arm', function(g) g.nodes.x = { 500, 50, 0, 4 }; g.edges[4] = { 'b', 'x', 1, 1, 0, 10, 1, 4 } end },
    { 'a signalled junction', function(g) g.signals = { { j = 'b', app = {} } } end },
    { 'a signal approach', function(g) g.signals = { { j = 'd', app = { { 'c' } } } } end },
    { 'a lane-count change', function(g) g.edges[3][4] = 4 end },
    { 'a tapered seam', function(g) g.edges[2][9] = 8 end },
    { 'an isolated speed restriction', function(g) g.edges[2][6] = 5 end },
    { 'an isolated posted limit', function(g) g.edges[2][10] = 5 end },
    { 'a rough segment', function(g) g.edges[2][11] = true end },
    { 'a blocked segment', function(g) g.edges[2][7] = 0 end },
    { 'opposed one-way edges', function(g) g.edges[3][1], g.edges[3][2] = 'd', 'c' end },
    { 'a one-way restriction change', function(g) g.edges[3][3] = 1 - g.edges[3][3] end },
    { 'a genuine corner', function(g) g.nodes.d[2] = 50 end },
    { 'a longer segment', function(g) g.nodes.c[1] = 51.1 end },
  }
  for _, twoWay in ipairs({false, true}) do
    for _, case in ipairs(variants) do
      local g = seam()
      if twoWay then for _, e in ipairs(g.edges) do e[3], e[4], e[5] = 0, 3, 2 end end
      case[2](g)
      local ns = N.toNodes(g, { -100, -100, 200, 200 }, 0, false)
      local kept = ns.b and ns.c and ns.b.links.c
      if case[1] == 'a real junction' then kept = ns.b and ns.b.links.x and (ns.b.links.c or ns.b.links.d) end
      T.check(kept, 'preserve ' .. case[1] .. (twoWay and ' on a two-way road' or ''))
    end
  end
  local reversed = seam()
  reversed.edges[1], reversed.edges[3] = reversed.edges[3], reversed.edges[1]
  local ns = N.toNodes(reversed, nil, 0, false)
  T.check(not ns.b and ns.a.links.c and ns.c.links.d, 'edge input order does not change the retained node')
  -- Both driving directions remain legal, including asymmetric lane counts and reversed stored edge direction.
  for _, reverse in ipairs({false, true}) do
    for _, leftHand in ipairs({false, true}) do
      local g = seam()
      for _, e in ipairs(g.edges) do
        e[3], e[4], e[5], e[6], e[10] = 0, 3, 2, 20, nil
        if reverse then e[1], e[2], e[4], e[5] = e[2], e[1], e[5], e[4] end
      end
      local ns, count, edges = N.toNodes(g, nil, 0, leftHand)
      local middle = reverse and 'b' or 'c'
      local e = ns.a and ns.a.links[middle]
      T.check(count == 3 and edges == 2 and e and ns[middle].links.a == e and ns[middle].links.d,
        'a two-way seam preserves connections in both driving directions')
      T.check(e and not e.oneWay and e.lanes == N.lanes(reverse and 2 or 3, reverse and 3 or 2, leftHand)
        and e.inNode == (reverse and middle or 'a') and e.outNode == (reverse and 'a' or middle),
        'two-way lane orientation and stored edge direction survive compaction')
    end
  end
  -- Recorded natural stop: a 1.4 cm rounded seam made the stock AI plan a 0.33 m/s corner on a clear highway.
  local tiny = { nodes = { a = {-2098.96,-2504.48,654.36,3.8}, b = {-2129.23,-2527.20,652.39,3.8},
      c = {-2129.24,-2527.21,652.39,3.8}, d = {-2176.95,-2561.65,649.75,3.8} },
    edges = {{'a','b',0,1,1,27.75,1,3.8},{'b','c',0,1,1,27.78,1,3.8},{'c','d',0,1,1,27.78,1,3.8}} }
  local ns, count, edges = N.toNodes(tiny, nil, 0, false)
  T.check(count == 3 and edges == 2 and not ns.b and ns.a.links.c and ns.c.links.d,
    'the captured two-way rounding seam no longer reaches the vehicle AI')
  -- Changing origin can round that seam to coincident points or an arbitrary centimetre-scale heading.
  for _, twoWay in ipairs({false, true}) do
    for _, offset in ipairs({{0,0,0}, {0,0.01,0}, {0,0.04,0}, {0.01,-0.01,0.01}}) do
      local g = seam(); g.nodes.c = {50+offset[1],offset[2],offset[3],10}
      if twoWay then for _, e in ipairs(g.edges) do e[3],e[4],e[5] = 0,3,2 end end
      local ns, count = N.toNodes(g, nil, 0, false)
      T.check(count == 3 and not ns.b and ns.a.links.c and ns.c.links.d,
        'centimetre-scale rounding cannot turn a continuous road into an AI corner')
    end
    local g = seam(); g.nodes.c = {50,0.06,0,10}
    if twoWay then for _, e in ipairs(g.edges) do e[3],e[4],e[5] = 0,3,2 end end
    T.check(N.toNodes(g,nil,0,false).b ~= nil, 'larger lateral geometry retains the existing heading checks')
    g.nodes.c = {50,0,0,10}; g.nodes.d[2] = 50
    T.check(N.toNodes(g,nil,0,false).b ~= nil, 'coincident points do not remove a genuine road corner')
  end
end
do
  local rg = { nodes = { a = { 0, 0, 0, 4 }, b = { 40, 0, 0, 4 } },
    edges = { { 'a', 'b', 0, 1, 1, 20, 1, 4, nil, nil, false, true } } }
  local rn = N.toNodes(rg, nil, 60, false)
  T.check(rn.a.links.b.rumble == true, 'rumble-line eligibility survives graph decoding')
end

local g = {
  nodes = { a = { 0, 0, 1, 4 }, b = { 50, 0, 1, 4 }, c = { 100, 0, 1, 3 }, far = { 5000, 0, 1, 3 } },
  edges = { { 'a', 'b', 0, 1, 1, 11.2, 0.8, 4 }, { 'b', 'c', 1, 1, 0, 8.9, 0.8, 3 }, { 'c', 'far', 0, 1, 1, 11.2, 1, 3 },
            { 'b', 'a', 0, 1, 1, 11.2, 0.8, 4 } },
}
local nodes, nn, ne, cuts = N.toNodes(g, { -500, -500, 500, 500 }, 60, false)
T.check(nn == 3 and ne == 2 and not nodes.far, 'clipped to the block: the far node and its edge left out')
T.check(#cuts == 1 and cuts[1][1] == 100 and cuts[1][2] == 0, 'the cut: c, whose road to the far node was left out')
-- GitHub #131: a link 6.4 m up in 8 m (a bridge's first node over its junction) is left out; a steep real street not
local steep = { nodes = { j = { 0, 0, 22.7, 4 }, d = { 8, 0, 29.1, 3 }, h = { 0, 30, 33.7, 3 } },
  edges = { { 'j', 'd', 0, 1, 1, 11.2, 1, 3 }, { 'j', 'h', 0, 1, 1, 11.2, 1, 3 } } }
local sn, _, sne = N.toNodes(steep, { -500, -500, 500, 500 }, 60, false)
T.check(sne == 1 and sn.j.links.h and not sn.j.links.d, 'a link steeper than MAX_GRADE left out; 37 % kept: ' .. sne)
-- a halo (route planning past the box): the far node kept, the cut still at the box's edge
do
  local hn, hnn, hne, hcuts = N.toNodes(g, { -500, -500, 500, 500 }, 60, false, nil, 5000)
  T.check(hnn == 4 and hne == 3 and hn.far ~= nil, 'halo: the node past the box kept, its road too')
  T.check(#hcuts == 1 and hcuts[1][1] == 100, 'halo: the cut stays where the box ends (c)')
end
-- the fast roads' halo (Montana's I-94 / I-90, 2026-11-05): a motorway's nodes kept past the box, a street's not
do
  local fg = {
    nodes = { a = { 0, 0, 1, 4 }, b = { 400, 0, 1, 4 }, m = { 700, 0, 1, 4 }, m2 = { 1200, 0, 1, 4 },
              s = { 400, 300, 1, 3 }, s2 = { 700, 300, 1, 3 } },
    edges = { { 'a', 'b', 1, 2, 0, 29.1, 1, 4 }, { 'b', 'm', 1, 2, 0, 29.1, 1, 4 }, { 'm', 'm2', 1, 2, 0, 29.1, 1, 4 },
              { 'b', 's', 0, 1, 1, 11.2, 0.8, 3 }, { 's', 's2', 0, 1, 1, 11.2, 0.8, 3 } },
  }
  local box = { -500, -500, 500, 500 }
  local fn, _, _, fcuts = N.toNodes(fg, box, 60, false, nil, 0, 650)   -- (the halo when on: FAST_HALO_M is 0 by default)
  T.check(fn.m ~= nil and fn.m2 == nil, 'fast halo: the motorway node 200 m past the box kept, not one 700 m past')
  T.check(fn.b.links.m ~= nil, 'fast halo: its road too')
  T.check(fn.s2 == nil, 'fast halo: a street node past the box left out')
  local bn = N.toNodes(fg, box, 60, false, nil, 0, 0)
  T.check(bn.m == nil, 'no fast halo: the motorway ends at the box')
  T.check(#fcuts >= 1 and fcuts[1][1] <= 440, 'fast halo: the cut stays at the box')
end
-- GitHub #256: a placed traffic car stands in a lane of its own direction, by the edge's lanes string (the driving side
-- orders it, M.lanes), wherever the stock placement put it across the road
do
  local function laneAt(lanes, half, lat)       -- (the lane the vehicle AI reads at lat m left of the line)
    local w = 2 * half / #lanes
    local i = math.max(1, math.min(#lanes, math.floor((half - lat) / w) + 1))
    return lanes:sub(i, i)
  end
  local bad = {}
  for _, leftHand in ipairs({ false, true }) do
    for _, lc in ipairs({ { 1, 1 }, { 2, 1 }, { 1, 2 }, { 2, 2 }, { 3, 2 }, { 2, 0 }, { 1, 0 } }) do
      local lanes = N.lanes(lc[1], lc[2], leftHand)
      local half = 1.75 * #lanes
      for _, along in ipairs({ true, false }) do
        for k = -20, 20 do
          local lat = half * k / 20
          local fixed, flip = N.laneFix(lanes, half, lat, along)
          local at = fixed or lat
          flip = fixed and flip
          local way = (along ~= (flip == true)) and '+' or '-'
          if laneAt(lanes, half, at) ~= way or (flip and lanes:find(along and '+' or '-', 1, true))
            or (not fixed and laneAt(lanes, half, lat) ~= (along and '+' or '-')) then
            bad[#bad + 1] = string.format('%s %s along=%s lat=%.2f -> %s', tostring(leftHand), lanes,
              tostring(along), lat, tostring(fixed))
          end
        end
      end
    end
  end
  T.check(#bad == 0, 'lane rule: every car ends in a lane of its own direction, both driving sides: '
    .. table.concat(bad, '; ', 1, math.min(#bad, 4)))
  -- driving on the left (Japan, the UK): a car going in -> out on a two-lane road keeps left of the line, one coming
  -- the other way keeps left of its own way (right of the line); on the right it is the mirror
  local lh, rh = N.lanes(1, 1, true), N.lanes(1, 1, false)
  T.check(N.laneFix(lh, 3.5, 1.75, true) == nil and N.laneFix(lh, 3.5, -1.75, false) == nil,
    'left-hand traffic: cars in their own lanes stay')
  T.check(N.laneFix(lh, 3.5, -1.75, true) == 1.75 and N.laneFix(lh, 3.5, 1.75, false) == -1.75,
    'left-hand traffic: a car in the oncoming lane goes to the left of its way')
  T.check(N.laneFix(rh, 3.5, 1.75, true) == -1.75 and N.laneFix(rh, 3.5, -1.75, false) == 1.75,
    'right-hand traffic: a car in the oncoming lane goes to the right of its way')
  -- a 2 + 1 road on the left ('++-'): the line's centre is not where the ways meet; a car coming the other way 1 m
  -- right of the centre line (in the second lane going in -> out, where a centre split put it) goes to the third lane
  local lat, flip, lane = N.laneFix(N.lanes(2, 1, true), 5.25, -1.0, false)
  T.check(lat == -3.5 and flip == false and lane == 3, 'left-hand 2 + 1 road: the car against goes to its one lane')
  -- a car facing against a one-way road is turned to the road's way, in the nearest lane
  lat, flip, lane = N.laneFix('++', 3.5, 1.0, false)
  T.check(lat == 1.75 and flip == true and lane == 1, 'one-way road: a car facing against it turned round')
  T.check(N.laneFix(nil, 3.5, 0, true) == nil and N.laneFix('+-', 0, 0, true) == nil, 'lane rule: no lanes, no fix')
end
-- #256: a placed car is set at its road's speed limit times a drawn factor, slowed for each vehicle ahead in its lane
-- (to its speed LAUNCH_GAP_M short of it) and for a stop line ahead, braking at LAUNCH_DECEL
do
  local function near(a, b) return a and math.abs(a - b) < 1e-9 end
  T.check(N.LAUNCH_SHARE[1] < N.LAUNCH_SHARE[2] and N.LAUNCH_SHARE[2] <= 1 and N.LAUNCH_SHARE[1] >= 0.7,
    'launch: the factor is drawn near the limit, not over it')
  T.check(near(N.launchSpeed(29, 0.9), 26.1) and near(N.launchSpeed(29, 0.9, {}), 26.1),
    'launch: an open road, the limit times the factor (90 % of 65 mph)')
  T.check(near(N.launchSpeed(13.9, 0.85), 13.9 * 0.85), 'launch: a town street too (no floor: 30 mph roads launched)')
  T.check(N.launchSpeed(nil, 0.9) == nil and N.launchSpeed(0, 0.9) == nil, 'launch: no limit, no launch')
  local g = N.LAUNCH_GAP_M
  T.check(near(N.launchSpeed(29, 1, { { gap = g, u = 0 } }), 0), 'launch: a stopped car just ahead in the lane: a stop')
  T.check(near(N.launchSpeed(29, 1, { { gap = g, u = 12 } }), 12), 'launch: a car just ahead: its speed')
  T.check(near(N.launchSpeed(29, 1, { { gap = g + 24, u = 0 } }), math.sqrt(2 * N.LAUNCH_DECEL * 24)),
    'launch: a stopped car 24 m past the gap: what stops the car short of it')
  T.check(near(N.launchSpeed(29, 1, { { gap = g, u = -10 } }), 0), 'launch: a car coming at it in its lane: a stop')
  T.check(near(N.launchSpeed(29, 1, { { gap = N.launchLook(29), u = 0 } }), 29),
    'launch: an obstacle at the stopping distance does not slow it')
  T.check(near(N.launchSpeed(29, 1, { { gap = 400, u = 20 }, { gap = g + 6, u = 0 } }),
    math.sqrt(2 * N.LAUNCH_DECEL * 6)), 'launch: the most constraining obstacle wins')
  T.check(N.launchSpeed(120, 1) == 80, 'launch: at most 80 m/s')
  -- obstacles: a vehicle ahead in the lane (any, at its speed along the car's way), not one in the next lane or behind;
  -- a stop line of the car's way ahead, not the other way's
  local others = { { x = 40, y = 0.5, vx = 8, vy = 0 }, { x = 30, y = 3.5, vx = 0, vy = 0 },
                   { x = -20, y = 0, vx = 0, vy = 0 }, { x = 60, y = -0.3, vx = -15, vy = 0 } }
  local stops = { { x = 80, y = 1, dx = 1, dy = 0 }, { x = 70, y = 3, dx = -1, dy = 0 } }
  local ob = N.obstaclesAhead(0, 0, 1, 0, 100, others, 1.6, stops, 3.5)
  table.sort(ob, function(a, b) return a.gap < b.gap end)
  T.check(#ob == 3 and ob[1].gap == 40 and ob[1].u == 8 and ob[2].gap == 60 and ob[2].u == -15
    and ob[3].gap == 80 and ob[3].u == 0, 'launch: obstacles are the vehicles in the lane ahead and the stop line ahead')
  T.check(#N.obstaclesAhead(0, 0, 1, 0, 35, others, 1.6, stops, 3.5) == 0, 'launch: none past the look-ahead')
end
local cmd = N.spawnVelocityCommand(26.1)
T.check(cmd and cmd:find('thrusters.applyVelocity', 1, true) and cmd:find('beamngEarth_spawnMotion', 1, true)
  and cmd:find('26.100', 1, true), 'launch: the vehicle command sets the car going and spins its wheels')
local stopCmd = N.spawnVelocityCommand(0)
T.check(stopCmd and stopCmd:find('thrusters.applyVelocity', 1, true) and stopCmd:find('0.000>=1', 1, true),
  'launch: a stop is a command too (the stock respawn boost taken off), no wheel spin')
T.check(N.spawnVelocityCommand(-1) == nil and N.spawnVelocityCommand(120) == nil, 'launch: no command for -1 or 120 m/s')
-- oncoming traffic (I-94, 2026-11-05): a respawn spot on the other carriageway, 26 m left of an eastbound player
do
  local function divided(x, y)          -- eastbound carriageway at y = 0, westbound at y = 26 (one-way roads)
    if math.abs(y) <= math.abs(y - 26) then return { dist = math.abs(y), dx = 1, dy = 0, oneWay = true } end
    return { dist = math.abs(y - 26), dx = -1, dy = 0, oneWay = true }
  end
  local box = { -600, -600, 600, 600 }
  local x, y, dx, dy = N.oncomingSpot(0, 0, 1, 0, box, false, divided)
  T.check(x and x > 100 and math.abs(y - 26) <= N.ONCOMING_ON_M and dx == -1 and dy == 0,
    'oncoming: a spot on the westbound carriageway ahead, facing the player: ' .. tostring(x) .. ',' .. tostring(y))
  local function undivided(x, y) return { dist = math.abs(y), dx = 1, dy = 0, oneWay = false } end
  T.check(N.oncomingSpot(0, 0, 1, 0, box, false, undivided) == nil, 'oncoming: no other carriageway, none')
  T.check(N.oncomingSpot(0, 0, 1, 0, { -100, -600, 150, 600 }, false, divided) == nil,
    'oncoming: none past the block\'s edge')
  local lx, ly = N.oncomingSpot(0, 0, 1, 0, box, true, function(x, y)
    if math.abs(y) <= math.abs(y + 26) then return { dist = math.abs(y), dx = 1, dy = 0, oneWay = true } end
    return { dist = math.abs(y + 26), dx = -1, dy = 0, oneWay = true }
  end)
  T.check(lx and math.abs(ly + 26) <= N.ONCOMING_ON_M, 'oncoming, left-hand traffic: the other carriageway is to the right')
end
-- GitHub #353: a car ahead of a player on the move, going its way, is not respawned for the cut ahead
T.check(N.followsPlayer({ x = 200, y = 0 }, { x = 1, y = 0 }, { x = 0, y = 0 }, { x = 30, y = 0 }), 'ahead, same way')
T.check(not N.followsPlayer({ x = -200, y = 0 }, { x = 1, y = 0 }, { x = 0, y = 0 }, { x = 30, y = 0 }), 'behind: not')
T.check(not N.followsPlayer({ x = 200, y = 0 }, { x = -1, y = 0 }, { x = 0, y = 0 }, { x = 30, y = 0 }), 'oncoming: not')
T.check(not N.followsPlayer({ x = 200, y = 0 }, { x = 1, y = 0 }, { x = 0, y = 0 }, { x = 2, y = 0 }), 'player slow: not')
T.check(N.followsPlayer({ x = 200, y = 0 }, { x = 1, y = 0 }, { x = 0, y = 0 }, { x = 30, y = 0 }, 31),
  'ahead, as fast: follows')
T.check(not N.followsPlayer({ x = 200, y = 0 }, { x = 1, y = 0 }, { x = 0, y = 0 }, { x = 25, y = 0 }, 31),
  'ahead and faster: outruns the graph, not following (GitHub #855)')
T.check(N.stopReach(31) > 200 and N.stopReach(10) < 60 + 1, 'a dead end seen as far as the car needs to stop')
T.check(N.headingToCut(60, 0, 1, 0, cuts, 60), 'a car 40 m from the cut, heading for it')
T.check(not N.headingToCut(60, 0, -1, 0, cuts, 60), '... heading away from it: not')
T.check(not N.headingToCut(60, 0, 0, 1, cuts, 60), '... across: not')
T.check(not N.headingToCut(-20, 0, 1, 0, cuts, 60), '... 120 m from it: not yet')
T.check(N.headingToCut(-20, 0, 1, 0, cuts, 30 * N.CUT_S), '... at 67 mph: from 120 m')
-- GitHub #855: a car that reached the cut no longer heads for it — stopped at the dead end at an angle, or turning
-- round across the road — and is respawned at once, not after STUCK_S
T.check(N.nearCut(95, 3, cuts, N.CUT_NEAR_M), 'a car 6 m from the cut is near it, whichever way it points')
T.check(not N.nearCut(0, 0, cuts, N.CUT_NEAR_M), '... 100 m away: not')
T.check(N.cutStopped(0.2, 0, 0.98, false, true), 'stopped facing the dead end')
T.check(N.cutStopped(0.2, 0, 0.1, false, false), 'stopped mid-turn, across its road')
T.check(N.cutStopped(0.3, 0, -0.9, true, false), 'stood turned round on a one-way road')
T.check(not N.cutStopped(0.2, 0, 0.98, false, false),
  'stopped aligned with its road, facing past the cut (a red light on a through road): left alone')
T.check(not N.cutStopped(0.2, 0, nil, nil, false), 'stopped off any road the map knows, not facing a cut: left alone')
T.check(not N.cutStopped(0.3, 0, -0.9, false, false),
  'stood turned round on a two-way road: reads as ordinary oncoming traffic (uncaught, by design)')
T.check(N.cutStopped(2.0, 1.9, 0.2, false, false), 'crawling through the turn, across its road')
T.check(N.cutStopped(4, -3.8, nil, nil, false), 'backing through it')
T.check(N.cutStopped(6, 5.5, 0.2, false, false), 'turning across the road at speed (78 degrees off its axis)')
T.check(N.cutStopped(6, 5.5, -0.9, true, false), 'driving along a one-way road against it')
T.check(not N.cutStopped(8, 7.9, 0.95, false, false), 'driving on along the road: left alone')
T.check(not N.cutStopped(8, 7.9, -0.95, false, false), 'back the other way on a two-way road: left alone')
-- a long frame (0.3-5 s hitches in session logs) widens the window by the missed time at the car's speed
T.near(N.cutReach(15, false, 0), 75, 1e-9, 'reach at 15 m/s: the stopping distance')
T.near(N.cutReach(15, false, 4.5), 142.5, 1e-9, 'a 5 s frame: widened by the missed 4.5 s at 15 m/s')
T.near(N.cutReach(0, true, 0), N.CUT_FRESH_M, 1e-9, 'a fresh car standing: CUT_FRESH_M as before')
T.check(not N.headingToCut(-40, 0, 1, 0, cuts, N.cutReach(20, false, 0)),
  'a car 140 m from the cut at 20 m/s: outside the normal window')
T.check(N.headingToCut(-40, 0, 1, 0, cuts, N.cutReach(20, false, 2)),
  '... after a 2.5 s frame: the widened window still catches it')
-- built over several frames (navgraph's buildNodes: a coroutine pausing every yieldEvery items): the same tables
do
  local co = coroutine.create(function() return { N.toNodes(g, { -500, -500, 500, 500 }, 60, false, 2) } end)
  local pauses, res = 0, nil
  while true do
    local ok, r = coroutine.resume(co)
    T.check(ok, 'resumes cleanly')
    if coroutine.status(co) == 'dead' then res = r break end
    pauses = pauses + 1
  end
  T.check(pauses >= 3, 'it paused along the way: ' .. pauses)
  T.check(res[2] == nn and res[3] == ne and #res[4] == #cuts and res[1].a.links.b.speedLimit == 11.2
    and not res[1].far, 'the same nodes, edges and cuts as in one go')
end
local ab = nodes.a.links.b
T.check(ab and nodes.b.links.a == ab, 'one edge table shared by both ends (double-sided)')
T.check(ab.inNode == 'a' and ab.outNode == 'b' and ab.inPos == nodes.a.pos and ab.outPos == nodes.b.pos, 'in / out nodes and positions')
T.check(ab.speedLimit == 11.2 and ab.lanes == '-+' and not ab.oneWay and ab.inRadius == 4 and ab.outRadius == 4, 'edge fields')
local bc = nodes.b.links.c
do      -- a road narrowing to a tunnel's portal: the edge's end radii (e[8] at its in node, e[9] at its out node)
  local g2 = { nodes = { p = { 0, 0, 0, 6 }, q = { 50, 0, 0, 3 } }, edges = { { 'p', 'q', 0, 1, 1, 20, 1, 6, 3 } } }
  local n2 = N.toNodes(g2, nil, 60, false)
  local pq = n2.p.links.q
  T.check(pq.inRadius == 6 and pq.outRadius == 3, 'per-end radii: ' .. tostring(pq.inRadius) .. ' ' .. tostring(pq.outRadius))
end
T.check(bc.oneWay and bc.lanes == '+' and bc.inNode == 'b', 'one-way: in -> out is the allowed direction')
T.check(N.inside(nil, 1e9, 0, 60) and not N.inside({ 0, 0, 100, 100 }, 50, 50, 60), 'inside')

-- a new signals table keeps the junctions a car may still remember (ai.lua reads them unchecked)
local got
mapmgr = { signalsData = { j1 = { a = { { action = 2 } } }, j2 = { b = { { action = 0 } }, c = { { action = 1 } } } },
           setSignals = function(d) got = d; mapmgr.signalsData = d end }
local f = loadstring(N.setSignalsLua('{ j2 = { b = { { action = 3 } } }, j3 = { d = { { action = 0 } } } }'))
f()
T.check(got.j3.d[1].action == 0 and got.j2.b[1].action == 3, 'the new signals')
T.check(got.j1.a[1].action == 2 and got.j2.c[1].action == 1, 'old junctions / approaches kept')
mapmgr = { setSignals = function(d) got = d end }
loadstring(N.setSignalsLua('{ j9 = {} }'))()
T.check(got.j9 and not got.j1, 'no old table: the new one as is')
T.check(not N.stuck(nil, 100, 500), 'moving: not stuck')
T.check(not N.stuck(60, 100, 500), 'still 40 s: a long signal, not stuck yet')
T.check(N.stuck(50, 100, 500) and not N.stuck(50, 100, 20), 'still 50 s: stuck, unless next to the player')
local o = { trafficMode = 'enabled', trafficParked = 'enabled', trafficPolice = 'disabled', trafficAmount = -1,
            trafficParkedAmount = 10 }
local c = N.takeChoice(o)
T.check(c.traffic and c.parked and not c.police and c.parkedAmount == 10, 'the configurator choice taken')
T.check(o.trafficMode == 'disabled' and o.trafficParked == 'disabled', 'freeroam spawns nothing before our roads')
T.check(N.takeChoice(o).traffic, 'taken twice (level start runs twice): the first choice kept')
N.restoreChoice()
T.check(o.trafficMode == 'enabled' and o.trafficParked == 'enabled', 'the player\'s options back afterwards')
T.check(not N.takeChoice({ trafficMode = 'fromSetting', trafficParked = 'disabled' }).traffic, 'fromSetting: off')
T.check(not N.takeChoice(nil).parked, 'no freeroam: off (the radial menu still works)')
settings = { getValue = function(k) if k == 'trafficParkedVehicles' then return false end end }
T.check(not N.takeChoice({ trafficMode = 'enabled', trafficParked = 'enabled' }).parked,
  'traffic and parked chosen, the parked vehicles setting off: none (as stock freeroam, GitHub #320)')
N.restoreChoice()
T.check(N.takeChoice({ trafficMode = 'disabled', trafficParked = 'enabled' }).parked, 'parked only: the setting does not apply')
N.restoreChoice()
settings = nil
T.check(math.abs(N.boxMoved({ -708, -452, 196, 452 }, { -1092, -452, -188, 452 }) - 384) < 1e-9,
  'the block moved 384 m: measured between the boxes\' centres')
T.check(N.boxMoved(nil, { 0, 0, 1, 1 }) == 0 and N.boxMoved({}, { 0, 0, 1, 1 }) == 0, 'no box yet: not moved')
T.check(384 >= N.RECLIP_M and 128 < N.RECLIP_M, 'a 384 m move re-clips the graph, one step of 128 m does not')
-- GitHub #353: at motorway speed a respawned car goes ahead, short of the block's edge guard; slower: behind (nil)
do
  local box = { -256, -256, 256, 256 }
  local x, y, dx, dy, lo, hi = N.aheadSpot(0, 0, 30, 0, box)
  T.check(x == 0 and dx == 1 and dy == 0 and lo == N.AHEAD_M[1] and hi == math.min(N.AHEAD_M[2], 256 - N.GUARD_M - 20),
    'aheadSpot: 67 mph east, ahead along the way: ' .. tostring(hi))
  T.check(N.aheadSpot(0, 0, 10, 0, box) == nil, 'aheadSpot: 22 mph: behind the camera as before')
  T.check(N.aheadSpot(150, 0, 30, 0, box) == nil, 'aheadSpot: near the block edge ahead: no room, behind')
  local _, _, _, _, _, h2 = N.aheadSpot(0, 0, 0, -30, box)
  T.check(h2 and h2 <= 256 - N.GUARD_M - 20, 'aheadSpot: south, limited by the box too')
end

-- a rebase moves the graph into the new anchor (core finishRebase): kept and applied again at once
do
  N.enabled = true
  local jd, rf = rawget(_G, 'jsonDecode'), rawget(_G, 'readFile')
  jsonDecode = function() return { nodes = { a = { 100, 200, 5, 3 }, b = { 150, 200, 5, 3 } },
                                   edges = { { 'a', 'b', 0, 1, 1, 13, 1, 3 } }, lines = { { 10, 20, 30, 40, 1 } } } end
  readFile = function() return '{}' end
  T.check(N.onMessage({ anchorId = 7, path = 'x', serial = 1 }, 7), 'a graph for anchor 7')
  local xf = { apply = function(_, x, y, z) return x - 1000, y + 50, z - 2 end }
  T.check(N.transform(xf, 8), 'moved into anchor 8')
  local g = N.currentGraph()
  T.check(g.anchor == 8 and g.nodes.a[1] == -900 and g.nodes.a[2] == 250 and g.nodes.a[3] == 3 and g.nodes.a[4] == 3,
    'its nodes in the new frame, radius kept')
  T.check(g.lines and g.lines[1][1] == -990 and g.lines[1][2] == 70 and g.lines[1][3] == -970 and g.lines[1][5] == 1,
    'its tunnel lines (the minimap) too')
  T.check(not N.transform(nil, 9) and N.currentGraph().anchor == 8, 'no transform: nothing')
  jsonDecode, readFile = jd, rf
end

-- adaptive traffic amount (PR #728 / #773): the graph's trafficProfile kept through a rebase; the target capped at the
-- player's amount, whole cars, one car a step; off by default
do
  T.check(N.ADAPTIVE == false, 'adaptive traffic off by default')
  T.check(N.adaptiveTarget(4.4, 10) == 4 and N.adaptiveTarget(4.6, 10) == 5 and N.adaptiveTarget(64, 12) == 12
    and N.adaptiveTarget(-1, 10) == 0 and N.adaptiveTarget(nil, 10) == nil and N.adaptiveTarget(0 / 0, 10) == nil,
    'adaptive target: rounded, capped at the player\'s amount, never negative')
  T.check(N.adaptiveStep(12, 7) == 11 and N.adaptiveStep(3, 8) == 4 and N.adaptiveStep(5, 5) == 5,
    'adaptive step: one car at a time')
  local jd, rf = rawget(_G, 'jsonDecode'), rawget(_G, 'readFile')
  jsonDecode = function() return { nodes = { a = { 0, 0, 5, 3 }, b = { 50, 0, 5, 3 } },
    edges = { { 'a', 'b', 0, 1, 1, 13, 1, 3, nil, nil, true } }, trafficProfile = { target = 6.5, band = 'suburban' } } end
  readFile = function() return '{}' end
  T.check(N.onMessage({ anchorId = 3, path = 'x', serial = 2 }, 3) and N.currentGraph().trafficProfile.target == 6.5,
    'the graph keeps its traffic profile')
  local roughNodes = N.toNodes(jsonDecode(), nil, 60, false)
  T.check(roughNodes.a.links.b.rough == true, 'the graph keeps the rough-road traffic speed flag')
  N.transform({ apply = function(_, x, y, z) return x, y, z end }, 4)
  T.check(N.currentGraph().trafficProfile.band == 'suburban', '... through a rebase')
  local st = N.trafficStatus()
  T.check(st.enabled == false and st.profile and st.profile.target == 6.5, 'traffic status: off, the profile shown')
  N.setAdaptive(true)
  T.check(N.ADAPTIVE == true and N.trafficStatus().enabled, 'the setting turns it on')
  N.setAdaptive(false)
  -- the stock traffic's ceiling moved toward the profile's 6.5 -> 7 cars, one every ADAPTIVE_STEP_S
  local gt0, log0 = rawget(_G, 'gameplay_traffic'), rawget(_G, 'log')
  local vars = { activeAmount = 10 }
  gameplay_traffic = { getState = function() return 'on' end, getTrafficVars = function() return vars end,
    getNumOfTraffic = function() return 10 end, setActiveAmount = function(n) vars.activeAmount = n end,
    getTrafficData = function() return {} end }
  if not log0 then log = function() end end
  N.takeChoice({ trafficMode = 'enabled', trafficParked = 'disabled' })
  N._startTraffic()
  N._adaptiveTick(100)
  T.check(vars.activeAmount == 10, 'off: the player\'s amount untouched')
  N.setAdaptive(true)
  N._adaptiveTick(101)
  T.check(vars.activeAmount == 9, 'on: one car down toward the target: ' .. tostring(vars.activeAmount))
  N._adaptiveTick(103)
  T.check(vars.activeAmount == 9, '... not again within ADAPTIVE_STEP_S')
  for t = 106, 140, 5 do N._adaptiveTick(t) end
  T.check(vars.activeAmount == 7 and N.trafficStatus().target == 7, 'settled at the target: ' .. tostring(vars.activeAmount))
  vars.activeAmount = 0                       -- (the player toggled the traffic off)
  for t = 146, 170, 5 do N._adaptiveTick(t) end
  T.check(vars.activeAmount == 0 and N.trafficStatus().paused, 'toggled off: left off')
  vars.activeAmount = 4                       -- (on again with another amount: theirs now, under the target)
  for t = 176, 200, 5 do N._adaptiveTick(t) end
  T.check(vars.activeAmount == 4 and N.trafficStatus().base == 4, 'the player\'s new amount caps it: ' ..
    tostring(vars.activeAmount))
  vars.activeAmount = 10
  for t = 206, 230, 5 do N._adaptiveTick(t) end
  T.check(vars.activeAmount == 7, 'raised again: back down to the target')
  N.setAdaptive(false)
  N._adaptiveTick(240)
  T.check(vars.activeAmount == 10, 'off again: the player\'s amount back: ' .. tostring(vars.activeAmount))
  N._adaptiveTick(245)
  T.check(vars.activeAmount == 10 and N.trafficStatus().base == nil, 'and left alone')
  N.reset()
  gameplay_traffic = gt0
  if not log0 then log = nil end
  jsonDecode, readFile = jd, rf
end

-- regional traffic vehicles: the road rules' country -> the stock levels' region, the game's own filters; none
-- elsewhere or without smart selections (the game's own group then)
do
  T.check(N.regionOf('US') == 'northAmerica' and N.regionOf('de') == 'europe' and N.regionOf('JP') == 'asiaPacific'
    and N.regionOf('BR') == nil and N.regionOf(nil) == nil, 'regions by country')
  local set = { trafficSmartSelections = true, trafficSimpleVehicles = false, trafficAllowMods = false }
  local get = function(k) return set[k] end
  local p, region = N.regionalGroupParams('DE', get)
  T.check(region == 'europe' and p.filters.Region.europe == 1 and p.filters.Region.default == 1
    and p.filters['Config Type'].Police == 0 and p.country == 'Germany' and p.minPop == 50, 'europe group params')
  T.check(N.regionalGroupParams('NL', get).country == 'default', 'a country the game has no name for: default')
  T.check(N.regionalGroupParams('BR', get) == nil, 'no region: the game\'s own group')
  set.trafficSmartSelections = false
  T.check(N.regionalGroupParams('US', get) == nil, 'smart selections off: the game\'s own group')
  set.trafficSmartSelections, set.trafficSimpleVehicles = true, true
  local ps, rs = N.regionalGroupParams('US', get)
  T.check(rs == 'northAmerica' and ps.filters.Type.proptraffic == 1 and ps.filters.Type.car == nil
    and ps.filters.Region.northAmerica == 1 and ps.minPop == 0 and ps.allConfigs, 'simple vehicles: of the region too')
  set.trafficSimpleVehicles, set.trafficAllowMods = false, true
  local pm = N.regionalGroupParams('US', get)
  T.check(pm.allMods and pm.filters.Type.automation == 1 and pm.minPop == 0, 'mods allowed: as the game')
end

-- GitHub #855 / #72 / #279 end to end: the guard respawns a car stopped or turning at a cut at once, honours
-- COOLDOWN_S, leaves cars far from cuts alone, and a long frame cannot carry a car past the catch window
do
  N.reset()
  N.takeChoice(nil)
  N.enabled = true
  local names = { 'jsonDecode', 'readFile', 'writeFile', 'jsonEncode', 'map', 'be', 'path',
                  'getObjectByID', 'gameplay_traffic' }
  local sg = {}
  for _, k in ipairs(names) do sg[k] = rawget(_G, k) end
  local log0 = rawget(_G, 'log')
  if not log0 then log = function() end end
  local clock0 = os.clock
  local now = 1000
  os.clock = function() return now end
  local function v(x, y, z)
    return { x = x, y = y, z = z or 0, length = function(s) return math.sqrt(s.x * s.x + s.y * s.y + s.z * s.z) end }
  end
  -- c is a junction: the a-b-c road loses its leg to `far` (the cut), and the c-s road runs through north
  jsonDecode = function() return { nodes = { a = { 0, 0, 1, 4 }, b = { 50, 0, 1, 4 }, c = { 100, 0, 1, 3 },
      far = { 5000, 0, 1, 3 }, s = { 100, 200, 1, 4 } },
    edges = { { 'a', 'b', 0, 1, 1, 11.2, 0.8, 4 }, { 'b', 'c', 0, 1, 1, 11.2, 0.8, 3 },
              { 'c', 'far', 0, 1, 1, 11.2, 1, 3 }, { 'c', 's', 0, 1, 1, 11.2, 0.8, 4 } } } end
  readFile = function() return '{}' end
  writeFile = function() end
  jsonEncode = function() return '{}' end
  path = { getPathLevelInfo = function() return '' end }
  local world = {}
  map = { reset = function(n) world.nodes = n end, getMap = function() return world end,
          findClosestRoad = function(p) if p.x > 97 and p.y > 5 then return 'c', 's' end return 'b', 'c' end }
  be = { getPlayerVehicleID = function() return -1 end, queueAllObjectLua = function() end,
         sendToMailbox = function() end }
  local cars, ports = {}, {}
  getObjectByID = function(id)
    local c = cars[id]
    if not c then return nil end
    return { getActive = function() return true end, getPosition = function() return c.pos end,
             getVelocity = function() return c.vel end, getDirectionVector = function() return c.dir end }
  end
  gameplay_traffic = {
    getState = function() return 'on' end,
    getTrafficData = function()
      local d = {}
      for id in pairs(cars) do d[id] = { isAi = true } end
      return d
    end,
    getTrafficList = function()
      local l = {}
      for id in pairs(cars) do l[#l + 1] = id end
      return l
    end,
    forceTeleport = function(id) ports[id] = (ports[id] or 0) + 1 end,
  }
  local box = { -500, -500, 500, 500 }
  T.check(N.onMessage({ anchorId = 1, path = 'x', serial = 1 }, 1), 'guard: a graph whose clip cuts c at (100, 0)')
  N.update(1, box)              -- applies the graph; the guard runs from the next frame on
  T.check(N.status().cuts == 1, 'guard: applied, one cut')
  cars[101] = { pos = v(95, 2), vel = v(0, 0), dir = v(0, 1) }      -- stopped at the dead end, turned off it
  cars[102] = { pos = v(92, -2), vel = v(-3, 0), dir = v(1, 0) }    -- backing through its turn, nose at the cut
  cars[103] = { pos = v(0, 0), vel = v(0, 0), dir = v(1, 0) }       -- stopped far from any cut (a signal queue)
  now = 1001
  N.update(1, box)
  T.check(ports[101] == nil and ports[102] == nil, 'guard: both just placed (FRESH_S): not yet')
  now = 1007                    -- past FRESH_S; stood 6 s, far less than STUCK_S = 45
  N.update(1, box)
  T.check(ports[101] == 1, 'guard: stopped at the cut, turned off it: respawned at once, not after STUCK_S')
  T.check(ports[102] == 1, 'guard: turning round at the cut (backing): respawned at once')
  T.check(ports[103] == nil, 'guard: a car stopped far from any cut: untouched')
  now = 1009                    -- within COOLDOWN_S of those respawns
  N.update(1, box)
  T.check(ports[101] == 1 and ports[102] == 1, 'guard: the same car within COOLDOWN_S: not again')
  now = 1016                    -- past COOLDOWN_S, still wedged at the cut
  N.update(1, box)
  T.check(ports[101] == 2, 'guard: still at the cut past COOLDOWN_S: again')
  -- a long frame: a car outside the window drives to the cut, stops and turns during the 5 s the guard missed.
  -- Before the lag widening, the 110 m it covered read as a respawn's jump (JUMP_M = 30): seenAt reset, the car
  -- "fresh" and uncaught for FRESH_S more, and headingToCut false once turned — it stood blocking the road.
  cars[104] = { pos = v(-30, 0), vel = v(20, 0), dir = v(1, 0) }
  now = 1017
  N.update(1, box)              -- first seen: 130 m from the cut, outside cutReach(20 m/s) = 110 m (+ a frame's lag)
  T.check(ports[104] == nil, 'guard: a car 130 m from the cut at 20 m/s: outside the window')
  cars[104].pos, cars[104].vel, cars[104].dir = v(80, 0), v(0.3, 0.4), v(0, 1)
  now = 1022                    -- one 5 s frame later: it reached the cut, stopped and began its turn meanwhile
  N.update(1, box)
  T.check(ports[104] == 1, 'guard: a 5 s frame carried it to the cut, stopped and turning: still caught at once')
  -- a car braking for a red light on the THROUGH road of the cut junction, aligned with its road and facing past
  -- the dead end, is not the cut's and stays put
  cars[105] = { pos = v(100, 25), vel = v(0, 8), dir = v(0, 1) }   -- northbound on the c -> s road, at the stop line
  now = 1023
  N.update(1, box)              -- first seen
  now = 1029                    -- past FRESH_S
  N.update(1, box)
  T.check(ports[105] == nil, 'guard: driving the through road past the cut junction: untouched')
  cars[105].vel = v(0, 2)       -- braking for the light, under CUT_NEAR_MS
  now = 1030
  N.update(1, box)
  cars[105].vel = v(0, 0)       -- stopped at the light, 25 m from the cut node
  now = 1031
  N.update(1, box)
  T.check(ports[105] == nil, 'guard: stopped at a red light on the through road, facing past the dead end: stays')
  -- a car stopped FACING the dead end is still taken at once (headingToCut's facing fallback, as before)
  cars[106] = { pos = v(93, 0), vel = v(0, 0), dir = v(1, 0) }
  now = 1032
  N.update(1, box)
  T.check(ports[106] == 1, 'guard: stopped facing the dead end: respawned at once')
  -- paused: nothing is taken while the player sits in the menu (as the stuck and launch paths)
  local tc0 = rawget(table, 'clear')
  table.clear = tc0 or function(t) for k in pairs(t) do t[k] = nil end end
  simTimeAuthority = { getPause = function() return true end }
  local p101 = ports[101]
  now = 1047                    -- car 101 still wedged at the cut, past COOLDOWN_S of its last respawn
  N.update(1, box)
  T.check(ports[101] == p101, 'guard: paused: the car wedged at the cut is left alone')
  simTimeAuthority = nil
  now = 1048
  N.update(1, box)
  T.check(ports[101] == p101 + 1, 'guard: unpaused: taken again')
  table.clear = tc0
  for _, k in ipairs(names) do _G[k] = sg[k] end
  if not log0 then log = nil end
  os.clock = clock0
  N.reset()
end

-- GitHub #256 end to end, driving on the left: a traffic car the stock placed in the oncoming lane is put in the lane of
-- its way, then set going at its road's speed; a car with a stopped vehicle just ahead in its lane is set only as
-- fast as lets it stop behind it
do
  N.reset()
  N.takeChoice(nil)
  N.enabled = true
  local names = { 'jsonDecode', 'readFile', 'writeFile', 'jsonEncode', 'map', 'be', 'path', 'getObjectByID',
                  'gameplay_traffic', 'spawn', 'quatFromDir', 'getAllVehicles' }
  local sg = {}
  for _, k in ipairs(names) do sg[k] = rawget(_G, k) end
  local log0 = rawget(_G, 'log')
  local logged = {}
  log = function(_, _, m) logged[#logged + 1] = m end
  local clock0, random0, rules0, sigType0 = os.clock, math.random, N.rules, N.SIGNAL_TYPE
  local now = 3000
  os.clock = function() return now end
  math.random = function() return 0.5 end         -- (the factor drawn: the middle of LAUNCH_SHARE)
  local function v(x, y, z)
    return { x = x, y = y, z = z or 0, length = function(s) return math.sqrt(s.x * s.x + s.y * s.y + s.z * s.z) end }
  end
  -- a two-way road of one lane each way, west to east, 20 m/s; the country drives on the left
  jsonDecode = function() return { nodes = { a = { 0, 0, 1, 3.5 }, b = { 200, 0, 1, 3.5 } },
    edges = { { 'a', 'b', 0, 1, 1, 20, 1, 3.5 } }, rules = { rightHandDrive = true, turnOnRed = false } } end
  readFile = function() return '{}' end
  writeFile = function() end
  jsonEncode = function() return '{}' end
  path = { getPathLevelInfo = function() return '' end }
  local world = {}
  map = { reset = function(n) world.nodes = n end, getMap = function() return world end,
          findClosestRoad = function() return 'a', 'b' end }
  be = { getPlayerVehicleID = function() return -1 end, queueAllObjectLua = function() end,
         sendToMailbox = function() end }
  local cars, cmds, teleports = {}, {}, {}
  local function obj(id)
    local c = cars[id]
    if not c then return nil end
    return { getActive = function() return true end, getPosition = function() return c.pos end,
             getVelocity = function() return c.vel end, getDirectionVector = function() return c.dir end,
             getId = function() return id end, queueLuaCommand = function(_, s) cmds[id] = s end }
  end
  getObjectByID = obj
  getAllVehicles = function()
    local l = {}
    for id in pairs(cars) do l[#l + 1] = obj(id) end
    return l
  end
  quatFromDir = function(d) return { dir = d } end
  spawn = { safeTeleport = function(o, pos, rot)
    local id = o:getId()
    teleports[id] = { pos = pos, dir = rot.dir }
    cars[id].pos, cars[id].dir = v(pos.x, pos.y, pos.z), v(rot.dir.x, rot.dir.y)
  end }
  local traffic = {}
  gameplay_traffic = { getState = function() return 'on' end, getTrafficData = function() return traffic end,
                       getTrafficList = function() return {} end, forceTeleport = function() end }
  local box = { -500, -500, 500, 500 }
  T.check(N.onMessage({ anchorId = 1, path = 'x', serial = 1 }, 1), 'settle: a left-hand graph')
  N.update(1, box)
  T.check(N.rules.rightHandDrive == true, 'settle: the country drives on the left')
  -- 201: eastbound 1.75 m right of the line (the oncoming lane on the left); 202: eastbound in its lane, a vehicle
  -- standing 12 m ahead of it in that lane (203, not traffic), 130 m past 201
  cars[201] = { pos = v(50, -1.75), vel = v(0, 0), dir = v(1, 0) }
  cars[202] = { pos = v(180, 1.75), vel = v(0, 0), dir = v(1, 0) }
  cars[203] = { pos = v(192, 1.75), vel = v(0, 0), dir = v(1, 0) }
  traffic[201] = { isAi = true, respawnCount = 0, state = 'active' }
  traffic[202] = { isAi = true, respawnCount = 0, state = 'active' }
  now = 3001
  N.update(1, box)              -- first seen: a first spawn, waits LAUNCH_DELAY_S
  T.check(next(cmds) == nil and next(teleports) == nil, 'settle: not before LAUNCH_DELAY_S')
  now = 3001.5
  N.update(1, box)
  T.check(teleports[201] and teleports[201].pos.y == 1.75 and teleports[201].pos.x == 50
    and teleports[201].dir.x == 1 and cmds[201] == nil, 'settle: the car in the oncoming lane put in its own (left)')
  local want = 20 * (N.LAUNCH_SHARE[1] + N.LAUNCH_SHARE[2]) / 2
  local stopV = math.sqrt(2 * N.LAUNCH_DECEL * (12 - N.LAUNCH_GAP_M))
  T.check(teleports[202] == nil and cmds[202] and cmds[202]:find(string.format('%.3f', stopV), 1, true),
    'settle: a vehicle stopped 12 m ahead in its lane: set at ' .. string.format('%.2f', stopV) .. ' m/s: '
    .. tostring(cmds[202]))
  now = 3002
  N.update(1, box)
  T.check(cmds[201] and cmds[201]:find(string.format('%.3f', want), 1, true), 'settle: then set going at '
    .. want .. ' m/s, its road\'s 20 m/s times the factor drawn: ' .. tostring(cmds[201]))
  T.check(teleports[201].pos.y == 1.75, 'settle: moved once only')
  local st = N.status()
  T.check(st.laneFixes == 1 and st.launches == 2, 'settle: counted (one lane fix, two launches)')
  -- a respawn (its count up) is settled again; a car seen first with respawns behind it is not a fresh spawn
  cmds[202] = nil
  traffic[202].respawnCount = 1
  traffic[204] = { isAi = true, respawnCount = 3, state = 'active' }
  cars[204] = { pos = v(190, 1.75), vel = v(5, 0), dir = v(1, 0) }
  cars[203] = nil
  now = 3003
  N.update(1, box)
  now = 3003.5
  N.update(1, box)
  T.check(cmds[202] and cmds[202]:find('5.000', 1, true),
    'settle: a respawn settled again, LAUNCH_GAP_M behind a car at 5 m/s: its speed: ' .. tostring(cmds[202]))
  T.check(cmds[204] == nil, 'settle: a car first seen with respawns behind it (driving already): untouched')
  for _, m in ipairs(logged) do T.check(not tostring(m):find('launch'), 'settle: no error: ' .. tostring(m)) end
  for _, k in ipairs(names) do _G[k] = sg[k] end
  log = log0
  os.clock, math.random = clock0, random0
  N.rules, N.SIGNAL_TYPE = rules0, sigType0      -- (N.reset keeps the last graph's rules)
  N.reset()
end

-- map.reset only when the clipped graph changed (the 2026-11-27 mod-compatibility study): a new server graph whose clip
-- is the graph in the game's map already is not handed to map.reset (no onNavgraphReloaded for every extension); a
-- moved node, an edge's speed, a node more, other signals or rules are; a foreign reset and a moved graph (a rebase)
-- always are. The applied graph's region writes the level's files once per region (levelinfo.syncRegion).
do
  N.reset()
  N.takeChoice(nil)
  N.enabled = true
  local names = { 'jsonDecode', 'readFile', 'writeFile', 'jsonEncode', 'map', 'be', 'path', 'getObjectByID',
                  'gameplay_traffic', 'core_trafficSignals', 'extensions' }
  local sg = {}
  for _, k in ipairs(names) do sg[k] = rawget(_G, k) end
  local log0 = rawget(_G, 'log')
  if not log0 then log = function() end end
  local tc0 = rawget(table, 'clear')
  table.clear = tc0 or function(t) for k in pairs(t) do t[k] = nil end end
  local clock0 = os.clock
  local now = 2000
  os.clock = function() return now end
  local data
  local function base()
    return { nodes = { a = { 0, 0, 1, 4 }, b = { 50, 0, 1, 4 }, c = { 100, 0, 1, 3 }, far = { 9000, 0, 1, 3 } },
      edges = { { 'a', 'b', 0, 1, 1, 11.2, 0.8, 4 }, { 'b', 'c', 0, 1, 1, 11.2, 0.8, 3 },
                { 'c', 'far', 0, 1, 1, 11.2, 0.8, 3 } } }
  end
  data = base()
  jsonDecode = function()       -- (a fresh decode each time, as the game's)
    local d = { nodes = {}, edges = {}, signals = data.signals, rules = data.rules }
    for k, n in pairs(data.nodes) do d.nodes[k] = { n[1], n[2], n[3], n[4] } end
    for i, e in ipairs(data.edges) do local c = {} for j = 1, 8 do c[j] = e[j] end d.edges[i] = c end
    return d
  end
  readFile = function() return '{}' end
  writeFile = function() end
  jsonEncode = function() return '{}' end
  path = { getPathLevelInfo = function() return '' end }
  core_trafficSignals = nil
  extensions = nil
  local world, resets, hooked = {}, 0, 0
  map = { reset = function(n)
            resets = resets + 1
            for _, nd in pairs(n) do            -- (as the game's convertToSingleSided: each edge kept at one end)
              local nl = {}
              for lid, e in pairs(nd.links) do if e.inNode == lid then nl[lid] = e end end
              nd.links = nl
            end
            world.nodes = n
            hooked = hooked + 1                 -- (map.lua's extensions.hook('onNavgraphReloaded'))
          end,
          getMap = function() return world end, findClosestRoad = function() return nil end }
  be = { getPlayerVehicleID = function() return -1 end, queueAllObjectLua = function() end,
         sendToMailbox = function() end }
  getObjectByID = function() return nil end
  gameplay_traffic = { getState = function() return 'off' end, getTrafficData = function() return {} end,
    getTrafficList = function() return {} end }
  local box = { -500, -500, 500, 500 }
  local serial = 0
  local function send()
    serial = serial + 1
    now = now + 2               -- (past MIN_GAP_S)
    T.check(N.onMessage({ anchorId = 1, path = 'x', serial = serial }, 1), 'skip: graph ' .. serial)
    N.update(1, box)
  end
  send()
  T.check(resets == 1 and N.status().skips == 0 and N.applies() == 1, 'skip: the first graph goes in')
  send()
  T.check(resets == 1 and N.status().skips == 1 and N.applies() == 1,
    'skip: the same clipped graph again (a new serial): no map.reset, no onNavgraphReloaded')
  T.check(N.status().compare.shared == 3 and N.status().compare.moved == 0, 'skip: its nodes all kept by name')
  data.nodes.far = { 9500, 0, 1, 3 }      -- (a node outside the clip moved: the clip is the same)
  send()
  T.check(resets == 1 and N.status().skips == 2, 'skip: a change outside the block: still the same graph')
  data.edges[2][6] = 13.4                 -- an edge's speed
  send()
  T.check(resets == 2, 'skip: an edge\'s speed changed: reset')
  send()
  T.check(resets == 2 and N.status().skips == 3, 'skip: ... then the same again: none')
  data.nodes.b = { 50, 0.5, 1, 4 }        -- a node moved
  send()
  T.check(resets == 3 and N.status().compare.moved >= 1, 'skip: a node moved: reset')
  data.nodes.d = { 100, 60, 1, 3 }        -- a road more
  data.edges[#data.edges + 1] = { 'c', 'd', 0, 1, 1, 11.2, 0.8, 3 }
  send()
  T.check(resets == 4 and N.status().compare.added == 1, 'skip: a node and an edge more: reset')
  data.signals = { { j = 'c', kind = 'stop', app = { { 'b', 95, 0, 1, 1, 0, 0 } } } }
  send()
  T.check(resets == 5, 'skip: other signals on the same nodes: reset')
  send()
  T.check(resets == 5, 'skip: the same signals decoded again: none')
  data.rules = { rightHandDrive = true, turnOnRed = false }
  send()
  T.check(resets == 6, 'skip: other road rules: reset')
  N.onReloaded()                           -- someone else rebuilt the map
  now = now + 2
  N.update(1, box)
  T.check(resets == 7, 'skip: a foreign reset is undone, the same graph or not')
  N.transform({ apply = function(_, x, y, z) return x, y, z end }, 1)   -- a rebase (here, the same frame)
  now = now + 0.1
  N.update(1, box)
  T.check(resets == 8, 'skip: a moved graph is applied at once')
  N.SKIP_SAME = false
  send()
  T.check(resets == 9, 'skip: off: every graph reset as before')
  N.SKIP_SAME = true
  T.check(hooked == resets, 'skip: onNavgraphReloaded once per reset')

  -- the level's region files follow the graph's country, written once a change of region (levelinfo.syncRegion)
  local li = require('beamngEarth/levelinfo')
  li._reset()
  local calls = {}
  local sr = li.syncRegion
  li.syncRegion = function(region, cc, make, allMods)
    calls[#calls + 1] = { region, cc, make and make() or nil }
    return true
  end
  local cms0 = rawget(_G, 'core_multiSpawn')
  core_multiSpawn = { createGroup = function(n, p)
    return { { model = 'fullsize', config = 'police', n = n, region = next(p.filters.Region) } } end }
  data.rules = { rightHandDrive = false, turnOnRed = true, country = 'DE' }
  send()
  T.check(N._syncLevelRegion() and calls[#calls][1] == 'europe' and calls[#calls][2] == 'DE'
    and calls[#calls][3][1].n == N.POLICE_GROUP_SIZE and calls[#calls][3][1].region ~= nil,
    'region: the graph\'s country, the police group made for its region')
  data.rules.country = 'BR'
  send()
  N._syncLevelRegion()
  T.check(calls[#calls][1] == nil and calls[#calls][3] == nil, 'region: none outside the regions, no group')
  li.syncRegion = sr
  core_multiSpawn = cms0

  table.clear = tc0
  for _, k in ipairs(names) do _G[k] = sg[k] end
  if not log0 then log = nil end
  os.clock = clock0
  N.reset()
end

-- the police group's params: the region's police configs, the country's first where the game knows it
do
  local set = { trafficAllowMods = false }
  local get = function(k) return set[k] end
  local p, region = N.policeGroupParams('US', get)
  T.check(region == 'northAmerica' and p.filters.Region.northAmerica == 1 and p.filters['Config Type'].police == 1
    and p.filters.Country['United States'] == 100 and p.allConfigs and p.minPop == 0 and not p.allMods,
    'police params: the region, police configs, the country first')
  T.check(N.policeGroupParams('NL', get).filters.Country == nil, 'police params: a country the game has no name for')
  T.check(N.policeGroupParams('BR', get) == nil, 'police params: none outside the regions')
  set.trafficAllowMods = true
  T.check(N.policeGroupParams('JP', get).filters.Type.automation == 1, 'police params: mods as the traffic setting')
end

-- the region files are written only at a loading moment (a write is ~0.3 s on a Steam Deck): the session's first, a
-- teleport or an anchor loading, the 3D map open, or the car stopped REGION_STOP_S; a border crossed while driving
-- only marks it pending until one comes
do
  T.check(N.regionWriteOk({ first = true }) and N.regionWriteOk({ loading = true }) and N.regionWriteOk({ mapOpen = true })
    and N.regionWriteOk({ stoppedS = N.REGION_STOP_S }) and not N.regionWriteOk({ stoppedS = N.REGION_STOP_S - 0.1 })
    and not N.regionWriteOk({}), 'regionWriteOk: the loading moments only')
  N.reset()
  local saved = { jsonDecode = rawget(_G, 'jsonDecode'), readFile = rawget(_G, 'readFile'),
    getPlayerVehicle = rawget(_G, 'getPlayerVehicle'), beamngEarth_core = rawget(_G, 'beamngEarth_core'),
    beamngEarth_map3d = rawget(_G, 'beamngEarth_map3d'), core_multiSpawn = rawget(_G, 'core_multiSpawn'),
    log = rawget(_G, 'log') or false }
  log = function() end
  local country = 'DE'
  jsonDecode = function() return { nodes = { a = { 0, 0, 1, 4 } }, edges = {},
    rules = { rightHandDrive = false, turnOnRed = false, country = country } } end
  readFile = function() return '{}' end
  local speed = 25
  getPlayerVehicle = function() return { getVelocity = function() return { x = speed, y = 0, z = 0 } end } end
  local st = { pending = nil }
  local ground = true
  beamngEarth_core = { _state = function() return st end, groundReady = function() return ground end }
  local mapOpen = false
  beamngEarth_map3d = { isActive = function() return mapOpen end }
  core_multiSpawn = { createGroup = function() return { { model = 'fullsize', config = 'police' } } end }
  local li = require('beamngEarth/levelinfo')
  local sr, rd = li.syncRegion, li.regionDue
  local written, last = {}, nil
  li.regionDue = function(region, cc) local s = tostring(region) .. cc return s ~= last, last == nil end
  li.syncRegion = function(region, cc) last = tostring(region) .. cc written[#written + 1] = cc return true end
  T.check(N.onMessage({ anchorId = 1, path = 'x', serial = 1 }, 1), 'region timing: a graph in Germany')
  T.check(N._syncLevelRegion(100) and written[1] == 'DE', 'region timing: the session\'s first: written at once, driving or not')
  country = 'FR'
  N.onMessage({ anchorId = 1, path = 'x', serial = 2 }, 1)
  T.check(not N._syncLevelRegion(102) and #written == 1 and N.regionPending, 'region timing: a border crossed driving: pending')
  T.check(not N._syncLevelRegion(140) and #written == 1, 'region timing: still driving 40 s later: still pending')
  speed = 0
  T.check(not N._syncLevelRegion(142) and #written == 1, 'region timing: just stopped: not yet')
  T.check(N._syncLevelRegion(142 + N.REGION_STOP_S) and written[2] == 'FR' and not N.regionPending,
    'region timing: stopped REGION_STOP_S: written')
  T.check(not N._syncLevelRegion(150) and #written == 2 and not N.regionPending, 'region timing: written once')
  speed, country = 30, 'IT'
  N.onMessage({ anchorId = 1, path = 'x', serial = 3 }, 1)
  N._syncLevelRegion(160)
  T.check(#written == 2 and N.regionPending, 'region timing: Italy driving: pending')
  mapOpen = true
  T.check(N._syncLevelRegion(162) and written[3] == 'IT', 'region timing: the 3D map open: written')
  mapOpen, country = false, 'JP'
  N.onMessage({ anchorId = 1, path = 'x', serial = 4 }, 1)
  st.pending = { purpose = 'teleport' }
  T.check(N._syncLevelRegion(170) and written[4] == 'JP', 'region timing: a teleport loading: written at once')
  st.pending, country = nil, 'US'
  N.onMessage({ anchorId = 1, path = 'x', serial = 5 }, 1)
  ground = false
  T.check(N._syncLevelRegion(180) and written[5] == 'US', 'region timing: an anchor still loading (no ground): written')
  li.syncRegion, li.regionDue = sr, rd
  for k, v in pairs(saved) do _G[k] = v or nil end
  N.reset()
end

-- (tq549) the static signal booms hidden at the switchable heads (trees.suppress): the same answers as the string-keyed
-- grid it replaced (a head's 4 m cell and the eight round it), signals only, no garbage a row (every signal row of a
-- pass asks)
do
  T.check(type(N.signalSuppress) == 'function', 'signalSuppress: the heads\' hider is a function of the heads')
  if type(N.signalSuppress) == 'function' then
    local seed = 11
    local function rnd() seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648 end
    local heads = {}
    for i = 1, 80 do heads['h' .. i] = { x = (rnd() - 0.5) * 300, y = (rnd() - 0.5) * 300 } end
    heads.edge = { x = -8, y = 4 }                  -- (on cell edges, negative)
    local grid = {}
    for _, h in pairs(heads) do grid[math.floor(h.x / 4) .. ',' .. math.floor(h.y / 4)] = true end
    local function old(g, x, y)
      if g ~= 'signal' and g ~= 'signal_left' then return false end
      local cx, cy = math.floor(x / 4), math.floor(y / 4)
      for dx = -1, 1 do for dy = -1, 1 do if grid[(cx + dx) .. ',' .. (cy + dy)] then return true end end end
      return false
    end
    local fn, groups = N.signalSuppress(heads)
    local same, hid = true, 0
    for i = 1, 20000 do
      local g = (i % 3 == 0) and 'signal' or (i % 3 == 1) and 'signal_left' or 'deciduous'
      local x, y = (rnd() - 0.5) * 320, (rnd() - 0.5) * 320
      if i % 5 == 0 then x = math.floor(x / 4) * 4 end
      if fn(g, x, y) ~= old(g, x, y) then same = false end
      if fn(g, x, y) then hid = hid + 1 end
    end
    T.check(same and hid > 100, 'signalSuppress: the same answers as the string grid (' .. hid .. ' hidden of 20,000)')
    T.check(type(groups) == 'table' and groups.signal and groups.signal_left and next(groups, next(groups, next(groups))) == nil
      and not groups.deciduous, 'signalSuppress: its groups are signal and signal_left only')
    collectgarbage('collect')
    collectgarbage('stop')
    local kb = collectgarbage('count')
    for i = 1, 20000 do fn('signal', (i % 300) - 150.5, (i % 170) - 85.25) end
    kb = collectgarbage('count') - kb
    collectgarbage('restart')
    T.check(kb < 16, ('signalSuppress: 20,000 signal rows checked, %.1f KB of garbage'):format(kb))
  end
end

T.done('test_navgraph')
