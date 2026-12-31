-- The simplified cars' power at speed (lua/vehicle/extensions/beamngEarth/trafficstyles/topSpeed.lua), the car's Lua mocked.
-- luajit mod/tests/test_trafficstyles_topspeed.lua
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end
local function near(a, b) return math.abs(a - b) < 1e-6 end
local eng = { type = 'combustionEngine', outputTorqueState = 1, maxTorqueRating = 240 }
powertrain = { getDevicesByType = function(t) return eng and t == eng.type and { eng } or {} end }
electrics = { values = { wheelspeed = 10 } }
ai = { mode = 'traffic' }
v = { data = { vehicleDirectory = 'vehicles/simple_traffic/' } }
local function fresh() package.loaded['beamngEarth/trafficstyles/topSpeed'] = nil return require('beamngEarth/trafficstyles/topSpeed') end
local T = fresh()
check('gain: none in town and up to 90', T.gain(0) == 1 and T.gain(14) == 1 and T.gain(25) == 1)
check('gain: all of it at 130-200, none from 230', near(T.gain(36), T.GAIN) and near(T.gain(50), T.GAIN) and T.gain(64) == 1 and T.gain(80) == 1)
check('gain: rises and falls in between', T.gain(30) > 1 and T.gain(30) < T.GAIN and T.gain(60) > 1 and T.gain(60) < T.GAIN)
check('which cars', T.simplified('vehicles/simple_traffic/') and T.simplified('/vehicles/agent_traffic_eu2/')
  and not T.simplified('vehicles/etk800/') and not T.simplified(nil))
T.updateGFX(0.01)
check('slow: the engine as it is', eng.outputTorqueState == 1 and eng.maxTorqueRating == 240)
electrics.values.wheelspeed = 40
T.updateGFX(0.01) T.updateGFX(0.01)
check('fast: more torque, once', near(eng.outputTorqueState, 1.7), eng.outputTorqueState)
check('fast: the rating with it', near(eng.maxTorqueRating, 240 * 1.7))
eng.outputTorqueState = eng.outputTorqueState * 0.5              -- (damage)
electrics.values.wheelspeed = 10
T.updateGFX(0.01)
check('slow again: only the damage left', near(eng.outputTorqueState, 0.5) and near(eng.maxTorqueRating, 240), eng.outputTorqueState)
electrics.values.wheelspeed = 40
eng.outputTorqueState = 0                                        -- (disabled)
T.updateGFX(0.01)
check('a dead engine stays dead', eng.outputTorqueState == 0)
T.onReset()
check('reset: its own again', eng.outputTorqueState == 1 and near(eng.maxTorqueRating, 240))
T.updateGFX(0.01)
check('after the reset: on again', near(eng.outputTorqueState, 1.7))
_tdsTopSpeed = false
T.updateGFX(0.01)
check('switched off: its own', near(eng.outputTorqueState, 1) and near(eng.maxTorqueRating, 240))
_tdsTopSpeed = true
T.updateGFX(0.01)
ai.mode = 'disabled'
T.updateGFX(0.01)
check('not driven by the traffic AI: its own', near(eng.outputTorqueState, 1))
ai.mode = 'traffic'
T.updateGFX(0.01) T.onExtensionUnloaded()
check('unloaded: its own', near(eng.outputTorqueState, 1) and near(eng.maxTorqueRating, 240))
v.data.vehicleDirectory = 'vehicles/etk800/'
T = fresh() T.updateGFX(0.01)
check('a full car: left alone', near(eng.outputTorqueState, 1))
v.data.vehicleDirectory = 'vehicles/simple_traffic/'
eng.type = 'electricMotor'
T = fresh() T.updateGFX(0.01)
check('an electric one: left alone', near(eng.outputTorqueState, 1))
eng = nil
T = fresh()
check('no engine: no error', pcall(T.updateGFX, 0.01) and pcall(T.onReset) and pcall(T.onExtensionUnloaded))

-- with the full car's figures (_tdsTopSpec)
local V3 = {}
V3.__index = V3
V3.__mul = function(a, k) return setmetatable({ x = a.x * k, y = a.y * k, z = a.z * k }, V3) end
function V3:length() return math.sqrt(self.x ^ 2 + self.y ^ 2 + self.z ^ 2) end
function V3:dot(b) return self.x * b.x + self.y * b.y + self.z * b.z end
local function vec(x, y, z) return setmetatable({ x = x, y = y or 0, z = z or 0 }, V3) end
check('share: none to 90, all of it in between, none past the top speed', T.share(25, 69) == 0 and T.share(50, 69) == 1 and T.share(70, 69) == 0)
check('share: a slow car: fades at its own top speed', T.share(47.5, 47.5) < 0.2 and T.share(44, 47.5) == 1)
check('engine: the full car\'s power', near(T.specGain(50, 69, 100, 220), 2.2) and near(T.specGain(20, 69, 100, 220), 1))
check('engine: at most GAIN_MAX, never less than its own', near(T.specGain(50, 69, 100, 900), T.GAIN_MAX) and T.specGain(45, 60, 100, 60) == 1
  and T.specGain(45, 60, 0, 60) == 1)
