-- The in-car gear after a launch (lua/vehicle/extensions/beamngEarth/trafficstyles/launchGear.lua) with the car's Lua mocked.
-- luajit mod/tests/test_trafficstyles_launchgear.lua  (traffic driver styles, ported from the add-on's tests)
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end

local speed = 24
obj = {
  getDirectionVector = function() return { x = 0, y = 1, z = 0 } end,
  getVelocity = function() return { x = 0, y = speed, z = 0 } end,
}
local gb, eng = nil, { maxAV = 650 }
powertrain = {
  getDevice = function(name) if name == 'gearbox' then return gb elseif name == 'mainEngine' then return eng end end,
  getDevicesByType = function() return {} end,
}
local shifted
local modeSet
controller = { mainController = { gearboxBehavior = 'arcade', shiftToGearIndex = function(i) shifted = i end,
  setGearboxMode = function(m) modeSet = m controller.mainController.gearboxBehavior = m end } }
ai = { mode = 'traffic' }

local G = require('beamngEarth/trafficstyles/launchGear')
G.WATCH_S = 1e9   -- (the watch: tested on its own below; here once, on the first frame)

-- a VAZ 2106 like box: 3.67 2.10 1.36 1.00, the final drive 4.1 and 0.29 m wheels folded into outputAV
local vaz = { 3.67, 2.10, 1.36, 1.00 }
local function outAV(ms) return ms / 0.29 * 4.1 end
check('pick: 87 km/h -> 4th (340 rad/s in the band)', G.pickGear(vaz, outAV(24), 170, 440) == 4)
check('pick: 50 km/h -> 4th (198 rad/s, still in the band)', G.pickGear(vaz, outAV(14), 170, 440) == 4)
check('pick: 30 km/h -> 2nd (3rd under the band)', G.pickGear(vaz, outAV(8.33), 170, 440) == 2, G.pickGear(vaz, outAV(8.33), 170, 440))
check('pick: 20 km/h -> 1st (2nd under the band)', G.pickGear(vaz, outAV(5.5), 170, 440) == 1)
check('pick: crawling -> 1st, the nearest to the band', G.pickGear(vaz, outAV(1), 170, 440) == 1)
check('pick: far too fast -> top gear, the nearest', G.pickGear(vaz, outAV(80), 170, 440) == 4)
check('pick: standing, no ratios, nil', G.pickGear(vaz, 0, 170, 440) == nil and G.pickGear(nil, 100, 170, 440) == nil)
check('pick: reverse speed counts as its size', G.pickGear(vaz, -outAV(24), 170, 440) == 4)
check('pick: neutral and reverse ratios skipped', G.pickGear({ [-1] = -3.5, [0] = 0, 3.67, 2.1 }, outAV(14), 170, 440) == 2)

-- manual: through the controller, up only
gb = { type = 'manualGearbox', gearIndex = 1, gearRatios = vaz, outputAV1 = outAV(24) }
shifted = nil
local to, from = G.shift()
check('manual: 1st at 87 km/h -> 4th through shiftToGearIndex', to == 4 and from == 1 and shifted == 4, tostring(to) .. ' ' .. tostring(shifted))
gb.gearIndex = 4 shifted = nil
check('manual: already in 4th, left alone', G.shift() == nil and shifted == nil)
gb.gearIndex = 1 gb.outputAV1 = outAV(100) eng.maxAV = 300  -- (a top of 300: the band up to 240)
shifted = nil
G.shift()
check('manual: past every band, the top gear (the nearest)', shifted == 4, shifted)
eng.maxAV = 650
gb.gearIndex = -1 shifted = nil
check('manual: in reverse, left alone', G.shift() == nil and shifted == nil)
gb.gearIndex = 1
speed = 3 shifted = nil
check('manual: slower than MIN_MS, left to itself', G.shift() == nil and shifted == nil)
speed = 24

-- automatic: the gearbox itself, as the stock controller does
local set
gb = { type = 'automaticGearbox', gearIndex = 1, gearRatios = { 4.2, 2.4, 1.5, 1.0, 0.75 }, outputAV1 = outAV(24),
  setGearIndex = function(self, i, t) set = { i, t } end }
shifted = nil
to = G.shift()
check('automatic: 1st at 87 km/h -> a high gear through setGearIndex', to and to >= 4 and set and set[1] == to and shifted == nil, to)

-- others: left alone
gb = { type = 'dctGearbox', gearIndex = 1, gearRatios = vaz, outputAV1 = outAV(24) }
local r, why = G.shift()
check('dual clutch: left alone', r == nil and why == 'dctGearbox')
gb = nil
r, why = G.shift()
check('no gearbox (electric): left alone', r == nil and why == 'no gearbox')

-- armed by a push, shifted once it is over
gb = { type = 'manualGearbox', gearIndex = 1, gearRatios = vaz, outputAV1 = outAV(24) }
shifted = nil
G.arm(0.5)
G.updateGFX(0.3)
check('armed: not during the push', shifted == nil)
G.updateGFX(0.3)
check('armed: not before AFTER_S past it', shifted == nil)
G.updateGFX(0.1)
check('armed: right after it (0.5 + AFTER_S)', shifted == 4 and G.shifts == 1)
shifted = nil
G.updateGFX(1)
check('armed: once only', shifted == nil)
G.updateGFX(1)
check('not armed: nothing', shifted == nil and G.shifts == 1)
-- realistic shifting: put back into arcade first (as the AI does), the gear on the next try; no AI: left alone
gb = { type = 'manualGearbox', gearIndex = 1, gearRatios = vaz, outputAV1 = outAV(24) }
controller.mainController.gearboxBehavior = 'realistic'
shifted, modeSet = nil, nil
local r0, w0 = G.shift()
check('realistic: no gear yet, put into arcade', r0 == nil and w0 == 'to arcade' and modeSet == 'arcade' and shifted == nil)
controller.mainController.gearboxBehavior = 'realistic'
shifted, modeSet = nil, nil
local s0 = G.shifts
G.arm(0.5) G.updateGFX(0.7)
check('realistic, armed: into arcade, not shifted in that frame', modeSet == 'arcade' and shifted == nil)
G.updateGFX(0.05)
check('realistic, armed: not before RETRY_S', shifted == nil)
G.updateGFX(0.06)
check('realistic, armed: shifted on the retry, through arcade', shifted == 4 and G.shifts == s0 + 1)
controller.mainController.gearboxBehavior = 'realistic'
controller.mainController.setGearboxMode = function() end   -- (a controller that will not switch)
shifted = nil
local k0 = G.skipped
G.arm(0) G.updateGFX(0.2) G.updateGFX(0.2) G.updateGFX(0.2)
check('realistic and stuck there: one retry, then given up, never shifted', shifted == nil and G.skipped == k0 + 1 and G.why == 'to arcade')
controller.mainController.gearboxBehavior = 'arcade'
ai.mode = 'disabled'
shifted = nil
local r1, w1 = G.shift()
check('AI off: left alone', r1 == nil and w1 == 'ai disabled' and shifted == nil)
ai.mode = 'traffic'
powertrain.getDevice = function() error('boom') end
G.arm(0) G.updateGFX(1)
check('an error inside: counted as skipped, nothing thrown', G.skipped >= 1)

-- the watch: arcade back while the traffic AI drives, worn synchros mended
local told = {}
obj.queueGameEngineLua = function(_, s) told[#told + 1] = s end
objectId = 77
controller.mainController.setGearboxMode = function(m) modeSet = m controller.mainController.gearboxBehavior = m end
powertrain.getDevice = function(name) if name == 'gearbox' then return gb elseif name == 'mainEngine' then return eng end end
controller.mainController.gearboxBehavior = 'realistic'
gb = { type = 'manualGearbox', gearIndex = 5, gearRatio = 0, maxExpectedInputTorque = 200,
  gearRatios = { [-1] = -3.2, [0] = 0, 3.2, 2.1, 1.5, 1.1, 0, 0.7 }, initialGearRatios = { [-1] = -3.2, [0] = 0, 3.2, 2.1, 1.5, 1.1, 0.9, 0.7 },
  synchroWear = { [-1] = 0, [0] = 0, 0, 0.1, 0.3, 0.6, 1, 0 }, previouslyReportedSynchroWear = { 0, 0, 0, 0.6, 1, 0 }, outputAV1 = 100 }
local inertia = 0
powertrain.calculateTreeInertia = function() inertia = inertia + 1 end
modeSet = nil
local did = G.watch()
check('watch: realistic -> arcade', modeSet == 'arcade' and controller.mainController.gearboxBehavior == 'arcade' and did and did:find('arcade'), did)
check('watch: 5th (100 %, ratio 0) and 4th (60 %) mended', gb.gearRatios[5] == 0.9 and gb.synchroWear[5] == 0 and gb.gearRatios[4] == 1.1 and gb.synchroWear[4] == 0 and G.mended == 2, G.mended)
check('watch: lightly worn gears left as they are', gb.synchroWear[2] == 0.1 and gb.synchroWear[3] == 0.3)
check('watch: in the mended gear, its ratio now and the tree again', gb.gearRatio == 0.9 and inertia == 1 and math.abs(gb.invMaxExpectedOutputTorque - 1 / 180) < 1e-9)
check('watch: reverse and neutral untouched', gb.gearRatios[-1] == -3.2 and gb.gearRatios[0] == 0)
check('watch: told the game engine (arcade, mend)', #told == 2 and told[1]:find('onGearbox%(77, "arcade"') and told[2]:find('"mend", 2, 5'), told[1])
modeSet = nil told = {}
check('watch: nothing to do, nothing done', G.watch() == nil and modeSet == nil and #told == 0)
ai.mode = 'disabled'
controller.mainController.gearboxBehavior = 'realistic' gb.synchroWear[1] = 1
check('watch: not while the AI is off (the player may drive it)', G.watch() == nil and modeSet == nil and gb.synchroWear[1] == 1)
ai.mode = 'traffic'
gb = { type = 'automaticGearbox', gearIndex = 2, gearRatios = { 3, 2 } }
controller.mainController.gearboxBehavior = 'arcade'
check('watch: an automatic, nothing to mend', G.watch() == nil)
G.WATCH_S = 0.5
local tw = G.toArcade
controller.mainController.gearboxBehavior = 'realistic'
G.updateGFX(0.6)
check('watch: run from updateGFX', G.toArcade == tw + 1 and controller.mainController.gearboxBehavior == 'arcade')

print(string.format('%d passed, %d failed', pass, fail))
os.exit(fail == 0 and 0 or 1)
