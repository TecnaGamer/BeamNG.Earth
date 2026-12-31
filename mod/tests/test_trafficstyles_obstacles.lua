-- luajit mod/tests/test_trafficstyles_obstacles.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_obstacles.lua (from the project folder): invisible obstacles on the road (the pure part).
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local O = require('beamngEarth/trafficstyles/obstacles')

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

check('look ahead: 15 m at least, 4 s of driving, 150 m at most', O.rayLen(2) == 15 and math.abs(O.rayLen(25) - 100) < 1e-9
  and O.rayLen(50) == 150)
check('a guard rail 6 m off (its position one end of it): drawn', O.kind(nil, { shape = 'guardrail_start' }) == 'tree'
  and O.kind(nil, { shape = 'beech_a' }) == 'unseen' and O.kind(nil, nil) == 'unseen')
check('nearest within a given radius', O.nearestItem({ { x = 6, y = 0 } }, 0, 0) == nil and O.nearestItem({ { x = 6, y = 0 } }, 0, 0, 10) ~= nil)
check('standing: 0.75 m over the ground just short of it', O.standing(0.75, 0))
check('not standing: the road rising ahead (hit at the ground\'s own height)', not O.standing(0.77, 0.75))
check('not standing: a kerb', not O.standing(0.15, 0))
check('standing: no ground found under it', O.standing(1, nil))
local segs = { { 0, 0, 100, 0, 3.5 } }
local on, lat = O.onRoad(50, 2, segs)
check('on the road: 2 m off the centre of a 3.5 m half width', on and math.abs(lat - 2) < 1e-9)
check('off the road: 5 m off it', not O.onRoad(50, 5, segs))
check('off the road: past its end', not O.onRoad(110, 0, segs))
check('on a joining segment', O.onRoad(100, 30, { { 0, 0, 100, 0, 3.5 }, { 100, 0, 100, 100, 3 } }))
local items = { { x = 10, y = 0 }, { x = 51, y = 1 }, { x = 52.5, y = 0, ghost = true } }
local it, d = O.nearestItem(items, 50, 0)
check('nearest tree within 3 m', it == items[2] and math.abs(d - math.sqrt(2)) < 1e-9)
check('no tree within 3 m', O.nearestItem(items, 30, 0) == nil)
check('kinds: none drawn, a drawn one, a ghost Forest\'s', O.kind(nil) == 'unseen' and O.kind({}) == 'tree'
  and O.kind({ ghost = true }) == 'ghostTree' and O.kind({ moved = true }) == 'ghostTree')
check('act: a drawn tree, nothing', O.act('tree', 5, 25, false) == nil)
check('act: unknown (trees unreadable), nothing', O.act('unknown', 5, 25, false) == nil)
check('act: invisible, unseen, near: put elsewhere', O.act('unseen', 30, 25, false) == 'away')
check('act: invisible, seen: slowed', O.act('ghostTree', 30, 25, true) == 'slow')
check('act: not near yet (over 4 s away)', O.act('unseen', 105, 25, false) == nil)
check('act: a drawn tree in its way: put elsewhere / slowed', O.act('tree', 30, 25, false, true) == 'away'
  and O.act('tree', 30, 25, true, true) == 'slow')
check('act: a thing in its way, trees unreadable: still', O.act('unknown', 30, 25, true, true) == 'slow')
check('act: in its way but far yet: nothing', O.act('tree', 120, 25, true, true) == nil)

-- in its way along the road: a straight road x 0 -> 200 (half width 5.25), the car at (50, 1.75) heading east
local straight = { { 0, 0, 200, 0, 5.25 } }
check('in path: a box ahead in its lane', O.inPath(110, 2.3, 50, 1.75, 1, 0, straight) == true)
check('in path: one in the next lane, not', O.inPath(110, -1.75, 50, 1.75, 1, 0, straight) == false)
check('in path: the segment given either way round', O.inPath(110, 2.3, 50, 1.75, 1, 0, { { 200, 0, 0, 0, 5.25 } }) == true)
check('in path: heading west, its lane on the other side', O.inPath(10, -1.75, 50, -1.75, -1, 0, straight) == true
  and O.inPath(10, 1.75, 50, -1.75, -1, 0, straight) == false)
-- a bend: the road turns left 30 degrees at x 100; the straight ray ahead hits the outer rail at the bend
local c30, s30 = math.cos(math.rad(30)), math.sin(math.rad(30))
local bend = { { 0, 0, 100, 0, 5.25 }, { 100, 0, 100 + 100 * c30, 100 * s30, 5.25 } }
check('in path: the outer rail of a bend straight ahead (5.25 m off the centre of the bent road), not',
  O.inPath(113.5, 1.75, 50, 1.75, 1, 0, bend) == false)
check('in path: on the bent road, in its lane there, yes', O.inPath(100 + 40 * c30 - 1.75 * s30,
  40 * s30 + 1.75 * c30, 50, 1.75, 1, 0, bend) == true)
