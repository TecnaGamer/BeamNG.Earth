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
-- Maneuvers follow the accepted plan, survive a failed replan and disappear with a new destination.
do
  local savedCore, savedGet = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle')
  local check, savedClock = G.CHECK_S, os.clock
  local clock = 0
  os.clock = function() return clock end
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
  clock = clock + G.REROUTE_S + 1
  G.update(anchor, player)
  T.check(requests == 2, 'off-route replan requested')
  answer = { error = 'HTTP 429', points = {} }
  G.update(anchor, player)
  T.check(G.route().version == first.version and G.route().steps[1].modifier == 'right',
    'failed replan retains the current plan and its maneuvers')
  clock = clock + G.ROUTE_RETRY_S + 1
  G.update(anchor, player)
  answer = { points = { { 0.3, 0 }, { 0, 1 } }, dist = 1100, dur = 70,
    steps = { { type = 'merge', modifier = 'left' } } }
  G.update(anchor, player)
  T.check(G.route().version > first.version and G.route().steps[1].type == 'merge',
    'a successful replan replaces the maneuvers with its own')
  G.setDestination(0, 2, 'Further east')
  T.check(G.route() == nil, 'new destination drops the old maneuvers')
  G.clear()
  T.check(G.route() == nil, 'clear has no maneuver data')
  G.CHECK_S, os.clock = check, savedClock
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
-- The maps' distances, times and re-plans along one drive (a flat test anchor: 1 degree of longitude is 1 km).
do
  local savedCore, savedGet = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle')
  local check, savedClock = G.CHECK_S, os.clock
  local clock = 0
  os.clock = function() return clock end
  G.CHECK_S = 0
  local answer, requests = nil, 0
  beamngEarth_core = { requestRoute = function() requests = requests + 1 return true end,
    takeRoute = function() local r = answer; answer = nil return r end }
  getPlayerVehicle = function() return nil end
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }
  local player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
  local function plan(points, dist, steps)
    G.update(anchor, player)
    answer = { points = points, dist = dist, dur = 1000, steps = steps }
    G.update(anchor, player)
    G.update(anchor, player)
  end
  local function at(lat, lon) return { lat = lat, lon = lon } end
  -- 1 km of town in 900 s, then 9 km of motorway in 100 s
  G.setDestination(0, 10, 'East')
  local east = { { 0, 0 }, { 0, 1 }, { 0, 10 } }
  local steps = { { type = 'depart', offset = 0, distance = 1000, duration = 900, name = 'Elm Street', location = at(0, 0) },
    { type = 'on ramp', modifier = 'right', offset = 1000, distance = 9000, duration = 100, name = '', ref = 'I 95',
      location = at(0, 1) },
    { type = 'arrive', modifier = 'left', offset = 10000, distance = 0, duration = 0, location = at(0, 10) } }
  plan(east, 10000, steps)
  T.near(G.status().eta, 1000, 1e-6, 'at the start: the whole time')
  player.x, player.lon, player.vx = 500, 0.5, 20
  G.update(anchor, player)
  local g = G.guide(clock)
  T.check(g.next.step.type == 'on ramp' and g.after.step.type == 'arrive' and g.on.step.name == 'Elm Street',
    'the ramp next, the arrival after it, on Elm Street')
  T.near(g.dist, 500, 1e-3, 'in 500 m')
  T.near(G.guide(clock + 1).dist, 480, 1e-3, 'between two checks the car is taken on at its speed')
  T.near(G.guide(clock + 60).dist, 470, 1e-3, '... for 1.5 s at most')
  player.x, player.lon = 1000, 1
  G.update(anchor, player)
  T.near(G.status().eta, 100, 1e-3, 'out of town: the motorway at its own speed (its share of the distance said 900 s)')
  T.near(G.status().remaining, 9000, 1e-3, 'and 9 km left')
  -- a missed turn: 60 m off the route for 4 s at speed is planned again (120 m, before)
  requests, clock = 0, clock + 100
  player.y, player.lat = 60, 0.06
  G.update(anchor, player)
  T.check(requests == 0 and not G.guide(clock).rerouting, '60 m off: not yet')
  clock = clock + G.OFF_NEAR_S
  G.update(anchor, player)
  T.check(requests == 1 and G.guide(clock).rerouting, '... for 4 s: planned again, and shown so')
  -- the new plan does not bring the car back (a track the map does not have): the next one waits longer
  answer = { points = east, dist = 10000, dur = 1000, steps = steps }
  G.update(anchor, player)
  clock = clock + G.REROUTE_S + 1
  G.update(anchor, player); clock = clock + G.OFF_NEAR_S; G.update(anchor, player)
  T.check(requests == 1, 'the second in a row: not after 8 s')
  clock = clock + G.REROUTE_S
  G.update(anchor, player)
  T.check(requests == 1 and not G.guide(clock).rerouting and G.guide(clock).lost,
    '... nor after 16 s while it stands where the last plan was made; and no "new route" is announced')
  player.x, player.lon = 600, 0.6
  G.update(anchor, player)
  T.check(requests == 2 and G.guide(clock).rerouting, '... but once it has driven on')
  -- the daily limit: no plan is coming, so none is announced
  answer = { error = 'limit', retryAt = os.time() + 3600 }
  G.update(anchor, player)
  clock, player.x, player.lon = clock + 100, 700, 0.7
  G.update(anchor, player); clock = clock + G.OFF_NEAR_S; G.update(anchor, player)
  T.check(requests == 2 and not G.guide(clock).rerouting and G.guide(clock).lost, 'the daily limit reached: off the route, no plan')
  T.check(G.rerouteWait(0) == 8 and G.rerouteWait(2) == 32 and G.rerouteWait(9) == 60, 'never more than a minute')
  T.check(not G.strayed(nil, 60, 1, 0) and select(2, G.strayed(3, 60, 1, 9)) == nil,
    'standing beside the road (a car park): no plan')
  T.check(select(2, G.strayed(3, 44, 20, 9)) == nil, 'back within 45 m: forgotten')

  -- driving back along the route, standing, off it: the guess between two checks goes the car's way, or nowhere
  G.clear()
  clock = clock + 1000
  player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
  G.setDestination(0, 10, 'East')
  plan(east, 10000, steps)
  player.x, player.lon, player.vx = 500, 0.5, -10
  G.update(anchor, player)
  T.near(G.guide(clock + 1).dist, 510, 1e-3, 'driving back: the turn is further away')
  T.check(G.guide(clock).pace == -10, 'and known to drive against the route')
  player.vx = 0
  G.update(anchor, player)
  T.near(G.guide(clock + 1).eta, G.guide(clock).eta, 1e-9, 'standing: the time left stands too')
  -- past the exit, 50 m off for less than 4 s, then under the road the route goes on by: still off it, still the same 4 s
  local over = { { 0, 0 }, { 0, 1 }, { 0.3, 1.2 }, { 0.3, 1.6 }, { -1, 1.6 } }
  G.clear()
  clock = clock + 1000
  player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
  G.setDestination(-1, 1.6, 'South')
  plan(over, 2680, { { type = 'depart', offset = 0, distance = 1000, duration = 50, location = at(0, 0) },
    { type = 'off ramp', modifier = 'slight left', offset = 1000, distance = 1680, duration = 100, location = at(0, 1) },
    { type = 'arrive', offset = 2680, distance = 0, duration = 0, location = at(-1, 1.6) } })
  local function on(x, dt)
    clock = clock + (dt or 1)
    player.x, player.lon, player.vx = x, x / 1000, 36
    G.update(anchor, player)
    return G.guide(clock)
  end
  on(980, 100)
  requests = 0
  T.check(not on(1016).unsure, 'on the route')
  T.check(on(1100).unsure and not G.guide(clock).lost, 'off it, not yet long enough for a new plan: unsure at once')
  T.check(on(1590).unsure and requests == 0, 'under the bridge: not back on it')
  on(1626); on(1662); on(1698)
  T.check(requests == 1, 'planned again 4 s after it left the route, bridge or not')

  -- a very long route's line, drawn up to 32 m off its road (the server's slack): the car on the road 60 m beside the
  -- line is on the route, 100 m beside it is not
  for _, c in ipairs({ { 32, 60, 0 }, { 32, 100, 1 }, { nil, 60, 1 }, { 1e9, 250, 1 } }) do
    G.clear()
    clock = clock + 1000
    player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
    G.setDestination(0, 30, 'Far')
    G.update(anchor, player)
    answer = { points = { { 0, 0 }, { 0, 30 } }, dist = 30000, dur = 1000, slack = c[1] }
    G.update(anchor, player)
    requests = 0
    for x = 0, 400, 20 do
      clock = clock + 1
      player.x, player.lon, player.y, player.lat, player.vx = x, x / 1000, c[2], c[2] / 1000, 20
      G.update(anchor, player)
    end
    T.check((requests > 0) == (c[3] > 0), string.format('slack %s, %d m beside the line: %d plans', tostring(c[1]), c[2], requests))
  end

  -- round three sides of a block, the car straight along the fourth: back on the route at once, no plan
  local block = { { 0, 0 }, { 0, 1 }, { 0.1, 1 }, { 0.1, 1.11 }, { 0, 1.11 }, { 0, 3 } }
  G.clear()
  clock = clock + 1000
  player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
  G.setDestination(0, 3, 'East')
  plan(block, 3200, { { type = 'depart', offset = 0, distance = 3200, duration = 200, location = at(0, 0) },
    { type = 'arrive', offset = 3200, distance = 0, duration = 0, location = at(0, 3) } })
  on(990, 100)
  requests = 0
  local v = 14
  for x = 1004, 1200, v do
    clock = clock + 1
    player.x, player.lon, player.vx = x, x / 1000, v
    G.update(anchor, player)
    if x > 1130 then T.check(not G.guide(clock).unsure and not G.guide(clock).lost, 'on the route again at ' .. x) end
  end
  T.check(requests == 0, 'a short cut back onto the route: no new plan')

  -- a round trip that ends a hair nearer to the car than it starts, the car standing: at its start
  G.clear()
  clock = clock + 1000
  player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
  G.setRoute({ { lat = 0, lon = 2 }, { lat = 0, lon = 0.001 } })
  G.update(anchor, player)
  answer = { points = { { 0, 0.004 }, { 0, 2 }, { 0, 0.001 } }, dist = 3995, dur = 300, steps = {
    { type = 'depart', offset = 0, distance = 1996, duration = 150, location = at(0, 0.004) },
    { type = 'arrive', offset = 1996, distance = 0, duration = 0, location = at(0, 2) },
    { type = 'depart', offset = 1996, distance = 1999, duration = 150, location = at(0, 2) },
    { type = 'arrive', offset = 3995, distance = 0, duration = 0, location = at(0, 0.001) } } }
  G.update(anchor, player)
  T.check(G.status() and G.status().remaining > 3900 and not G.guide(clock).next.final, 'the whole trip ahead')

  -- a round trip on one road, 5 km out and back: a rebase on the way back keeps the way back
  G.clear()
  player = { x = 0, y = 0, lat = 0, lon = 0, vx = 0, vy = 0 }
  beamngEarth_api = nil
  G.setRoute({ { lat = 0, lon = 5 }, { lat = 0, lon = 0.001 } })
  local pts = {}
  for k = 0, 50 do pts[#pts + 1] = { 0, k / 10 } end
  for k = 49, 0, -1 do pts[#pts + 1] = { 0.001, k / 10 } end
  plan(pts, 10000)
  for k = 1, 50 do player.x, player.lon, player.vx = k * 100, k / 10, 20; G.update(anchor, player) end
  for k = 49, 20, -1 do player.x, player.lon, player.vx = k * 100, k / 10, -20; G.update(anchor, player) end
  T.near(G.status().remaining, 2000, 20, 'on the way back, 2 km left')
  local moved = { geodeticToEnu = function(_, lat, lon) return lon * 1000 - 2000, lat * 1000, 0 end }
  player.x, player.vx = 0, 0      -- (standing at a light: the direction says nothing)
  G.update(moved, player)
  T.near(G.status().remaining, 2000, 20, 'after a rebase still 2 km (it was found on the way out again: 8 km)')
  G.clear()
  G.CHECK_S, os.clock = check, savedClock
  beamngEarth_core, getPlayerVehicle = savedCore, savedGet
end
-- The rest of a route past the arrows, by its real lengths (NY to LA: the flat frame's own sum is 232 km short)
do
  local e = { x = { 0, 100, 200 }, y = { 0, 0, 0 }, cum = { 0, 100, 200 }, along = { 0, 100, 1000 } }
  T.near(G.restAfter(e, 50), 950, 1e-9, 'rest: near the car'); T.near(G.restAfter(e, 150), 450, 1e-9, 'rest: far along')
  T.check(G.restAfter(e, 200) == 0 and G.restAfter(e, 900) == 0, 'rest: nothing past the end')
  T.near(G.restAfter({ x = e.x, y = e.y, cum = e.cum }, 50), 150, 1e-9, 'rest: no real lengths, the frame\'s')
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
-- tq266: the maps' stops are a queue of plain destinations (G.setQueue). The route goes to the first stop alone; it is
-- arrived at by the destination's rule (G.arrived), then once the next entry is planned; routeArrived only at the end.
do
  local check = G.CHECK_S
  G.CHECK_S = 0
  local sent, answers, events = {}, {}, {}
  local savedCore, savedGet, savedApi = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle'), rawget(_G, 'beamngEarth_api')
  beamngEarth_api = { _event = function(e, info) events[#events + 1] = { e, info } end }
  beamngEarth_core = {
    requestRoute = function(id, la0, lo0, la1, lo1, b, via) sent[#sent + 1] = { id = id, la1 = la1, lo1 = lo1, via = via }
      return true end,
    takeRoute = function(id) local r = answers[id]; answers[id] = nil return r end }    -- (by id, as core's mailbox)
  getPlayerVehicle = function() return nil end
  local savedGm, paths = rawget(_G, 'core_groundMarkers'), {}
  core_groundMarkers = { setPath = function(t) paths[#paths + 1] = t or 'none' return true end }
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }   -- (a degree: 1 km)
  local function at(y) return { x = 0, y = y, lat = y / 1000, lon = 0 } end
  G.clear()
  local rev0 = G.stopsRev()
  T.check(G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'S2' }, { lat = 0, lon = 0, name = 'Home' } }),
    'queue set')
  local st = G.status()
  T.check(st.name == 'Home' and #st.waypoints == 2 and st.queue == true and st.stopsRev > rev0,
    'the destination last, two stops, a queue, a new revision')
  G.update(anchor, at(0))
  T.check(#sent == 1 and sent[1].la1 == 1 and sent[1].via == nil, 'planned to the first stop alone, no via list')
  T.check(G.status() ~= nil and #events == 0, 'at Home (0 m) with stops ahead: not arrived')
  answers[sent[1].id] = { points = { { 0, 0 }, { 1, 0 } }, dist = 1000, dur = 60 }
  G.update(anchor, at(0))
  T.check(G.route() and G.route().dist == 1000, 'the plan to S1 taken')
  G.setAutodrive(true)
  G.update(anchor, at(500))
  T.check(#G.status().waypoints == 2 and #events == 0, 'halfway: S1 still ahead')
  local rev1 = G.stopsRev()
  G.update(anchor, at(980))     -- (20 m of the plan left, on it: the destination's rule)
  st = G.status()
  T.check(st and #st.waypoints == 1 and st.waypoints[1].name == 'S2' and st.queue == true, 'S1 reached: S2 next')
  T.check(#events == 1 and events[1][1] == 'waypointReached' and events[1][2].name == 'S1' and events[1][2].left == 1,
    'one waypointReached, no routeArrived')
  T.check(G.route() == nil and not G.autodrive() and G.stopsRev() > rev1,
    'a new leg (no plan), autodrive stopped at the stop, a new revision')
  G.update(anchor, at(980))
  T.check(#sent == 2 and sent[2].la1 == 2 and sent[2].via == nil and #events == 1, 'the next check plans S2 alone, once')
  answers[sent[1].id] = { points = { { 0, 0 }, { 1, 0 } }, dist = 1000, dur = 60 }   -- (a late answer for S1: not taken)
  G.update(anchor, at(1000))
  T.check(G.route() == nil and #G.status().waypoints == 1, "S1's old plan is not this leg's")
  G.update(anchor, at(1975))    -- (no plan yet: 25 m straight from S2)
  st = G.status()
  T.check(st and st.waypoints == nil and st.queue == nil and #events == 2 and events[2][2].name == 'S2'
    and events[2][2].left == 0, 'S2 reached: on to the destination, a plain one now')
  G.update(anchor, at(1975))
  T.check(sent[#sent].la1 == 0 and sent[#sent].via == nil, 'planned to Home')
  G.update(anchor, at(10))
  T.check(G.status() == nil and #events == 3 and events[3][1] == 'routeArrived' and events[3][2].name == 'Home',
    'Home: arrived, routeArrived once, at the end only')

  -- Codex v266a P2: the arrows to a reached stop go with it, also when the next leg has no plan and no graph node
  do
    local savedMap, savedVec = rawget(_G, 'map'), rawget(_G, 'vec3')
    vec3 = savedVec or function(x, y, z) return { x = x, y = y, z = z } end
    local graph = { nodes = { n = { pos = { x = 0, y = 1000, z = 0 } } } }   -- (a node at S1)
    map = { getMap = function() return graph end }
    G.clear()
    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 0, lon = 0, name = 'Home' } })
    G.update(anchor, at(500))     -- (no plan comes: the arrows toward S1 over the graph)
    T.check(G.status().arrows == 'final' and type(paths[#paths]) == 'table', 'arrows to S1 up')
    graph.nodes = {}              -- (the next leg: no plan, no graph node near)
    G.update(anchor, at(990))
    T.check(G.status() and G.status().waypoints == nil, 'S1 reached')
    G.update(anchor, at(990))
    T.check(paths[#paths] == 'none' and G.status().arrows == nil, "S1's arrows cleared with it, none set for Home")
    G.clear()
    map, vec3 = savedMap, savedVec
  end

  -- a listener that sets or clears the GPS: what it set stays (events fire after the check)
  events = {}
  G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 0, lon = 0, name = 'Home' } })
  beamngEarth_api = { _event = function(e, info)
    events[#events + 1] = { e, info }
    if e == 'waypointReached' then G.setDestination(5, 0, 'Elsewhere') end end }
  G.update(anchor, at(990))
  T.check(G.status() and G.status().name == 'Elsewhere' and G.status().waypoints == nil, "a listener's new destination stays")
  beamngEarth_api = { _event = function(e, info) events[#events + 1] = { e, info }
    if e == 'routeArrived' then G.setDestination(6, 0, 'Next job') end end }
  G.update(anchor, at(5000))
  T.check(G.status() and G.status().name == 'Next job', "routeArrived's listener sets the next job, and it stays")

  -- Clear in the middle of a queue: nothing left, no request after it
  G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'S2' }, { lat = 3, lon = 0, name = 'Home' } })
  G.update(anchor, at(0))
  local n, revC = #sent, G.stopsRev()
  G.clear()
  G.update(anchor, at(0))
  T.check(G.status() == nil and #sent == n and G.stopsRev() > revC, 'Clear: no destination, no stops, no request, a new revision')

  -- Codex v266c P2: the active stop edited (removed, moved) while Autodrive runs: it stops with the brakes, as at a
  -- stop reached, not left driving the old path while the new leg plans. Codex v266d P2: only then (and at a stop
  -- reached): any other new destination keeps Autodrive on and it picks up the new leg, as on dev
  do
    local cmds = {}
    getPlayerVehicle = function() return { queueLuaCommand = function(_, c) cmds[#cmds + 1] = c end } end
    local function braked(n) return #cmds == n + 1 and cmds[#cmds]:find('arrive()', 1, true) ~= nil end
    local function kept(n, what)
      T.check(G.autodrive() and #cmds == n and G.route() == nil, what .. ': autodrive kept on, no brakes, a new leg')
      G.update(anchor, at(0))
      return sent[#sent]
    end
    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'Home' } })
    G.setAutodrive(true)
    T.check(G.autodrive(), 'autodrive on toward S1')
    local n = #cmds
    G.setQueue({ { lat = 2, lon = 0, name = 'Home' } })        -- (S1 removed on the map)
    T.check(not G.autodrive() and braked(n), 'the active stop removed: autodrive stopped with the brakes')

    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'Home' } })
    G.setAutodrive(true); n = #cmds
    G.setQueue({ { lat = 1.5, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'Home' } })   -- (S1 moved in place)
    T.check(not G.autodrive() and braked(n), 'the active stop moved: autodrive stopped with the brakes')

    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 3, lon = 0, name = 'S2' }, { lat = 2, lon = 0, name = 'Home' } })
    G.setAutodrive(true); n = #cmds
    G.setQueue({ { lat = 3, lon = 0, name = 'S2' }, { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'Home' } })
    T.check(not G.autodrive() and braked(n), 'the active stop moved down the list: autodrive stopped with the brakes')

    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 3, lon = 0, name = 'S2' }, { lat = 2, lon = 0, name = 'Home' } })
    G.setAutodrive(true); n = #cmds
    G.setQueue({ { lat = 1 + 1e-12, lon = 0, name = 'S1' }, { lat = 4, lon = 0, name = 'S2' }, { lat = 2, lon = 0, name = 'Home' } })
    local r = kept(n, 'a later stop moved')   -- (S1 as the page sent it back: through %.14g JSON, the last bits apart)
    T.check(math.abs(r.la1 - 1) < 1e-9, 'still planned to S1')
    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 5, lon = 0, name = 'S3' }, { lat = 4, lon = 0, name = 'S2' },
      { lat = 2, lon = 0, name = 'Home' } })
    kept(n, 'a stop added after the active one')
    G.setQueue({ { lat = 1, lon = 0, name = 'S1' } })          -- (the stops after S1 removed: S1 the destination now)
    r = kept(n, 'the later stops removed')
    T.check(r.la1 == 1, 'planned to S1, the destination')

    G.clear()
    G.setAutodrive(true); n = #cmds                                -- (enabled just before a destination is set)
    G.setDestination(6, 0, 'Plain')
    r = kept(n, 'a plain destination (gpsSet, the station finder)')
    T.check(r.la1 == 6, 'planned to the new destination')
    G.setDestination(7, 0, 'Retarget')
    r = kept(n, 'a plain destination retargeted')
    T.check(r.la1 == 7, 'planned to the retargeted destination')
    G.setRoute({ { lat = 8, lon = 0, name = 'W' }, { lat = 9, lon = 0, name = 'Far' } })
    r = kept(n, 'a through route (gpsSetRoute)')
    T.check(r.la1 == 9 and r.via and #r.via == 1, 'planned through W to Far')
    G.setQueue({ { lat = 10, lon = 0, name = 'Click' } })      -- (a map click with no stops)
    r = kept(n, 'a map click with no stops')
    T.check(r.la1 == 10, 'planned to the clicked place')
    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'Home' } })
    G.setRoute({ { lat = 8, lon = 0, name = 'W' }, { lat = 9, lon = 0, name = 'Far' } })
    kept(n, "a through route over the maps' stops")

    G.setQueue({ { lat = 1, lon = 0, name = 'S1' }, { lat = 2, lon = 0, name = 'Home' } })
    n = #cmds
    G.clear()                                                    -- (the map's Clear over the stops)
    T.check(not G.autodrive() and braked(n), 'the stops cleared: autodrive stopped with the brakes')
    G.setDestination(6, 0, 'Plain')
    G.setAutodrive(true); n = #cmds
    G.clear()
    T.check(not G.autodrive() and #cmds == n + 1 and not cmds[#cmds]:find('arrive()', 1, true),
      'a plain destination cleared: autodrive off, control handed back (dev)')
    getPlayerVehicle = function() return nil end
  end

  -- the API's route through waypoints keeps its contract: one request through them, passed within ARRIVE_M
  G.setRoute({ { lat = 1, lon = 0, name = 'W' }, { lat = 2, lon = 0, name = 'Home' } })
  G.update(anchor, at(0))
  T.check(sent[#sent].la1 == 2 and #sent[#sent].via == 1 and G.status().queue == nil, 'setRoute: one route through, no queue')
  G.setDestination(1, 1, 'plain')
  T.check(G.status().queue == nil and G.status().waypoints == nil, 'a plain destination ends the queue')
  G.clear()

  -- bad input refused whole, nothing changed
  local r0 = G.stopsRev()
  T.check(not G.setQueue({ { lat = 0 / 0, lon = 0 }, { lat = 1, lon = 1 } }) and not G.setDestination(0 / 0, 1)
    and not G.setDestination(1, 200) and G.status() == nil and G.stopsRev() == r0, 'NaN or out of range: refused, nothing set')
  G.CHECK_S = check
  beamngEarth_core, getPlayerVehicle, beamngEarth_api, core_groundMarkers = savedCore, savedGet, savedApi, savedGm
end
-- tq266 (Codex r250c #7, v266a / v266b P1): a revision is epoch * 2^32 + count, the epoch drawn once per fresh load.
-- A codeswap (globals kept) goes on past the old load; a Ctrl+L (globals gone) in the same wall second, after many
-- edits, draws a new epoch: none of the old load's revisions comes again unless both drew the same epoch (1 in 16383)
do
  local savedClock, savedTime = os.clock, os.time
  local wall, clock = 1800000000, 100
  os.time = function() return wall end
  os.clock = function() return clock end
  local function load()
    package.loaded['beamngEarth/gps'] = nil
    return require('beamngEarth/gps')
  end
  local C = 2 ^ 32
  local function epoch(r) return math.floor(r / C) end
  rawset(_G, 'beamngEarthGpsRev', nil)
  local a = load()
  local r0 = a.stopsRev()
  T.check(r0 % C == 0 and epoch(r0) >= 1 and epoch(r0) < 2 ^ 14, 'a fresh load: count 0 of an epoch in 1 .. 2^14 - 1')
  for k = 1, 3000 do a.setDestination(1, k / 1000, 'A') end
  T.check(a.stopsRev() - r0 >= 3000 and epoch(a.stopsRev()) == epoch(r0), 'each change counts on in the epoch')
  local b = load()                      -- (a codeswap: the global kept, the clocks not moved)
  T.check(b.stopsRev() == a.stopsRev() + 1, 'codeswap after a burst: goes on past the old load')
  -- 1000 Ctrl+L, all in the same wall second, each with another process clock (another seed); the first load made
  -- 50000 edits, the others a few each. A revision two loads both gave must come from loads that drew one epoch.
  local by, ep, shared, nShared, crossBad = {}, {}, {}, 0, 0
  local function give(i, r)
    local j = by[r]
    if j and j ~= i and not shared[j .. ':' .. i] then
      shared[j .. ':' .. i], nShared = true, nShared + 1
      if ep[j] ~= ep[i] then crossBad = crossBad + 1 end
    end
    by[r] = i
  end
  ep[0] = epoch(b.stopsRev())
  give(0, b.stopsRev())
  for k = 1, 50000 do b.setDestination(2, k / 100000, 'B') give(0, b.stopsRev()) end
  local loads, perEpoch = 1000, { [ep[0]] = 1 }
  for i = 1, loads do
    rawset(_G, 'beamngEarthGpsRev', nil)  -- (Ctrl+L: globals gone)
    clock = clock + 0.001 * (i % 37 + 1)
    local c = load()
    ep[i] = epoch(c.stopsRev())
    perEpoch[ep[i]] = (perEpoch[ep[i]] or 0) + 1
    give(i, c.stopsRev())
    for k = 1, i % 5 do c.setDestination(3, k / 1000, 'C') give(i, c.stopsRev()) end
  end
  local pairs_ = 0
  for _, n in pairs(perEpoch) do pairs_ = pairs_ + n * (n - 1) / 2 end
  -- (1001 loads: C(1001, 2) / 16383 = 30.6 pairs of one epoch expected; the clock seeds gave every load a revision
  -- of the first one's burst)
  T.check(nShared <= 60 and crossBad == 0,
    'Ctrl+L, same wall second, after many edits: only loads of one epoch share a revision')
  T.check(pairs_ >= 10 and pairs_ <= 60, 'epochs collide as often as 1 in 16383 predicts')
  print('  (epoch pairs: ' .. pairs_ .. ', load pairs sharing a revision: ' .. nShared .. ')')
  -- the top of the range prints exactly through the game's JSON (%.14g) and a count at 2^32 draws another epoch
  local top = (2 ^ 14 - 1) * C + C - 2
  rawset(_G, 'beamngEarthGpsRev', top)
  local c = load()                      -- (a codeswap from there)
  local r = c.stopsRev()
  T.check(r == 2 ^ 46 - 1 and string.format('%.14g', r) == string.format('%d', r) and r < 1e14,
    'the largest revision prints exactly')
  c.setDestination(3, 3, 'C')
  T.check(c.stopsRev() % C == 0 and epoch(c.stopsRev()) ~= 2 ^ 14 - 1 and epoch(c.stopsRev()) >= 1,
    'the count wraps into another epoch')
  rawset(_G, 'beamngEarthGpsRev', 1.8e12 + 0.5)  -- (not one of ours: a fresh epoch)
  c = load()
  T.check(c.stopsRev() % C == 0, 'a global that is no revision: a fresh epoch')
  c.clear()
  c.setQueue({ { 1, 0, 'S' }, { 2, 0, 'H' } })
  require('beamngEarth/codeswap').keepGps()          -- (a codeswap's carry of the running GPS)
  local carry = rawget(_G, 'beamngEarthGpsCarry')
  T.check(carry and carry.queue == true and #carry == 2 and carry[2].name == 'H', 'codeswap carries the queue as one')
  local d = load()
  T.check(d.status() and d.status().queue == true and #d.status().waypoints == 1, 'a carried queue stays a queue')
  d.clear()
  os.clock, os.time = savedClock, savedTime
  package.loaded['beamngEarth/gps'] = G
end
-- A new route replaces the old one: the car's place along the old route (progressS) is not carried into it (it would
-- pull the car onto the far stretch of a hairpin's way back).
do
  local savedCore, savedGet = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle')
  local check = G.CHECK_S
  G.CHECK_S = 0
  local answer = nil
  beamngEarth_core = { requestRoute = function() return true end,
    takeRoute = function() local r = answer; answer = nil return r end }
  getPlayerVehicle = function() return nil end
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }
  G.setDestination(0, 0.4, 'East')
  G.update(anchor, { x = 0, y = 0, lat = 0, lon = 0 })
  answer = { points = { { 0, 0 }, { 0, 0.4 } }, dist = 400, dur = 30 }
  G.update(anchor, { x = 300, y = 0, lat = 0, lon = 0.3 })
  G.update(anchor, { x = 300, y = 0, lat = 0, lon = 0.3 })       -- (300 m along the first route)
  local v1 = G.route().version
  local reroute = G.REROUTE_S
  G.REROUTE_S = -1
  G.update(anchor, { x = 300, y = 300, lat = 0.3, lon = 0.3 })     -- (off the route: a new one is asked for)
  G.REROUTE_S = reroute
  -- the replacement: out along y = 0, round, and back along y = 20 (the car at 100, 8 is on the way out, 100 m along)
  answer = { points = { { 0, 0 }, { 0, 0.2 }, { 0.02, 0.2 }, { 0.02, 0 } }, dist = 420, dur = 40 }
  G.update(anchor, { x = 100, y = 8, lat = 0.008, lon = 0.1 })
  T.check(G.route().version > v1, 'the replacement route was accepted on the first update')
  T.check(G.status().routeVersion == G.route().version and math.abs(G.status().remaining - 328) < 30,
    'the first update matched the car onto the new route\'s way out (about 330 m left), not a stretch carried from the old one')
  G.update(anchor, { x = 100, y = 8, lat = 0.008, lon = 0.1 })
  T.check(G.status().progress == 1, 'a new route starts the car at its own place, not the old route\'s distance')
  G.clear()
  G.CHECK_S = check
  beamngEarth_core, getPlayerVehicle = savedCore, savedGet
end
-- a bus line's route (busline.lua): asked with the profile 'bus' until the GPS is given anything else
do
  local savedCore, savedGet = rawget(_G, 'beamngEarth_core'), rawget(_G, 'getPlayerVehicle')
  local sent = {}
  beamngEarth_core = { requestRoute = function(...) sent[#sent + 1] = { n = select('#', ...), profile = select(8, ...) } return true end,
    takeRoute = function() return nil end }
  getPlayerVehicle = function() return nil end
  local anchor = { geodeticToEnu = function(_, lat, lon) return lon * 1000, lat * 1000, 0 end }
  local stops = { { lat = 1, lon = 0 }, { lat = 2, lon = 0 } }
  local function asked() G.update(anchor, { x = 0, y = 0, lat = 0, lon = 0 }) return sent[#sent].profile end
  G.clear()
  T.check(G.profile() == nil, 'no route: no profile')
  T.check(G.setRoute(stops, 'bus') and G.profile() == 'bus' and asked() == 'bus', 'a bus line: asked as a bus')
  T.check(G.setRoute({ { lat = 99, lon = 0 } }) == false and G.profile() == 'bus', 'a refused route changes nothing')
  for name, set in pairs({ setDestination = function() G.setDestination(1, 1) end, setRoute = function() G.setRoute(stops) end,
      setQueue = function() G.setQueue(stops) end }) do
    G.setRoute(stops, 'bus')
    set()
    T.check(G.profile() == nil and asked() == nil, name .. ' after a bus line: a car\'s route')
  end
  G.setRoute(stops, 'bus')
  G.clear()
  T.check(G.profile() == nil, 'cleared')
  T.check(G.setDestination(1, 1) and G.profile() == nil and asked() == nil, 'the next destination: a car\'s route')
  G.clear()
  beamngEarth_core, getPlayerVehicle = savedCore, savedGet
end
T.done('test_gps')
