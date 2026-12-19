-- luajit mod/tests/test_trafficstyles_stopline.lua  (traffic driver styles, ported from the add-on's tests)
-- our cars at traffic lights in the log (stopline.lua).
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

local SL = require('beamngEarth/trafficstyles/stopline')
local function v(x, y) return { x = x, y = y, z = 0 } end

-- the game's map node signals: one approach a (0, 0) -> b (100, 0), its signal at x = 95; one on nodes not in the map
local nodes = { a = { pos = v(0, 0) }, b = { pos = v(100, 0) } }
local raw = { a = { b = { { pos = v(95, 0), action = 0 } } }, q = { r = { { pos = v(1, 1), action = 0 } } } }
local list = SL.signalList(raw, nodes)
check('signal list: the known approach, its direction', #list == 1 and list[1].key == 'a>b' and list[1].dx == 1 and list[1].dy == 0)
check('signal list: nothing from nothing', #SL.signalList(nil, nodes) == 0)
check('front along: the corner furthest along', SL.frontAlong({ v(90, 1), v(93, -1), v(88, 0) }, list[1]) == -2)

-- a car moving along +x, front 2 m ahead of its centre
local notes = {}
local function note(id, kind, e) notes[#notes + 1] = { id = id, kind = kind, e = e } end
local function frontOf(id, g) return SL.frontAlong({ v(cars[id].pos.x + 2, 0) }, g) end
local function step(clock, action, x, speed)
  list[1].action = action
  cars[7].pos, cars[7].speed = v(x, 0.5), speed
  SL.update(clock, list, cars, frontOf, note)
end
cars = { [7] = { pos = v(0, 0), dir = v(1, 0), speed = 0, info = { sty = 'normal', lim = 50 } } }

-- red from 10.0 s: it comes at 14 m/s, rolls over the line braking and stops 2.3 m past (not a red run)
step(10, 2, 60, 14)
step(11, 2, 80, 8)
step(12, 2, 95.3, 2)
step(13, 2, 95.3, 0)
check('a stop past the line: stopOver', #notes == 1 and notes[1].kind == 'stopOver' and notes[1].e.m == 2.3
  and notes[1].e.kmh == 50.4 and notes[1].e.from == 33 and notes[1].e.light == 'red' and notes[1].e.sty == 'normal', notes[1] and notes[1].e.m)
step(14, 2, 95.3, 0)
check('counted once, no red run', #notes == 1 and SL.stats.stops == 1 and SL.stats.over == 1 and SL.stats.runs == 0)
step(15, 0, 95.3, 0)                -- green: it drives off
step(16, 0, 120, 10)
check('crossing on green: nothing', #notes == 1 and SL.stats.runs == 0)

-- next time it stops short of the line: counted, not logged
SL.reset() notes = {}
step(20, 1, 50, 14)
step(21, 1, 80, 6)
step(22, 1, 92.5, 0)
check('a stop short of the line: counted, not logged', #notes == 0 and SL.stats.stops == 1 and SL.stats.over == 0)

-- a red run: it crosses at 12 m/s 1.5 s after red
SL.reset() notes = {}
step(30, 0, 70, 12)
step(30.5, 2, 85, 12)
step(32, 2, 99, 12)
check('over the line, not yet past 8 m: not yet', #notes == 0)
step(32.5, 2, 105, 12)
check('crossing on red: redRun', #notes == 1 and notes[1].kind == 'redRun' and notes[1].e.kmh == 43.2 and notes[1].e.redS == 1.5
  and SL.stats.runs == 1, notes[1] and notes[1].kind)
-- creeping over the line on red at a walking pace: no red run
SL.reset() notes = {}
step(40, 2, 80, 5)
step(41, 2, 92.5, 1)
step(42, 2, 93.5, 1)
check('creeping over on red: not a red run', SL.stats.runs == 0)

-- a car on another road (across the approach) or the other way: not looked at
SL.reset() notes = {}
cars[7].dir = v(-1, 0)
step(50, 2, 97, 12) step(51, 2, 92, 12)
check('the other way: not looked at', #notes == 0 and SL.stats.runs == 0)
cars[7].dir = v(1, 0)
cars[7].pos = v(90, 20)
SL.update(52, list, cars, frontOf, note)
check('beside the road: not looked at', #notes == 0)

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
