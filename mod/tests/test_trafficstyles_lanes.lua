-- luajit mod/tests/test_trafficstyles_lanes.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_lanes.lua (from the project folder): lanes and passing (the pure part).
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local L = require('beamngEarth/trafficstyles/lanes')

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

check('orient: along', L.orient('-++', true) == '-++')
check('orient: against (reversed, signs swapped)', L.orient('-++', false) == '--+')
check('orient: nothing', L.orient(nil, true) == nil and L.orient('', true) == nil)

-- two lanes one way ('++', half width 3.5: lanes 3.5 m)
local f = L.frame('++', -1.75, 3.5)
check('frame: lane width, the car in the left lane', f.n == 2 and math.abs(f.w - 3.5) < 1e-9 and f.idx == 1 and #f.mine == 2 and f.other == 0)
check('frame: centres', math.abs(L.center(f, 1) + 1.75) < 1e-9 and math.abs(L.center(f, 2) - 1.75) < 1e-9)
check('keep: every style right on two lanes (reckless too, moving in only to pass)', L.keepLane(f, 'normal', false) == 2
  and L.keepLane(f, 'reckless', false) == 2 and L.keepLane(f, 'calm', false) == 2)
check('keep: left-hand traffic mirrored', L.keepLane(f, 'normal', true) == 1 and L.keepLane(f, 'reckless', true) == 1)
check('keep: one lane its way, none', L.keepLane(L.frame('-+', 1.75, 3.5), 'normal', false) == nil)
local f3 = L.frame('+++', 0, 5.25)
check('three lanes: calm right, normal and reckless middle', L.keepLane(f3, 'calm', false) == 3
  and L.keepLane(f3, 'normal', false) == 2 and L.keepLane(f3, 'reckless', false) == 2)
check('three lanes, left-hand traffic: mirrored', L.keepLane(f3, 'calm', true) == 1 and L.keepLane(f3, 'normal', true) == 2
  and L.keepLane(f3, 'reckless', true) == 2)
check('a dual carriageway\'s lanes with the other way on it too', L.keepLane(L.frame('--++', 1, 7), 'calm', false) == 4
  and L.keepLane(L.frame('--++', 1, 7), 'reckless', false) == 4)
check('step towards: one lane at a time', L.stepTowards(f3, 1, 3) == 2 and L.stepTowards(f3, 3, 1) == 2
  and L.stepTowards(f3, 2, 2) == nil and L.stepTowards(L.frame('-++', 0, 5.25), 2, 1) == nil)
check('move look and distance grow with speed', L.moveLook(10) == 150 and L.moveLook(50) == 200
  and L.moveDist(10) == 60 and math.abs(L.moveDist(31) - 124) < 1e-9)
check('revert backoff doubles, capped', L.revertBackoff(1) == 45 and L.revertBackoff(2) == 90 and L.revertBackoff(3) == 180
  and L.revertBackoff(5) == 240)
-- side by side
local fa = L.frame('++', -1.75, 3.5)
check('abreast: one alongside in the next lane at the same speed', L.abreastOf(fa, { { id = 3, ahead = 4, lat = 1.75, v = 25 } }, 25.5))
check('abreast: not when well ahead', L.abreastOf(fa, { { ahead = 30, lat = 1.75, v = 25 } }, 25) == nil)
check('abreast: not at another speed', L.abreastOf(fa, { { ahead = 2, lat = 1.75, v = 20 } }, 25) == nil)
check('abreast: not in the same lane', L.abreastOf(fa, { { ahead = 2, lat = -1.6, v = 25 } }, 25) == nil)

-- a lane clear?
local others = { { id = 1, ahead = 30, lat = 1.75, v = 20 }, { id = 2, ahead = -60, lat = -1.75, v = 40 } }
check('clear: a car 30 m ahead in the right lane', L.laneClear(f, others, 2, 25) == false)
check('clear: the left lane (one far behind, but closing fast)', L.laneClear(f, others, 1, 25) == false)
check('clear: the left lane when it is slower', L.laneClear(f, { { ahead = -60, lat = -1.75, v = 20 } }, 1, 25) == true)
check('clear: one 120 m behind, 90 km/h faster, is not (5 s of closing)',
  L.laneClear(f, { { ahead = -120, lat = 1.75, v = 50 } }, 2, 25, 30, 60) == false)
check('clear: one 200 m behind at that speed is', L.laneClear(f, { { ahead = -200, lat = 1.75, v = 50 } }, 2, 25, 30, 60))
check('threat during a move: one alongside in the lane moved into', L.moveThreat(f, { { id = 7, ahead = 2, lat = 1.75, v = 25 } }, 2, 25))
check('threat: one 60 m behind closing at 30 m/s', L.moveThreat(f, { { ahead = -60, lat = 1.75, v = 55 } }, 2, 25) ~= nil)
check('no threat: 100 m behind at that closing, or well ahead, or in the other lane',
  L.moveThreat(f, { { ahead = -100, lat = 1.75, v = 55 }, { ahead = 40, lat = 1.75, v = 25 }, { ahead = 0, lat = -1.75, v = 25 } }, 2, 25) == nil)
local lead, gap = L.leadIn(f, others, 2, 45)
check('lead in a lane', lead and lead.id == 1 and gap == 30)
check('no lead ahead in the other lane', L.leadIn(f, others, 1, 45) == nil)

-- one lane each way ('-+'): the oncoming lane is the left one
local g = L.frame('-+', 1.75, 3.5)
check('two-way: my lane right, pass lane left', g.idx == 2 and #g.mine == 1 and g.other == 1 and L.passLane(g, false) == 1)
check('two-way, left-hand traffic: pass lane right', L.passLane(L.frame('+-', -1.75, 3.5), true) == 2)
check('no pass lane on a one-way road', L.passLane(f, false) == nil)
local t, need, passV = L.passPlan(20, 20, 5, 25)
check('pass plan: time and room', t and math.abs(t - 50 / 11) < 1e-9 and need > 300 and need < 450 and passV == 31,
  string.format('%s %s', tostring(t), tostring(need)))
check('pass plan: too slow to pass', L.passPlan(20, 44, 5, 25) == nil)
check('pass plan: too long', L.passPlan(200, 20, 5, 25) == nil)
local onc = { { id = 9, ahead = 250, lat = -1.75, v = -25 } }
check('oncoming clear: one within the room needed', L.oncomingClear(g, onc, 1, 380) == false)
check('oncoming clear: beyond it', L.oncomingClear(g, onc, 1, 200) == true)
check('oncoming clear: one in my own lane does not count', L.oncomingClear(g, { { ahead = 100, lat = 1.75, v = 20 } }, 1, 380))
check('abort: oncoming 3 s away', L.mustAbort(g, { { ahead = 140, lat = -1.75, v = -25 } }, 1, 28) == true)
check('abort: far enough', L.mustAbort(g, { { ahead = 400, lat = -1.75, v = -25 } }, 1, 28) == false)
check('abort: one standing in the lane close ahead', L.mustAbort(g, { { ahead = 35, lat = -1.75, v = 0 } }, 1, 10) == true)

-- the lane a respawned car is put in on a one-way road
local sh = { calm = 30, normal = 55, reckless = 15 }
check('spawn lane, two lanes: every style outer', L.spawnLane(2, sh, 0.1) == 0 and L.spawnLane(2, sh, 0.95) == 0)
check('spawn lane: the keep-left reckless ones (30 % of the 15 %) inner', L.spawnLane(2, sh, 0.96, 0.3) == 1
  and L.spawnLane(2, sh, 0.9, 0.3) == 0 and L.spawnLane(3, sh, 0.97, 0.3) == 2)
check('keep: a keep-left reckless one, the inner lane', L.keepLane(f, 'reckless', false, true) == 1
  and L.keepLane(f3, 'reckless', false, true) == 1 and L.keepLane(f3, 'normal', false, true) == 2)
check('spawn lane, three lanes: calm outer, normal and reckless the next one in', L.spawnLane(3, sh, 0.2) == 0
  and L.spawnLane(3, sh, 0.5) == 1 and L.spawnLane(3, sh, 0.9) == 1)
check('fast behind in its own lane: closing 30 m/s 41 m back', L.fastBehind(f, { { id = 9, ahead = -41, lat = 1.75, v = 50 } }, 2, 20) ~= nil)
check('not fast behind: slower, or far, or in the other lane', L.fastBehind(f, { { ahead = -20, lat = 1.75, v = 21 },
  { ahead = -300, lat = 1.75, v = 30 }, { ahead = -30, lat = -1.75, v = 50 } }, 2, 20) == nil)
-- the player near: no lane move in their way, in either lane or between them
check('player: 20 m behind in its own lane, same speed', L.playerNear(f, { { player = true, ahead = -20, lat = 1.75, v = 20 } }, 2, 1, 20) ~= nil)
check('player: in the lane moved into, 30 m behind', L.playerNear(f, { { player = true, ahead = -30, lat = -1.75, v = 20 } }, 2, 1, 20) ~= nil)
check('player: between the lanes, swinging out', L.playerNear(f, { { player = true, ahead = -25, lat = 0, v = 30 } }, 2, 1, 20) ~= nil)
check('player: closing at 18 m/s from 100 m', L.playerNear(f, { { player = true, ahead = -100, lat = 1.75, v = 38 } }, 2, 1, 20) ~= nil)
check('player: far behind and slower, or well ahead, or not the player', L.playerNear(f, {
  { player = true, ahead = -60, lat = 1.75, v = 18 }, { player = true, ahead = 40, lat = 1.75, v = 20 },
  { ahead = -10, lat = 1.75, v = 20 } }, 2, 1, 20) == nil)
check('player: slow ahead in its own lane, it may move out to pass them', L.playerNear(f,
  { { player = true, ahead = 10, lat = 1.75, v = 10 } }, 2, 1, 20) == nil)
check('player: alongside or just ahead in the lane moved into', L.playerNear(f,
  { { player = true, ahead = 10, lat = -1.75, v = 20 } }, 2, 1, 20) ~= nil and L.playerNear(f,
  { { player = true, ahead = 0, lat = -1.75, v = 20 } }, 2, 1, 20) ~= nil)
check('player: a lane away from both lanes', L.playerNear(f3 or f, { { player = true, ahead = -10, lat = 99, v = 20 } }, 2, 1, 20) == nil)
-- held behind a slower car: the player just following it is no reason, the player gaining or swinging out is
check('player held: following 30 m behind at +0.8 m/s, in the middle of its lane: it goes', L.playerNear(f,
  { { player = true, ahead = -30, lat = 1.75, v = 20.8 } }, 2, 1, 20, true) == nil)
check('player held: gaining at 3 m/s: still no move', L.playerNear(f,
  { { player = true, ahead = -30, lat = 1.75, v = 23 } }, 2, 1, 20, true) ~= nil)
check('player held: off the middle toward the lane it moves into: no move', L.playerNear(f,
  { { player = true, ahead = -20, lat = 1.75 - 0.9, v = 20 } }, 2, 1, 20, true) ~= nil)
check('player held: off the middle the other way: it goes', L.playerNear(f,
  { { player = true, ahead = -20, lat = 1.75 + 0.9, v = 20 } }, 2, 1, 20, true) == nil)
check('player held: in the lane moved into: no move', L.playerNear(f,
  { { player = true, ahead = -30, lat = -1.75, v = 20 } }, 2, 1, 20, true) ~= nil)
-- a reckless one passing: the player right on its tail is no reason (up to 4 m/s of closing), further back or swinging out is
check('player on the tail, reckless: gaining at 3 m/s from 10 m behind: it goes', L.playerNear(f,
  { { player = true, ahead = -10, lat = 1.75, v = 23 } }, 2, 1, 20, true, 'reckless') == nil)
check('player on the tail, a normal driver: still no move', L.playerNear(f,
  { { player = true, ahead = -10, lat = 1.75, v = 23 } }, 2, 1, 20, true, 'normal') ~= nil)
check('player on the tail, reckless: too fast, too far back, swinging out or in the next lane: no move',
  L.playerNear(f, { { player = true, ahead = -10, lat = 1.75, v = 25 } }, 2, 1, 20, true, 'reckless') ~= nil
  and L.playerNear(f, { { player = true, ahead = -32, lat = 1.75, v = 23 } }, 2, 1, 20, true, 'reckless') ~= nil
  and L.playerNear(f, { { player = true, ahead = -10, lat = 0.85, v = 20 } }, 2, 1, 20, true, 'reckless') ~= nil
  and L.playerNear(f, { { player = true, ahead = -10, lat = -1.75, v = 20 } }, 2, 1, 20, true, 'reckless') ~= nil)
-- a reckless one passing from far off: the ETK of 2026-12-28 (129 km/h, a car at 91 km/h 92 m ahead)
local function early(gap, v, my, want) return L.earlyLead(f, { { id = 7, ahead = gap, lat = 1.75, v = v } }, 2, my, want) end
check('early: 92 m behind one 38 km/h slower', early(92, 25.3, 35.8, 41.7) ~= nil)
check('early: not when hardly faster, too far off for its speed, past 130 m, or as fast as it wants', early(92, 34, 35.8, 41.7) == nil
  and early(92, 30, 35.8, 41.7) == nil and early(140, 5, 35.8, 41.7) == nil and early(60, 20, 30, 22) == nil)
check('early: one in the other lane is nobody', L.earlyLead(f, { { ahead = 80, lat = -1.75, v = 10 } }, 2, 30, 41) == nil)
local slow = { id = 7, ahead = 90, lat = 1.75, v = 25 }
check('early free: the other lane empty, or the one there past the slow one, or a good deal faster',
  L.earlyFree(f, { slow }, 1, slow, 90, 35) and L.earlyFree(f, { slow, { ahead = 125, lat = -1.75, v = 20 } }, 1, slow, 90, 35)
  and L.earlyFree(f, { slow, { ahead = 80, lat = -1.75, v = 31 } }, 1, slow, 90, 35))
check('early free: not behind another slow one there', not L.earlyFree(f, { slow, { ahead = 80, lat = -1.75, v = 28 } }, 1, slow, 90, 35))
-- a bend: the car 100 m ahead 3.5 m to the left in the straight frame is in the same lane of a road bending left
local bent, far = L.unbend({ { id = 1, ahead = -20, lat = 1.75 }, { id = 2, ahead = 100, lat = -1.75, v = 9 }, { id = 3, ahead = 170, lat = 0 } },
  { { 20, 0 }, { 60, -1 }, { 140, -6 } })
check('unbend: behind as it was, ahead put in its lane, past the known road left out', #bent == 2 and bent[1].lat == 1.75
  and math.abs(bent[2].lat - 1.75) < 1e-9 and bent[2].v == 9 and bent[2].id == 2 and far == 140, bent[2] and bent[2].lat)
-- turn signals
check('signal side: left for a shift left, none for a small correction', L.signalSide(-3.5) == 'left'
  and L.signalSide(3.5) == 'right' and L.signalSide(0.5) == nil and L.signalSide(-0.9) == nil)
check('signal time: the move (4 s) and a second after; at most 8 s', math.abs(L.signalFor(25) - 5) < 0.01
  and L.signalFor(2) == L.SIGNAL_MAX_S)
check('signal lead: calm longest, reckless shortest', L.signalLead('calm') > L.signalLead('normal') and L.signalLead('normal') > L.signalLead('reckless') and L.signalLead('reckless') > 0)
-- pushed from behind
check('pusher: 12 m behind in its lane keeping up', L.pusher(f, { { id = 5, ahead = -12, lat = 1.75, v = 25 } }, 2, 25) ~= nil)
check('pusher: 1 s gap at 30 m/s counts (28 m)', L.pusher(f, { { ahead = -28, lat = 1.75, v = 30 } }, 2, 30) ~= nil)
check('no pusher: falling back, far, other lane, parked or ahead', L.pusher(f, { { ahead = -12, lat = 1.75, v = 20 },
  { ahead = -40, lat = 1.75, v = 25 }, { ahead = -10, lat = -1.75, v = 25 }, { ahead = -10, lat = 1.75, v = 25, parked = true },
  { ahead = 10, lat = 1.75, v = 25 } }, 2, 25) == nil)
check('push room: none with a car 50 m ahead in its lane, room with it in the other lane', not L.pushRoom(f,
  { { ahead = 50, lat = 1.75, v = 20 } }, 2, 25) and L.pushRoom(f, { { ahead = 50, lat = -1.75, v = 20 } }, 2, 25))
check('push aggression: +0.2, capped', math.abs(L.pushAggr(0.6) - 0.8) < 1e-9 and L.pushAggr(0.8) == L.PUSH_AGGR_MAX)
check('inner lane: lower number in right-hand traffic', L.isInner(2, 1, false) and not L.isInner(1, 2, false) and L.isInner(1, 2, true))
-- each driver's place across a road of three lanes or more
local f4, f5 = L.frame('++++', 5.25, 7), L.frame('+++++', 7, 8.75)
check('place: lane of a pref', L.prefLane(3, 0) == 0 and L.prefLane(3, 0.34) == 1 and L.prefLane(3, 0.7) == 2
  and L.prefLane(3, 1) == 2 and L.prefLane(5, 0.45) == 2)
check('three lanes: calm outer, normal outer or middle, reckless middle or inner', L.keepLane(f3, 'calm', false, false, 0.29) == 3
  and L.keepLane(f3, 'normal', false, false, 0.2) == 3 and L.keepLane(f3, 'normal', false, false, 0.5) == 2
  and L.keepLane(f3, 'reckless', false, false, 0.5) == 2 and L.keepLane(f3, 'reckless', false, false, 0.75) == 1)
check('two lanes: everyone right whatever the place', L.keepLane(f, 'reckless', false, false, 0.8) == 2)
check('four lanes: normal second, reckless third, keep-left inner', L.keepLane(f4, 'normal', false, false, 0.4) == 3
  and L.keepLane(f4, 'reckless', false, false, 0.6) == 2 and L.keepLane(f4, 'reckless', false, true, 1) == 1)
check('five lanes, left-hand traffic: mirrored', L.keepLane(f5, 'normal', true, false, 0.45) == 3
  and L.keepLane(f5, 'calm', true, false, 0.1) == 1)
local S = require('beamngEarth/trafficstyles/styles')
local count5 = { 0, 0, 0, 0, 0 }
for i = 0, 999 do count5[1 + L.spawnLane(5, sh, (i + 0.5) / 1000, 0.3, S.LANE_PREF)] = count5[1 + L.spawnLane(5, sh, (i + 0.5) / 1000, 0.3, S.LANE_PREF)] + 1 end
check('spawn on five lanes: most in the outer two, fewer in, the inner one least', count5[1] + count5[2] > 500
  and count5[5] < count5[2] and count5[3] > 0 and count5[4] > 0, table.concat(count5, ','))

check('spawn lane: one lane, none', L.spawnLane(1, sh, 0.5) == nil)
local function same(a, b) if #a ~= #b then return false end for i = 1, #a do if a[i] ~= b[i] then return false end end return true end
check('spawn order: its own lane first, then the nearest', same(L.spawnOrder(0, 2), { 0, 1 }) and same(L.spawnOrder(1, 3), { 1, 0, 2 })
  and same(L.spawnOrder(2, 3), { 2, 1, 0 }))
check('spawn x: outer of two, along the road, right-hand traffic: right of the road\'s way', math.abs(L.spawnXnorm(2, 0, 1, false) - 0.5) < 1e-9)
check('spawn x: against the road\'s node order: mirrored', math.abs(L.spawnXnorm(2, 0, -1, false) + 0.5) < 1e-9)
check('spawn x: left-hand traffic: the outer lane on the left', math.abs(L.spawnXnorm(2, 0, 1, true) + 0.5) < 1e-9)
check('spawn x: inner of three', math.abs(L.spawnXnorm(3, 2, 1, false) + 2 / 3) < 1e-9 and math.abs(L.spawnXnorm(3, 1, 1, false)) < 1e-9)

-- after a move: settled, back, or straddling; the wait after moves with no effect; when to look
check('settled in the lane moved to: within a quarter lane of its centre', L.settled(L.frame('++', 1.0, 3.5), 1, 2) == 'to')
local w1, n1 = L.settled(L.frame('++', 0.4, 3.5), 1, 2)
check('straddling the line: between, the nearer lane', w1 == 'between' and n1 == 2, tostring(w1) .. ' ' .. tostring(n1))
check('back in its old lane', L.settled(L.frame('++', -1.6, 3.5), 1, 2) == 'from')
check('no effect: the wait doubles, then a long rest', L.noEffectWait(1) == 10 and L.noEffectWait(2) == 20
  and L.noEffectWait(3) == 240)
check('look after the move\'s own length at its speed, 4 s at least', L.checkAfter(30) == 4 and math.abs(L.checkAfter(10) - 6) < 1e-9)

check('not slow: up to 1.25 of the limit counts as dawdling', L.NOT_SLOW_SHARE == 1.25)

-- an aborted pass: back in ahead once past the queue's last car; behind the last one when past the first only
check('abort: 9 m ahead of the last car, back in ahead, no braking', L.abortCap(-27, 15, -9, 16) == nil)
check('abort: past the first car, level with the last: behind the last one', L.abortCap(-12, 15, 3, 16) == 13)
check('abort: still level with the first car: behind it', L.abortCap(2, 15, 25, 16) == 12)
-- lanes a graph edge leaves out, guessed from its width
check('guessed lanes: two-way 7 m, one each way; 4.5 m, none; 13 m, two each way', L.guessLanes(false, 3.5) == '-+'
  and L.guessLanes(false, 2.25) == nil and L.guessLanes(false, 6.5) == '--++')
check('guessed lanes, traffic on the left: its own lanes on the left', L.guessLanes(false, 3.5, true) == '+-'
  and L.guessLanes(false, 6.5, true) == '++--' and L.guessLanes(true, 3.5, true) == '++')
check('traffic on the left: the pass lane is the one on its right', L.passLane(L.frame('+-', -1.75, 3.5), true) == 2
  and L.passLane(L.frame('-+', 1.75, 3.5), false) == 1)
check('traffic on the left: calm keeps to the left lane, reckless passes on the right',
  L.keepLane(L.frame('++', -1.75, 3.5), 'calm', true) == 1 and L.isInner(1, 2, true))
check('guessed lanes: one-way 7 m, two; 3 m, one', L.guessLanes(true, 3.5) == '++' and L.guessLanes(true, 1.5) == '+')
-- a parked car: not a lead in its own lane, but a car standing on the oncoming lane
local gp = L.frame('-+', 1.75, 3.5)
check('parked at the edge ahead: no lead in its own lane', L.leadIn(gp, { { ahead = 20, lat = 3.0, v = 0, parked = true } }, 2, 45) == nil)
check('parked on the oncoming lane close ahead: the pass aborted', L.mustAbort(gp, { { ahead = 30, lat = -2.8, v = 0, parked = true } }, 1, 15) == true)

check('reckless want: 1.5 of the limit, the limit + 8 m/s at least (a 70 road: ~105 km/h)', math.abs(L.recklessWant(19.4) - 29.1) < 1e-9
  and math.abs(L.recklessWant(30) - 45) < 1e-9)

check('pass cap: the car passed + 12 m/s, 1.3 of the limit at most, never under its own', L.passCap(26, 12.5, 25) == 26
  and math.abs(L.passCap(20, 12.5, 25) - 24.5) < 1e-9 and math.abs(L.passCap(20, 25, 25) - 32.5) < 1e-9)
check('back in over 4 s of driving, 60 m at least', L.returnDist(10) == 60 and L.returnDist(25) == 100)

local gb = L.frame('-+', 1.75, 3.5)
check('pass lane busy: one going our way alongside on the oncoming lane', L.passLaneBusy(gb, { { id = 1, ahead = -1, lat = -1.75, v = 22 } }, 1, 15) ~= nil)
check('pass lane busy: one 70 m behind closing at 10 m/s too (40 + 4 s of closing)', L.passLaneBusy(gb, { { ahead = -70, lat = -1.75, v = 25 } }, 1, 15) ~= nil)
check('pass lane not busy: an oncoming car, or one in my own lane, or far behind', L.passLaneBusy(gb, { { ahead = 30, lat = -1.75, v = -20 },
  { ahead = -5, lat = 1.75, v = 20 }, { ahead = -120, lat = -1.75, v = 16 } }, 1, 15) == nil)

local ow, aw = L.passPower(136, 1731, 11)
check('pass power: a 136 hp 1.7 t car, margin ~6.5 m/s, speeding up ~2.2 m/s2', math.abs(ow - 136 / 1.731 / 12) < 1e-6 and math.abs(aw - 136 / 1.731 / 35) < 1e-6)
local op, ap = L.passPower(490, 2437, 11)
check('pass power: a strong car keeps its style margin, speeding up at most 3.5', op == 11 and ap == 3.5)
check('pass power: no figures, the style margin, no speeding-up term', L.passPower(nil, nil, 8) == 8)
check('a weak car: a pass of one 28 m ahead at 87 km/h too long', L.passPlan(28, 24.2, 5, 25, ow, nil, aw) == nil
  and L.passPlan(28, 24.2, 5, 25, 11) ~= nil)
check('abort back-off: 10, 20, 40 s, 120 at most', L.abortBackoff(1) == 10 and L.abortBackoff(3) == 40 and L.abortBackoff(9) == 120)

check('spot taken: a car 10 m off in the lane; one 40 m behind at 25 m/s driving to it (1.6 s)', L.spotTaken(10, 0, 3.5, 0)
  and L.spotTaken(-40, 0.5, 3.5, 25))
check('spot free: one 40 m behind standing or driving away, one ahead driving on, one in the other lane', not L.spotTaken(-40, 0, 3.5, 0)
  and not L.spotTaken(-40, 0, 3.5, -10) and not L.spotTaken(40, 0, 3.5, 25) and not L.spotTaken(5, 3.5, 3.5, 0))

-- a queue ahead: the whole of it passed
local q1 = { id = 11, ahead = 20, lat = 1.75, v = 16 }
local q = { q1, { id = 12, ahead = 42, lat = 1.6, v = 16 }, { id = 13, ahead = 120, lat = 1.75, v = 16 },
  { id = 14, ahead = 30, lat = -1.75, v = -20 } }
local last, lastAhead, n = L.platoon(g, q, 2, q1)
check('platoon: the car 22 m on joins, the one 78 m on and the oncoming one do not', last.id == 12 and lastAhead == 42 and n == 2,
  tostring(last.id) .. ' ' .. tostring(n))
local solo = L.platoon(g, { q1, { id = 15, ahead = 70, lat = 1.75, v = 16 } }, 2, q1)
check('platoon: one car alone', solo.id == 11)
check('a two-car queue still fits a pass', L.passPlan(lastAhead, 16, 5, 19) ~= nil)

-- steady enough for a lane move: speeding up by 2 at most, slowing by 3.5 at most
check('steady: braking behind a slower car still counts', L.steady(27, 30) == true and L.steady(26, 30) == false)
check('steady: speeding up (a launch) does not', L.steady(33, 30) == false and L.steady(32, 30) == true)
-- the outer lane to pass on: nobody slower there than the one ahead
do
  local fo = L.frame('++', -1.75, 3.5)
  check('outer free: empty', L.outerFree(fo, {}, 2, { v = 15 }) == true)
  check('outer free: a slower one there, no', L.outerFree(fo, { { ahead = 80, lat = 1.75, v = 14 } }, 2, { v = 15 }) == false)
  check('outer free: a faster one there, yes', L.outerFree(fo, { { ahead = 80, lat = 1.75, v = 25 } }, 2, { v = 15 }) == true)
  check('outer free: past OUTER_LOOK_M, not counted', L.outerFree(fo, { { ahead = 130, lat = 1.75, v = 5 } }, 2, { v = 15 }) == true)
end
check('pass back room: reckless cuts in closer', L.passBack('reckless') == 12 and L.passBack('normal') == L.PASS_CLEAR_BACK_M)

-- a stopped car ahead (not a queue), and crawling round it
local fs = L.frame('++', -1.75, 3.5)
local stopped = { id = 7, ahead = 20, lat = -1.75, v = 0.5, len = 4.5 }
check('stopped: a car standing alone ahead', L.stoppedAhead(fs, { stopped }, 1, stopped) == true)
check('stopped: not one still rolling (WRECK_MS)', L.stoppedAhead(fs, { { ahead = 20, lat = -1.75, v = 4 } }, 1, { ahead = 20, lat = -1.75, v = 4 }) == false)
local queue = { stopped, { id = 8, ahead = 33, lat = -1.7, v = 0 } }
check('stopped: the tail of a queue is not (one 8.5 m in front of it)', L.stoppedAhead(fs, queue, 1, stopped) == false)
check('stopped: one far in front of it does not make a queue', L.stoppedAhead(fs, { stopped, { ahead = 60, lat = -1.75, v = 0 } }, 1, stopped) == true)
check('stopped: one in the other lane does not either', L.stoppedAhead(fs, { stopped, { ahead = 28, lat = 1.75, v = 0 } }, 1, stopped) == true)
check('stopped: parked cars do not', L.stoppedAhead(fs, { stopped, { ahead = 28, lat = -1.75, v = 0, parked = true } }, 1, stopped) == true)
check('stopped: no lead, no', L.stoppedAhead(fs, {}, 1, nil) == false)
local away = { { ahead = 25, lat = 1.75, v = 9 } }
check('crawl: one pulling away 25 m up the next lane blocks a normal move', L.laneClear(fs, away, 2, 2, 20, 50) == false)
check('crawl: ... but not a crawl round a stopped car (CRAWL_AHEAD_M)', L.laneClear(fs, away, 2, 2, 20, 50, true) == true)
check('crawl: one 10 m up is still in the way', L.laneClear(fs, { { ahead = 10, lat = 1.75, v = 9 } }, 2, 2, 20, 50, true) == false)
check('crawl: one standing up there still blocks', L.laneClear(fs, { { ahead = 25, lat = 1.75, v = 3 } }, 2, 2, 20, 50, true) == false)

-- a car yields to the player flashing only when he is behind in its own lane and that lane is not the outer one
do
  local g = L.frame('++', -1.75, 3.5)          -- the car in the left lane (1)
  local pl = function(lat, ahead, v) return { { player = true, lat = lat, ahead = ahead or -30, v = v or 30 } } end
  local function ahead(d, v2, lat) return { { ahead = d, lat = lat or 1.75, v = v2 } } end
  check('yield: not in right behind one much slower (122 behind 52 km/h, 60 m on)', not L.roomAhead(g, ahead(60, 14.4), 2, 33.9))
  check('... with room for it, or one as fast, or one in the other lane: yes', L.roomAhead(g, ahead(200, 14.4), 2, 33.9)
    and L.roomAhead(g, ahead(30, 34), 2, 33.9) and L.roomAhead(g, ahead(60, 14.4, -1.75), 2, 33.9))
  check('yield cue: player behind in the left lane', L.playerBehindIn(g, pl(-1.75), 1, 90, false) ~= nil)
  check('yield cue: player in the right lane, no', L.playerBehindIn(g, pl(1.75), 1, 90, false) == nil)
  check('yield cue: player 1 m over the line into the right lane, no', L.playerBehindIn(g, pl(1.0), 1, 90, false) == nil)
  check('yield cue: player off centre in the left lane, yes', L.playerBehindIn(g, pl(-0.3), 1, 90, false) ~= nil)
  check('yield cue: the car in the right lane (the outer one), never', L.playerBehindIn(g, pl(1.75), 2, 90, false) == nil)
  check('yield cue: too far back, no', L.playerBehindIn(g, pl(-1.75, -120), 1, 90, false) == nil)
  check('yield cue: player standing, no', L.playerBehindIn(g, pl(-1.75, -30, 0), 1, 90, false) == nil)
  check('yield cue: left-hand traffic, the right lane is the inner one', L.playerBehindIn(g, pl(1.75), 2, 90, true) ~= nil
    and L.playerBehindIn(g, pl(-1.75), 1, 90, true) == nil)
end

-- the turn or exit ahead on its route, and no weaving
do
  local f = L.frame('+++', 0, 5.4)                                  -- (three lanes of 3.6 m, in the middle one)
  check('turn: as told, less the way driven since', (function() local s, d = L.turnNow({ side = 1, dist = 400, at = 10 }, 12, 30) return s == 1 and d == 340 end)())
  check('turn: none, the route known free', (function() local s, d = L.turnNow({ side = 0, look = 300, at = 10 }, 11, 30) return s == 0 and d == 270 end)())
  check('turn: an old word counts for nothing', L.turnNow({ side = 1, dist = 400, at = 10 }, 15, 30) == nil and L.turnNow(nil, 1, 1) == nil)
  check('turn lane: a right exit, the lane to the right', L.turnStep(f, 1, 300, 30) == 3 and L.turnStep(f, -1, 300, 30) == 1)
  check('turn lane: not yet, too late, none', L.turnStep(f, 1, 500, 30) == nil and L.turnStep(f, 1, 90, 30) == nil and L.turnStep(f, 0, 300, 30) == nil)
  check('turn lane: there already', L.turnStep(L.frame('+++', 3.6, 5.4), 1, 300, 30) == nil)
  check('turn: no move away from it', L.turnBars(2, 1, 1, 500, 30) and not L.turnBars(2, 3, 1, 500, 30) and not L.turnBars(2, 1, 1, 900, 30)
    and not L.turnBars(2, 1, 0, 100, 30) and not L.turnBars(2, 1, nil, nil, 30))
  local slow = { { id = 1, ahead = 150, lat = 3.6, v = 22 } }
  check('back in: not behind a slower one it would soon catch up with', L.catchUp(f, slow, 3, 36) ~= nil)
  check('back in: that one hardly slower, or in another lane', L.catchUp(f, slow, 3, 23) == nil and L.catchUp(f, slow, 2, 36) == nil)
  check('no move straight back', L.justLeft({ from = 1, at = 10 }, 1, 15, 'normal') and not L.justLeft({ from = 1, at = 10 }, 1, 21, 'normal')
    and not L.justLeft({ from = 1, at = 10 }, 3, 15, 'normal') and not L.justLeft(nil, 1, 15, 'normal'))
  check('go: lane free / one alongside / one just behind (a reckless one cuts in)', L.goAhead(f, {}, 3, 30, 'normal')
    and not L.goAhead(f, { { ahead = 2, lat = 3.6, v = 30 } }, 3, 30, 'reckless')
    and not L.goAhead(f, { { ahead = -16, lat = 3.6, v = 28 } }, 3, 30, 'normal') and L.goAhead(f, { { ahead = -16, lat = 3.6, v = 28 } }, 3, 30, 'reckless'))
end

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
