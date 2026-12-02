-- luajit mod/tests/test_gps.lua  (the world map's GPS destination on the game's route)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
local G = require('beamngEarth/gps')
local nodes = { a = { pos = { x = 0, y = 0, z = 1 } }, b = { pos = { x = 300, y = 0, z = 2 } }, c = { pos = { x = 0, y = 400, z = 3 } } }
local id, p, d = G.pickNode(nodes, 1000, 50)
T.check(id == 'b' and p.z == 2 and math.abs(d - math.sqrt(700 * 700 + 50 * 50)) < 1e-6, 'the node nearest a far destination')
T.check(G.pickNode({}, 0, 0) == nil, 'no graph: none')
T.check(math.abs(G.bearing(0, 0, 0, 10)) < 1e-9 and math.abs(G.bearing(0, 0, 10, 0) - 90) < 1e-9
  and math.abs(G.bearing(0, 0, -10, 0) - 270) < 1e-9, 'bearings: north 0, east 90, west 270')
T.check(G.setDestination(39.28, -76.59, 'x') and G.status().name == 'x', 'destination set')
T.check(not G.setDestination(nil, 1), 'a bad destination refused')
G.clear()
T.check(G.status() == nil, 'cleared')
T.check(G.setDestination(39.28, -76.59, 'x'), 'destination set again')
G.onRouteDownload({ total = 10, done = 3, active = true })
local rd = G.status().routeDownload
T.check(rd.total == 10 and rd.done == 3 and rd.active == true, 'the route_download push reaches status()')
G.clear()
T.check(G.status() == nil, 'cleared again (routeDownload gone with the rest)')
T.check(G.setDestination(39.28, -76.59, 'y') and G.status().routeDownload == nil,
  'a fresh destination starts without the previous one\'s download bar')
