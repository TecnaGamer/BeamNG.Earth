-- luajit mod/tests/test_trafficstyles_sighook.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- traffic lights in a car's Lua (the wrapper): reckless drivers run a yellow they could not stop for in comfort, every car's stop position moved back from the signal.
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

vec3 = function(x, y, z) return { x = x, y = y, z = z } end
-- a stand-in for the vehicle's mapmgr: setSignals keeps the table, updateSignals (a local in the game) writes in place;
-- nodes a (0, 0) -> b (100, 0): the approach runs along +x, the signal at x = 95
mapmgr = { mapData = { positions = { a = vec3(0, 0, 0), b = vec3(100, 0, 0), c = vec3(0, 0, 0), d = vec3(0, 50, 0) } } }
function mapmgr.setSignals(data) mapmgr.signalsData = data end
local function updateSignals(n1, n2, idx, action) mapmgr.signalsData[n1][n2][idx].action = action end
mapmgr.setSignals({ a = { b = { { action = 0, pos = vec3(95, 0, 1) } } } })
local reported
local carX, carV = 0, 15           -- the car's front at (carX, 0), its speed (m/s)
obj = { queueGameEngineLua = function(_, s) reported = s end, getId = function() return 9 end,
  getFrontPositionXYZ = function() return carX, 0, 0 end, getSmoothRefVelocityXYZ = function() return carV, 0, 0 end }

local SIG = require('beamngEarth/trafficstyles/sighook')
local src = SIG.HOOK
assert(load(src .. '\n_tdsRunYellow = true'))()
check('wrapper in, reported back', _tdsSig == true and _tdsSigV == 3 and reported and reported:find('onSigHook%(9, true%)'), reported)
local sig = mapmgr.signalsData.a.b[1]
check('green reads green, the position as it is', sig.action == 0 and sig.pos.x == 95 and sig.pos.z == 1)

-- yellow, a reckless driver: 15 m/s, a comfortable stop (3 m/s2) takes 37.5 m
carX = 70                          -- 25 m from the light: no comfortable stop
updateSignals('a', 'b', 1, 1)
check('yellow 25 m off at 54 km/h: go', sig.action == 0)
carX = 40                          -- the car slows or moves: the yellow is decided once
check('decided once per yellow', sig.action == 0)
updateSignals('a', 'b', 1, 2)
check('red stays red', sig.action == 2)
updateSignals('a', 'b', 1, 0)
updateSignals('a', 'b', 1, 1)      -- a new yellow, 55 m off: it can stop in comfort
check('yellow 55 m off at 54 km/h: stops', sig.action == 1)
carX = 70
check('the next look the same yellow', sig.action == 1)
updateSignals('a', 'b', 1, 0)
carX, carV = 20, 30                -- 75 m off at 108 km/h: no comfortable stop (150 m), but 2.5 s away (under 3 s)
updateSignals('a', 'b', 1, 1)
check('yellow 75 m off at 108 km/h: go', sig.action == 0)
updateSignals('a', 'b', 1, 0)
carX, carV = -30, 35               -- 125 m off at 126 km/h: 3.6 s away, red before the line
updateSignals('a', 'b', 1, 1)
check('yellow over 3 s away: stops', sig.action == 1)
updateSignals('a', 'b', 1, 3)
check('a stop sign stays', sig.action == 3)
_tdsRunYellow = false
updateSignals('a', 'b', 1, 0)
carX, carV = 70, 15
updateSignals('a', 'b', 1, 1)
check('yellow for any other driver', sig.action == 1)

-- the stop position moved back along the approach
_tdsStopBack = 3
check('position moved back 3 m', sig.pos.x == 92 and sig.pos.y == 0 and sig.pos.z == 1, sig.pos.x)
check('the same table each look', sig.pos == sig.pos)
_tdsStopBack = 0
check('0: as it is', sig.pos.x == 95)
_tdsStopBack = 3
sig.pos = vec3(90, 0, 1)
check('a new position written: moved from it', sig.pos.x == 87)

