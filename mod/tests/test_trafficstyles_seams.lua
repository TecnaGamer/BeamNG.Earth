-- seams.lua: sub-half-metre seams next to junctions taken out of Earth's double-sided node table
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local SM = require('beamngEarth/trafficstyles/seams')
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end
local function P(x, y, z) return { x = x, y = y, z = z or 0 } end

-- nodes from {name = pos} and edges {a, b, oneWay}; edges in both ends' links, in = a, out = b
local function graph(pos, edges)
  local nodes = {}
  for k, p in pairs(pos) do nodes[k] = { pos = p, radius = 5, links = {} } end
  for _, e in ipairs(edges) do
    local a, b = e[1], e[2]
    local ed = { oneWay = e[3] == true, inNode = a, outNode = b, inPos = nodes[a].pos, outPos = nodes[b].pos, lanes = e[4] or '+-' }
    nodes[a].links[b], nodes[b].links[a] = ed, ed
  end
  return nodes
end

-- the Konenkova case: a one-way road into junction J (with a side road S joining), a 7 cm seam J -> B, on to Q
local function konenkova(seamM)
  return graph({ P = P(-30, 0), S = P(-10, 10), J = P(0, 0), B = P(seamM or 0.07, 0.01), Q = P(56, -40) },
    { { 'P', 'J', true, '+++' }, { 'S', 'J', true, '+' }, { 'J', 'B', true, '+++' }, { 'B', 'Q', true, '+++' } })
end
local g = konenkova()
local n = SM.compactJunctionSeams(g, {}, 0.5)
check('7 cm seam past a junction: taken out', n == 1 and g.B == nil, n)
check('the road on goes from the junction now', g.J.links.Q and g.Q.links.J and g.J.links.Q == g.Q.links.J)
check('its one-way flow from the junction', g.J.links.Q.inNode == 'J' and g.J.links.Q.outNode == 'Q' and g.J.links.Q.inPos == g.J.pos)
check('its lanes kept', g.J.links.Q.lanes == '+++')
check('no link to the removed node left', g.J.links.B == nil and g.Q.links.B == nil)
check('the junction keeps its other roads', g.J.links.P and g.J.links.S)

check('a 0.8 m seam: kept', SM.compactJunctionSeams(konenkova(0.8), {}, 0.5) == 0)
check('a protected seam node (a clip cut, a signal): kept', SM.compactJunctionSeams(konenkova(), { B = true }, 0.5) == 0)
check('a protected junction: kept', SM.compactJunctionSeams(konenkova(), { J = true }, 0.5) == 0)

-- one-way roads meeting head on at the seam: not run on through
local h = graph({ J = P(0, 0), K = P(-20, 5), L = P(-20, -5), B = P(0.05, 0), Q = P(40, 0) },
  { { 'K', 'J' }, { 'L', 'J' }, { 'J', 'B', true }, { 'Q', 'B', true } })
check('one-way flows that do not run on: kept', SM.compactJunctionSeams(h, {}, 0.5) == 0)
-- one-way then two-way: kept
local w = graph({ J = P(0, 0), K = P(-20, 5), L = P(-20, -5), B = P(0.05, 0), Q = P(40, 0) },
  { { 'K', 'J' }, { 'L', 'J' }, { 'J', 'B', true }, { 'B', 'Q' } })
check('one-way on one side only: kept', SM.compactJunctionSeams(w, {}, 0.5) == 0)
-- two-way seam at a junction, the far road kept the other way round (in = Q)
local t = graph({ J = P(0, 0), K = P(-20, 5), L = P(-20, -5), B = P(0, 0.2), Q = P(0, 45) },
  { { 'K', 'J' }, { 'L', 'J' }, { 'B', 'J' }, { 'Q', 'B' } })
check('two-way seam: taken out', SM.compactJunctionSeams(t, {}, 0.5) == 1 and t.B == nil)
check('its far road ends at the junction (out node)', t.Q.links.J and t.Q.links.J.outNode == 'J' and t.Q.links.J.inNode == 'Q')
-- the junction already has a road to Q (a little triangle): kept
local tri = graph({ J = P(0, 0), K = P(-20, 5), B = P(0.05, 0), Q = P(40, 0) },
  { { 'K', 'J' }, { 'J', 'B' }, { 'B', 'Q' }, { 'J', 'Q' } })
check('the junction already reaches Q: kept', SM.compactJunctionSeams(tri, {}, 0.5) == 0)
-- a plain road seam (both ends plain road nodes): left to Earth's own pass
local plain = graph({ P = P(-30, 0), A = P(0, 0), B = P(0.05, 0), Q = P(30, 0) }, { { 'P', 'A' }, { 'A', 'B' }, { 'B', 'Q' } })
check('a seam between two plain road nodes: left to Earth', SM.compactJunctionSeams(plain, {}, 0.5) == 0)
-- a dead end with a seam: taken out
local de = graph({ A = P(0, 0), B = P(0.1, 0), Q = P(30, 0) }, { { 'A', 'B' }, { 'B', 'Q' } })
check('a dead end with a seam: taken out', SM.compactJunctionSeams(de, {}, 0.5) == 1 and de.A.links.Q ~= nil)
-- two seams in a row at one junction
local two = graph({ J = P(0, 0), K = P(-20, 5), L = P(-20, -5), B = P(0.05, 0), C = P(0.1, 0), Q = P(40, 0) },
  { { 'K', 'J' }, { 'L', 'J' }, { 'J', 'B' }, { 'B', 'C' }, { 'C', 'Q' } })
local n2 = SM.compactJunctionSeams(two, {}, 0.5)
check('two seams in a row: both taken out', n2 == 2 and two.J.links.Q ~= nil, n2)

print(pass .. ' passed, ' .. fail .. ' failed')
if fail > 0 then os.exit(1) end