local xs, ys = { 0, 100, 100 }, { 0, 0, 100 }
local si, st, sd = G.nearestSegment(xs, ys, 50, 10)
T.check(si == 1 and math.abs(st - 0.5) < 1e-9 and math.abs(sd - 10) < 1e-9, 'on the first segment, halfway, 10 m off')
si, st, sd = G.nearestSegment(xs, ys, 120, 60)
T.check(si == 2 and math.abs(st - 0.6) < 1e-9 and math.abs(sd - 20) < 1e-9, 'on the second segment')
-- a hairpin (GitHub #269): the route goes east along y = 0, turns, and comes back west along y = 20; a car at (100, 12)
-- driving east, last seen 90 m along: on the way out (the way back passes nearer, 8 m, but runs against it)
do
  local hx, hy, hc = { 0, 200, 200, 0 }, { 0, 0, 20, 20 }, { 0, 200, 220, 420 }
  local ri, rt, rd = G.routePosition(hx, hy, hc, 100, 12, 15, 0, 90, 1, 4)
  T.check(ri == 1 and math.abs(rt - 0.5) < 1e-9 and math.abs(rd - 12) < 1e-9, 'hairpin: the car on its own stretch')
  ri = G.routePosition(hx, hy, hc, 100, 12, 0, 0, nil, 1, 4)
  T.check(ri == 3, 'standing, nothing known: the nearest stretch as before')
  ri = G.routePosition(hx, hy, hc, 100, 12, -15, 0, 300, 1, 4)
  T.check(ri == 3, 'on the way back (driving west, last seen 300 m along): that stretch')
end
local gnodes = { a = { pos = { x = 0, y = 0, z = 1 }, links = { b = {} } }, b = { pos = { x = 200, y = 0, z = 3 }, links = { a = {} } } }
local segs = G.edgeSegments(gnodes)
T.check(#segs == 1, 'one edge, once')
local ed, ez = G.nearestEdge(segs, 100, 10)
T.check(math.abs(ed - 10) < 1e-9 and ez == 2, 'a point beside the middle of an edge: on the graph')
-- a divided road: two one-way carriageways 20 m apart; with the route's heading only the one running its way counts
local div = { n1 = { pos = { x = 0, y = 0, z = 0 }, links = { n2 = { oneWay = true, inNode = 'n1' } } },
              n2 = { pos = { x = 0, y = 300, z = 0 }, links = {} },
              s1 = { pos = { x = 20, y = 400, z = 5 }, links = { s2 = { oneWay = true, inNode = 's1' } } },
              s2 = { pos = { x = 20, y = 0, z = 5 }, links = {} } }
local dsegs = G.edgeSegments(div)
local dn = G.nearestEdge(dsegs, 10, 350)
T.check(math.abs(dn - 10) < 1e-9, 'without a heading: past the northbound end, the southbound carriageway 10 m away')
dn = G.nearestEdge(dsegs, 10, 350, 0, 1)
T.check(math.abs(dn - math.sqrt(100 + 50 * 50)) < 1e-9, 'heading north: only the northbound carriageway (its end 51 m off)')
dn = G.nearestEdge(dsegs, 10, 100, 0, -1)
T.check(math.abs(dn - 10) < 1e-9, 'heading south: the southbound one')
local _, _, bp = G.nearestEdge(dsegs, 10, 100, 0, -1)
T.check(bp and math.abs(bp.x - 20) < 1e-9 and math.abs(bp.y - 100) < 1e-9 and bp.dy < 0 and math.abs(bp.dx) < 1e-9,
  'the point on the southbound carriageway, facing the way it is driven')
_, _, bp = G.nearestEdge(dsegs, 10, 100, 0, 1)
T.check(bp and math.abs(bp.x) < 1e-9 and bp.dy > 0, 'and on the northbound one, facing north')
-- Recovery must face along the route, independently of a two-way edge's stored order.
for _, axis in ipairs({ { 1, 0 }, { 0, 1 }, { 0.6, 0.8 } }) do
  for _, order in ipairs({ -1, 1 }) do
    local dx, dy = axis[1] * 100 * order, axis[2] * 100 * order
    for _, heading in ipairs({ -1, 1 }) do
      local hx, hy = axis[1] * heading, axis[2] * heading
      local distance, z, point = G.nearestEdge({ { -dx, -dy, dx, dy, 7, 0 } }, 0, 0, hx, hy)
      T.check(point.dx * hx + point.dy * hy > 0, 'two-way recovery follows the requested heading in either stored order')
      T.check(distance == 0 and z == 7 and point.x == 0 and point.y == 0,
        'orienting the edge preserves the recovery point, distance and height')
      for _, way in ipairs({ -1, 1 }) do
        local d, _, p = G.nearestEdge({ { -dx, -dy, dx, dy, 7, way } }, 0, 0, hx, hy)
        local legal = order * way == heading
        T.check(legal and p and p.dx * hx + p.dy * hy > 0 or not legal and p == nil and d == math.huge,
          'one-way recovery accepts only the legal direction in either stored order')
      end
    end
    local _, _, point = G.nearestEdge({ { -dx, -dy, dx, dy, 7, 0 } }, 0, 0)
    T.check(point.dx == 2 * dx and point.dy == 2 * dy, 'without a heading a two-way edge retains its stored direction')
  end
end
local e = { x = { 0, 100, 100 }, y = { 0, 0, 100 }, cum = { 0, 100, 200 } }
do
  local a = { 0, 0, 100, 0, 0, 0, a = 'a', b = 'b' }
  local b = { 100, 0, 200, 0, 0, 1, a = 'b', b = 'c' }
  local c = { 200, 0, 300, 0, 0, -1, a = 'c', b = 'd' }
  local links = G.routeLinks({ a, b, c })
  local p = { segment = a, t = 0.4 }
  local q = { segment = b, t = 0.6 }
  T.check(G.routeConnected(links, p, q, 120) and not G.routeConnected(links, p, q, 119),
    'projection connection includes partial edges and respects its distance limit')
  T.check(not G.routeConnected(links, q, p, 1000), 'a connection cannot go backwards through a one-way edge')
  T.check(G.routeConnected(links, { segment = a, t = 0.5 }, { segment = a, t = 0.25 }, 25),
    'a two-way edge can be driven either way')
  T.check(not G.routeConnected(links, q, { segment = c, t = 0.5 }, 1000),
    'a reverse-stored one-way edge cannot be entered in the wrong direction')
  T.check(G.routeConnected(links, { segment = c, t = 0.5 }, { segment = c, t = 0.1 }, 40),
    'reverse-stored one-way projections connect in their permitted direction')
  a[6] = 1
  local back = { 200, 0, 0, 0, 0, 1, a = 'c', b = 'a' }
  links = G.routeLinks({ a, b, back })
  local start, finish = { segment = a, t = 0.8 }, { segment = a, t = 0.2 }
  T.check(G.routeConnected(links, start, finish, 340) and not G.routeConnected(links, start, finish, 339),
    'a valid directed loop reaches an earlier projection only by driving the loop')
end
local sl = G.routeSlice(e, 50, 160, 25)
T.check(#sl == 6 and sl[1][1] == 50 and sl[3][1] == 100 and sl[3][2] == 0 and sl[6][1] == 100 and sl[6][2] == 60,
  'the route sliced every 25 m round its corner, both ends included')
sl = G.routeSlice(e, 150, 5000, 25)
T.check(sl[#sl][2] == 100 and #sl == 3, 'a slice past the end stops at the destination')
local ids = G.pathNodes({ { pos = 1 }, { wp = 'a' }, { wp = 'a' }, { wp = 'b' }, { pos = 2, fixed = true }, { pos = 3 } })
T.check(#ids == 2 and ids[1] == 'a' and ids[2] == 'b', 'the AI path: the graph nodes of the planner path, in order, once')
do
  local nodes = {
    a = { pos = { x = 0, y = 0, z = 0 }, links = {} },
    b = { pos = { x = 100, y = 0, z = 10 }, links = { a = {} } },
    upper = { pos = { x = 100, y = 0, z = 30 }, links = { a = {} } },
  }
  local function ending(x, y, z)
    return G.pathNodes({ { wp = 'a', pos = nodes.a.pos }, { pos = { x = x, y = y, z = z }, fixed = true } }, nodes)
  end
  local got = ending(99.99, 0, 9.999)
  T.check(table.concat(got, ',') == 'a,b', 'a destination just before a node retains the final drivable edge')
  got = ending(50, 0, 5)
  T.check(table.concat(got, ',') == 'a,b', 'a position-only destination partway along an edge retains its forward endpoint')
  T.check(table.concat(ending(50, 0, 15), ',') == 'a,upper', 'terminal edge selection includes elevation')
  T.check(nodes.b.links.a ~= nil and #got == 2, 'terminal edge lookup supports single-sided game links')
  T.check(#ending(120, 0, 12) == 1, 'a destination beyond the loaded edge does not invent a continuation')
  T.check(#ending(50, 8, 5) == 1, 'an off-road destination does not select a nearby edge')
  T.check(#ending(0, 0, 0) == 1, 'a destination at the existing endpoint adds nothing')
  T.check(#G.pathNodes({ { pos = { x = 50, y = 0, z = 5 } } }, nodes) == 0,
    'a path without a known graph endpoint does not invent an approach')
  local projected = { pos = { x = 50, y = 0, z = 5 }, linkCount = 2 }
  local path = { { wp = 'a', pos = nodes.a.pos }, projected,
    { pos = { x = 50, y = 0, z = 3.5 }, fixed = true } }
  T.check(table.concat(G.pathNodes(path, nodes), ',') == 'a,b',
    'a destination below a slope retains the edge through the projected road endpoint')
  path[3].pos = { x = 50, y = 8, z = 5 }
  T.check(table.concat(G.pathNodes(path, nodes), ',') == 'a,b',
    'a destination beside the road uses its planned road projection')
  path[3].pos = { x = 50, y = 0, z = 15 }
  T.check(table.concat(G.pathNodes(path, nodes), ',') == 'a,b',
    'the planned road projection takes precedence over another road near the destination')
  projected.linkCount = nil; path[3].pos.y = 8
  T.check(#G.pathNodes(path, nodes) == 1, 'an arbitrary coordinate-only tail is not a road projection')
  projected.linkCount = 2
  local ended = { { wp = 'a' }, projected, { wp = 'b' }, { pos = { x = 110, y = 8, z = 10 } } }
  T.check(table.concat(G.pathNodes(ended, nodes), ',') == 'a,b',
    'a projection before the last named waypoint is not reused')
  local unnamed = { { pos = { x = 20, y = 0, z = 2 }, linkCount = 2 }, projected, path[3] }
  T.check(table.concat(G.pathNodes(unnamed, nodes, 'a', 'b'), ',') == 'a,b',
    'two projected road points identify the final directed edge when both ids were removed')
  T.check(#G.pathNodes(unnamed, nodes) == 0, 'a position-only path still requires a confirmed starting edge')
  T.check(#G.pathNodes(unnamed, nodes, 'b', 'a') == 0, 'a position-only path cannot run backward along the confirmed edge')
  T.check(#G.pathNodes(unnamed, nodes, 'a', 'upper') == 0, 'the projected endpoint must lie on the confirmed edge at its elevation')
  unnamed[1].pos.z = 6
  T.check(#G.pathNodes(unnamed, nodes, 'a', 'b') == 0, 'the projected start must also lie on the confirmed edge')
  unnamed[1].pos = projected.pos
  T.check(#G.pathNodes(unnamed, nodes, 'a', 'b') == 0, 'a zero-length projected path does not invent a continuation')
  unnamed[1].pos = { x = 20, y = 0, z = 2 }; unnamed[1].linkCount = nil
  T.check(#G.pathNodes(unnamed, nodes, 'a', 'b') == 0, 'an arbitrary coordinate start cannot seed a final-edge route')
  unnamed[1].linkCount = 2
  nodes.b.links.a = { oneWay = true, inNode = 'b' }
  T.check(#ending(50, 0, 5) == 1, 'the final edge cannot be driven against its one-way direction')
  T.check(#G.pathNodes(path, nodes) == 1, 'a projected endpoint cannot override one-way restrictions')
  T.check(#G.pathNodes(unnamed, nodes, 'a', 'b') == 0, 'an entirely projected path still obeys one-way restrictions')
  nodes.b.links.a.inNode = 'a'
  T.check(table.concat(ending(50, 0, 5), ',') == 'a,b', 'the legal direction of a one-way terminal edge is accepted')
  nodes.b.links.a = { drivability = 0 }
  T.check(#ending(50, 0, 5) == 1, 'a non-drivable terminal edge is not appended')
  nodes.b.links.a = nil
  T.check(#ending(50, 0, 5) == 1, 'a missing terminal edge does not snap to a disconnected or elevated node')
  T.check(#G.pathNodes(path, nodes) == 1, 'a projected endpoint cannot bridge a missing graph edge')
  T.check(#G.pathNodes(unnamed, nodes, 'a', 'b') == 0, 'an entirely projected path cannot bridge a missing edge')
end
local cmd = G.aiCommand({ 'a', 'b"c' })
T.check(cmd:find('beamngEarth_autodrive.drive', 1, true) and cmd:find('"a","b\\"c"', 1, true),
  'the AI command sends quoted node ids to the vehicle route helper')
T.check(loadstring(cmd) ~= nil and loadstring(G.aiCommand(nil)) ~= nil, 'both AI commands are valid Lua')
T.check(G.aiCommand(nil):find('stop("disabled")', 1, true), 'autodrive off: route state cleared and AI disabled')
-- the AI's path starts on the edge under the car (not at the first node past a turn ahead)
local g2 = { w = { pos = { x = 0, y = 0, z = 0 }, links = { j = {} } }, j = { pos = { x = 100, y = 0, z = 0 }, links = { w = {}, s = {} } },
             s = { pos = { x = 160, y = -60, z = 0 }, links = { j = {} } } }
local ea, eb = G.edgeUnder(g2, 40, 2, 1, 0)
T.check(ea == 'w' and eb == 'j', 'the car heading east on w-j')
T.check(G.edgeUnder(g2, 40, 20, 1, 0) == nil, 'nothing within 8 m: no edge')
local jn = G.joinStart({ 's' }, 'w', 'j', g2)
T.check(#jn == 2 and jn[1] == 'j' and jn[2] == 's', 'the path goes through the forward junction, not across the corner')
jn = G.joinStart({ 'j', 's' }, 'w', 'j', g2)
T.check(#jn == 2 and jn[1] == 'j', 'a path starting ahead stays ahead')
jn = G.joinStart({ 'w', 'j', 's' }, 'w', 'j', g2)
T.check(#jn == 2 and jn[1] == 'j', 'the rear endpoint is removed when the path follows the current segment')
jn = G.joinStart({ 'w', 's' }, 'w', 'j', g2)
T.check(#jn == 2 and jn[1] == 'w', 'a planner path taking another direction is preserved')
jn = G.joinStart({ 's', 'j' }, 'w', 'j', g2)
T.check(#jn == 2 and jn[1] == 's', 'a join must not create a loop through a later route node')

-- Wide lanes and tapered edges use their local half-width, even on a single-sided graph.
do
  local edge = { inNode = 'a', outNode = 'b', inRadius = 12, outRadius = 4 }
  local wide = {
    a = { pos = { x = 0, y = 0 }, radius = 20, links = {} },
    b = { pos = { x = 100, y = 0 }, radius = 20, links = { a = edge } },
  }
  local a, b = G.edgeUnder(wide, 25, 9, 1, 0)
  T.check(a == 'a' and b == 'b', 'an outer lane beyond 8 m is on the wide end of the road')
  a, b = G.edgeUnder(wide, 25, 9, -1, 0)
  T.check(a == 'b' and b == 'a', 'edge radii keep their orientation when driving the other way')
  T.check(G.edgeUnder(wide, 75, 9, 1, 0) == nil, 'the narrow end uses the tapered edge width, not the wider node radius')
  T.check(G.edgeUnder(wide, 25, 11, 1, 0) == nil, 'outside the local road width is still rejected')
  edge.oneWay = true
  T.check(G.edgeUnder(wide, 25, 9, -1, 0) == nil, 'wide roads still reject a reverse one-way start')
  wide.a.radius, wide.b.radius = 12, 12
  wide.b.links.a = {}
  T.check(G.edgeUnder(wide, 25, 10, 1, 0) == 'a', 'node radii supply the width when edge radii are absent')
  wide.c = { pos = { x = 0, y = 14 }, radius = 3, links = { d = {} } }
  wide.d = { pos = { x = 100, y = 14 }, radius = 3, links = {} }
  T.check(G.edgeUnder(wide, 25, 10, 1, 0) == 'a', 'a road containing the car wins over another road found only through the fallback tolerance')
  T.check(G.edgeUnder(wide, 25, 10, 1, 0, nil, 25) == 'c', 'approximate route projections retain their explicit search tolerance')
end

-- Balzac: a narrow service road is slightly closer than the occupied highway lane.
do
  local function n(x, y, radius, links) return { pos = { x = x, y = y, z = 0 }, radius = radius, links = links } end
  local roads = { a = n(0, 0, 6, { b = {} }), b = n(100, 0, 6, {}),
    c = n(0, 9, 1.5, { d = {} }), d = n(100, 9, 1.5, {}) }
  T.check(G.edgeUnder(roads, 50, 4.6, 1, 0, 0) == 'a', 'a service road outside its own width cannot steal the highway anchor')
  T.check(G.edgeUnder(roads, 50, 8, 1, 0, 0) == 'c', 'driving on the service road still selects it')
  roads.c, roads.d = nil, nil
  T.check(G.edgeUnder(roads, 50, 7, 1, 0, 0) == 'a', 'the eight-metre fallback still supports a car just beyond the mapped road width')
end

-- Overlapping fork lanes retain an active path only while it is physically underfoot.
do
  local function n(x, y, links) return { pos = { x = x, y = y, z = 0 }, radius = 4, links = links } end
  local roads = { a = n(0, 0, { b = {} }), b = n(100, 0, {}),
    c = n(0, 3, { d = {} }), d = n(100, 3, {}) }
  local path = { 'a', 'b' }
  local a, b = G.edgeUnder(roads, 50, 2, 1, 0, 0, nil, path)
  T.check(a == 'a' and b == 'b', 'inside the active highway lane: a nearer ramp centre does not steal the anchor')
  T.check(G.edgeUnder(roads, 50, 5, 1, 0, 0, nil, path) == 'c',
    'outside the active road width: choose the actual road, without the eight-metre continuity tolerance')
  roads.a.pos.z, roads.b.pos.z = 4, 4
  T.check(G.edgeUnder(roads, 50, 2, 1, 0, 0, nil, path) == 'c', 'a cached path on another elevation is not preferred')
  roads.a.pos.z, roads.b.pos.z = 0, 0
  roads.a.links.b = { oneWay = true, inNode = 'b' }
  T.check(G.edgeUnder(roads, 50, 2, 1, 0, 0, nil, path) == 'c', 'a cached path cannot override a one-way restriction')
  T.check(G.edgeUnder(roads, 50, 2, 1, 0, 0, nil, { 'a', 'c', 'b' }) == 'c',
    'path membership alone does not prefer an edge absent from the active path')
end

-- Continuity applies inside a segment, not around its clamped endpoints.
do
  local roads = {
    a = { pos = { x = 0, y = 0, z = 0 }, radius = 10, links = { b = { inNode = 'a', inRadius = 10, outRadius = 10 } } },
    b = { pos = { x = 100, y = 0, z = 0 }, radius = 10, links = { c = { inNode = 'b', inRadius = 2, outRadius = 2 } } },
    c = { pos = { x = 200, y = 0, z = 0 }, radius = 2, links = {} },
  }
  local a, b = G.edgeUnder(roads, 105, 3, 1, 0, 0, nil, { 'a', 'b', 'c' })
  T.check(a == 'b' and b == 'c', 'a passed wide endpoint cannot override the nearer forward road at a narrowing')
  roads.a.links.b.inRadius, roads.a.links.b.outRadius = 2, 2
  roads.b.links.c.inRadius, roads.b.links.c.outRadius = 10, 10
  a, b = G.edgeUnder(roads, 95, 3, 1, 0, 0, nil, { 'a', 'b', 'c' })
  T.check(a == 'a' and b == 'b', 'a future wide segment is not preferred before reaching its start')
end

-- Stacked roads can share a heading and be closer in XY on the wrong level.
do
  local stacked = {
    a = { pos = { x = 0, y = 1, z = 10 }, radius = 6, links = { b = {} } },
    b = { pos = { x = 100, y = 1, z = 20 }, radius = 6, links = {} },
    c = { pos = { x = 0, y = 0, z = 0 }, radius = 6, links = { d = {} } },
    d = { pos = { x = 100, y = 0, z = 0 }, radius = 6, links = {} },
  }
  local a, b = G.edgeUnder(stacked, 50, 0, 1, 0, 15)
  T.check(a == 'a' and b == 'b', 'bridge height beats a horizontally closer road below')
  a, b = G.edgeUnder(stacked, 50, 1, 1, 0, 0)
  T.check(a == 'c' and b == 'd', 'the road below beats a horizontally closer bridge above')
  a, b = G.edgeUnder(stacked, 50, 0, -1, 0, 15)
  T.check(a == 'b' and b == 'a', 'interpolated bridge height also works in the reverse direction')
  stacked.c.pos.z, stacked.d.pos.z = 14, 14
  T.check(G.edgeUnder(stacked, 75, 0, 1, 0, 17.5) == 'a',
    'sloping edges are compared at the car position, not at an endpoint')
end

-- the AI's path across a road-graph change: from the edge under the car, as far as every step is an edge in both graphs
do
  local function n(x, links) return { pos = { x = x, y = 0 }, links = links } end
  local old = { a = n(0, { b = 1 }), b = n(100, { a = 1, c = 1 }), c = n(200, { b = 1, d = 1 }), d = n(300, { c = 1 }) }
  local new = { a = n(0, { b = 1 }), b = n(100, { a = 1, c = 1 }), c = n(200, { b = 1 }), d = n(300, {}) }
  local ids = { 'a', 'b', 'c', 'd' }
  T.check(G.pathIndexAt(ids, old, 150, 3) == 2, 'the car on the second edge')
  local v = G.validFrom(ids, 2, { old, new })
  T.check(#v == 2 and v[1] == 'b' and v[2] == 'c', 'cut where the new graph has no edge')
  v = G.validFrom(ids, 1, { old })
  T.check(#v == 4, 'all valid in the old graph')
  T.check(#G.validFrom({ 'a', 'x' }, 1, { old }) == 1, 'an unknown node: cut')
end

-- a graph update that keeps the AI's path ahead valid leaves the AI alone
do
  local sent = {}
  local veh = { getPosition = function() return { x = 150, y = 0 } end,
                queueLuaCommand = function(_, c) sent[#sent + 1] = c end }
  local keep = { ids = { 'b', 'c' }, full = 2 }
  local function n(x, links) return { pos = { x = x, y = 0 }, links = links } end
  local same = { b = n(100, { c = 1 }), c = n(200, { b = 1 }) }
  local saved = getPlayerVehicle
  getPlayerVehicle = function() return veh end
  G.afterGraph(keep, same)
  T.check(#sent == 0, 'still valid: no new path for the AI')
  G.afterGraph(keep, { b = n(100, {}), c = n(200, {}) })
  T.check(#sent == 1 and sent[1]:find('stop', 1, true), 'a broken step: hold until the vehicle has the new graph')
  -- a rebase moved the graph (navgraph.transform): the same ids, but the AI's plan held the old frame's points
  local before = G.graphMoves or 0
  G.afterGraph(keep, same, true)
  T.check(#sent == 1 and (G.graphMoves or 0) == before + 1, 'a moved graph: no new path (the AI plans again by itself on the new map)')
  getPlayerVehicle = saved
end
do -- the game's loaded graph keeps each edge on one node only (map.lua convertToSingleSided)
  local P = function(x, y) return { x = x, y = y, z = 0 } end
  local one = {
    a = { pos = P(0, 0), links = { b = { oneWay = false } } },
    b = { pos = P(50, 0), links = {} },
    c = { pos = P(100, 0), links = { b = { oneWay = false } } },
    d = { pos = P(150, 0), links = { c = { oneWay = true, inNode = 'd' } } },
  }
  T.check(#G.validFrom({ 'a', 'b', 'c', 'd' }, 1, { one }) == 3, 'a reverse one-way step is not a valid continuation')
  local f, t = G.edgeUnder(one, 70, 1, 1, 0)
  T.check(f == 'b' and t == 'c', 'the edge under the car, stored on its far node: ' .. tostring(f) .. tostring(t))
  f, t = G.edgeUnder(one, 70, 1, -1, 0)
  T.check(f == 'c' and t == 'b', 'driven the other way: ' .. tostring(f) .. tostring(t))
  T.check(G.edgeUnder(one, 120, 1, 1, 0) == nil, 'a one-way edge against its way: none')
  f, t = G.edgeUnder(one, 120, 1, -1, 0)
  T.check(f == 'd' and t == 'c', 'a one-way edge its way: ' .. tostring(f) .. tostring(t))
  local j = G.joinStart({ 'c', 'd' }, 'a', 'b', one)
  T.check(#j == 3 and j[1] == 'b' and j[2] == 'c', 'joined through the forward endpoint across an edge stored on the far node')
  one.c.links.b = { oneWay = true, inNode = 'c' }
  j = G.joinStart({ 'c', 'd' }, 'a', 'b', one)
  T.check(#j == 2 and j[1] == 'c', 'a join must not traverse a one-way edge backwards')
end
do -- a new path waits for the car's copy of the graph
  local savedMap, gm = map, { buildSerial = 3 }
  map = { getMap = function() return gm end }
  local veh = { getId = function() return 77 end }
  T.check(not G.vehicleHasGraph(veh), 'a vehicle that has not taken the graph: wait')
  G.onVehicleMapmgrUpdate(77)
  T.check(G.vehicleHasGraph(veh), 'taken: go')
  gm.buildSerial = 4
  T.check(not G.vehicleHasGraph(veh), 'a newer graph: wait again')
  map = savedMap
end
T.check(G.compass(0, 1) == 0 and G.compass(1, 0) == 90 and G.compass(-1, 0) == 270 and G.compass(0, 0) == nil,
  'the car heading as a compass bearing')
do -- the route request carries the car's heading (a nil global here once broke every request)
  local got
  local savedCore, savedGet = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle')
  beamngEarth_core = { requestRoute = function(id, la0, lo0, la1, lo1, b) got = { b = b }; return true end }
  getPlayerVehicle = function() return { getDirectionVector = function() return { x = 1, y = 0, z = 0 } end } end
  G.clear()
  G.setDestination(39.3, -76.6, 'route test')
  local anchor = { geodeticToEnu = function() return 0, 0, 0 end }
  local ok, err = pcall(G.update, anchor, { x = 0, y = 0, lat = 39.28, lon = -76.59 })
  T.check(ok, 'update with a destination runs: ' .. tostring(err))
  T.check(got and got.b == 90, 'the route request has the heading east: ' .. tostring(got and got.b))
  G.clear()
  beamngEarth_core, getPlayerVehicle = savedCore, savedGet
end
do -- the minimap's distance counts the whole planned route, not only the arrows' reach
  local rp = { path = { { distToTarget = 2700 }, { distToTarget = 1000 }, { distToTarget = 0 } }, distance = 2700 }
  G.addRest(rp, 480000)
  T.check(rp.path[1].distToTarget == 482700 and rp.path[3].distToTarget == 480000 and rp.distance == 482700,
    'the rest of the route added to every point')
  G.addRest(rp, 0)
  T.check(rp.path[1].distToTarget == 482700, 'nothing left past the path: unchanged')
end
-- GitHub #623: arrival on the route, not by straight line; driving back along the route plans it again
do
  T.check(not G.arrived(35, 82, 2), 'within 40 m in a straight line, 82 m of route and two turns to go: not yet')
  T.check(G.arrived(35, 20, 2), 'the route\'s end reached')
  T.check(G.arrived(150, 10, 3), 'the route\'s end, the destination off the road beyond it: arrived')
  T.check(G.arrived(30, 500, 200), 'the destination reached away from the route')
  T.check(G.arrived(30, nil, 0) and not G.arrived(50, nil, 0), 'no route: by straight line, as before')
  local least, back = nil, false
  for _, r in ipairs({ 1000, 900, 800, 850, 950 }) do back, least = G.backtracking(least, r, 30) end
  T.check(not back and least == 800, 'turned round: 150 m back is not yet a re-plan')
  back, least = G.backtracking(least, 1010, 30)
  T.check(back and least == 800, '210 m back along the route at speed: planned again')
  T.check(not G.backtracking(800, 1010, 2), 'creeping (a U-turn manoeuvre): no re-plan')
  T.check(not G.backtracking(nil, 5000, 30), 'the first look sets the mark')
end
-- GitHub #103 / #38: a failed route request is asked again (it was never, the GPS steered straight for good)
do
  T.check(G.retryRoute(nil, 0, 0), 'no route asked yet: ask')
  T.check(not G.retryRoute({ points = {} }, 999, 0), 'a planned route: no new request here (off-route / backtrack do that)')
  T.check(not G.retryRoute(false, 10, 1) and G.retryRoute(false, 15, 1), 'one failure: again after 15 s')
  T.check(not G.retryRoute(false, 50, 3) and G.retryRoute(false, 60, 3), 'three in a row: after 60 s')
  T.check(G.retryRoute(false, 240, 20), 'never longer than 4 min')
end
-- GitHub #935 / #886: a route through waypoints, planned in one request, each passed in order
do
  local stops, why = G.routeStops({ { lat = 1, lon = 2, name = 'A' }, { 3, 4 }, { lat = 5, lon = 6, name = 'B' } })
  T.check(stops and #stops == 3 and stops[1].name == 'A' and stops[2].lat == 3 and stops[3].name == 'B',
    'stops from tables and pairs, in order')
  T.check(G.routeStops({}) == nil and G.routeStops(nil) == nil, 'none: refused')
  stops, why = G.routeStops({ { lat = 1, lon = 2 }, { lat = 99, lon = 0 } })
  T.check(stops == nil and why == 'bad coordinates', 'a bad stop refuses the list')
  local many = {}
  for k = 1, G.MAX_VIA + 2 do many[k] = { lat = k, lon = k } end
  T.check(G.routeStops(many) == nil, 'more than MAX_VIA waypoints: refused')
  -- tq255 (Codex r250a P2 #4): NaN is not a coordinate; the count is enforced while reading
  T.check(G.routeStops({ { 0 / 0, 1 }, { 1, 1 } }) == nil and G.routeStops({ { 1, 0 / 0 } }) == nil, 'NaN: refused')
  T.check(not G.setDestination(0 / 0, 1) and not G.setDestination(1, math.huge) and not G.setDestination(91, 0),
    'a NaN, infinite or out-of-range destination: refused')
  many[#many] = { lat = 'x', lon = 0 }
  local _, why2 = G.routeStops(many)
  T.check(why2 == 'at most ' .. (G.MAX_VIA + 1) .. ' points', 'too many: refused at the cap, before the rest is read')

  local sent = {}
  local savedCore, savedGet, savedApi = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle'), rawget(_G, 'beamngEarth_api')
  local events = {}
  beamngEarth_api = { _event = function(e, info) events[#events + 1] = { e, info } end }
  beamngEarth_core = { requestRoute = function(id, la0, lo0, la1, lo1, b, via) sent[#sent + 1] = { la1 = la1, via = via }
    return true end, takeRoute = function() return nil end }
  getPlayerVehicle = function() return nil end
  G.clear()
  T.check(G.setRoute({ { lat = 1, lon = 0, name = 'Charger' }, { lat = 2, lon = 0, name = 'Stop 2' },
    { lat = 0, lon = 0.0001, name = 'Home' } }), 'route set')
  T.check(G.status().name == 'Home' and #G.status().waypoints == 2, 'the last is the destination, two waypoints')
  -- (a flat test anchor: a degree is 1 km)
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }
  G.update(anchor, { x = 0, y = 0, lat = 0, lon = 0 })
  T.check(#sent == 1 and sent[1].la1 == 0 and #sent[1].via == 2 and sent[1].via[1][1] == 1 and sent[1].via[2][1] == 2,
    'one request, the waypoints in order')
  T.check(G.status() ~= nil, 'at the start, the destination 0 m off: not arrived while waypoints are ahead')
  G.reset()
  G.update(anchor, { x = 0, y = 1012, lat = 1.012, lon = 0 })
  T.check(#G.status().waypoints == 1 and G.status().waypoints[1].name == 'Stop 2', 'the first waypoint passed')
  T.check(events[1] and events[1][1] == 'waypointReached' and events[1][2].name == 'Charger' and events[1][2].left == 1,
    'the waypointReached event')
  G.reset()
  G.update(anchor, { x = 0, y = 2000, lat = 2, lon = 0 })
  T.check(G.status().waypoints == nil, 'the second passed: none left')
  G.reset()
  G.update(anchor, { x = 0, y = 0, lat = 0, lon = 0 })
  T.check(G.status() == nil and events[#events][1] == 'routeArrived', 'back home: arrived')
  T.check(G.setDestination(1, 1, 'plain') and G.status().waypoints == nil, 'a plain destination drops the waypoints')
  G.clear()
  beamngEarth_core, getPlayerVehicle, beamngEarth_api = savedCore, savedGet, savedApi
end
-- tq257 (Codex r250a/r250b): ONE rule passes a stop. Its place is the router's leg end, an index into the planned points
-- (G.legEnds), bound to the waypoint objects sent with that plan; it is passed when the car's progress along the plan
-- crosses it, on the line, at a speed it can drive (G.stopCrossed). Pure parts first, then a table of scenarios.
do
  local e = G.legEnds({ { 1, 1, 3 }, { 1, 1, 7 }, { 1, 1, 9 } }, 10, 2)
  T.check(e[1] == 4 and e[2] == 8, 'legEnds: 0-based leg ends as 1-based vertices')
  T.check(next(G.legEnds({ { 1, 1, 3 }, { 1, 1, 9 } }, 10, 2)) == nil, 'legEnds: legs not one more than the stops sent: none')
  T.check(next(G.legEnds(nil, 10, 0)) == nil and next(G.legEnds({ { 1, 1 } }, 10, 1)) == nil, 'legEnds: no legs: none')
  e = G.legEnds({ { 1, 1, 7 }, { 1, 1, 3 }, { 1, 1, 9 } }, 10, 2)
  T.check(e[1] == 8 and e[2] == nil, 'legEnds: a leg end going back: a gap')
  e = G.legEnds({ { 1, 1, 2.5 }, { 1, 1, 10 }, { 1, 1, 9 } }, 10, 2)
  T.check(e[1] == nil and e[2] == nil, 'legEnds: a fraction or past the last point: a gap')
  e = G.legEnds({ { 1, 1, -1 }, { 1, 1, 'x' }, { 1, 1, 9 } }, 10, 2)
  T.check(e[1] == nil and e[2] == nil, 'legEnds: negative or not a number: a gap')
  local function c(s0, off0, s1, off1, dt, v, carry)
    return G.stopCrossed({ s = s0, off = off0, at = 0, speed = v, carry = carry }, { s = s1, off = off1, at = dt, speed = v },
      1000)
  end
  T.check(c(990, 0, 1010, 0, 1, 20), 'stopCrossed: across the mark on the line')
  T.check(c(980, 0, 1000, 0, 1, 20), 'stopCrossed: to the mark')
  T.check(c(1020, 0, 1025, 0, 1, 5) and not c(1031, 0, 1040, 0, 1, 9), 'stopCrossed: from at most STOP_BACK_M past it')
  T.check(not c(950, 0, 990, 0, 1, 40), 'stopCrossed: still before it')
  T.check(not c(990, 31, 1010, 0, 1, 20) and not c(990, 0, 1010, 31, 1, 20), 'stopCrossed: off the line at either check')
  T.check(not c(10, 0, 1600, 0, 1, 20), 'stopCrossed: a teleport over it')
  T.check(c(800, 0, 1180, 0, 1, 223), 'stopCrossed: 223 m/s within 60 + 1.5 v dt')
  T.check(not c(800, 0, 1180, 0, 30, 0), 'stopCrossed: standing still for long is no licence to jump')
  T.check(not c(800, 0, 1180, 0, 30, 20) and c(800, 0, 1180, 0, 30, 20, 300),
    'stopCrossed: time counted at most STOP_DT_MAX_S; the recovery carry allowed')
  T.check(not G.stopCrossed(nil, { s = 1, off = 0, at = 0 }, 0) and not G.stopCrossed({ s = 0, off = 0, at = 0 },
    { s = 1, off = 0, at = 1 }, nil), 'stopCrossed: no check before or no mark: not passed')
end
do
  local K = 111320          -- (a true-scale anchor at the equator: metres)
  local function ll(x, y) return { y / K, x / K } end
  local function pt(x, y, name) return { lat = y / K, lon = x / K, name = name } end
  -- points every ~10 m along corners {{x, y}...}; at[k]: corner k's index (0-based, as the server sends it)
  local function polyline(cs)
    local pts, at = { ll(cs[1][1], cs[1][2]) }, { 0 }
    for k = 2, #cs do
      local a, b = cs[k - 1], cs[k]
      local n = math.max(1, math.floor(math.sqrt((b[1] - a[1]) ^ 2 + (b[2] - a[2]) ^ 2) / 10 + 0.5))
      for j = 1, n do pts[#pts + 1] = ll(a[1] + (b[1] - a[1]) * j / n, a[2] + (b[2] - a[2]) * j / n) end
      at[k] = #pts - 1
    end
    return pts, at
  end
  -- where along corners cs a car is after s metres
  local function along(cs, s)
    for k = 2, #cs do
      local a, b = cs[k - 1], cs[k]
      local L = math.sqrt((b[1] - a[1]) ^ 2 + (b[2] - a[2]) ^ 2)
      if s <= L then return a[1] + (b[1] - a[1]) * s / L, a[2] + (b[2] - a[2]) * s / L end
      s = s - L
    end
    return cs[#cs][1], cs[#cs][2]
  end
  local function length(cs)
    local L = 0
    for k = 2, #cs do L = L + math.sqrt((cs[k][1] - cs[k - 1][1]) ^ 2 + (cs[k][2] - cs[k - 1][2]) ^ 2) end
    return L
  end

  local saved = { rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle'), rawget(_G, 'beamngEarth_api'),
    rawget(_G, 'beamngEarth_settings'), os.clock, G.REROUTE_S }
  local clock, answer, requests, events, listener, avoid = 0, nil, {}, {}, nil, false
  os.clock = function() return clock end
  G.REROUTE_S = 0
  beamngEarth_core = {
    requestRoute = function(id, la0, lo0, la1, lo1, b, via, key)
      requests[#requests + 1] = { x = lo0 * K, y = la0 * K, via = via, key = key }
      return true
    end,
    takeRoute = function() local r = answer; answer = nil return r end }
  beamngEarth_api = { _event = function(ev, info)
    events[#events + 1] = { ev, info }
    if listener then listener(ev, info) end
  end }
  beamngEarth_settings = { get = function(k) return k == 'routeAvoidHighways' and avoid or nil end }
  getPlayerVehicle = function() return nil end
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * K, lat * K, 0 end }
  local lastX, lastY = nil, nil
  -- one check a second (the GPS's CHECK_S), the car's velocity from the last check unless given
  local function at(x, y, vx, vy)
    clock = clock + 1
    if not vx then vx, vy = lastX and x - lastX or 0, lastY and y - lastY or 0 end
    lastX, lastY = x, y
    local ok, err = pcall(G.update, anchor, { x = x, y = y, lat = y / K, lon = x / K, vx = vx, vy = vy })
    T.check(ok, 'update without error: ' .. tostring(err))
  end
  -- drive along corners cs at v m/s from s0 to s1 (inclusive)
  local function drive(cs, v, s0, s1)
    s0, s1 = s0 or 0, s1 or length(cs)
    local s = s0
    while true do
      at(along(cs, s))
      if s >= s1 then break end
      s = math.min(s1, s + v)
    end
  end
  -- the route set (stops: {x, y, name}...; the last the destination), planned along corners with the stops at corners
  -- stopAt[k]
  local function plan(stops, cs, stopAt)
    G.clear()
    events, requests, lastX, lastY = {}, {}, nil, nil
    local list = {}
    for k, s in ipairs(stops) do list[k] = pt(s[1], s[2], s[3]) end
    T.check(G.setRoute(list), 'route set')
    at(cs[1][1], cs[1][2])
    local pts, idx = polyline(cs)
    local legs = {}
    for k = 1, #stopAt do legs[k] = { 1, 1, idx[stopAt[k]] } end
    legs[#legs + 1] = { 1, 1, #pts - 1 }
    answer = { points = pts, dist = length(cs), dur = 100, legs = legs }
    at(cs[1][1], cs[1][2])
    T.check(G.route() ~= nil and #(G.status().waypoints or {}) == #stopAt, 'planned, the stops ahead')
    return pts, idx
  end
  local function reached()
    local out = {}
    for _, ev in ipairs(events) do
      if ev[1] == 'waypointReached' then out[#out + 1] = ev[2].name elseif ev[1] == 'routeArrived' then out[#out + 1] = '#' end
    end
    return table.concat(out, ',')
  end

  local straight = { { 0, 0 }, { 0, 1000 }, { 0, 2000 } }
  -- a loop crossing itself at X = (0, 1000): north, east, south, west through X again, on south to the end
  local loop = { { 0, 0 }, { 0, 1000 }, { 0, 2000 }, { 500, 2000 }, { 500, 1000 }, { 0, 1000 }, { -500, 1000 },
    { -500, 0 } }
  -- out and back on one road: the stop on the way back
  local outback = { { 0, 0 }, { 0, 1000 }, { 0, 2000 }, { 0, 1000 }, { 0, 500 } }
  local shapes = {
    { name = 'straight, the stop 39 m off the road', cs = straight, stops = { { 39, 1000, 'A' }, { 0, 2000, 'D' } },
      at = { 2 } },
    { name = 'loop, the stop on the second pass', cs = loop, stops = { { 0, 1000, 'A' }, { -500, 0, 'D' } }, at = { 6 },
      notBefore = 3000 },
    { name = 'out and back, the stop on the way back', cs = outback, stops = { { 0, 1000, 'A' }, { 0, 500, 'D' } },
      at = { 4 }, notBefore = 2500 },
    { name = 'two stops', cs = { { 0, 0 }, { 0, 800 }, { 0, 1600 }, { 0, 2400 } },
      stops = { { 0, 800, 'A' }, { 0, 1600, 'B' }, { 0, 2400, 'D' } }, at = { 2, 3 } },
  }
  for _, sh in ipairs(shapes) do
    for _, v in ipairs({ 20, 223 }) do
      local tag = sh.name .. ' at ' .. v .. ' m/s: '
      plan(sh.stops, sh.cs, sh.at)
      if sh.notBefore then
        drive(sh.cs, v, 0, sh.notBefore)
        T.check(reached() == '', tag .. 'not passed on the earlier pass through its place')
        drive(sh.cs, v, sh.notBefore)
      else
        drive(sh.cs, v)
      end
      local want = {}
      for k = 1, #sh.at do want[k] = sh.stops[k][3] end
      want[#want + 1] = '#'
      T.check(reached() == table.concat(want, ','), tag .. 'each passed once in order, then arrived (' .. reached() .. ')')
      T.check(#requests == 1, tag .. 'no plan asked again (' .. #requests .. ')')
    end
  end

  -- a road beside the route (40, 80, 120 m): the stop is never passed from it; past it, the GPS plans back to it
  for _, d in ipairs({ 40, 80, 120 }) do
    plan({ { 0, 1000, 'A' }, { 0, 2000, 'D' } }, straight, { 2 })
    local early = #requests
    drive({ { d, 0 }, { d, 1040 } }, 20)
    T.check(reached() == '' and (d >= 120 or #requests == early), 'parallel ' .. d .. ' m: not passed, no plan before it')
    drive({ { d, 1040 }, { d, 1200 } }, 20)
    local r = requests[#requests]
    T.check(reached() == '' and #requests > early and r.y > 1060 and r.via and #r.via == 1
      and math.abs(r.via[1][1] * K - 1000) < 1e-6, 'parallel ' .. d .. ' m: past it, planned back through it')
  end

  -- a teleport over the stop: not passed, planned again from there; the new plan's leg end then passes it
  local function teleportOver()
    plan({ { 0, 1000, 'A' }, { 0, 2000, 'D' } }, straight, { 2 })
    drive(straight, 20, 0, 100)
    local n = #requests
    at(0, 1600, 0, 0)
    T.check(reached() == '' and #requests == n + 1 and #requests[#requests].via == 1, 'teleport over it: not passed, '
      .. 'planned again through it')
  end
  teleportOver()
  local back = { { 0, 1600 }, { 0, 1700 }, { -20, 1700 }, { -20, 1000 }, { 0, 1000 }, { 0, 2000 } }
  local bpts, bidx = polyline(back)
  answer = { points = bpts, dist = length(back), dur = 100, legs = { { 1, 1, bidx[5] }, { 1, 1, #bpts - 1 } } }
  drive(back, 20)
  T.check(reached() == 'A,#', 'teleport, then the plan back: passed once, then arrived (' .. reached() .. ')')

  -- a failed re-plan keeps the old plan: driven back to the stop on it, it is passed once
  teleportOver()
  answer = { error = 'no route' }
  drive({ { 0, 1600 }, { 0, 1005 } }, 20)
  T.check(reached() == 'A', 'failed re-plan, driven back to it: passed once (' .. reached() .. ')')
  drive({ { 0, 1000 }, { 0, 2000 } }, 20)
  T.check(reached() == 'A,#', 'failed re-plan: then arrived, the stop not again (' .. reached() .. ')')

  -- a listener on waypointReached replaces the route or clears it: no error, and its state stays
  plan({ { 0, 1000, 'A' }, { 0, 2000, 'D' } }, straight, { 2 })
  listener = function(ev)
    if ev == 'waypointReached' then
      T.check(G.setRoute({ pt(500, 500, 'C'), pt(900, 900, 'E') }), 'listener: setRoute from the event')
    end
  end
  drive(straight, 20, 0, 1100)
  listener = nil
  local st = G.status()
  T.check(reached() == 'A' and st and st.name == 'E' and st.waypoints and st.waypoints[1].name == 'C',
    'listener replaced the route: the new one stays')
  at(0, 1120)
  T.check(#requests >= 2 and requests[#requests].via and math.abs(requests[#requests].via[1][2] * K - 500) < 1e-6,
    'listener replaced the route: planned through its stop')
  plan({ { 0, 1000, 'A' }, { 0, 2000, 'D' } }, straight, { 2 })
  listener = function(ev) if ev == 'waypointReached' then G.clear() end end
  drive(straight, 20, 0, 1100)
  listener = nil
  T.check(reached() == 'A' and G.status() == nil, 'listener cleared the route: cleared, no error')
  -- ... and on routeArrived (fired after the GPS cleared): its new route stays
  plan({ { 0, 1000, 'A' }, { 0, 2000, 'D' } }, straight, { 2 })
  listener = function(ev) if ev == 'routeArrived' then G.setDestination(0, 500 / K, 'next') end end
  drive(straight, 20)
  listener = nil
  T.check(reached() == 'A,#' and G.status() and G.status().name == 'next', 'routeArrived listener: its new destination stays')

  -- two stops passed between two checks: both, in order, in that one update
  plan({ { 0, 1000, 'A' }, { 0, 1010, 'B' }, { 0, 2000, 'D' } }, { { 0, 0 }, { 0, 1000 }, { 0, 1010 }, { 0, 2000 } },
    { 2, 3 })
  drive(straight, 40, 30, 990)
  T.check(reached() == '', 'two stops 10 m apart: not yet')
  at(0, 1030)
  T.check(reached() == 'A,B', 'two stops 10 m apart: both passed in one check, in order (' .. reached() .. ')')

  -- a plan in flight while stop 1 passes: stop 2 takes ITS leg end from the plan (bound to the objects sent), not stop
  -- 1's; asked at y = 900 (the setting changed), answered at y = 1100
  local cs3 = { { 0, 0 }, { 0, 1000 }, { 0, 1500 }, { 0, 2000 } }
  plan({ { 0, 1000, 'A' }, { 0, 1500, 'B' }, { 0, 2000, 'D' } }, cs3, { 2, 3 })
  drive(cs3, 20, 0, 880)
  avoid = true
  at(0, 900)
  T.check(#requests == 2 and #requests[2].via == 2, 'plan in flight: asked with both stops')
  drive(cs3, 20, 920, 1100)
  T.check(reached() == 'A', 'plan in flight: stop 1 passed on the old plan')
  local fresh = { { 0, 900 }, { 0, 1000 }, { 0, 1500 }, { 0, 2000 } }
  local fpts, fidx = polyline(fresh)
  answer = { points = fpts, dist = length(fresh), dur = 100,
    legs = { { 1, 1, fidx[2] }, { 1, 1, fidx[3] }, { 1, 1, #fpts - 1 } } }
  drive(cs3, 20, 1120, 1480)
  T.check(reached() == 'A' and #requests == 2, 'plan in flight: stop 2 not passed early, nothing asked again')
  drive(cs3, 20, 1500, 1520)
  T.check(reached() == 'A,B', 'plan in flight: stop 2 passed at its own leg end (' .. reached() .. ')')
  drive(cs3, 20, 1540)
  T.check(reached() == 'A,B,#' and #requests == 2, 'plan in flight: then arrived')
  avoid = false

  -- a new plan's distances start again: asked at y = 1000 (2000 m along the old plan), it goes out to the stop and back
  -- through the car's place (1000 m along it); the old progress must not put the car on that later stretch
  local old = { { 0, -1000 }, { 0, 1500 }, { 0, 600 } }
  plan({ { 0, 1500, 'A' }, { 0, 600, 'D' } }, old, { 2 })
  drive(old, 20, 0, 2000)
  avoid = true
  local re = { { 0, 1000 }, { 0, 1500 }, { 0, 600 } }
  local rpts, ridx = polyline(re)
  answer = { points = rpts, dist = length(re), dur = 100, legs = { { 1, 1, ridx[2] }, { 1, 1, #rpts - 1 } } }
  drive(old, 20, 2020)
  T.check(reached() == 'A,#' and #requests == 2, 'a new plan through the car\'s place twice: on its first stretch, the '
    .. 'stop passed, arrived, nothing asked again (' .. reached() .. ', ' .. #requests .. ' requests)')
  avoid = false

  G.clear()
  beamngEarth_core, getPlayerVehicle, beamngEarth_api, beamngEarth_settings, os.clock, G.REROUTE_S =
    saved[1], saved[2], saved[3], saved[4], saved[5], saved[6]
end
-- Maneuvers follow the accepted plan, survive a failed replan and disappear with a new destination.
do
  local savedCore, savedGet = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle')
  local check, reroute = G.CHECK_S, G.REROUTE_S
  G.CHECK_S = 0
  local answer, requests = nil, 0
  beamngEarth_core = {
    requestRoute = function() requests = requests + 1 return true end,
    takeRoute = function() local r = answer; answer = nil return r end,
  }
  getPlayerVehicle = function() return nil end
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }
  local player = { x = 0, y = 0, lat = 0, lon = 0 }
  G.setDestination(0, 1, 'East')
  G.update(anchor, player)
  answer = { points = { { 0, 0 }, { 0, 1 } }, dist = 1000, dur = 60,
    steps = { { type = 'turn', modifier = 'right', location = { lat = 0, lon = 0.5 } } } }
  G.update(anchor, player)
  local first = G.route()
  T.check(first and first.steps[1].modifier == 'right', 'accepted route keeps its maneuvers')
  player.y, player.lat = 300, 0.3
  G.REROUTE_S = -1
  G.update(anchor, player)
  G.REROUTE_S = reroute
  T.check(requests == 2, 'off-route replan requested')
  answer = { error = 'HTTP 429', points = {} }
  G.update(anchor, player)
  T.check(G.route().version == first.version and G.route().steps[1].modifier == 'right',
    'failed replan retains the current plan and its maneuvers')
  G.REROUTE_S = -1
  G.update(anchor, player)
  G.REROUTE_S = reroute
  answer = { points = { { 0.3, 0 }, { 0, 1 } }, dist = 1100, dur = 70,
    steps = { { type = 'merge', modifier = 'left' } } }
  G.update(anchor, player)
  T.check(G.route().version > first.version and G.route().steps[1].type == 'merge',
    'a successful replan replaces the maneuvers with its own')
  G.setDestination(0, 2, 'Further east')
  T.check(G.route() == nil, 'new destination drops the old maneuvers')
  G.clear()
  T.check(G.route() == nil, 'clear has no maneuver data')
  G.CHECK_S, G.REROUTE_S = check, reroute
  beamngEarth_core, getPlayerVehicle = savedCore, savedGet
end
-- At speed the arrows are the route's line, its heights from rays onto the ground loaded then: a bridge deck that
-- arrives later lifts them at the next check, not after another LINE_REBUILD_M (codex-speedlod, 130 mph).
do
  local savedCore, savedGet, savedGm, savedRay = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle'),
    rawget(_G, 'core_groundMarkers'), rawget(_G, 'castRayStatic')
  local savedVec = rawget(_G, 'vec3')
  vec3 = savedVec or function(x, y, z) return { x = x, y = y, z = z } end
  local check = G.CHECK_S
  G.CHECK_S = 0
  local answer, serial, deck = nil, 0, nil
  beamngEarth_core = { requestRoute = function() return true end,
    takeRoute = function() local r = answer; answer = nil return r end, groundSerial = function() return serial end }
  getPlayerVehicle = function() return nil end
  local sets = 0
  core_groundMarkers = { setPath = function() sets = sets + 1 return true end, routePlanner = { path = {} } }
  -- the ground at 0 m; the deck (once loaded) 12 m up between 300 and 500 m east
  castRayStatic = function(from, _, len)
    if deck and from.x >= 300 and from.x <= 500 then return from.z - 12 end
    return from.z
  end
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }
  local player = { x = 0, y = 0, z = 0, vx = 58, vy = 0, lat = 0, lon = 0 }
  G.setDestination(0, 3, 'East')
  G.update(anchor, player)
  answer = { points = { { 0, 0 }, { 0, 3 } }, dist = 3000, dur = 100 }
  G.update(anchor, player)
  local function deckZ()
    for _, p in ipairs(core_groundMarkers.routePlanner.path) do
      if p.pos.x >= 350 and p.pos.x <= 450 then return p.pos.z end
    end
  end
  local n0 = G.lineSets or 0
  T.check(n0 > 0 and math.abs(deckZ()) < 1e-9, 'line arrows at speed, on the ground under the bridge before its deck')
  G.update(anchor, player)
  T.check((G.lineSets or 0) == n0, 'nothing new: the line is not set again')
  deck, serial = true, 1         -- the deck's road tile came: a collision rebuild
  G.update(anchor, player)
  T.check((G.lineSets or 0) == n0 + 1 and math.abs(deckZ() - 12) < 1e-9 and (G.lineRefreshes or 0) >= 1,
    'the ground changed: set again at the next check, the arrows on the deck')
  G.update(anchor, player)
  T.check((G.lineSets or 0) == n0 + 1, 'and once only')
  G.clear()
  G.CHECK_S = check
  beamngEarth_core, getPlayerVehicle, core_groundMarkers, castRayStatic = savedCore, savedGet, savedGm, savedRay
  vec3 = savedVec
end
-- Marker simplification must not remove topology: nearby nodes may still be required edges.
do
  local function node(x, links, z) return { pos = { x = x, y = 0, z = z or 0 }, links = links or {} } end
  local nodes = { a = node(0), b = node(0.07, { a = {} }), c = node(40, { b = {} }) }
  local path = { { wp = 'a', pos = nodes.a.pos }, { wp = 'c', pos = nodes.c.pos } }
  local function ids() return table.concat(G.pathNodes(path, nodes), ',') end
  T.check(ids() == 'a,b,c', 'restore a merged 7 cm edge stored on its far endpoint')
  T.check(#G.validFrom(G.pathNodes(path, nodes), 1, { nodes }) == 3, 'restored path is connected')
  T.check(#path == 2 and path[2].wp == 'c', 'restoring the AI path leaves the marker path unchanged')
  nodes.d = node(0.5, { b = {} }); nodes.c.links = { d = {} }
  T.check(ids() == 'a,b,d,c', 'restore multiple nodes merged into the same marker')
  nodes.b.links.d = {}; nodes.d.links.a = {} -- a short cycle, not an unbounded search
  local joined = G.pathNodes(path, nodes)
  T.check(#joined <= 4 and joined[#joined] == 'c', 'short cycles terminate with a connected path')
  nodes.b.links.d, nodes.d.links.a = nil, nil
  nodes.d.pos.x = 1.01
  T.check(ids() == 'a,c', 'do not repair a chain which leaves the marker merge radius')
  nodes.d.pos.x = 0.5; nodes.d.pos.z = 12
  T.check(ids() == 'a,c', 'an overlapping elevated road is not a merged node')
  nodes.d.pos.z = 0
  nodes.b.links.a = { oneWay = true, inNode = 'b' }
  T.check(ids() == 'a,c', 'do not restore a connection against a one-way edge')
  nodes.b.links.a.inNode = 'a'
  T.check(ids() == 'a,b,d,c', 'restore a short connection in its legal direction')
  nodes.d.links.b = { drivability = 0 }
  T.check(ids() == 'a,c', 'an undrivable short connector is not restored')
  nodes.d.links.b = nil
  T.check(ids() == 'a,c', 'a genuine disconnected route is left for validation to truncate')
  nodes.a.links.c = {}
  T.check(ids() == 'a,c', 'an existing direct edge needs no reconstruction')
  nodes.a.links.c = { oneWay = true, inNode = 'c' }; nodes.d.links.b = {}
  T.check(ids() == 'a,c', 'an existing illegal direct edge is not replaced with an invented detour')
  nodes.a.links.c = nil
  path = { { wp = 'a' }, { wp = 'c' }, { wp = 'a' } }
  nodes.b.links.a = {}
  T.check(ids() == 'a,b,d,c,a', 'restore only a local merge gap and retain the planned return')
  path = { { wp = 'missing' }, { wp = 'c' } }
  T.check(ids() == 'missing,c', 'missing graph nodes remain invalid without throwing')
  nodes = { a = node(0.6), b = node(-0.6, { a = {} }), c = node(-40, { b = {} }) }
  path = { { wp = 'a', pos = { x = 0, y = 0, z = 0 } }, { wp = 'c', pos = nodes.c.pos } }
  T.check(ids() == 'a,b,c', 'the merge radius is centred on the retained marker position, not its waypoint')
  nodes.b.pos.x = -1
  T.check(ids() == 'a,b,c', 'the stock inclusive one-metre merge boundary is restored')
  nodes.b.pos.x = -1.001
  T.check(ids() == 'a,c', 'nodes beyond the stock merge radius remain invalid')
end
-- A viaduct (one-way, eastbound, 400 m up its approach) over a two-way track whose line runs 3 m beside it, 24 m
-- below (the A7's Zillbach viaduct, 2026-11-16): height-aware choices take the deck, the 2D one the track.
do
  local function n(x, y, z, links) return { pos = { x = x, y = y, z = z }, links = links or {} } end
  local ow = function(from) return { oneWay = true, inNode = from } end
  local vnodes = { d0 = n(-200, 0, 30), d1 = n(0, 0, 30), d2 = n(200, 0, 30), d3 = n(400, 0, 30),
    t1 = n(0, -3, 6), t2 = n(400, -3, 6) }
  vnodes.d0.links.d1 = ow('d0'); vnodes.d1.links.d2 = ow('d1'); vnodes.d2.links.d3 = ow('d2')
  vnodes.t1.links.t2 = {}
  local segs = G.edgeSegments(vnodes)
  local _, _, flat = G.nearestEdge(segs, 150, -2.5, 1, 0)
  T.check(flat and flat.segment.a:sub(1, 1) == 't', 'in 2D the track under the viaduct is the nearer edge (the old pick)')
  local d3, z3, deck = G.nearestEdge3(segs, 150, -2.5, 30.5, 1, 0)
  T.check(deck and deck.segment.a:sub(1, 1) == 'd' and math.abs(z3 - 30) < 1e-9 and math.abs(d3 - 2.5) < 1e-9,
    'nearestEdge3 from the car\'s height takes the deck, with its height and 2D distance')
  local _, _, low = G.nearestEdge3(segs, 150, -2.5, 6, 1, 0)
  T.check(low and low.segment.a:sub(1, 1) == 't', 'from the track\'s height the track')
  local _, z, pick = G.recoverPick(segs, -100, -2.5, 1, 0, 50, -2.9, 1, 0, 30.5, 150)
  T.check(pick and pick.segment.a:sub(1, 1) == 'd' and math.abs(z - 30) < 1e-9,
    'recovery ahead picks the viaduct the car is on, joined to its road')
  _, _, pick = G.recoverPick(segs, -100, -2.5, 1, 0, 50, -2.9, -1, 0, 30.5, 150)
  T.check(pick and pick.segment.a:sub(1, 1) == 't', 'never against a one-way carriageway: the only edge drivable west')
  local carNodes = { d0 = vnodes.d0, d1 = vnodes.d1, d2 = vnodes.d2, d3 = vnodes.d3, t1 = vnodes.t1, t2 = vnodes.t2,
    u = n(-200, -40, 6, { t1 = {} }) }
  _, _, pick = G.recoverPick(G.edgeSegments(carNodes), -150, -38, 1, 0.19, 50, -2.9, 1, 0, 6.5, 150)
  T.check(pick and pick.segment.a:sub(1, 1) == 't', 'a car down on the track road stays on its own road')
end
T.done('test_gps')
