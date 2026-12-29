-- luajit mod/tests/test_guidance.lua  (turn-by-turn along the planned route: distances, the next maneuver, words, prompts)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
local N = require('beamngEarth/guidance')

-- lengths on the globe
T.near(N.metres(0, 0, 0, 1), 111195, 5, 'a degree on the equator')
T.near(N.metres(60, 179.9, 60, -179.9), 11119, 10, 'across the antimeridian: the short way')
local ny, la = {}, 6000
for i = 0, la do ny[i + 1] = { 40.7 + (34.05 - 40.7) * i / la, -74 + (-118.24 + 74) * i / la } end
local far = N.along(ny)
T.near(far[#far], 3976500, 8000, 'New York to Los Angeles in a line of 6,000 points')
T.check(N.along(ny, 4500000)[#ny] == 4500000, "the planner's length where it is known")
T.near(N.along({ { 0, 0 }, { 0, 1 }, { 0, 4 } }, 400)[2], 100, 1e-6, '... shared out')
T.check(N.along({ { 1, 1 }, { 1, 1 } }, 50)[2] == 0, 'a route of no length: no division by zero')

-- a route: east along Elm St, right onto US 1 (5 km), exit 12A to I 95, a roundabout, arrive
local pts = { { 0, 0 }, { 0, 0.01 }, { -0.04, 0.01 }, { -0.04, 0.05 }, { -0.05, 0.05 } }
local along = N.along(pts)
local function at(lat, lon) return { lat = lat, lon = lon } end
local steps = {
  { type = 'depart', offset = 0, duration = 60, name = 'Elm St', location = at(0, 0) },
  { type = 'turn', modifier = 'right', offset = 1100, duration = 300, name = 'Main Street', ref = 'US 1; US 9', location = at(0, 0.01) },
  { type = 'new name', modifier = 'straight', offset = 3000, duration = 200, name = 'Oak Road', location = at(-0.018, 0.01) },
  { type = 'off ramp', modifier = 'slight left', offset = 5500, duration = 100, name = '', exits = '12A;12B',
    destinations = 'I 95 North: New York, Newark, Boston', location = at(-0.04, 0.01) },
  { type = 'roundabout', modifier = 'right', exit = 2, offset = 9900, duration = 10, name = 'Ring', bearingBefore = 90, location = at(-0.04, 0.05) },
  { type = 'exit roundabout', modifier = 'right', offset = 9930, duration = 30, name = 'Park Lane', bearingAfter = 180, location = at(-0.0402, 0.05) },
  { type = 'arrive', modifier = 'left', offset = 11000, duration = 0, name = 'Park Lane', location = at(-0.05, 0.05) },
}
local g = N.prepare(pts, along, steps)
T.check(#g.steps == 7 and #g.turns == 4, 'announced: the turn, the exit, the roundabout, the arrival')
T.near(g.steps[2].at, along[2], 1, "a step's place is its spot on the drawn line, not the planner's 1,100 m")
T.near(g.steps[7].at, along[5], 1e-6, 'the arrival is the end')
local nxt, after, on = N.at(g, 500)
T.check(nxt.step.type == 'turn' and after.step.type == 'off ramp' and on == 1, 'on Elm St: the right turn, then the exit')
nxt, after, on = N.at(g, along[2] + 3)
T.check(nxt.step.type == 'turn' and on == 2, 'on the corner: still the turn')
nxt, after, on = N.at(g, along[2] + 2500)
T.check(nxt.step.type == 'off ramp' and N.road(g.steps[on].step) == 'Oak Road', 'the road changed its name on the way: known, not announced')
T.check(select(1, N.at(g, along[5])).step.type == 'arrive' and select(2, N.at(g, along[5])) == nil, 'the last one, nothing after')
T.near(N.timeLeft(g, 0), 700, 1e-6, 'the whole time')
T.near(N.timeLeft(g, along[2] / 2), 670, 1e-6, 'half of Elm St driven')
T.near(N.timeLeft(g, along[5]), 0, 1e-6, 'there')
T.check(N.prepare(pts, along, nil) == nil and N.prepare(pts, along, {}) == nil, 'no steps (an older server): no guidance')
T.check(N.timeLeft(N.prepare(pts, along, { { type = 'arrive', offset = 1 } }), 0) == nil, 'no times: none made up')
-- a road driven twice (out and back): a step on the way back is not put on the way out
do
  local p2 = { { 0, 0 }, { 0, 0.1 }, { 0, 0 } }
  local a2 = N.along(p2)
  local g2 = N.prepare(p2, a2, { { type = 'depart', offset = 0, location = at(0, 0) },
    { type = 'turn', modifier = 'left', offset = a2[2] * 1.5, location = at(0, 0.05) }, { type = 'arrive', offset = a2[3], location = at(0, 0) } })
  T.near(g2.steps[2].at, a2[2] * 1.5, 1, 'the turn on the way back')
end

-- the destination behind the car: 360 m on, a U-turn, back along the same road. A name step 120 m before the U-turn,
-- a hair nearer to the way back in the drawn line, stays on the way out, and the U-turn with it
do
  local d = 1 / 111195
  local p2 = { { 0, 0 }, { 2 * d, 180 * d }, { 0, 360 * d }, { -0.5 * d, 240 * d }, { 0, 0 }, { 0, -200 * d } }
  local a2 = N.along(p2)
  local g2 = N.prepare(p2, a2, { { type = 'depart', offset = 0, location = at(0, 0) },
    { type = 'new name', modifier = 'straight', offset = 240, location = at(-0.4 * d, 240 * d) },
    { type = 'continue', modifier = 'uturn', offset = 360, location = at(0, 360 * d) },
    { type = 'arrive', offset = 920, location = at(0, -200 * d) } })
  T.near(g2.steps[2].at, 240, 5, 'the name step on the way out'); T.near(g2.steps[3].at, 360, 5, 'the U-turn at its place')
end
-- through waypoints: only the last arrival is the end
do
  local g3 = N.prepare(pts, along, { { type = 'depart', offset = 0 }, { type = 'arrive', offset = 2000 }, { type = 'depart', offset = 2000 },
    { type = 'arrive', offset = 9000 } })
  T.check(not g3.steps[2].final and g3.steps[4].final, 'an arrival on the way is not the end')
end

-- names and signs
T.check(N.road(steps[2]) == 'US 1 Main Street' and N.road({ name = '', ref = 'I 95' }) == 'I 95' and N.road({ name = '' }) == nil
  and N.road({ name = 'A 8', ref = 'A 8' }) == 'A 8', 'the number first, one of them, never twice')
local road, to = N.onto(g, 4)
T.check(road == nil and to == 'New York, Newark', 'an exit: the places on its sign (two)')
T.check(N.onto(g, 5) == 'Park Lane', "a roundabout: the road out of it, not the ring's name")
-- words
local function phrase(t, m, x) x = x or {}; x.type, x.modifier = t, m; return N.phrase(x) end
T.check(phrase('turn', 'sharp left') == 'sharpLeft' and phrase('end of road', 'right') == 'right'
  and phrase('continue', 'uturn') == 'uturn' and phrase('fork', 'slight left') == 'keepLeft' and phrase('fork', 'straight') == 'keepStraight'
  and phrase('on ramp', 'right') == 'rampRight' and phrase('off ramp', 'slight right') == 'exitRight' and phrase('off ramp') == 'exit'
  and phrase('merge', 'slight left') == 'merge' and phrase('arrive', 'left') == 'arriveLeft' and phrase('arrive') == 'arrive'
  and phrase('roundabout', 'right') == 'roundabout' and phrase('something new', 'left') == 'left' and phrase('something new') == 'straight',
  'each maneuver has words')
local k, p = N.phrase(steps[5]); T.check(k == 'roundaboutExit' and p.exit == '2', 'the second exit')
k, p = N.phrase(steps[4]); T.check(k == 'exitNumber' and p.exit == '12A, 12B', 'exit 12A, 12B')
T.check(N.phrase({ type = 'arrive', modifier = 'left' }, false) == 'stop', 'a stop on the way is no destination')
T.check(N.phrase({ type = 'continue', mode = 'ferry' }) == 'ferry' and N.announced({ type = 'continue', mode = 'ferry' }), 'a ferry is announced')

-- arrows: on the 24 x 24 grid, for every maneuver
for _, t in ipairs({ 'turn', 'fork', 'merge', 'on ramp', 'off ramp', 'roundabout', 'rotary', 'arrive', 'new kind' }) do
  for _, m in ipairs({ 'straight', 'left', 'right', 'slight left', 'slight right', 'sharp left', 'sharp right', 'uturn', 'odd' }) do
    for _, st in ipairs(N.strokes({ type = t, modifier = m })) do
      local ok = #st >= 4 and #st % 2 == 0
      for _, v in ipairs(st) do ok = ok and v == v and v >= -1 and v <= 25 end
      T.check(ok, 'arrow on its grid: ' .. t .. ' ' .. m)
    end
  end
end
T.check(N.svg({ { 1, 2, 3, 4 }, { 5, 6, 7, 8 } }) == 'M1.0 2.0L3.0 4.0M5.0 6.0L7.0 8.0', 'as an SVG path')
T.check(N.svg(N.laneStrokes({ 'uturn' }, 'left')) == N.svg(N.strokes({ type = 'turn', modifier = 'uturn', driving_side = 'left' }))
  and N.svg(N.laneStrokes({ 'uturn' }, 'left')) ~= N.svg(N.laneStrokes({ 'uturn' })), 'a U-turn lane turns the way the traffic drives')
T.check(#N.laneStrokes({ 'straight', 'right' }) == 4 and #N.laneStrokes({ 'none' }) == 1, "a lane's arrows")
local right = N.strokes({ type = 'turn', modifier = 'right' })[1]
T.check(right[5] > right[3] and N.strokes({ type = 'turn', modifier = 'left' })[1][5] < 12, 'right is right')

-- distances as shown and as said
T.check(N.distance(3, true) == '10 m' and N.distance(287, true) == '300 m' and N.distance(128, true) == '130 m'
  and N.distance(1249, true) == '1.2 km' and N.distance(1249, true, 'de-DE') == '1,2 km' and N.distance(12600, true) == '13 km', 'metric')
T.check(N.distance(30, false) == '100 ft' and N.distance(200, false) == '650 ft' and N.distance(300, false) == '0.2 mi'
  and N.distance(804, false) == '0.5 mi' and N.distance(40000, false) == '25 mi', 'imperial')
T.check(N.number(1.5, 1, 'es-ES') == '1,5' and N.number(1.5, 1, 'es-419') == '1.5' and N.number(1.5, 1, nil) == '1.5', 'the decimal sign')
k, p = N.spoken(320, true); T.check(k == 'metres' and p == 300, 'said: 300 metres')
k, p = N.spoken(1980, true); T.check(k == 'kilometres' and p == 2, 'said: 2 kilometres')
T.check(N.spoken(400, false) == 'quarterMile' and N.spoken(805, false) == 'halfMile' and select(2, N.spoken(1600, false)) == 1
  and select(2, N.spoken(150, false)) == 500, 'said: 500 feet, a quarter, a half, a mile')

-- prompts: each once, in order
local function drive(from, speed, key, mem)
  local out, d = {}, from
  mem = mem or {}
  while d > -5 do
    local w = N.due(mem, key or 'a', d, speed, true)
    if w then out[#out + 1] = w .. ':' .. math.floor(d / 10 + 0.5) * 10 end
    d = d - speed * 0.25
  end
  return table.concat(out, ' ')
end
T.check(drive(5000, 30) == 'far:2000 near:390 now:120', 'motorway: ' .. drive(5000, 30))
T.check(drive(3000, 14) == 'far:800 near:180 now:50', 'country road: ' .. drive(3000, 14))
T.check(drive(3000, 8) == 'near:150 now:30' or drive(3000, 8) == 'near:150 now:40', 'town: ' .. drive(3000, 8))
T.check(drive(100, 8) == 'near:100 now:40' or drive(100, 8) == 'near:100 now:30', 'a turn soon after the last: ' .. drive(100, 8))
T.check(drive(50, 10) == 'now:40', 'right after the start: only the turn itself: ' .. drive(50, 10))
T.check(drive(1700, 30) == 'far:1180 near:390 now:120', 'started 1.7 km before the turn: said at a distance that is true: ' .. drive(1700, 30))
do   -- out of a turn 310 m before the next one, speeding up: "in 300 metres" once
  local mem, d, v, out = {}, 310, 14, {}
  while d > 0 do
    local w = N.due(mem, 'a', d, v, true)
    if w then out[#out + 1] = w .. ' ' .. select(2, N.spoken(d, true)) end
    v = math.min(22, v + 0.5); d = d - v * 0.25
  end
  T.check(out[1] == 'far 300' and out[2] == 'near 200' and out[3]:match('^now') and #out == 3, 'not twice: ' .. table.concat(out, ', '))
end
for _, metric in ipairs({ true, false }) do     -- at every speed: the second word and the last, at a true distance
  local bad = {}
  for v = 3, 85 do
    local mem, d, said = {}, 5000, {}
    while d > 0 do
      local w = N.due(mem, 'a', d, v, metric)
      if w then said[w] = true; if w ~= 'now' and not N.spokenFits(d, metric) then bad[#bad + 1] = v end end
      d = d - v * 0.25
    end
    if not (said.near and said.now) then bad[#bad + 1] = -v end
  end
  T.check(#bad == 0, 'm/s with a wrong or missing prompt: ' .. table.concat(bad, ' '))
end
T.check(N.spokenFits(1609, false) and not N.spokenFits(1190, false) and N.spokenFits(900, false), 'half a mile is not 0.7')
do
  local mem = {}
  drive(300, 8, 'a', mem)
  T.check(N.due(mem, 'a', 20, 8, true) == nil and N.due(mem, 'b', 20, 8, true) == 'now', 'the next maneuver starts anew')
end
T.done('test_guidance')
