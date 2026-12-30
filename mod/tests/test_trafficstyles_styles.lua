-- luajit mod/tests/test_trafficstyles_styles.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_styles.lua (from the project folder)
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local S = require('beamngEarth/trafficstyles/styles')

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end
local function near(a, b, eps) return a and b and math.abs(a - b) <= (eps or 1e-6) end
local function seq(list)
  local i = 0
  return function() i = i + 1 return list[(i - 1) % #list + 1] end
end
local kmh = function(x) return x / 3.6 end

-- settings
local st = S.merge(nil)
check('defaults: shares', st.shares.calm == 30 and st.shares.normal == 55 and st.shares.reckless == 15)
local st2 = S.merge({ shares = { calm = 150, normal = 'x' }, labels = true, normal = { overRoad = { 20, 5 } }, junk = 1,
  reckless = { aggression = { 0.8, 1 } } })
check('merge: clamps, keeps types', st2.shares.calm == 100 and st2.shares.normal == 55 and st2.labels == true and st2.junk == nil)
check('merge: saved ranges are not taken (the mod\'s own)', st2.normal.overRoad[1] == 4 and st2.reckless.aggression[1] == 0.55)
check('merge: defaults untouched', S.DEFAULTS.shares.calm == 30 and S.DEFAULTS.normal.overRoad[1] == 4)
local st3 = S.merge({ on = false, cameras = false, labels = true })
check('merge: a switch saved off stays off', st3.on == false and st3.cameras == false and st3.labels == true and st3.log == false)

-- picking a style
local sh = { calm = 30, normal = 55, reckless = 15 }
check('pick: calm', S.pick(sh, 0.0) == 'calm' and S.pick(sh, 0.299) == 'calm')
check('pick: normal', S.pick(sh, 0.30) == 'normal' and S.pick(sh, 0.849) == 'normal')
check('pick: reckless', S.pick(sh, 0.851) == 'reckless' and S.pick(sh, 0.9999) == 'reckless')
check('pick: any scale', S.pick({ calm = 1, normal = 1, reckless = 2 }, 0.6) == 'reckless')
check('pick: all zero -> normal', S.pick({ calm = 0, normal = 0, reckless = 0 }, 0.5) == 'normal')
check('pick: only reckless', S.pick({ calm = 0, normal = 0, reckless = 5 }, 0.01) == 'reckless')
local counts = { calm = 0, normal = 0, reckless = 0 }
math.randomseed(7)
for _ = 1, 20000 do local d = S.driver(st, math.random) counts[d.style] = counts[d.style] + 1 end
check('driver: shares hold', math.abs(counts.calm / 20000 - 0.30) < 0.02 and math.abs(counts.reckless / 20000 - 0.15) < 0.02,
  counts.calm .. ' ' .. counts.normal .. ' ' .. counts.reckless)

-- drivers and caps
local calm = S.driver(st, seq({ 0.1, 0.5, 0.5 }))         -- style, aggression, under
check('calm driver', calm.style == 'calm' and near(calm.aggression, 0.29) and near(calm.under, 0.03))
check('calm cap: 3 % under 60', near(S.cap(calm, kmh(60)), kmh(60) * 0.97))
local exact = { style = 'calm', under = 0 }
check('calm cap: exactly the limit', near(S.cap(exact, kmh(90)), kmh(90)))
local normal = S.driver(st, seq({ 0.5, 0.0, 1.0, 0.0 }))   -- style, aggression, overRoad (max), overTown (min)
check('normal driver', normal.style == 'normal' and near(normal.overRoad, kmh(19)) and near(normal.overTown, kmh(3)))
check('normal cap: +19 on a 90 road', near(S.cap(normal, kmh(90)), kmh(109)))
check('normal cap: +3 on a 50 street', near(S.cap(normal, kmh(50)), kmh(53)))
check('normal cap: never past +19', S.cap({ style = 'normal', overRoad = kmh(19), overTown = kmh(12) }, kmh(60)) * 3.6 < 79.01)
local reck = S.driver(st, seq({ 0.9, 0.5 }))
check('reckless driver: no cap, aggression 0.55-0.72', reck.style == 'reckless' and S.cap(reck, kmh(60)) == nil
  and near(reck.aggression, 0.635))
local a1, a2 = S.aheadM(20), S.aheadM(66)
check('put back ahead: 180-300 m for a player no faster than the traffic; 7-11 s of closing at 236 km/h',
  a1[1] == 180 and a1[2] == 300 and a2[1] == 287 and a2[2] == 451, a2[1] .. ' ' .. a2[2])
check('earth tuning: halo on, respawns farther than Earth\'s own', S.EARTH_TUNING.HALO_M > 0 and S.EARTH_TUNING.FAST_HALO_M > 0
  and S.EARTH_TUNING.RESPAWN_M[1] > 60 and S.EARTH_TUNING.AHEAD_M[1] > 100 and S.EARTH_TUNING.ONCOMING_M[2] > 170
  and S.DEFAULTS.earthTuning == true)
check('cap: no limit known', S.cap(calm, nil) == nil and S.cap(calm, 0) == nil and S.cap(calm, math.huge) == nil)

-- weather
check('weather: dry', S.weatherFactor(0, 0) == 1 and S.weatherFactor(nil, nil) == 1)
check('weather: rain', near(S.weatherFactor(1, 0), 0.85))
check('weather: snow, floor', near(S.weatherFactor(0, 1), 0.70) and S.weatherFactor(1, 1) >= 0.6)
check('weather: on the cap', near(S.cap(exact, kmh(100), 0.85), kmh(85)))

-- slowing for a lower limit ahead
local here, ahead = kmh(90), kmh(50)
check('brake: no lower one ahead', S.brakeCap('calm', here, nil, 100) == here and S.brakeCap('calm', here, kmh(110), 50) == here)
check('brake: far ahead, full speed', S.brakeCap('calm', here, ahead, 500) == here)
local atSign = S.brakeCap('calm', here, ahead, 10)
check('brake: calm is down to it at the sign', near(atSign, ahead), atSign * 3.6)
check('brake: at 100 m a normal driver has not started yet, a calm one has',
  S.brakeCap('normal', here, ahead, 100) == here and S.brakeCap('calm', here, ahead, 100) < here)
local n60 = S.brakeCap('normal', here, ahead, 60)
check('brake: normal brakes later than calm', n60 > S.brakeCap('calm', here, ahead, 60) and n60 < here)
local prevCap, mono = here, true
for d = 300, 0, -10 do
  local c = S.brakeCap('calm', here, ahead, d)
  if c > prevCap + 1e-9 then mono = false end
  prevCap = c
end
check('brake: falls as the sign nears', mono)
check('look: at least 60 m on', S.lookDist(0) >= 60 and S.lookDist(40) > S.lookDist(20) and S.lookDist(200) <= 600)

-- the style by the car
local covet = { Power = 89, Weight = 1051, ['0-100 km/h'] = 12.4 }
local hotCar = { Power = 450, Weight = 1400, ['0-100 km/h'] = 4.1 }
local vanCar = { Power = 150, Weight = 3300, ['0-100 km/h'] = 14 }
check('car score: an economy car is not hot', S.carScore(covet) == 0)
check('car score: a sports car is', S.carScore(hotCar) == 1)
check('car score: by 0-100 alone', S.carScore({ ['0-100 km/h'] = 7.5 }) == 0.5)
check('car score: heavy', select(2, S.carScore(vanCar)) == 1 and select(2, S.carScore(covet)) == 0)
check('car score: nothing known', S.carScore({}) == nil and S.carScore(nil) == nil)
local function share(car, style, n)
  local c, stc = 0, S.merge(nil)
  math.randomseed(11)
  for _ = 1, n do if S.driver(stc, math.random, car).style == style then c = c + 1 end end
  return c / n
end
local hotR, covR, vanC = share(hotCar, 'reckless', 6000), share(covet, 'reckless', 6000), share(vanCar, 'calm', 6000)
check('a hot car: mostly reckless', hotR > 0.55 and hotR < 0.7, hotR)
check('an economy car: rarely reckless', covR < 0.05, covR)
check('a heavy van: mostly calm', vanC > 0.45, vanC)
check('nothing known about the car: the plain shares', math.abs(share(nil, 'reckless', 6000) - 0.15) < 0.02)
local stOff = S.merge({ matchCars = false })
math.randomseed(11)
local off = 0
for _ = 1, 6000 do if S.driver(stOff, math.random, hotCar).style == 'reckless' then off = off + 1 end end
check('matching off: the plain shares even for a hot car', math.abs(off / 6000 - 0.15) < 0.02, off / 6000)

-- seen by the camera
local cam, fwd = { x = 0, y = 0, z = 2 }, { x = 0, y = 1, z = 0 }
check('seen: ahead, near', S.seen(cam, fwd, { x = 5, y = 100, z = 0 }) == true)
check('seen: behind, far', S.seen(cam, fwd, { x = 0, y = -150, z = 0 }) == false)
check('seen: right beside the camera (90 degrees), near', S.seen(cam, fwd, { x = 3, y = 0, z = 0 }) == true)
check('seen: behind but near (the mirror)', S.seen(cam, fwd, { x = 0, y = -50, z = 0 }) == true)
check('seen: beside the player\'s car, the camera far off', S.seen(cam, fwd, { x = 0, y = -200, z = 0 }, nil, 3) == true)
check('seen: off to the side (80 deg), far', S.seen(cam, fwd, { x = 120, y = 21, z = 0 }) == false)
check('seen: too far', S.seen(cam, fwd, { x = 0, y = 400, z = 0 }) == false)
check('seen: behind a building', S.seen(cam, fwd, { x = 0, y = 200, z = 0 }, 80) == false)
check('seen: near, always (a ray grazing the road)', S.seen(cam, fwd, { x = 0, y = 40, z = 0 }, 5) == true)
-- slowing at the ground's edge
check('edge cap: far from the edge, none', S.edgeCap(200, 1, 25) == nil)
check('edge cap: heading along the edge or in, none', S.edgeCap(50, 0.1, 25) == nil and S.edgeCap(50, -1, 25) == nil)
check('edge cap: at the slow-down start just under the player', math.abs(S.edgeCap(90, 1, 25) - 21) < 1e-9)
check('edge cap: near the edge, no road limit known: a crawl', S.edgeCap(25, 1, 25) == 2 and S.edgeCap(60, 1, 25) < 21
  and S.edgeCap(60, 1, 25) > 2)
check('edge cap: never under 60 % of the limit (no rolling road block)', math.abs(S.edgeCap(25, 1, 15, 100, 100 / 3.6) - 60 / 3.6) < 1e-9)
check('edge cap: a car far from the player: none (let it go at the edge)', S.edgeCap(25, 1, 15, 200, 100 / 3.6) == nil)
local ox, oy = S.outOf({ 0, 0, 1000, 1000 }, 950, 500)
check('out of: the nearest side', ox == 1 and oy == 0)
check('seen: the ray hit only near the car itself', S.seen(cam, fwd, { x = 0, y = 200, z = 0 }, 197) == true)

-- holding a seen car's respawn back
local box = { 0, 0, 1023, 1023 }
check('edge: inside / outside', S.edgeDist(box, 500, 1000) == 23 and S.edgeDist(box, 500, 1030) == -7)
check('hold: seen, well inside the ground: held however long', S.holdPop(true, 100, 60) == true)
check('hold: seen, at the ground\'s edge: let go', S.holdPop(true, 10, 0) == false)
check('hold: no ground known: 8 s', S.holdPop(true, nil, 7) == true and S.holdPop(true, nil, 9) == false)
check('hold: not seen: never', S.holdPop(false, 100, 0) == false)

-- the launch speed
check('launch: reckless 15 % over the limit', near(S.launchSpeed(reck, kmh(60)), kmh(69))
  and near(S.launchSpeed(reck, kmh(100)), kmh(115)))
check('launch: reckless at most 162 km/h', near(S.launchSpeed(reck, kmh(150)), 45))
check('launch: reckless on a fast road, the player going its way at 150: his speed', near(S.launchSpeed(reck, kmh(90), nil, kmh(150)), kmh(150))
  and near(S.launchSpeed(reck, kmh(90), nil, kmh(300)), 45) and near(S.launchSpeed(reck, kmh(90), nil, kmh(60)), kmh(103.5)))
check('... in town not', near(S.launchSpeed(reck, kmh(60), nil, kmh(150)), kmh(69)))
check('... the others neither', near(S.launchSpeed(normal, kmh(90), kmh(95), kmh(150)), kmh(95)))
check('slip road: a fast one-way road only', S.slipRoad({ oneWay = true, speedLimit = kmh(90) }) and not S.slipRoad({ oneWay = true, speedLimit = kmh(60) })
  and not S.slipRoad({ speedLimit = kmh(90) }) and not S.slipRoad(nil))
check('seen: farther out for a car about to go', not S.seen({ x = 0, y = 0 }, { x = 1, y = 0 }, { x = 500, y = 0 })
  and S.seen({ x = 0, y = 0 }, { x = 1, y = 0 }, { x = 500, y = 0 }, nil, nil, S.POP.KEEP_M))
check('launch: the others at most 10 % over the limit', near(S.launchSpeed(normal, kmh(90), kmh(109)), kmh(99)) and near(S.launchSpeed(normal, kmh(90), kmh(95)), kmh(95))
  and near(S.launchSpeed(calm, kmh(60), kmh(58)), kmh(58)))
check('sign number: km/h, mph to 5', S.signNumber(kmh(90)) == 90 and S.signNumber(65 / 2.23694, true) == 65
  and S.signNumber(nil) == nil and S.signNumber(math.huge) == nil)
check('camera line', S.cameraLine(347) == 'CAM 350 m' and S.cameraLine(1234) == 'CAM 1.2 km' and S.cameraLine(nil) == nil)
check('earth tuning: launch at the road speed', S.EARTH_TUNING.LAUNCH_SHARE == 1.0)
check('launch: no limit, none', S.launchSpeed(reck, nil) == nil)
check('launch: at most 80 m/s', S.launchSpeed(normal, 90) == 80)
check('sporty names', S.sportyName('bastion_sport') and S.sportyName('etkc_kc6') and not S.sportyName('etk800_eu_base_sedan')
  and not S.sportyName('bastion_taxi'))

-- label
check('label', S.label(normal, kmh(72), kmh(60), kmh(70.4)) == 'normal  72 / 60  (70 km/h)')
check('label: reckless', S.label(reck, nil, kmh(60), nil) == 'reckless  -- / 60  (-- km/h)')

-- some reckless drivers keep left all the way
math.randomseed(7)
local nLeft = 0
for _ = 1, 1000 do
  local d = S.driver({ shares = { calm = 0, normal = 0, reckless = 1 }, reckless = { aggression = { 0.65, 0.85 } }, matchCars = false },
    math.random)
  if d.keepLeft then nLeft = nLeft + 1 end
end
check('about 30 % of the reckless keep left', nLeft > 200 and nLeft < 400, nLeft)
check('label says so', S.label({ style = 'reckless', keepLeft = true }, nil, 25, nil):find('reckless %(left%)') ~= nil)
-- a car put back with one closing fast behind: away at once
check('flee: 26 m behind closing at 23 m/s', S.fleeFrom(26, 23.5, 0))
check('flee: not one far behind, or slower, or barely closing', not S.fleeFrom(200, 25, 0) and not S.fleeFrom(10, 5, 10)
  and not S.fleeFrom(10, 12, 10))
check('flee: within the closing window only', S.fleeFrom(14, 4, 0) and not S.fleeFrom(40, 5, 0))
check('flee: not from a teleported car (its jump as its speed)', not S.fleeFrom(30, 41000, 0) and S.fleeFrom(30, 50, 0))
check('flee target: the one behind, at most 36 m/s, not under its own', S.fleeTarget(30, 50, 300, 1500) == 36
  and S.fleeTarget(30, 25, 300, 1500) == 30)
check('flee target: a weak van (197 hp, 2.4 t) its own start speed only', S.fleeTarget(30, 50, 197, 2396) == 30)
check('flee target: power unknown, as before', S.fleeTarget(30, 50, nil, nil) == 36)

-- the stock AI's patience: sent with the speed commands, a turn round only after 10 s blocked
check('patience: trafficWaitTime 5', S.TRAFFIC_WAIT_S == 5 and S.WAIT_CMD:find('ai.setParameters({trafficWaitTime = 5})', 1, true) ~= nil)

-- the speed sign drawn as the country's own
check('sign: US board', S.signStyle('US') == 'us' and S.signStyle('us') == 'us')
check('sign: Canada', S.signStyle('CA') == 'ca')
check('sign: Japan', S.signStyle('JP') == 'jp')
check('sign: Sweden yellow', S.signStyle('SE') == 'yellow' and S.signStyle('FI') == 'yellow')
check('sign: Vienna elsewhere', S.signStyle('DE') == 'vienna' and S.signStyle('RU') == 'vienna' and S.signStyle(nil) == 'vienna')

check('push cap: 20 m behind a car at 14 m/s -> 16; 10 m behind one standing -> 0; 100 m -> 36',
  S.pushCap(20, 14) == 16 and S.pushCap(10, 0) == 0 and S.pushCap(100, 14) == 36)

check('soft launch: a 20 degree bend none, 55 degrees halfway, 90 and over 30 km/h (bends only; no junction speed)',
  S.softLaunch(20) == nil and math.abs(S.softLaunch(55) - 11.65) < 1e-9 and S.softLaunch(90) == 8.3
  and S.softLaunch(170) == 8.3 and S.softLaunch(0) == nil and S.softLaunch(nil) == nil and S.LAUNCH_SOFT_JUNCTION_MS == nil)

-- a driver in a car-following model's terms (S.model, the API for hwTraffic)
do
  local calm = S.model({ style = 'calm', under = 0.05 })
  check('model: calm 5 % under, longer gap, courteous, keeps right',
    math.abs(calm.v0f - 0.95) < 1e-9 and calm.T > 1 and calm.politeness == 0.5 and calm.keepRight > 0.2)
  local normal = S.model({ style = 'normal', overRoad = 10 / 3.6 })
  check('model: normal 10 km/h over -> 1.10 of the limit', math.abs(normal.v0f - 1.1) < 1e-9 and normal.T == 1)
  local r0 = S.model({ style = 'reckless', aggression = 0.55 })
  local r1 = S.model({ style = 'reckless', aggression = 0.72 })
  local rl = S.model({ style = 'reckless', aggression = 0.9, keepLeft = true })
  check('model: reckless 1.15-1.30 by aggression (clamped), short gap, selfish',
    math.abs(r0.v0f - 1.15) < 1e-9 and math.abs(r1.v0f - 1.30) < 1e-9 and math.abs(rl.v0f - 1.30) < 1e-9
    and r0.T < 1 and r0.politeness < 0.1)
  check('model: reckless keep-left pulls inward, others not', rl.keepRight < 0 and r0.keepRight == 0)
  check('model: the speed on an open road', math.abs(r0.openV * 3.6 - 165) < 0.01 and math.abs(r1.openV * 3.6 - 210) < 0.01
    and S.model({ style = 'normal', open = 40 }).openV == 40 and math.abs(S.model({ style = 'calm' }).openV * 3.6 - 117.5) < 0.01)
  check('model: no driver, unknown style -> nil', S.model(nil) == nil and S.model({ style = 'x' }) == nil)
  local seq, i = { 0.1, 0.5, 0.2, 0.9, 0.3 }, 0
  local function rnd() i = i + 1 return seq[(i - 1) % #seq + 1] end
  local all = {}
  for _ = 1, 30 do local d = S.driver(S.merge({}), rnd, nil) all[#all + 1] = S.model(d) ~= nil end
  local okAll = true for _, v in ipairs(all) do okAll = okAll and v end
  check('model: every driver S.driver makes has one', okAll)
end

-- robot delivery vans off fast roads (S.offFastRoads / S.swapFor)
do
  check('robot van: Careful-Bot matched', S.offFastRoads('robotvan_carefulbot'))
  check('robot van: any robotvan', S.offFastRoads('Robotvan_Stock'))
  check('robot van: a car is not', not S.offFastRoads('covet_base'))
  check('robot van: no config', not S.offFastRoads(nil))
  local k = S.swapFor({ 'robotvan_stock', 'pessima_sport_parked', 'etk800_xc' }, function() return 0.99 end, 'covet_base')
  check('robot van: swapped for a moving traffic car', k == 'etk800_xc', k)
  check('robot van: nothing else in the traffic: the fallback', S.swapFor({ 'robotvan_bamboo' }, math.random, 'covet_base') == 'covet_base')
  check('robot van: no fallback, no swap', S.swapFor({}, math.random, nil) == nil)
  check('robot van: on by default', S.DEFAULTS.noRobotVans == true)
end

-- the country's way of driving (S.COUNTRY)
do
  local function runOf(cc, n, stX)
    local c, sum, k = { calm = 0, normal = 0, reckless = 0 }, 0, 0
    for _ = 1, n do
      local d = S.driver(stX, math.random, nil, cc)
      c[d.style] = c[d.style] + 1
      if d.style == 'normal' then sum, k = sum + d.overRoad * 3.6, k + 1 end
    end
    return c, sum / math.max(1, k)
  end
  local stC = S.merge({})
  local ch, chOver = runOf('CH', 8000, stC)
  local ru, ruOver = runOf('ru', 8000, stC)
  local no, noOver = runOf(nil, 8000, stC)
  check('country: Switzerland calmer than the settings, Russia less so', ch.reckless < no.reckless and ru.reckless > no.reckless
    and ch.calm > no.calm, ch.reckless .. ' ' .. no.reckless .. ' ' .. ru.reckless)
  check('country: over the limit by the country', chOver < noOver and ruOver > noOver, chOver .. ' ' .. noOver .. ' ' .. ruOver)
  local un = select(2, runOf('ZZ', 4000, stC))
  check('country: an unlisted one drives by the settings', math.abs(un - noOver) < 1)
  local off = S.merge({ byCountry = false })
  check('country: switched off', S.country(off, 'CH') == nil and off.byCountry == false)
  local none = runOf('GE', 500, S.merge({ shares = { calm = 100, normal = 0, reckless = 0 } }))
  check('country: a share at 0 stays 0', none.calm == 500)
  local okT = true
  for cc, p in pairs(S.COUNTRY) do
    okT = okT and #cc == 2 and #p.shares == 3 and p.road[1] <= p.road[2] and p.town[1] <= p.town[2]
  end
  check('country: the table is whole', okT and S.COUNTRY.DE and S.COUNTRY.US and S.COUNTRY.RU)
end

-- the open autobahn (S.openRoad)
do
  local v120 = 120 / 3.6
  local function e(t) t.oneWay = t.oneWay ~= false return t end
  check('autobahn: the class default in a bend', S.openRoad(e { speedLimit = 30, posted = -33.3, lanes = '++' }, 'DE'))
  check('autobahn: nothing posted, straight', S.openRoad(e { speedLimit = 33.33 }, 'de'))
  check('autobahn: a sign of 120 in a bend is kept', not S.openRoad(e { speedLimit = 30, posted = 33.3 }, 'DE'))
  check('autobahn: 100 and 130 are signs', not S.openRoad(e { speedLimit = 100 / 3.6 }, 'DE') and not S.openRoad(e { speedLimit = 130 / 3.6 }, 'DE'))
  check('autobahn: a tight bend, a one-lane ramp, a two-way road are not', not S.openRoad(e { speedLimit = 20, posted = -33.3 }, 'DE')
    and not S.openRoad(e { speedLimit = v120, lanes = '+' }, 'DE') and not S.openRoad(e { speedLimit = v120, oneWay = false }, 'DE'))
  check('autobahn: Germany only', not S.openRoad(e { speedLimit = v120 }, 'AT') and not S.openRoad(e { speedLimit = v120 }, nil)
    and not S.openRoad(nil, 'DE'))
  local lo, hi = 1e9, 0
  for _ = 1, 4000 do
    local d = S.driver(S.merge({ shares = { calm = 0, normal = 1, reckless = 0 } }), math.random, nil, 'DE')
    local c = S.cap(d, v120, 1, true) * 3.6
    lo, hi = math.min(lo, c), math.max(hi, c)
    if S.cap(d, v120) * 3.6 > 134 then hi = 999 end
  end
  check('autobahn: normal 125-170 there, by the sign elsewhere', lo >= 124.9 and lo < 128 and hi > 167 and hi <= 170.1, lo .. ' ' .. hi)
  local truck = S.driver(S.merge({ shares = { calm = 0, normal = 1, reckless = 0 } }), math.random, { Weight = 9000, Power = 300 }, 'DE')
  check('autobahn: a truck keeps under 92', S.cap(truck, v120, 1, true) * 3.6 <= 92.1)
  check('autobahn: a driver from before the border', math.abs(S.cap({ style = 'calm', under = 0 }, v120, 1, true) * 3.6 - 117.5) < 0.1)
  check('autobahn: reckless still without a cap', S.cap({ style = 'reckless' }, v120, 1, true) == nil)
  check('autobahn: rain slows it too', S.cap({ style = 'calm', open = 30 }, v120, 0.8, true) == 24)
  local keep = S.merge({ autobahn = false, topSpeed = false })
  check('settings: the new switches are kept', keep.autobahn == false and keep.topSpeed == false and S.merge({}).autobahn == true)
  local saved = {}
  for _, k in ipairs(S.SAVED_KEYS) do saved[k] = true end
  check('settings: the new switches are saved', saved.byCountry and saved.autobahn and saved.topSpeed and saved.parked and saved.hwSemis)
end

-- buses and trucks: no reckless driver, the outer lane, a bus's speed
do
  local bad = nil
  for _ = 1, 200 do
    local d = S.driver(S.merge({ shares = { calm = 0, normal = 0, reckless = 1 } }), math.random, nil, 'RU', 12.9)
    local cap = S.cap(d, 130 / 3.6)
    if d.style == 'reckless' or d.keepLeft or d.lanePref ~= 0 or not d.heavy or cap * 3.6 > 98.01 then bad = d.style .. ' ' .. tostring(cap) end
  end
  check('a 13 m coach, reckless drivers only: a normal one, 98 km/h at most', bad == nil, bad)
  local d = S.driver(S.merge({ shares = { calm = 0, normal = 1, reckless = 0 } }), math.random, nil, nil, 12.9)
  check('... in town by the limit', S.cap(d, 50 / 3.6) < 70 / 3.6)
  check('a heavy truck by its weight, a van not', S.isHeavy(nil, { Weight = 9000 }) and not S.isHeavy(5.5, { Weight = 2400 }) and not S.isHeavy(nil, nil))
  local r = S.driver(S.merge({ shares = { calm = 0, normal = 0, reckless = 1 } }), math.random, nil, 'RU', 4.8)
  check('a car: as before', r.style == 'reckless' and not r.heavy and S.cap(r, 30) == nil)
end

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
