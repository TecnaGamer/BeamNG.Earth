-- luajit mod/tests/test_us_stop_nodes.lua
-- The road graph's own nodes at US stop points (server/navgraph.py _stop_nodes, graph.stopNodes): none is merged away,
-- and what reads the roads edge by edge (ghost traffic, the driver styles' checks) sees them in one piece, as without them.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local N = require('beamngEarth/navgraph')
local R = require('beamngEarth/ghosts/roads')
local S = require('beamngEarth/trafficstyles')

local function row(a, b, r0, r1) return { a, b, 0, 1, 1, 11, 1, r0 or 3, r1 or r0 or 3, 11 } end
-- J a junction of three; its stem k - j split at the stops for j (sj, 12 m from it) and, on a short block, for k (sk)
local function graph(split, both)
  local g = { nodes = { j = { 0, 0, 0, 3 }, w = { -90, 0, 0, 3 }, e = { 90, 0, 0, 3 }, k = { 0, -40, 4, 5 },
    kw = { -90, -40, 4, 3 }, ke = { 90, -40, 4, 3 } },
    edges = { row('w', 'j'), row('j', 'e'), row('kw', 'k'), row('k', 'ke') }, signals = {} }
  local app = { 'k', -1.5, -11.5, 0, 0, 1 }
  if split then
    g.nodes.sj, g.stopNodes = { 0, -12, 1.2, 3.6 }, { sj = { 'k', 'j' } }
    app[1] = 'sj'
    if both then
      g.nodes.sk, g.stopNodes.sk = { 0, -28, 2.8, 4.4 }, { 'j', 'k' }
      g.edges[5], g.edges[6], g.edges[7] = row('k', 'sk', 5, 4.4), row('sk', 'sj', 4.4, 3.6), row('sj', 'j', 3.6, 3)
      g.signals[2] = { j = 'k', kind = 'stop', app = { { 'sk', 1.5, -28.5, 3, 0, -1 } } }
    else
      g.edges[5], g.edges[6] = row('k', 'sj', 5, 3.6), row('sj', 'j', 3.6, 3)
    end
  else
    g.edges[5] = row('k', 'j', 5, 3)
    if both then g.signals[2] = { j = 'k', kind = 'stop', app = { { 'j', 1.5, -28.5, 3, 0, -1 } } } end
  end
  g.signals[1] = { j = 'j', kind = 'stop', app = { app } }
  return g
end

local function links(g)
  local net = R.build(g, { tooSteep = function() return false end }, function() end)
  local out = {}
  for _, l in ipairs(net.edges) do
    out[#out + 1] = string.format('%s>%s %.3f %.3f %.3f %.1f %s', l.a, l.b, l.len, l.width, l.taper, l.speed, tostring(l.stop == true))
  end
  table.sort(out)
  return table.concat(out, '\n'), net
end
for _, both in ipairs({ false, true }) do
  local name = both and 'a stop at both ends' or 'one stop'
  local want = links(graph(false, both))
  local got, net = links(graph(true, both))
  T.check(got == want, 'ghost roads as without the nodes, ' .. name .. ':\n' .. got .. '\nnot\n' .. want)
  T.check(not net.nodes.sj and net.nodes.k.to.j.stop == true, 'the whole approach has the stop, ' .. name)
end
-- A bend between the stop and the junction: the approach's node is the bend, and the ghosts stop once, before it
do
  local g = graph(false)
  g.nodes.b = { 0, -6, .6, 3 }
  g.edges[5], g.edges[6] = row('k', 'b', 5, 3), row('b', 'j')
  g.signals[1].app[1][1] = 'b'
  local _, old = links(g)
  T.check(old.nodes.b.to.j.stop and not old.nodes.k.to.b.stop, 'the test: without the node the stop is on the last piece')
  g.nodes.sj, g.stopNodes = { 0, -12, 1.2, 3.6 }, { sj = { 'k', 'b', 'b', 'j' } }
  g.edges[5], g.edges[7] = row('k', 'sj', 5, 3.6), row('sj', 'b', 3.6, 3)
  local _, net = links(g)
  T.check(net.nodes.k.to.b.stop and not net.nodes.b.to.j.stop, 'one stop, before the bend')
  T.check(not net.nodes.b.to.k.stop and not net.nodes.j.to.b.stop, 'none the other way')
end
-- The game's signals hang on the pieces its map has: a link knows them in its own direction, the brain asks for each
local _, net = links(graph(true, true))
T.check(table.concat(net.nodes.k.to.j.via, ' ') == 'k sk sj j', 'the pieces towards j')
T.check(table.concat(net.nodes.j.to.k.via, ' ') == 'j sj sk k', 'and towards k')
T.check(not net.nodes.w.to.j.via, 'an unsplit road has none')
package.loaded['beamngEarth/ghosts/fleet'] = { parkShape = function() end, paint = function() return {} end, orient = function() end,
  detach = function() end, trim = function() end, wheels = function() end, release = function() end }
package.loaded['beamngEarth/ghosts/lamps'] = { update = function() end }
be = be or {}
be.getSurfaceHeightBelow = function() return nil end
local B = require('beamngEarth/ghosts/brain')
-- a ghost from j to k, 40 m, past the stop for j, to a light at k: { the y it came to, its speed there } after 20 s
local function drive(split, action)
  math.randomseed(7)
  local g = graph(split)
  for i, r in ipairs(g.edges) do if r[1] == 'sj' or r[2] == 'j' and r[1] == 'k' then r[5] = 1 end end
  B.ghosts = {}
  R.install(R.build(g, { tooSteep = function() return false end }, function() end))
  B.signals = split and { sj = { k = { { action = action } } } } or { j = { k = { { action = action } } } }
  local link = R.nodes.j.to.k
  local car = B.spawnGhost({ pool = { { setHidden = function() end } }, info = { length = 4.5 } }, link, 2, 1, 6)
  local low = 99
  for _ = 1, 1200 do
    B.update(1 / 60, { x = 0, y = 0 }, { pos = { x = 0, y = 0, z = 0 }, fwd = { x = 0, y = 1 } }, { radius = 500, wheels = 0 }, {}, true)
    if #B.ghosts == 0 or car.e ~= link then return 'gone on' end
    low = car.v
  end
  return low < 0.1 and 'held' or 'moving'
end
T.check(drive(false, 2) == 'held' and drive(false, 0) == 'gone on', 'the test: a red light holds a ghost, a green one does not')
T.check(drive(true, 2) == 'held', 'a red light holds it on a road with a stop at its other end')
T.check(drive(true, 0) == 'gone on', 'a green one does not')

local plain = graph(false)
T.check(R.whole(plain) == plain.edges, 'no stop nodes: the very same edges')

-- A stop behind a bend: the approach row names the bend, so nothing but the list keeps the node
local function bend(listed)
  local g = { nodes = { j = { 0, 0, 0, 4 }, w = { -90, 0, 0, 4 }, e = { 90, 0, 0, 4 }, b = { 0, -6, 0, 4 }, d = { 0, -16, 0, 4 },
    x = { 40, -16, 0, 2 }, s = { 0, -18.5, 0, 4 }, k = { 0, -80, 0, 4 } },
    edges = { row('w', 'j', 4), row('j', 'e', 4), row('b', 'j', 4), row('d', 'b', 4), row('d', 'x', 2), row('s', 'd', 4), row('k', 's', 4) },
    signals = { { j = 'j', kind = 'stop', app = { { 'b', -2, -18, 0, 0, 1 } } } } }
  if listed then g.stopNodes = { s = { 'k', 'd' } } end
  return (N.toNodes(g, nil, 0, false))
end
T.check(not bend(false).s, 'without the list the node at the stop is merged away')
T.check(bend(true).s and bend(true).s.links.d and bend(true).s.links.k, 'with it the node stays on its road')

-- The driver styles' checks, on the stock node table
local function styles(split, both, n1, n2, y)
  local g = graph(split, both)
  N.stopEnds = function(id) return g.stopNodes and g.stopNodes[id] end
  package.loaded['beamngEarth/navgraph'] = N
  local nodes = N.toNodes(g, nil, 0, false)
  local tr = { n1 = n1, n2 = n2, pos = { x = 1.5, y = y, z = 0 } }
  local len = 0
  for _, s in ipairs(S._roadSegs(nodes, tr)) do len = len + math.sqrt((s[1] - s[3]) ^ 2 + (s[2] - s[4]) ^ 2) end
  return S._nearJunction(nodes, tr), math.floor(len * 10 + 0.5) / 10
end
for _, c in ipairs({ { false, 'k', 'sj', -15 }, { false, 'sj', 'j', -8 }, { true, 'sk', 'sj', -20.5 }, { true, 'sj', 'j', -8 }, { true, 'k', 'sk', -35 } }) do
  local near0, len0 = styles(false, c[1], 'k', 'j', c[4])
  local near, len = styles(true, c[1], c[2], c[3], c[4])
  local at = c[2] .. ' - ' .. c[3]
  T.check(near == near0, 'near a junction as without the nodes, ' .. at)
  T.check(len == len0 and len > 300, 'the roads round the car as without the nodes, ' .. at .. ': ' .. len .. ' m, not ' .. len0)
end
T.done('test_us_stop_nodes')
