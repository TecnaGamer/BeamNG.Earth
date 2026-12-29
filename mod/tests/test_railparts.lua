-- luajit mod/tests/test_railparts.lua
-- railparts.lua: which of a tile's switch rails and crossing panels are solid for what runs on the tracks. The routes are
-- earthfast's railmesh/drive.rs (server/tests/test_raildrive.py runs a wheelset over what it calls solid).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local R = require('beamngEarth/railparts')

-- A main track along x (through), a branch leaving it at x 0 to the left, their rails in each other's way from x 5 to 25.
local function branch(x) return x < 0 and 0 or x * 0.12 end
local function line(f)
  local out = {}
  for x = -150, 150, 10 do out[#out + 1] = x; out[#out + 1] = f(x); out[#out + 1] = 10 end
  return out
end
local main, side = line(function() return 0 end), line(branch)
local routes = { pieces = { { { 0, 0 } }, { { 0, 1 } } },
  junctions = { { a = main, b = side, set = 0, c = { 15, 0.9, 10 }, r = 10 } }, x = { main } }
local tile = {}
local function place() return function(x, y, z) return x + 1000, y, z end, 'here' end
local set = {}
R.onSet = function(t, what, solid) T.check(t == tile, 'the tile it belongs to'); set[what] = solid end
R.say = function() end

local function at(x, y, dx, dy, id, speed)
  local l = math.sqrt(dx * dx + dy * dy)
  speed = speed or 10
  return { id = id or 1, x = x + 1000, y = y, z = 11.5, dx = dx / l, dy = dy / l, vx = dx / l * speed, vy = dy / l * speed, half = 4 }
end
local function look(vehicles, seconds)
  for _ = 1, math.ceil((seconds or 1.2) / 0.1) do R.update(0.1, vehicles, place) end
end
local function start()
  R.clear()
  set = {}
  R.add('k', tile, routes)
end

T.check(#R.LIST == R.PIECES + 1 and R.SET.railcolX and R.SET.railcolS1 and not R.SET.railcol, 'the part names')
start()
T.check(R.count() == 1 and R.solid('k', 'railcolS1') and not R.solid('k', 'railcolS2') and R.solid('k', 'railcolX'),
  'at first: the through track and the crossing whole')
T.check(R.solid('other', 'railcolS1'), 'a tile without routes: solid as it is')

-- a train coming from the branch sets its own route; nothing changes for a car across the track, or one passing
look({ at(60, branch(60), -1, -0.12) })
T.check(not R.solid('k', 'railcolS1') and R.solid('k', 'railcolS2') and set.railcolS2 == true and set.railcolS1 == false,
  'from the branch: the branch')
start()
look({ at(60, 0, 0, 1) }, 3)
T.check(R.solid('k', 'railcolS1') and R.solid('k', 'railcolX'), 'a car standing across the track is no train')
look({ at(60, 0, 1, 0) }, 0.3)
T.check(R.solid('k', 'railcolX'), 'a car there for a moment is no train')
look({ at(60, 0, 1, 0) }, 0.6)
T.check(not R.solid('k', 'railcolX') and R.solid('k', 'railcolS1'), 'a train on the main track: no panel between its rails')
look({ at(60, 0, 1, 0), { id = 2, x = 1070, y = 40, z = 11, dx = 1, dy = 0 } }, 1)
T.check(R.solid('k', 'railcolS1'), 'a car beside the tracks changes nothing')

-- the panels come back a while after the train, not while something stands between the rails
look({}, R.PANEL_S - 1)
T.check(not R.solid('k', 'railcolX'), 'not at once')
look({ at(20, 0.5, 0, 1, 3) }, 4)
T.check(not R.solid('k', 'railcolX'), 'not with a car standing there')
look({}, 1)
T.check(R.solid('k', 'railcolX'), 'then again')

-- where a train may take either: the track that goes on, or the player's choice
start()
local v = at(-80, 0, 1, 0)
look({ v })
T.check(R.solid('k', 'railcolS1') and not R.solid('k', 'railcolS2'), 'towards the branch: straight on')
T.check(R.throw(v, 10, 0) == 'left', 'the switch ahead set to the branch, on the left')
look({ v }, 0.3)
T.check(R.solid('k', 'railcolS2') and not R.solid('k', 'railcolS1'), '... and its rails are')
T.check(R.throw(v, 10, 0) == 'right' and #R._choices() == 1, 'and back')
look({ v }, 0.3)
T.check(R.solid('k', 'railcolS1'), '... straight on again')
T.check(R.throw(v, -10, 0) == nil, 'none behind it')
R.throw(v, 10, 0)
look({ v }, 0.3)
-- it is not thrown under a train, whatever comes the other way
look({ at(10, 0.6, 1, 0.1), at(90, 0, -1, 0, 2) }, 1)
T.check(R.solid('k', 'railcolS2'), 'not under a train')
look({ at(90, 0, -1, 0, 2) }, 1)
T.check(R.solid('k', 'railcolS1'), 'after it: the other one its own')

-- over or under a track is not on it
start()
local high = at(60, branch(60), -1, -0.12)
high.z = 18
look({ high }, 2)
T.check(R.solid('k', 'railcolS1'), 'a bridge over it')

-- the tile placed anew (a rebase): its lines are too
start()
look({ at(60, branch(60), -1, -0.12) })
local moved = function() return function(x, y, z) return x, y + 500, z end, 'there' end
for _ = 1, 20 do R.update(0.1, { { id = 1, x = 60, y = 500, z = 11, dx = 1, dy = 0 } }, moved) end
T.check(R.solid('k', 'railcolS1') and not R.solid('k', 'railcolS2'), 'placed anew')
R.drop('k')
T.check(R.count() == 0 and R.solid('k', 'railcolS2'), 'dropped')
R.add('k', tile, nil)
R.add('k', tile, { pieces = 1 })
T.check(R.count() == 0, 'no routes, no work')
R.update(1, function() error('looked') end, place)

-- the train that comes to the points next decides: not one that stands beyond them or drives away
start()
local parked, leaving = at(105, branch(105), 1, 0.12, 7, 0), at(70, branch(70), 1, 0.12, 8)
look({ parked, at(-100, 0, 1, 0) })
T.check(R.solid('k', 'railcolS1'), 'a wagon parked on the branch: straight on')
look({ leaving, at(-100, 0, 1, 0) })
T.check(R.solid('k', 'railcolS1'), 'one driving away on the branch: straight on')
T.check(R.throw(at(-100, 0, 1, 0), 10, 0) == 'left', 'thrown')
look({ at(105, 0, 1, 0, 7, 0), at(-100, 0, 1, 0) })
T.check(R.solid('k', 'railcolS2'), '... whoever stands on the main track')
start()
look({ at(60, branch(60), -1, -0.12, 1, 0), at(-100, 0, 1, 0, 2, 0) })
T.check(R.solid('k', 'railcolS1'), 'none of them moves: as it goes on')

-- a train through from the branch keeps its route until it is out, in a tile that has only the points' toe as well
local toe = { pieces = { { { 0, 0 } }, { { 0, 1 } } }, x = {},
  junctions = { { a = main, b = side, set = 0, c = { 3, 0.1, 10 }, r = 3 } } }
start()
local tile2 = {}
R.onSet = function() end
R.add('toe', tile2, toe)
local bad = 0
for x = 80, -40, -0.5 do
  look({ at(x, branch(x), -1, x > 0 and -0.12 or 0) }, 0.2)
  -- (the toe's own rails while any wheel is on them)
  if x < 78 and x > -4 and not R.solid('toe', 'railcolS2') then bad = bad + 1 end
  if x < 78 and x > 0 and not R.solid('k', 'railcolS2') then bad = bad + 1 end
end
T.check(bad == 0, 'both halves stay with the train from the branch, ' .. bad)
look({ at(-60, 0, -1, 0) }, 0.4)
T.check(R.solid('toe', 'railcolS1') and R.solid('k', 'railcolS1'), '... and go back after it')
-- it reverses towards them again: it faces them now, and may take either
look({ at(-60, 0, 1, 0) }, 0.4)
T.check(R.solid('toe', 'railcolS1'), 'facing: straight on')

-- every tile is looked at, also one that comes while the train is on another's line
R.clear()
local late = {}
for k = 1, 6 do R.add('t' .. k, late, routes); look({ at(60, branch(60), -1, -0.12) }, 0.8) end
for k = 1, 6 do T.check(R.solid('t' .. k, 'railcolS2') and not R.solid('t' .. k, 'railcolX') == true or R.solid('t' .. k, 'railcolS2'),
  'late tile ' .. k) end

-- the server sends the tile again with a train in the points: nothing moves under it
R.clear()
R.add('k', tile, routes)
look({ at(60, branch(60), -1, -0.12) })
look({ at(15, branch(15), -1, -0.12) }, 0.4)
R.drop('k')
R.add('k', tile, routes)
T.check(R.solid('k', 'railcolS2') and not R.solid('k', 'railcolS1'), 'sent again: still the branch before anything looks')
look({ at(15, branch(15), -1, -0.12) }, 0.4)
T.check(R.solid('k', 'railcolS2'), '... and after')
-- a train put into the points on the branch gets its rails
R.clear()
R.add('k', tile, routes)
look({ at(22, branch(22), 1, 0.12, 1, 0) }, 2)
T.check(R.solid('k', 'railcolS2'), 'put on the branch')
R.clear()
R.add('k', tile, routes)
look({ at(-100, 0, 1, 0) }, 1)
look({ at(22, branch(22), 1, 0.12, 1, 0) }, 0.4)
T.check(R.solid('k', 'railcolS2'), 'moved there from another track')

-- a long vehicle across the track has an axle between the rails, its middle away from them
R.clear()
R.add('k', tile, routes)
look({ at(60, 0, 1, 0) })
local truck = at(20, 5, 0, 1, 9, 0)
truck.half = 7
look({ truck }, 8)
T.check(not R.solid('k', 'railcolX'), 'no panel under a truck')
look({}, 1)
T.check(R.solid('k', 'railcolX'), 'then it is')
-- a switch cut by a tile's edge is one: both halves turn, never one alone, whichever tile names its lines first
do
  local halfA = { pieces = { { { 0, 0 } }, { { 0, 1 } } }, x = {},
    junctions = { { a = main, b = side, set = 0, c = { 6, 0.4, 10 }, r = 5 } } }
  local halfB = { pieces = { { { 0, 0 } }, { { 0, 1 } } }, x = {},
    junctions = { { a = side, b = main, set = 1, c = { 20, 1.2, 10 }, r = 6 } } }
  local function both(want)      -- (0: the main track in both)
    return R.solid('A', 'railcolS1') == (want == 0) and R.solid('B', 'railcolS2') == (want == 0)
      and R.solid('A', 'railcolS2') == (want == 1) and R.solid('B', 'railcolS1') == (want == 1)
  end
  R.clear()
  R.onSet = function() end
  R.add('A', {}, halfA)
  R.add('B', {}, halfB)
  local v = at(-80, 0, 1, 0)
  look({ v })
  T.check(both(0), 'two halves: straight on')
  T.check(R.throw(v, 10, 0) == 'left', 'thrown once')
  look({ v }, 0.3)
  T.check(both(1), '... both of them')
  -- a train on the first half: the second is not turned either
  look({ at(4, 0.3, 1, 0.1, 1, 3) }, 1)
  T.check(R.throw(at(4, 0.3, 1, 0.1, 1, 3), 3, 0.3) == nil and both(1), 'held as one')
  local bad = 0
  for x = -60, 120, 1 do
    look({ at(x, branch(x), 1, x > 0 and 0.12 or 0) }, 0.2)
    if not both(1) and x < 40 and x > -40 then bad = bad + 1 end
  end
  T.check(bad == 0, 'and stay together under a train, ' .. bad)
  -- the second tile comes while a train stands in the first one's half
  R.clear()
  R.add('A', {}, halfA)
  look({ at(60, branch(60), -1, -0.12) })
  look({ at(8, branch(8), -1, -0.12, 1, 1) }, 0.6)
  R.add('B', {}, halfB)
  look({ at(6, branch(6), -1, -0.12, 1, 1) }, 0.4)
  T.check(both(1), 'the other half comes later: as this one is')
end

-- too late: a switch the train is almost in is not promised, nor turned by an old choice
start()
do
  local fast = at(-50, 0, 1, 0, 1, 40)
  look({ fast })
  T.check(R.throw(fast, 40, 0) == nil and #R._choices() == 0, 'at 40 m/s 45 m before it: too late')
  T.check(R.throw(at(-50, 0, 1, 0, 1, 4), 4, 0) == 'left', 'at 4 m/s it is not')
  local long = at(-20, 0, 1, 0, 1, 0)
  long.half = 30
  T.check(R.throw(long, 0, 0) == nil, 'a long one already stands in it')
end

-- a choice moves with the world (a rebase)
start()
do
  local v = at(-80, 0, 1, 0)
  look({ v })
  R.throw(v, 10, 0)
  look({ v }, 0.3)
  R.transform({ apply = function(_, x, y, z) return x - 1000, y + 700, z + 5 end })
  local there = function() return function(x, y, z) return x, y + 700, z + 5 end, 'moved' end
  local w = { id = 1, x = -80, y = 700, z = 16.5, dx = 1, dy = 0, vx = 10, vy = 0, half = 4 }
  for _ = 1, 12 do R.update(0.1, { w }, there) end
  T.check(R.solid('k', 'railcolS2'), 'the choice is still there after a rebase')
end

-- a crossing's panels: open for a train that comes or stands there, not for one that stands far off or has gone by
do
  local r = { pieces = {}, junctions = {}, x = { main }, xc = { { 0, 0, 10, 4 } } }
  local function go(v, s) R.clear(); R.add('k', tile, r); look({ v }, s or 1.2); return not R.solid('k', 'railcolX') end
  T.check(go(at(-90, 0, 1, 0)), 'one that comes')
  T.check(not go(at(-90, 0, 1, 0, 1, 0)), 'a wagon parked 90 m off: the road is whole')
  T.check(not go(at(90, 0, 1, 0)), 'one that drives away')
  T.check(go(at(10, 0, 1, 0, 1, 0)), 'one that stands on it')
  T.check(go(at(60, 0, -1, 0, 1, 3)), 'one that comes back')
  R.clear()
  R.add('k', tile, r)
  for x = -90, 40, 2 do look({ at(x, 0, 1, 0) }, 0.2) end
  T.check(not R.solid('k', 'railcolX'), 'open as it drives over')
  look({ at(40, 0, 1, 0, 1, 0) }, R.PANEL_S + 2)
  T.check(R.solid('k', 'railcolX'), 'whole again behind one that stops 40 m on')
  look({ at(-30, 0, 1, 0) })
  look({ at(12, 0, 1, 0, 1, 0) }, R.PANEL_S + 2)
  T.check(not R.solid('k', 'railcolX'), 'never while it stands on it')
end

-- one switch told as two in one tile (the map cuts a track within it): both turn
do
  local r = { pieces = { { { 0, 0 }, { 1, 0 } }, { { 0, 1 }, { 1, 1 } } }, x = {}, junctions = {
    { a = main, b = side, set = 0, c = { 8, 0.5, 10 }, r = 3 }, { a = main, b = side, set = 0, c = { 20, 1.2, 10 }, r = 6 } } }
  R.clear()
  R.add('k', tile, r)
  local v = at(-60, 0, 1, 0)
  look({ v })
  local function both(s) local e = R._tiles().k; return e.state[1] == s and e.state[2] == s end
  T.check(both(0), 'both straight on')
  for i = 1, 4 do
    T.check(R.throw(v, 10, 0) == (i % 2 == 1 and 'left' or 'right'), 'thrown ' .. i)
    look({ v }, 0.3)
    T.check(both(i % 2), 'both turned ' .. i)
  end
end

-- a switch the train stands in stays; the key then chooses among the ways it leaves
do
  local function leg(x) return x < 0 and 0 or x * 0.12 end
  local M2 = line(function(x) return x < 60 and 0 or -(x - 60) * 0.12 end)
  local B2 = line(function(x) return leg(x) + (x < 60 and 0 or (x - 60) * 0.12) end)
  local r = { pieces = {}, x = {}, junctions = {
    { a = main, b = side, set = 0, c = { 12, 0.7, 10 }, r = 8 }, { a = main, b = M2, set = 0, c = { 72, -0.7, 10 }, r = 8 },
    { a = side, b = B2, set = 0, c = { 72, 9.3, 10 }, r = 8 } } }
  R.clear()
  R.add('k', tile, r)
  local v = at(-8, 0, 1, 0)
  look({ v })
  local e, last = R._tiles().k, nil
  for i = 1, 5 do
    T.check(R.throw(v, 10, 0) ~= nil, 'a way ' .. i)
    look({ v }, 0.3)
    T.check(e.state[1] == 0 and e.state[2] ~= last, 'the first stays, the next one turns each time ' .. i)
    last = e.state[2]
  end
end

-- a crossover that leaves close behind a branch: every way can be chosen, and each is what is set then
do
  local function way(f) return line(f) end
  local M0, B, C = way(function() return 0 end), way(function(x) return x < 0 and 0 or x * 0.12 end),
    way(function(x) return x < 12 and 0 or -(x - 12) * 0.1 end)
  local r = { pieces = { { { 0, 0 } }, { { 0, 1 } }, { { 1, 0 } }, { { 1, 1 } } }, x = {}, junctions = {
    { a = M0, b = B, set = 0, c = { 12, 0.7, 10 }, r = 8 }, { a = M0, b = C, set = 0, c = { 24, -0.6, 10 }, r = 8 } } }
  R.clear()
  R.add('k', tile, r)
  local v = at(-90, 0, 1, 0)
  look({ v })
  local seen = {}
  for _ = 1, 6 do
    local got = R.throw(v, 10, 0)
    T.check(got ~= nil, 'a way each time')
    look({ v }, 0.3)
    seen[(R.solid('k', 'railcolS2') and 'B' or R.solid('k', 'railcolS4') and 'C' or 'M')] = true
  end
  T.check(seen.B and seen.C and seen.M, 'all three ways: ' .. (seen.B and 'B' or '') .. (seen.C and 'C' or '') .. (seen.M and 'M' or ''))
end

-- a junction over the server's limit (told without routes) beside a listed one: the tile sent again leaves the points as set
do
  local P = require('beamngEarth/railparts')
  local routes = { pieces = {}, x = {}, junctions = {
    { a = { 0, 0, 10, 30, 0, 10 }, b = { 0, 0, 10, 30, 2, 10 }, set = 1, c = { 15, 0.5, 10 }, r = 10 }, { c = { 15.4, 0.6, 10 }, r = 10 } } }
  P.clear()
  P.add('limit', {}, routes)
  P.drop('limit')
  P.add('limit', {}, routes)
  local e = P._tiles().limit
  T.check(e.state[1] == 1, 'sent again: the points stay as set')
  P.clear()
end
T.done('railparts')
