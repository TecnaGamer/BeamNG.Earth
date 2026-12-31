-- luajit mod/tests/test_trafficstyles_winter.lua  (traffic driver styles, ported from the add-on's tests)
-- driving by the road's grip.
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local W = require('beamngEarth/trafficstyles/winter')
local S = require('beamngEarth/trafficstyles/styles')

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end
local function near(a, b, eps) return a and b and math.abs(a - b) <= (eps or 1e-6) end

-- the grip from BeamNG.Earth
local mult = nil
check('grip: no Earth: dry', W.grip() == 1)
package.loaded['beamngEarth/winter'] = { AI_MARGIN = 1, aiParams = function() return mult and { staticFrictionCoefMult = mult } or nil end }
check('grip: a dry road (nil): dry', W.grip() == 1)
mult = 0.95 * 0.45
check('grip: the share of dry asphalt', near(W.grip(), 0.45), W.grip())
package.loaded['beamngEarth/winter'].AI_MARGIN = 0.75
mult = 0.95 * 0.45 * 0.75
check('grip: Earth\'s margin taken out', near(W.grip(), 0.45), W.grip())
package.loaded['beamngEarth/winter'].aiParams = function() error('x') end
check('grip: an error: dry', W.grip() == 1)

-- speed, planning, aggression
check('dry: nothing changed', W.speedFactor(1) == 1 and W.speedFactor(0.9) == 1 and W.plan('normal', 1) == nil
  and W.aggression('reckless', 0.7, 1) == 0.7 and W.accel('normal', 2, 1) == 2)
local prev = 1
local down = true
for g = 0.89, 0.05, -0.02 do
  local f = W.speedFactor(g)
  if f > prev + 1e-9 or f < 0.5 then down = false end
  prev = f
end
check('speed: the less grip the slower, at least half', down)
check('plan: under the real friction, reckless closest to it', W.plan('calm', 0.4) < W.plan('normal', 0.4)
  and W.plan('normal', 0.4) < W.plan('reckless', 0.4) and W.plan('reckless', 0.4) < 0.4 * W.DRY)
check('aggression: held, never raised', W.aggression('reckless', 0.7, 0.4) == W.AGGRESSION.reckless and W.aggression('calm', 0.2, 0.4) == 0.2)
check('braking: no more than the grip gives', W.accel('normal', 2.4, 0.2) < 0.2 * W.DRY * 9.81 and W.accel('calm', 1, 0.8) == 1)

-- slowing in time with that braking
check('brakeCap: without a grip as before', S.brakeCap('calm', 25, 14, 100) == S.brakeCap('calm', 25, 14, 100, 99))
check('brakeCap: slippery: earlier', S.brakeCap('calm', 40, 14, 100, 0.8) < S.brakeCap('calm', 40, 14, 100))
check('lookDist: slippery: farther', S.lookDist(20, 0.8) > S.lookDist(20) and S.lookDist(20, 5) == S.lookDist(20))

-- spots
local function spot(t) local s = { x = 100, y = 0, z = 0, ux = 1, uy = 0, hl = 10, hw = 2, fs = 0.3 } for k, v in pairs(t or {}) do s[k] = v end return s end
local f, d = W.spotAhead({ spot() }, 0, 0, 0, 1, 0, 200)
check('spot: ahead, to its start', f == W.SPOT_BAD_SLOW and near(d, 90), d)
check('spot: a mild one', W.spotAhead({ spot({ fs = 0.5 }) }, 0, 0, 0, 1, 0, 200) == W.SPOT_SLOW)
check('spot: grippy enough: none', W.spotAhead({ spot({ fs = 0.7 }) }, 0, 0, 0, 1, 0, 200) == nil)
check('spot: reckless: only the worst', W.spotAhead({ spot({ fs = 0.5 }) }, 0, 0, 0, 1, 0, 200, true) == nil
  and W.spotAhead({ spot() }, 0, 0, 0, 1, 0, 200, true) == 1)
check('spot cap: reckless: sheds no speed', near(W.spotCap(40, 1, 0, 2, 47, true), 47) and near(W.spotCap(40, 1, 0, 2, 30, true), 40))
check('spot cap: got into its way late: lifted off for, not braked', near(W.spotCap(25, 0.82, 0, 2, 25), 25 - W.SPOT_LIFT_MS))
check('spot cap: a share off, gently from afar', near(W.spotCap(20, 0.9, 0), 18) and W.spotCap(20, 0.9, 100, 2) > 20
  and W.spotCap(5, 0.5, 0) == W.SPOT_MIN_MS)
check('spot: on it', select(2, W.spotAhead({ spot() }, 95, 0, 0, 1, 0, 200)) == 0)
check('spot: passed', W.spotAhead({ spot() }, 115, 0, 0, 1, 0, 200) == nil)
check('spot: out of reach', W.spotAhead({ spot() }, 0, 0, 0, 1, 0, 50) == nil)
check('spot: the other lane', W.spotAhead({ spot({ y = 5 }) }, 0, 0, 0, 1, 0, 200) == nil)
check('spot: a crossing road\'s', W.spotAhead({ spot({ ux = 0, uy = 1 }) }, 0, 0, 0, 1, 0, 200) == nil)
check('spot: a bridge over', W.spotAhead({ spot({ z = 8 }) }, 0, 0, 0, 1, 0, 200) == nil)
check('spot: drawn the other way round', W.spotAhead({ spot({ ux = -1 }) }, 0, 0, 0, 1, 0, 200) ~= nil)
check('spot: the nearest', select(2, W.spotAhead({ spot(), spot({ x = 50 }) }, 0, 0, 0, 1, 0, 200)) == 40)

-- Winter Road Grip's list
local wst = { on = true, traffic = true }
winterRoadGrip = { getSettings = function() return wst end, getSpots = function() return { spot() } end }
check('spots: taken', W.spots() and #W.spots() == 1)
wst.traffic = false
check('spots: not felt by the traffic: none', W.spots() == nil)
winterRoadGrip = nil
check('spots: without that mod: none', W.spots() == nil)

-- in the car
local stat, params, sets = 0.47, { staticFrictionCoefMult = 0.427 }, 0
obj = { getStaticFrictionCoef = function() return stat end }
ai = { mode = 'traffic', getParameters = function() return params end,
  setParameters = function(t) sets = sets + 1 for k, v in pairs(t) do params[k] = v end end }
local D = dofile(HERE .. '/../beamng_earth/lua/vehicle/extensions/beamngEarth/trafficstyles/winterDrive.lua')
local function product() return params.staticFrictionCoefMult * stat end
D.updateGFX(1)
check('car: nothing set yet: not touched', sets == 0)
D.set(0.25)
check('car: the game says the real grip: the product as asked', near(product(), 0.25), product())
stat = 0.96
D.updateGFX(0.6)
check('car: the game says dry asphalt: the product as asked too', near(product(), 0.25), product())
local n = sets
D.updateGFX(0.6)
check('car: unchanged: not written again', sets == n)
params.staticFrictionCoefMult = 0.427          -- (BeamNG.Earth's own, sent again)
D.updateGFX(0.1)
check('car: looked at every CHECK_S', sets == n)
D.updateGFX(0.5)
check('car: put back after Earth\'s', near(product(), 0.25))
stat = 0
params.staticFrictionCoefMult = 0.3
D.updateGFX(0.6)
check('car: no wheel on the ground: left', params.staticFrictionCoefMult == 0.3)
stat = 0.5
D.set(nil)
check('car: off: the stock multiplier', params.staticFrictionCoefMult == D.STOCK)
local n2 = sets
D.updateGFX(0.6)
check('car: off: left alone', sets == n2)

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
