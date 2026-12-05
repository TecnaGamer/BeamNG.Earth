-- luajit mod/tests/test_trafficstyles_sighook.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_sighook.lua (from the project folder): reckless drivers run yellow lights (the wrapper in a car's Lua).
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

-- a stand-in for the vehicle's mapmgr: setSignals keeps the table, updateSignals (a local in the game) writes in place
mapmgr = {}
function mapmgr.setSignals(data) mapmgr.signalsData = data end
local function updateSignals(n1, n2, idx, action) mapmgr.signalsData[n1][n2][idx].action = action end
mapmgr.setSignals({ a = { b = { { action = 0, pos = 'p1' } } } })
local reported
obj = { queueGameEngineLua = function(_, s) reported = s end, getId = function() return 9 end }

local src = require('beamngEarth/trafficstyles/sighook')
assert(load(src .. '\n_tdsRunYellow = true'))()
check('wrapper in, reported back', _tdsSig == true and reported and reported:find('onSigHook%(9, true%)'), reported)
local sig = mapmgr.signalsData.a.b[1]
check('green reads green', sig.action == 0 and sig.pos == 'p1')
updateSignals('a', 'b', 1, 1)
check('yellow reads go for a reckless driver', sig.action == 0)
updateSignals('a', 'b', 1, 2)
check('red stays red', sig.action == 2)
updateSignals('a', 'b', 1, 3)
check('a stop sign stays', sig.action == 3)
_tdsRunYellow = false
updateSignals('a', 'b', 1, 1)
check('yellow for any other driver', sig.action == 1)
-- a new signals table later (a new road graph): wrapped too
_tdsRunYellow = true
mapmgr.setSignals({ c = { d = { { action = 1 } } } })
check('a new table wrapped', mapmgr.signalsData.c.d[1].action == 0)
-- sent again: one wrapper only
local before = mapmgr.setSignals
assert(load(src .. '\n_tdsRunYellow = false'))()
check('sent again: not wrapped twice, the flag set', mapmgr.setSignals == before and _tdsRunYellow == false
  and mapmgr.signalsData.c.d[1].action == 1)

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
