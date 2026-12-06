-- luajit mod/tests/test_trafficstyles_logger.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_logger.lua (from the project folder): the traffic logger's events.
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

local lines = {}
function log() end
function jsonEncode(t) return t end           -- (the lines stay tables here)
io.open = function() return { write = function(_, d) end, close = function() end } end
local asked = {}
function getObjectByID(id) return { queueLuaCommand = function(_, c) asked[#asked + 1] = { id = id, cmd = c } end } end
local nodes = { a = {}, b = {} }
map = { getMap = function() return { nodes = nodes } end }

local L = require('beamngEarth/trafficstyles/logger')
-- keep what is written: wrap table.concat use by catching out() through jsonEncode
local captured = {}
jsonEncode = function(t) captured[#captured + 1] = t return 'x' end
L.start({ on = true })

local function vec(x, y) return { x = x, y = y, length = function(s) return math.sqrt(s.x * s.x + s.y * s.y) end } end
local car = { isAi = true, state = 'active', speed = 20, pos = vec(0, 0), damage = 0,
  role = { name = 'standard', actionName = 'none', state = 'none' },
  tracking = { n1 = 'a', n2 = 'b', dirVec = vec(1, 0), alignment = 1, isOnRoad = true } }
local data = { [5] = car }
local function step(n, f)
  for _ = 1, n do
    if f then f() end
    L.update(0.5, data, {}, nil)
  end
end
local function events(name)
  local out = {}
  for _, e in ipairs(captured) do if e.k == 'ev' and e.ev == name then out[#out + 1] = e end end
  return out
end

step(4)
check('trace lines written', (function() for _, e in ipairs(captured) do if e.k == 'c' and e.id == 5 then return true end end end)())
check('no event while it just drives', #events('brake') == 0 and #events('uturn') == 0 and #events('across') == 0)

-- hard braking: 20 -> 10 m/s in a second
car.speed = 15 step(1)
car.speed = 10 step(1)
local b = events('brake')
check('hard braking logged', #b == 1 and b[1].from == 20 and b[1].v == 10, #b)
check('its AI asked', #asked >= 1 and asked[#asked].id == 5 and asked[#asked].cmd:find('beamngEarth_trafficstyles.onAiReport%(5, "brake@'))
car.speed = 4 step(1)
check('not again within 5 s', #events('brake') == 1)

-- turned round: heading east -> west within 6 s
car.speed = 6
for i = 1, 12 do
  local a = math.pi * i / 12
  step(1, function() car.tracking.dirVec = vec(math.cos(a), math.sin(a)) end)
end
check('u-turn logged', #events('uturn') >= 1, #events('uturn'))

-- stopped across the road
car.speed = 0 car.tracking.alignment = 0.1
step(6)
check('not yet across after 3 s', #events('across') == 0)
step(4)
local a = events('across')
check('stopped across logged', #a == 1 and a[1].stoppedS >= 4, #a)
-- stopped in line with the road (a red light): nothing
local car2 = { isAi = true, state = 'active', speed = 0, pos = vec(0, 0), role = car.role,
  tracking = { n1 = 'a', n2 = 'b', dirVec = vec(1, 0), alignment = 0.98, isOnRoad = true } }
data[6] = car2
step(12)
check('stopped at a light: no across event', (function() for _, e in ipairs(events('across')) do if e.id == 6 then return false end end return true end)())

-- the role changes
car.role = { name = 'standard', actionName = 'flee', state = 'none' }
step(1)
local r = events('role')
check('role change logged', #r >= 1 and r[#r].act == 'flee' and r[#r].prevAct == 'none')

-- the graph rebuilt: car 5's nodes gone, car 6's kept
nodes = { a = {}, b = {} }
car.tracking.n1, car.tracking.n2 = 'x', 'y'
L.onReload(data)
local rl = events('reload')
check('reload: lost and kept cars', #rl == 1 and rl[1].kept == 1 and #rl[1].lost == 1 and rl[1].lost[1] == 5 and rl[1].nodes == 2)
car.speed = 20 step(3)
car.speed = 9 step(2)
local b2 = events('brake')
check('events after it carry the time since the reload', b2[#b2] and b2[#b2].sinceReload ~= nil and b2[#b2].sinceReload < 5,
  b2[#b2] and b2[#b2].sinceReload)

-- a respawn: a jump the speed does not explain; no braking or u-turn read across it
car.speed = 20 car.tracking.dirVec = vec(1, 0) step(4)
local nb, nu = #events('brake'), #events('uturn')
car.pos = vec(600, 0) car.tracking.dirVec = vec(-1, 0) car.speed = 2
step(1)
local rs = events('respawn')
check('respawn logged', #rs == 1 and rs[1].jump == 600, #rs)
check('no braking / u-turn read across the respawn', #events('brake') == nb and #events('uturn') == nu)
-- driving on normally after it: positions follow the speed
for i = 1, 4 do car.pos = vec(600 - i * 1, 0) step(1) end
check('no second respawn while it drives on', #events('respawn') == 1)

-- BeamNG.Earth's counters
package.loaded['beamngEarth/navgraph'] = { HALO_M = 300, FAST_HALO_M = 650,
  status = function() return { nodes = 120, cutRespawns = 7, aheadRespawns = 3, oncomingRespawns = 2 } end }
step(25)
local es
for _, e in ipairs(captured) do if e.k == 'earth' then es = e end end
check('earth counters logged', es and es.cutRespawns == 7 and es.halo == 300 and es.nodes == 120)

-- the AI report
L.onAi(5, 'brake@1', { mode = 'traffic', brake = 1 })
check('ai report kept', captured[#captured].k == 'ai' and captured[#captured].mode == 'traffic' and captured[#captured].id == 5)

-- a car gone: forgotten
data[5] = nil
step(1)
check('gone car forgotten without errors', true)

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
