-- The warm engine (lua/vehicle/extensions/beamngEarth/trafficstyles/warmEngine.lua) with the car's Lua mocked.
-- luajit mod/tests/test_trafficstyles_warmengine.lua  (traffic driver styles, ported from the add-on's tests)
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end

local function coldThermals()
  return { engineBlockTemperature = -9, cylinderWallTemperature = -9, oilTemperature = -9, coolantTemperature = -9, exhaustTemperature = -9 }
end
local eng = { ignitionCoef = 1, thermals = coldThermals() }
local engines = { eng, { electric = true } }
powertrain = { getDevicesByCategory = function(c) return c == 'engine' and engines or {} end }
ai = { mode = 'disabled' }
local W = require('beamngEarth/trafficstyles/warmEngine')

W.updateGFX(0.02)
check('not the traffic AI: left cold', eng.thermals.exhaustTemperature == -9 and eng.thermals.oilTemperature == -9)
ai.mode = 'traffic'
W.updateGFX(0.02)
local t = eng.thermals
check('warmed up', t.engineBlockTemperature == 80 and t.cylinderWallTemperature == 80 and t.oilTemperature == 80 and t.coolantTemperature == 80)
check('exhaust over the vapour limit', t.exhaustTemperature > 150)
t.exhaustTemperature, t.oilTemperature = 120, 60
W.updateGFX(0.02)
check('exhaust kept hot, the rest left to the game', t.exhaustTemperature == 200 and t.oilTemperature == 60)
t.exhaustTemperature = 480
W.updateGFX(0.02)
check('never cooled', t.exhaustTemperature == 480)
for _, off in ipairs({ { isStalled = true }, { isDisabled = true }, { ignitionCoef = 0 } }) do
  local e = { ignitionCoef = 1, thermals = coldThermals() }
  for k, v in pairs(off) do e[k] = v end
  engines[1] = e
  W.updateGFX(0.02)
  check('engine off: the exhaust cools', e.thermals.exhaustTemperature == -9)
end
eng.thermals = coldThermals()
eng.thermals.coolantTemperature = nil
engines[1] = eng
W.onReset()
W.updateGFX(0.02)
check('reset: warm again; air cooled: no coolant made up', eng.thermals.oilTemperature == 80 and eng.thermals.coolantTemperature == nil)

print(string.format('%d passed, %d failed', pass, fail))
os.exit(fail == 0 and 0 or 1)