check('in path: the segment nearest a side street, not', O.inPath(100, 30, 95, 1.75, 1, 0,
  { { 0, 0, 100, 0, 5 }, { 100, 0, 100, 200, 5 } }) == false)
check('in path: no road, not', O.inPath(110, 2, 50, 2, 1, 0, {}) == false)

-- would the car touch it: its own width, its way along the road at the hit
check('half width: half the car and a little, 1.0 .. 1.5 m', math.abs(O.halfWidth(2.1) - 1.15) < 1e-9 and O.halfWidth(1.5) == 1.0
  and math.abs(O.halfWidth(4) - 1.5) < 1e-9 and math.abs(O.halfWidth(nil) - 1.05) < 1e-9)
do
  local x, y, ux, uy = O.wayAt(110, 3.2, 50, 1.75, 1, 0, straight)
  check('its way at the hit: from 6 m short of it, at its own place across', x == 104 and math.abs(y - 1.75) < 1e-9 and ux == 1 and uy == 0)
  x, y, ux = O.wayAt(10, -3.2, 50, -1.75, -1, 0, straight)
  check('its way at the hit: heading west', x == 16 and math.abs(y + 1.75) < 1e-9 and ux == -1)
  x, y, ux, uy = O.wayAt(100 + 40 * c30, 40 * s30, 50, 1.75, 1, 0, bend)
  check('its way at the hit: along the bent road there', math.abs(ux - c30) < 1e-9 and math.abs(uy - s30) < 1e-9
    and math.abs(x - (100 + 34 * c30 - 1.75 * s30)) < 1e-9 and math.abs(y - (34 * s30 + 1.75 * c30)) < 1e-9)
  check('its way: no road, none', O.wayAt(1, 1, 0, 0, 1, 0, {}) == nil)
end
check('between the edges: no pad', O.betweenEdges(50, 5.2, straight) and not O.betweenEdges(50, 5.4, straight))
check('off BeamNG.Earth: everything drawn there, the ground too', O.kind(nil, nil, 'Forest:theForest', true) == 'drawn'
  and O.kind(nil, nil, 'TerrainBlock:x', true) == 'drawn' and O.act('drawn', 5, 25, true, false) == nil
  and O.act('drawn', 5, 25, true, true) == 'slow')