-- calibrated US stop entries: action 3 with a position listed in _tdsCalibrated is not shifted a second time;
-- traffic lights and unlisted stop entries keep the shift
_tdsCalibrated = { ['95.00,0.00,1.00'] = true }
mapmgr.setSignals({ a = { b = { { action = 3, pos = vec3(95, 0, 1) } } } })
local cs = mapmgr.signalsData.a.b[1]
check('calibrated US stop entry action 3: not shifted again', cs.action == 3 and cs.pos.x == 95 and cs.pos.z == 1, cs.pos.x)
updateSignals('a', 'b', 1, 2)
check('a traffic light at the same position still shifts back 3 m', cs.action == 2 and cs.pos.x == 92, cs.pos.x)
_tdsCalibrated = { ['1.00,1.00,1.00'] = true }
mapmgr.setSignals({ a = { b = { { action = 3, pos = vec3(95, 0, 1) } } } })
check('an unlisted stop entry still shifts back 3 m', mapmgr.signalsData.a.b[1].pos.x == 92)
-- after a graph reload an already-hooked car gets new signals at new positions: the new calibrated US stop stays
-- unshifted once the reload's calibration list arrives, while a traffic light and an unlisted (non-US) stop shift
_tdsCalibrated = { ['95.00,0.00,1.00'] = true }           -- stale list before the reload update
mapmgr.setSignals({ a = { b = { { action = 3, pos = vec3(77, 0, 1) },
                                  { action = 2, pos = vec3(77, 0, 1) },
                                  { action = 3, pos = vec3(88, 0, 1) } } } })
local r1, r2, r3 = mapmgr.signalsData.a.b[1], mapmgr.signalsData.a.b[2], mapmgr.signalsData.a.b[3]
check('stale list: new stop position would shift before the reload update', r1.pos.x == 74, r1.pos.x)
_tdsCalibrated = { ['77.00,0.00,1.00'] = true }           -- the reload command updates the already-hooked car
check('reload: new calibrated US stop position remains unshifted', r1.action == 3 and r1.pos.x == 77 and r1.pos.z == 1,
  r1.pos.x)
check('reload: traffic light at the same position still shifts back 3 m', r2.action == 2 and r2.pos.x == 74, r2.pos.x)
check('reload: an unlisted (non-US) stop still shifts back 3 m', r3.action == 3 and r3.pos.x == 85, r3.pos.x)
-- the lookup (a string made of the position) happens once per position and list, and not at all without a list
do
  local format, made = string.format, 0
  string.format = function(...) made = made + 1 return format(...) end
  _tdsCalibrated = { ['77.00,0.00,1.00'] = true }
  mapmgr.setSignals({ a = { b = { { action = 3, pos = vec3(77, 0, 1) }, { action = 3, pos = vec3(88, 0, 1) } } } })
  local s1, s2 = mapmgr.signalsData.a.b[1], mapmgr.signalsData.a.b[2]
  for _ = 1, 50 do local _ = s1.pos, s2.pos end
  check('50 reads of two stops: one lookup each', made == 2 and s1.pos.x == 77 and s2.pos.x == 85, made)
  s1.pos = vec3(78, 0, 1)
  check('a new position is looked up again', s1.pos.x == 75 and made == 3, made)
  _tdsCalibrated, made = nil, 0
  for _ = 1, 50 do local _ = s1.pos, s2.pos end
  check('no list: no lookup, the shift as ever', made == 0 and s2.pos.x == 85, made)
  string.format = format
end
-- a car wrapped by version 2 (its position already moved to _tdsP) keeps its position under version 3
do
  local sg = mapmgr.signalsData.a.b[1]
  _tdsSigV = 2
  assert(load(src))()
  check('an older wrapper: the position is kept', _tdsSigV == 3 and rawget(sg, '_tdsP') and sg.pos.x == 75)
end
_tdsCalibrated = nil
mapmgr.setSignals({ a = { b = { { action = 0, pos = vec3(95, 0, 1) } } } })
sig = mapmgr.signalsData.a.b[1]
_tdsStopBack = 3

