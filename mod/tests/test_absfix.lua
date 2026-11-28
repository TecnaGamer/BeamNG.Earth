-- luajit mod/tests/test_absfix.lua
-- The ABS fix on snow and ice (vehicle extension beamngEarth_absFix): the brake functions wrapped through the stock
-- setWheelBrakeUpdate, the ground speed as the ABS's reference only while a tyre is on snow / ice and the brake is on,
-- the stock functions back when off.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local check, near = T.check, T.near
local F = dofile(dir .. '/../beamng_earth/lua/vehicle/extensions/beamngEarth/absFix.lua')

-- pure
local a, ia, c = F.reference(4, 0.25, false, 1, 12, true)
check(a == 12 and c == true, 'engaged and braking: the ground speed')
near(ia, 1 / 12, 1e-9, 'its inverse')
a = F.reference(10, 0.1, true, 1, 12, false)
check(a == 10, 'not engaged: the estimate')
a = F.reference(10, 0.1, true, 0, 12, true)
check(a == 10, 'no brake: the estimate')
a = F.reference(14, 1 / 14, true, 1, 12, true)
check(a == 14, 'an estimate above the ground speed is kept')

-- runtime: two wheels and a driveshaft rotator, the stock API
local seen = {}
local function stockABS(name)
  return function(wd, brake, inv, airspeed, cut, dt) seen[#seen + 1] = { name, airspeed, cut, wd.slipRatioTarget } return 100 end
end
local noABS = function() return 50 end
local wrs = {}
for i, name in ipairs({ 'FL', 'FR', 'shaft' }) do
  wrs[i - 1] = { name = name, updateBrakeABS = stockABS(name), updateBrakeNoABS = noABS }
end
local apiCalls = 0
_G.wheels = {
  wheelRotators = wrs, wheelRotatorCount = 3, wheelCount = 2,
  wheels = { [0] = wrs[0], [1] = wrs[1] },
  setWheelBrakeUpdate = function(name, n, abs)
    apiCalls = apiCalls + 1
    for i = 0, 2 do if wrs[i].name == name then wrs[i].updateBrakeNoABS, wrs[i].updateBrakeABS = n, abs end end
  end,
}
local ground = 13
_G.obj = { getGroundSpeed = function() return ground end }
local orig = wrs[0].updateBrakeABS
F.set(true)
check(apiCalls == 3 and wrs[0].updateBrakeABS ~= orig, 'on: every rotator wrapped through the stock API')
F.set(true)
check(apiCalls == 3, 'on again: no change')
-- on dry asphalt: the stock reference
wrs[0].contactMaterialID1, wrs[1].contactMaterialID1 = 10, 10
F.updateGFX(0.016)
check(wrs[0].updateBrakeABS(wrs[0], 1, 0.25, 4, false, 0.0005) == 100 and seen[#seen][2] == 4, 'dry: the estimate')
-- one tyre on snow: engaged
wrs[1].contactMaterialID1 = 22
F.updateGFX(0.016)
wrs[2].updateBrakeABS(wrs[2], 1, 0.25, 4, false, 0.0005)
check(seen[#seen][1] == 'shaft' and seen[#seen][2] == 13 and seen[#seen][3] == true, 'snow: the ground speed, rotators too')
wrs[0].updateBrakeABS(wrs[0], 0, 0.25, 4, false, 0.0005)
check(seen[#seen][2] == 4, 'no brake: untouched')
wrs[0].slipRatioTarget = 0.18
wrs[1].contactMaterialID1 = 22
F.updateGFX(0.016)
seen = {}
wrs[0].updateBrakeABS(wrs[0], 0.6, 0.25, 4, false, 0.0005)
check(wrs[0].slipRatioTarget == 0.18, 'snow: the stock slip target')
-- split grip: the right front on an icy shoulder, the left front on asphalt
wrs[0].contactMaterialID1, wrs[1].contactMaterialID1 = 10, 21
wrs[1].slipRatioTarget = 0.18
F.updateGFX(0.016)
wrs[1].updateBrakeABS(wrs[1], 0.6, 0.25, 4, false, 0.0005)
check(seen[#seen][2] == 13, 'ice: engaged')
near(seen[#seen][4], F.iceTarget(1 / 13), 1e-12, 'the tyre on ice: the ice target')
check(wrs[1].slipRatioTarget == 0.18, 'its own target given back after the call')
wrs[0].updateBrakeABS(wrs[0], 0.6, 0.25, 4, false, 0.0005)
check(seen[#seen][4] == 0.18 and seen[#seen][2] == 13,
  'split grip: the tyre on asphalt keeps the stock target (the car-wide speed reference)')
wrs[2].slipRatioTarget = 0.18
wrs[2].updateBrakeABS(wrs[2], 0.6, 0.25, 4, false, 0.0005)
check(seen[#seen][4] == 0.18, 'a rotator without a contact: the stock target')
near(F.iceTarget(1 / 13.4) + 2 / 13.4, 0.03 + 0.8 / 13.4, 1e-12, 'ice: the total target 9 % at 30 mph')
check(F.status():find('ice=1', 1, true) ~= nil, 'status: one tyre on ice')
-- ice to asphalt: the target follows the tyre's contact at once
wrs[1].contactMaterialID1 = 10
wrs[0].contactMaterialID1 = 21
F.updateGFX(0.016)
wrs[1].updateBrakeABS(wrs[1], 0.6, 0.25, 4, false, 0.0005)
check(seen[#seen][4] == 0.18, 'off the ice: the stock target again')
wrs[0].slipRatioTarget = 0.18
wrs[0].updateBrakeABS(wrs[0], 0.6, 0.25, 4, false, 0.0005)
near(seen[#seen][4], F.iceTarget(1 / 13), 1e-12, 'the other tyre onto ice: its target')
wrs[0].contactMaterialID1, wrs[1].contactMaterialID1 = 10, 10
F.updateGFX(0.016)
wrs[0].updateBrakeABS(wrs[0], 0.6, 0.25, 4, false, 0.0005)
check(seen[#seen][2] == 4 and seen[#seen][4] == 0.18, 'all on asphalt: stock reference and target')
check(F.status():find('engaged=false', 1, true) and F.status():find('wrapped=3', 1, true), 'status')
-- off: the stock functions back
F.set(false)
check(wrs[0].updateBrakeABS == orig and apiCalls == 6, 'off: the stock functions back')
F.updateGFX(0.016)
check(F.status():find('on=false engaged=false', 1, true), 'off: idle')
-- another controller sets its own function while the fix is on: it keeps it when the fix goes off
F.set(true)
local theirs = function() return 7 end
wheels.setWheelBrakeUpdate('FR', noABS, theirs)
local n0 = apiCalls
F.set(false)
check(wrs[1].updateBrakeABS == theirs, "a newer function set meanwhile: kept")
check(wrs[0].updateBrakeABS == orig and wrs[2].updateBrakeABS ~= theirs and apiCalls == n0 + 2,
  'the others: the stock functions back')
F.set(true)
check(wrs[1].updateBrakeABS ~= theirs and wrs[1].updateBrakeABS(wrs[1], 0, 1, 1, false, 0.001) == 7,
  'on again: the newer function wrapped, not the old stock one')
F.set(false)
check(wrs[1].updateBrakeABS == theirs, 'off again: the newer function back')

T.done('test_absfix')