check('stop cap: none left 20 m short of it', O.stopCap(20) == 0 and O.stopCap(5) == 0)
check('stop cap: grows with the room', math.abs(O.stopCap(70) - math.sqrt(300)) < 1e-9 and O.stopCap(120) > O.stopCap(70))
check('side lanes: its way only, the inner one first', table.concat(O.sideLanes(3, { 3, 4 }, 4), ',') == '4'
  and table.concat(O.sideLanes(2, { 1, 2, 3 }, 3), ',') == '1,3' and #O.sideLanes(1, { 1 }, 2) == 0)
check('side lanes: three its way, outer lane: one beside it', table.concat(O.sideLanes(1, { 1, 2, 3 }, 6), ',') == '2')
check('the same obstacle: within 6 m of one watched', O.known({ { x = 0, y = 0 } }, 4, 3) ~= nil and O.known({ { x = 0, y = 0 } }, 6, 3) == nil)

local A, B, C = {}, {}, {}
local n1, d1 = O.goneNear({ [A] = { x = 10, y = 0 }, [B] = { x = 500, y = 0 }, [C] = { x = 3, y = 4 } }, { [C] = true }, 0, 0, 400)
check('gone near: one within 400 m gone, one far gone, one kept', n1 == 1 and d1 == 10)
local orig = function() return true end
check('roll wait: kept with nothing pending, or slow; none at 58 km/h and over while pending',
  O.deferStale(orig, false, 20, 0) == true and O.deferStale(orig, true, 10, 0) == true and O.deferStale(orig, true, 16, 0) == false)

local cg = O.clumpGroups({ conifer_clump = true, oak_west_clump = true, off = false }, { oak_west_clump = true })
check('clump groups: the far-only ones not yet non-colliding', #cg == 1 and cg[1] == 'conifer_clump')

-- pits: the ground every 4 m ahead
local function S(...) local out = {} for i, z in ipairs({ ... }) do out[i] = { d = (i - 1) * 4, z = z } end return out end
check('pit: flat road, none', O.pitEdge(S(0, 0, 0.1, 0, -0.1)) == nil)
check('pit: downhill at 10 %, none', O.pitEdge(S(0, -0.4, -0.8, -1.2, -1.6)) == nil)
local i1, dep1 = O.pitEdge(S(0, 0, -2, -3))
check('pit: a drop of 2 m in 4 m: the edge before it', i1 == 2 and math.abs(dep1 - 2) < 1e-9)
local i2, dep2 = O.pitEdge(S(0, 0, 0, false))
check('pit: no ground found at all: the edge, depth unknown', i2 == 3 and dep2 == nil)
check('pit: up a step then level (a kerb up), none', O.pitEdge(S(0, 0.3, 0.3, 0.3)) == nil)

-- the terrain itself over the road: an obstacle whatever stands near it
check('kind: the ray hit the terrain, a lamp 2.3 m off: ground', O.kind(nil, { shape = 'bne_lamp_lens' }, 'TerrainBlock:bngEarthTerrain') == 'ground'
  and O.kind({ x = 0, y = 0 }, nil, 'TerrainBlock:x') == 'ground')
check('kind: a Forest hit with a tree there: still a tree', O.kind({ x = 0, y = 0 }, nil, 'Forest:bngEarthForest_1') == 'tree')
check('act: ground on the road, not in its way: still acted on', O.act('ground', 14, 3.3, true, false) == 'slow')
check('in path: a hit beyond the end of its road (straight on past a bend), not', O.inPath(300, 1.75, 50, 1.75, 1, 0,
  { { 0, 0, 100, 0, 5.25 } }) == false)
check('in path: 1.5 m off its line (turned a little toward it), yes', O.inPath(80, 3.25, 50, 1.75, 1, 0,
  { { 0, 0, 200, 0, 5.25 } }) == true)

-- a respawn onto a bridge whose AI graph runs under its deck: put on the deck's top
check('deck lift: the graph 4 m under the deck, nothing under it (it would fall): onto the top',
  O.deckLift(161.9, 167.26, nil, 149.7) == 167.26 + O.LIFT_PAD_M)
check('deck lift: on a lower piece inside the bridge, 4.3 m under the top: onto the top',
  O.deckLift(165.69, 169.33, 165.0, 150) == 169.33 + O.LIFT_PAD_M)
check('deck lift: a road of its own under a bridge (resting on it, 6 m to the top): kept', O.deckLift(150.2, 156.4, 150.0, 150) == nil)
check('deck lift: on its road, nothing over it: kept', O.deckLift(150.2, 150.0, 150.0, 150) == nil)
check('deck lift: a tunnel (the ground over the top): kept', O.deckLift(150, 154, nil, 170) == nil)
check('deck lift: a bridge arched over its straight graph edge, 0.67 m under the deck: onto it',
  math.abs((O.deckLift(142.44, 143.11, nil, 130) or 0) - 143.41) < 1e-9)
check('deck lift: 0.2 m (an ordinary road own unevenness): kept', O.deckLift(150, 150.2, nil, 149) == nil)
check('deck lift: nothing found: kept', O.deckLift(150, nil, nil, nil) == nil)
check('deck lift: a top past LIFT_UP_M: kept', O.deckLift(150, 150 + O.LIFT_UP_M + 1, nil, 100) == nil)

-- face-offs
check('faceOff: nose to nose 6 m apart, 1.8 m across', O.faceOff(0, 0, 0, 1, 1.8, 6, 0, -1))
check('faceOff: the same, slightly turned (168 deg)', O.faceOff(727, 604.5, 0.07, 1, 725.3, 610.6, 0.2, -0.98))
check('faceOff: side by side in opposite lanes (3.5 m across): no', not O.faceOff(0, 0, 0, 1, 3.5, 6, 0, -1))
check('faceOff: back to back: no', not O.faceOff(0, 0, 0, -1, 1, 6, 0, 1))
check('faceOff: same way (a queue): no', not O.faceOff(0, 0, 0, 1, 0, 6, 0, 1))
check('faceOff: too far apart: no', not O.faceOff(0, 0, 0, 1, 0, 20, 0, -1))

-- queuedBehind: the cars that have the car in front of them on their way
do
  local list = { { x = 392, y = 0, dx = 1, dy = 0 }, { x = 384, y = 1, dx = 0.99, dy = 0.1 }, { x = 400, y = 0, dx = 1, dy = 0 },
    { x = 410, y = 0, dx = 1, dy = 0 }, { x = 395, y = 6, dx = 1, dy = 0 }, { x = 390, y = 0, dx = -1, dy = 0 },
    { x = 360, y = 0, dx = 1, dy = 0 } }
  check('queuedBehind: two with it ahead on their way (not itself, past it, beside, facing away, 40 m back)',
    O.queuedBehind(400, 0, list) == 2, O.queuedBehind(400, 0, list))
  check('queuedBehind: a car across the road counts the queue behind it all the same', O.queuedBehind(400, 0.5, list) == 2)
end

-- the end of what is loaded, far from the player: not braked for, put elsewhere just before it
do
  local e, now = O.worldEdge(80, 25, 340)
  check('far off: the end of what is loaded, not there yet', e and not now)
  e, now = O.worldEdge(35, 25, 340)
  check('... there: put elsewhere', e and now)
  check('near the player: a pit', not O.worldEdge(10, 25, 120))
  local gap = {}
  check('no ground: not a pit at once', not O.missingLong(gap, 100, 0, 10) and not O.missingLong(gap, 104, 0, 11))
  check('... gone for 2 s: one', O.missingLong(gap, 100, 0, 12))
  check('... there again in between: from the start', not O.missingLong(gap, 100, 0, 14) and #gap == 1)
end

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