check('air: a body no worse than the full car: nothing taken off', T.dragShare(50, 69, 0.28, 270000) == 0 and T.dragShare(50, 69, 0, 1) == 0)
check('air: never more than DRAG_MAX', T.dragShare(50, 69, 50, 270000) == T.DRAG_MAX)

-- a run at full throttle: does it get to the full car's top speed? (power at the wheels 85 %, 75 % of the best on average)
local pushA, pushT, speed, K = nil, 0, 26, 1.2
local function setup(kind, ps)
  eng = { type = kind, outputTorqueState = 1, maxTorqueRating = 370, maxPower = ps, maxPowerThrottleMap = ps * 735.5 }
  pushA, pushT = nil, 0
  thrusters = { getAccelDt = function() return pushT end, applyAccel = function(a, t) pushA, pushT = a, t end }
  obj = { getVelocity = function() return vec(speed) end, getDirectionVector = function() return vec(1) end,
    calcTotalAeroForces = function() return vec(-K * speed * speed) end, calcBeamStats = function() return { total_weight = 1500 } end }
  v.data.vehicleDirectory = 'vehicles/simple_traffic/'
  ai.mode, _tdsTopSpeed = 'traffic', true
  T = fresh()
end
local function run(ps, spec, k, kind)
  K, speed = k, 26
  setup(kind or 'combustionEngine', ps)
  _tdsTopSpec = spec
  for _ = 1, 240 * 10 do
    electrics.values.wheelspeed, pushT, pushA = speed, 0, nil
    T.updateGFX(0.1)
    local f = ps * 735.5 * eng.outputTorqueState * 0.85 * 0.75 / speed - K * speed * speed - 1500 * 9.81 * 0.012 + (pushA and pushA.x * 1500 or 0)
    speed = speed + f / 1500 * 0.1
  end
  return speed
end
local kc6, own = run(179, { ms = 68.9, hp = 366 }, 1.2), run(179, nil, 1.2)
check('KC6: to 90-101 % of 248 km/h', kc6 > 0.9 * 68.9 and kc6 < 1.01 * 68.9, kc6 * 3.6)
check('... without the figures far less', own < 0.8 * kc6, own * 3.6)
local covet = run(106, { ms = 50.6, hp = 78 }, 1.17)
check('Covet, its engine stronger than the full one: not past 182 km/h', covet > 0.88 * 50.6 and covet < 1.01 * 50.6, covet * 3.6)
local lux = run(312, { ms = 55, hp = 284 }, 1.0)
check('Bastion: not past 198 km/h', lux > 0.9 * 55 and lux < 1.01 * 55, lux * 3.6)

-- the electric ones: their motor's power cap and limiter too
local lim, act
controller = { mainController = { setTopSpeedLimitTemporary = function(x) lim = x end, setTopSpeedLimitTemporaryActive = function(x) act = x end } }
speed, K = 40, 1
setup('electricMotor', 187)
_tdsTopSpec = { ms = 49.7, hp = 321 }
electrics.values.wheelspeed = 40
T.updateGFX(0.1)
check('electric: more torque and power, the limiter at the full car\'s', eng.outputTorqueState > 1.6 and near(eng.maxPowerThrottleMap, 187 * 735.5 * eng.outputTorqueState) and lim == 49.7 and act == true)
T.onExtensionUnloaded()
check('electric, unloaded: all its own', near(eng.outputTorqueState, 1) and near(eng.maxPowerThrottleMap, 187 * 735.5) and lim == nil and act == false)

-- when not to push
setup('combustionEngine', 179)
_tdsTopSpec = { ms = 68.9, hp = 366 }
pushT = 0.4
T.updateGFX(0.1)
check('a launch is on: not pushed', pushA == nil)
pushT = 0
obj.getDirectionVector = function() return vec(0.5, 0.86) end
T.updateGFX(0.1)
check('sliding: not pushed', pushA == nil)
obj.getDirectionVector = function() return vec(1) end
T.updateGFX(0.1)
check('driving straight: pushed forward, by less than the air holds it back', pushA and pushA.x > 0 and pushA.x * 1500 < K * speed * speed)
pushA = nil
ai.mode = 'disabled'
T.updateGFX(0.1)
check('not driven by the traffic AI: not pushed', pushA == nil and near(eng.outputTorqueState, 1))
ai.mode, eng.outputTorqueState = 'traffic', 0
T.updateGFX(0.1)
check('a dead engine: not pushed', pushA == nil and eng.outputTorqueState == 0)
T.onReset()
electrics.values.wheelspeed, speed = 20, 20
T.updateGFX(0.1)
check('in town: nothing', pushA == nil and near(eng.outputTorqueState, 1))
T.onReset()
electrics.values.wheelspeed, speed = 45, 10
T.updateGFX(0.1)
check('wheelspin at the start: nothing', pushA == nil and near(eng.outputTorqueState, 1))
_tdsTopSpec = nil
print(string.format('%d passed, %d failed', pass, fail))
os.exit(fail == 0 and 0 or 1)