-- a new signals table later (a new road graph): wrapped too; c (0, 0) -> d (0, 50)
_tdsRunYellow = true
mapmgr.setSignals({ c = { d = { { action = 1, pos = vec3(0, 45, 0) } } } })
local s2 = mapmgr.signalsData.c.d[1]
check('a new table wrapped, moved along its own approach', s2.pos.x == 0 and s2.pos.y == 42)
-- a signal on nodes the car's map does not have: as it is
mapmgr.setSignals({ x = { y = { { action = 0, pos = vec3(5, 5, 0) } } } })
check('nodes unknown: as it is', mapmgr.signalsData.x.y[1].pos.x == 5)
-- sent again: one wrapper only
local before = mapmgr.setSignals
assert(load(src .. '\n_tdsRunYellow = false'))()
check('sent again: not wrapped twice, the flag set', mapmgr.setSignals == before and _tdsRunYellow == false
  and s2.action == 1)

-- an earlier version's wrapper in the car (a game session with the old mod): this one goes in over it
_tdsSigV, _tdsSig = nil, true
local oldMeta = { __index = function(t, k) if k == 'action' then return rawget(t, '_tdsA') end end,
  __newindex = function(t, k, v) if k == 'action' then rawset(t, '_tdsA', v) else rawset(t, k, v) end end }
local o = setmetatable({ _tdsA = 2, pos = vec3(95, 0, 0) }, oldMeta)
mapmgr.setSignals = function(data) mapmgr.signalsData = data end
mapmgr.signalsData = { a = { b = { o } } }
assert(load(src .. '\n_tdsStopBack = 3'))()
check('over an older wrapper: its action kept, the position moved', o.action == 2 and o.pos.x == 92 and _tdsSigV == 3)

-- taken out again (review of PR #1620: switched off, unloaded, or the car given back): the game's setSignals back, every
-- entry plain again with its last action and its own position, the flags cleared; sent again later it goes back in
do
  local plain = function(data) mapmgr.signalsData = data end
  mapmgr.setSignals = plain
  _tdsSigV, _tdsSig = nil, nil
  mapmgr.signalsData = { a = { b = { { action = 0, pos = vec3(95, 0, 1) } } } }
  assert(load(src .. '\n_tdsRunYellow = true\n_tdsStopBack = 3\n_tdsCalibrated = {}'))()
  local e = mapmgr.signalsData.a.b[1]
  e.action = 2
  check('in: wrapped, moved', mapmgr.setSignals ~= plain and getmetatable(e) ~= nil and e.pos.x == 92)
  assert(load(SIG.UNHOOK))()
  check('out: the game setSignals back', mapmgr.setSignals == plain)
  check('out: the entry plain, its last action and own position', getmetatable(e) == nil and rawget(e, 'action') == 2
    and rawget(e, 'pos').x == 95 and rawget(e, '_tdsA') == nil and rawget(e, '_tdsP') == nil and rawget(e, '_tdsN1') == nil)
  check('out: flags cleared', _tdsSig == nil and _tdsSigV == nil and _tdsRunYellow == nil and _tdsStopBack == nil
    and _tdsCalibrated == nil)
  mapmgr.setSignals({ a = { b = { { action = 1, pos = vec3(95, 0, 1) } } } })
  check('out: a new table stays plain', getmetatable(mapmgr.signalsData.a.b[1]) == nil)
  assert(load(SIG.UNHOOK))()
  check('out twice: nothing breaks', mapmgr.setSignals == plain)
  -- someone wrapped setSignals over ours: ours is left in the chain but only passes through
  assert(load(src .. '\n_tdsStopBack = 3'))()
  local ours = mapmgr.setSignals
  local seen = 0
  mapmgr.setSignals = function(data, ...) seen = seen + 1 return ours(data, ...) end
  local theirs = mapmgr.setSignals
  assert(load(SIG.UNHOOK))()
  check('wrapped over: theirs kept', mapmgr.setSignals == theirs)
  mapmgr.setSignals({ a = { b = { { action = 0, pos = vec3(95, 0, 1) } } } })
  check('wrapped over: ours passes through', seen == 1 and getmetatable(mapmgr.signalsData.a.b[1]) == nil)
  assert(load(src .. '\n_tdsStopBack = 3'))()
  mapmgr.setSignals({ a = { b = { { action = 0, pos = vec3(95, 0, 1) } } } })
  local w = mapmgr.signalsData.a.b[1]
  check('back in over it: wrapped once, moved once', getmetatable(w) ~= nil and w.pos.x == 92)
end


print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
